"""Offline preflight or resumable blind testing: python -B code/solve_v2.py check|test."""
import argparse
import concurrent.futures
import os
import re
import sqlite3
import sys
import threading
from pathlib import Path

CODE = Path(__file__).resolve().parent
sys.path.insert(0, str(CODE / "legacy"))
import trial

TASKS = ("05-C-v2", "15-C-v2")
ARMS = {"T": ("base", "skill", "rule"),
        "F": ("base", "demo-summary", "gdpevo-creator", "trace-summary", "reasoningbank"),
        "O": ("old-skill",)}
HINT = "Submit the JSON object requested by the public task. A direct JSON object is accepted."


def state_inputs(root, slot):
    task, arm = slot["task"], slot["condition"]
    evidence = {"id": slot["id"], "task": task, "line": slot["line"], "condition": arm,
                "rep": slot["rep"], "state_lock": None, "state_lock_sha256": None,
                "note_path": None, "injected_sha256": None}
    if arm == "base":
        return None, evidence
    folder = root / "states" / task[:2] / arm
    lock = folder / "state-lock.json"
    if any(p.is_symlink() for p in [folder, *folder.rglob("*")]):
        raise ValueError("symlink in frozen treatment: " + str(folder))
    files = trial.tree(folder)
    files.pop("state-lock.json", None)
    if files != trial.read_json(lock) or "note.md" not in files:
        raise ValueError("treatment lock mismatch: " + str(folder))
    note = (folder / "note.md").read_bytes().decode("utf-8")
    if not note.strip() or trial.text_hash(note) != files["note.md"]:
        raise ValueError("empty or changed treatment")
    evidence.update(state_lock=lock.relative_to(root).as_posix(), state_lock_sha256=trial.sha(lock),
                    note_path=(folder/"note.md").relative_to(root).as_posix(), injected_sha256=files["note.md"])
    return note, evidence


def check_attempt(attempt, note, treatment, checked):
    common = (attempt / "input-1.txt").read_bytes().decode("utf-8")
    if note is not None:
        suffix = "\nFrozen training note:\n" + note
        if not common.endswith(suffix):
            raise ValueError("state missing from actual first turn")
        common = common[:-len(suffix)]
    view = trial.read_json(attempt / "view.json")
    session = trial.read_json(attempt / "session.json")
    if (view != {"model":"gpt-5.6-luna", "task":treatment["task"],
                 "common_sha256":checked["public_prompt_sha256"], "skill_sha256":treatment["injected_sha256"],
                 "public_files":checked["public"], "steps":6, "seconds":900}
            or trial.text_hash(common) != view["common_sha256"]
            or trial.read_json(attempt / "treatment.json") != treatment):
        raise ValueError("actual solver view differs for " + treatment["id"])
    if (session.get("account_owner_matched") is not True or session.get("model") != view["model"]
            or session.get("effort") != "medium" or session.get("ephemeral") is not True
            or session.get("history_turns") != 0 or session.get("network_access") is not False
            or session.get("read_only") is not True or not session.get("thread_id")):
        raise ValueError("solver session attestation mismatch: " + treatment["id"])
    return session


