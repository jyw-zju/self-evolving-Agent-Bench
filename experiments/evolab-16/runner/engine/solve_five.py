"""Blind C trials. Only the task's public broker and the selected frozen text enter the model."""
import argparse
import concurrent.futures as futures
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading

ENGINE = Path(__file__).resolve().parent
LEGACY = ENGINE / "legacy"
sys.path.insert(0, str(LEGACY))
import native
import trial

ARMS = ("base", "demo-summary", "gdpevo-creator", "trace-summary", "reasoningbank")


def state_inputs(root, task, arm):
    if arm == "base":
        return None, {"condition": arm, "state_locks": {}, "note_path": None,
                      "injected_sha256": None}
    import methods
    note = methods.test_note(root, task, arm)
    path = Path(methods.state_path(root, task, arm)).resolve()
    locks = [root / "frozen" / task[:2] / arm / "state-lock.json"]
    if arm == "reasoningbank":
        locks.append(root / "retrieval" / task / "state-lock.json")
    digests = {}
    if not any(path.is_relative_to(lock.parent) for lock in locks):
        raise ValueError("note path is outside its scoped state")
    for lock in locks:
        material = trial.tree(lock.parent)
        del material["state-lock.json"]
        if material != trial.read_json(lock):
            raise ValueError("frozen files differ: " + str(lock))
        digests[lock.relative_to(root).as_posix()] = trial.sha(lock)
    if not isinstance(note, str) or not note.strip() or path.read_bytes().decode("utf-8") != note:
        raise ValueError(f"injected note differs from frozen bytes for {task}/{arm}")
    return note, {"condition": arm, "state_locks": digests,
                  "note_path": path.relative_to(root).as_posix(), "injected_sha256": trial.text_hash(note)}


def validate_evidence(attempt, task, state, note, check):
    view = trial.read_json(attempt/"view.json")
    common = (attempt/"input-1.txt").read_bytes().decode("utf-8")
    if note is not None:
        suffix = "\nFrozen training note:\n"+note
        if not common.endswith(suffix):
            raise ValueError("frozen note missing from actual input")
        common = common[:-len(suffix)]
    if (trial.text_hash(common) != check["public_prompt_sha256"] or
            view["common_sha256"] != check["public_prompt_sha256"] or view["task"] != task or
            view["steps"] != 6 or view["seconds"] != 900 or view["public_files"] != check["public"] or
            view["skill_sha256"] != state["injected_sha256"] or
            trial.read_json(attempt/"treatment.json") != state):
        raise ValueError("sealed view or frozen treatment mismatch: " + task)