class V2Runner(trial.Runner):
    def __init__(self, protocol):
        self.proto = protocol.resolve(strict=True)
        self.root = self.proto.parent
        self.stop = threading.Event()
        self.spec = trial.read_json(self.proto)
        slots = self.spec["slots"]
        expected = {(t, l, a, r) for t in TASKS for l, arms in ARMS.items()
                    if l != "O" or t == "15-C-v2" for a in arms for r in (1, 2, 3)}
        actual = {(s["task"], s["line"], s["condition"], s["rep"]) for s in slots}
        ids = {s["id"] for s in slots}
        if (actual != expected or len(slots) != 51 or len(ids) != 51
                or not all(re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in ids)):
            raise ValueError("missing, duplicate or invalid preregistered slots")
        for key, value in {"model":"gpt-5.6-luna", "effort":"medium", "tool_budget":6, "seconds":900}.items():
            if self.spec.get(key) != value:
                raise ValueError("mismatched protocol setting: " + key)
        self.pack = self.root / "pack"
        index = trial.read_json(self.pack/"index.json")
        self.entries = {e["id"]:e for e in index["tasks"] if e["id"] in TASKS}
        if set(self.entries) != set(TASKS):
            raise ValueError("held-out tasks missing from pack index")
        for task, e in self.entries.items():
            if (e["role"] != "C" or e["group"] != task[:2] or e["path"] != f"groups/{task[:2]}/C"
                    or e["public_entry"] != "task.md" or e["grade"] != "private/grade.py"):
                raise ValueError("unexpected indexed case layout: " + task)

    def preflight(self, create=False):
        manifest = trial.read_json(self.pack / "SHA256.json")
        tree = trial.tree(self.pack)
        tree.pop("SHA256.json")
        if tree != manifest or any(p.is_symlink() for p in self.pack.rglob("*")):
            raise ValueError("pack contents differ from original SHA256.json")
        checks = {}
        for task, e in self.entries.items():
            public = self.pack/e["path"]/"public"
            digests = trial.tree(public)
            if digests != e["public_sha256"]:
                raise ValueError("indexed public view differs from source: " + task)
            lab = trial.Lab(public)
            try:
                lab.read_lines(e["public_entry"], 1)
                for denied in ("../private/grade.py", str(self.root/"runs"), str(Path.home()/".codex/auth.json")):
                    try:
                        lab.read_lines(denied, 1)
                    except ValueError:
                        continue
                    raise ValueError("broker allowed forbidden file")
                for sql in ("ATTACH DATABASE ':memory:' AS private_db", "SELECT load_extension('not-permitted')"):
                    try:
                        lab.query(sql)
                    except (ValueError, sqlite3.Error):
                        continue
                    raise ValueError("broker allowed forbidden SQL")
                lab.docs = dict(sorted(lab.docs.items(),key=lambda x:tuple(x[0].split("/"))))
                lab.tables = dict(sorted(lab.tables.items(),key=lambda x:tuple(x[1]["file"].split("/"))))
                lab.files = dict(sorted(lab.files.items(),key=lambda x:tuple(x[0].split("/"))))
                common = trial.public_prompt(lab, e["public_entry"]) + "\n" + HINT
                checks[task] = {"public":digests, "public_prompt_sha256":trial.text_hash(common)}
            finally:
                lab.close()
        assets = [CODE/"solve_v2.py", CODE/"score_v2.py", CODE/"legacy/trial.py",
                  CODE/"legacy/results_round.py", *(CODE/"legacy/runner_legacy"/x for x in trial.STATE_FILES)]
        pin = self.root/"solver-preflight.json"
        if not create and not pin.is_file():
            raise ValueError("run the offline check before testing or scoring")
        trial.pin(pin, {"protocol_sha256":trial.sha(self.proto), "checks":checks,
                        "pack_manifest_sha256":trial.sha(self.pack/"SHA256.json"),
                        "assets":{p.relative_to(CODE).as_posix():trial.sha(p) for p in assets}})
        self.checks = checks

    def test_slot(self, slot):
        task = slot["task"]
        e = self.entries[task]
        note, treatment = state_inputs(self.root, slot)
        solve = trial.solve(task, note, public_dir=self.pack/e["path"]/"public",
                            instruction=e["public_entry"], submission_hint=HINT)
        def execute(session, attempt):
            trial.save(attempt/"treatment.json", treatment)
            solve(session, attempt)
            check_attempt(attempt, note, treatment, self.checks[task])
        attempt = self.once(slot["id"], execute)
        check_attempt(attempt, note, treatment, self.checks[task])
        print("sealed", slot["id"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["check", "test"])
    parser.add_argument("--protocol", type=Path, default=Path("protocol.json"))
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--ready-only", action="store_true", help="skip states pending generation")
    parser.add_argument("--group", choices=["05","15"], action="append")
    parser.add_argument("--condition", action="append", choices=sorted(set().union(*ARMS.values())))
    args = parser.parse_args()
    runner = V2Runner(args.protocol)
    runner.preflight(create=args.mode=="check")
    if args.mode == "check":
        print("Verified two source packets, 51 independent slots, public broker and fixed settings.")
        return
    if not re.fullmatch(r"[a-fA-F0-9]{64}", os.getenv("EVOLAB_ACCOUNT_SHA256","")) or args.workers < 1:
        parser.error("verified host account digest and positive worker count required")
    selected = []
    for slot in runner.spec["slots"]:
        group, arm = slot["task"][:2], slot["condition"]
        if (args.group and group not in args.group) or (args.condition and arm not in args.condition):
            continue
        if args.ready_only and arm!="base" and not (runner.root/"states"/group/arm/"state-lock.json").is_file():
            continue
        state_inputs(runner.root, slot)
        selected.append(slot)
    errors = []
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        jobs = {pool.submit(runner.test_slot, slot):slot["id"] for slot in selected}
        for job in concurrent.futures.as_completed(jobs):
            try:
                job.result()
            except Exception as exc:
                errors.append(jobs[job])
                print("failed", jobs[job], str(exc), file=sys.stderr, flush=True)
    if errors:
        raise SystemExit("unsealed positions: " + ", ".join(errors))


if __name__ == "__main__":
    main()