class FiveRunner(trial.Runner):
    def __init__(self, protocol):
        self.proto = protocol.resolve(strict=True)
        self.root = self.proto.parent
        self.spec = trial.read_json(self.proto)
        self.stop = threading.Event()
        self.entries = self.spec["entries"]
        slots = self.spec["slots"]
        ids = {s["id"] for s in slots}
        tasks = {s["task"] for s in slots}
        allowed = {(t, a, r) for t in tasks for a in ARMS for r in (1,2,3)}
        actual = {(s["task"], s["condition"], s["rep"]) for s in slots}
        if (not slots or actual != allowed or len(slots) != len(allowed) or len(ids) != len(slots) or
                not all(re.fullmatch(r"[A-Za-z0-9_-]+", k) for k in ids) or
                not all(re.fullmatch(r"\d{2}-C\d*", t) for t in tasks)):
            raise ValueError("invalid/duplicate/missing five-condition positions")
        self.cases = {t:(self.root/self.spec["case_paths"][t]).resolve(strict=True) for t in sorted(tasks)}
        for t, p in self.cases.items():
            if not p.is_relative_to((self.root/"pack/groups").resolve()) or p.name != t.split("-")[1]:
                raise ValueError("case is outside the selected pack or has wrong role: "+t)
        for key, value in [("model","gpt-5.6-luna"),("effort","medium"),("tool_budget",6),("seconds",900)]:
            if self.spec.get(key) != value:
                raise ValueError("unexpected fixed " + key)

    def preflight(self, create=False):
        p = self.root/"solver-preflight.json"
        checks = {}
        prior = self.root/"prior_coverage/runner-preflight.json"
        prior_checks = trial.read_json(prior)["checks"] if prior.exists() else {}
        for task, path in self.cases.items():
            lab = trial.Lab(path/"public")
            entry = self.entries[task]
            try:
                lab.read_lines(entry,1)
                for denied in ("../private/grade.py","../runs",str(path/"private"),str(Path.home()/".codex/auth.json")):
                    try: lab.read_lines(denied,1)
                    except ValueError: continue
                    raise ValueError("unexpected file access")
                for sql in ["ATTACH DATABASE ':memory:' AS private_db","SELECT load_extension('not-permitted')"]:
                    try: lab.query(sql)
                    except (ValueError,sqlite3.Error): continue
                    raise ValueError("unexpected database access")
                # Historical solver ran on POSIX. Windows Path sorts case-insensitively
                # (02-C mixes uppercase and lowercase CSV names). Canonicalize the
                # view for independent Windows replay against the same first-turn bytes.
                lab.docs = dict(sorted(lab.docs.items(),key=lambda x:tuple(x[0].split("/"))))
                lab.tables = dict(sorted(lab.tables.items(),key=lambda x:tuple(x[1]["file"].split("/"))))
                lab.files = dict(sorted(lab.files.items(),key=lambda x:tuple(x[0].split("/"))))
                common = trial.public_prompt(lab,entry)
                hint = native.submission_hint(path,task)
                if hint:
                    common += "\n"+hint
                checks[task] = {"public":trial.tree(path/"public"), "files":trial.tree(path),
                                "entry":entry, "public_prompt_sha256":trial.text_hash(common)}
                if prior_checks and (checks[task]["public_prompt_sha256"] != prior_checks[task]["public_prompt_sha256"]
                                     or checks[task]["files"] != prior_checks[task]["files"]):
                    raise ValueError("case or common solver presentation differs from round 2: "+task)
            finally: lab.close()
        assets = [Path(__file__), ENGINE/"score_five.py", LEGACY/"trial.py", LEGACY/"native.py",
                  LEGACY/"native_contracts.json", LEGACY/"results_round.py",
                  *(LEGACY/"runner_legacy"/f for f in trial.STATE_FILES)]
        freeze = {"protocol":trial.sha(self.proto),"checks":checks,
                  "assets":{f.relative_to(ENGINE).as_posix():trial.sha(f) for f in assets}}
        if not create and not p.exists():
            raise ValueError("run offline check before trials")
        trial.pin(p,freeze)
        self.checks = checks

    def test_slot(self, slot):
        task, arm = slot["task"], slot["condition"]
        note, state = state_inputs(self.root,task,arm)
        case = self.cases[task]
        solve = trial.solve(task, note, public_dir=case/"public", instruction=self.entries[task],
                            submission_hint=native.submission_hint(case,task))
        def run(session,attempt):
            trial.save(attempt/"treatment.json",state)
            solve(session,attempt)
            validate_evidence(attempt,task,state,note,self.checks[task])
        att = self.once(slot["id"],run)
        validate_evidence(att,task,state,note,self.checks[task])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["check","test"])
    parser.add_argument("--protocol",type=Path,default=Path("protocol.json"))
    parser.add_argument("--group",action="append",default=[])
    parser.add_argument("--condition",action="append",choices=ARMS,default=[])
    parser.add_argument("--workers",type=int,default=5)
    parser.add_argument("--ready-only",action="store_true",help="Only submit slots whose state files have already been frozen")
    args = parser.parse_args()
    obj = FiveRunner(args.protocol)
    obj.preflight(create=args.mode=="check")
    if args.mode=="check":
        print("Validated public/broker views and original scoring bytes for",len(obj.cases),"held-out tasks.")
        return
    if not re.fullmatch(r"[a-fA-F0-9]{64}",os.environ.get("EVOLAB_ACCOUNT_SHA256","")) or args.workers < 1:
        parser.error("positive workers and authenticated operator digest required")
    groups = {g.zfill(2) for g in args.group} or {t[:2] for t in obj.cases}
    if not groups <= {t[:2] for t in obj.cases}:
        parser.error("unknown group")
    selected = []
    for s in obj.spec["slots"]:
        arm, task = s["condition"], s["task"]
        if task[:2] not in groups or (args.condition and arm not in args.condition):
            continue
        if args.ready_only and arm!="base":
            lock = obj.root/"frozen"/task[:2]/arm/"state-lock.json"
            if not lock.is_file() or (arm=="reasoningbank" and not (obj.root/"retrieval"/task/"state-lock.json").is_file()):
                continue
        selected.append(s)
    errors = []
    with futures.ThreadPoolExecutor(args.workers) as pool:
        jobs = {}
        cursor = 0
        while jobs or cursor<len(selected):
            while len(jobs)<args.workers and cursor<len(selected) and not obj.stop.is_set():
                s=selected[cursor]
                cursor+=1
                jobs[pool.submit(obj.test_slot,s)] = s["id"]
            if not jobs: break
            completed,_ = futures.wait(jobs,return_when=futures.FIRST_COMPLETED)
            for f in completed:
                k = jobs.pop(f)
                try:
                    f.result()
                    print("sealed",k,flush=True)
                except Exception as exc:
                    errors.append(k)
                    print("blocked",k,str(exc)[:300],flush=True)
    if obj.stop.is_set(): raise SystemExit(75)
    if errors: raise SystemExit(1)


if __name__=="__main__":
    main()
