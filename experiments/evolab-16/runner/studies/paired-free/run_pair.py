"""Offline-lock and execute the 18 frozen independent paired audit sessions."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import product
import os
from pathlib import Path
import re
import sqlite3
import threading

import trial

ARMS = ("base", "trace-summary", "reasoningbank")
VERSIONS = ("p", "q")
EXPECTED = dict(model="gpt-5.6-luna", effort="medium", tool_budget=6, seconds=900)


class PairedRunner(trial.Runner):
    def __init__(self, protocol):
        self.proto = protocol.resolve(strict=True)
        self.root = self.proto.parent
        self.spec = trial.read_json(self.proto)
        self.stop = threading.Event()
        slots = self.spec["slots"]
        expected = set(product(VERSIONS, ARMS, (1, 2, 3)))
        actual = {(s["task"], s["condition"], s["rep"]) for s in slots}
        if (len(slots) != 18 or actual != expected or len({s["id"] for s in slots}) != 18
                or any(not re.fullmatch(r"[A-Za-z0-9_-]+", s["id"]) for s in slots)):
            raise ValueError("Protocol must define 18 unique paired slots.")
        if any(self.spec.get(k) != v for k, v in EXPECTED.items()):
            raise ValueError("Model, effort, timing or tool protocol changed.")
        self.public = {}
        self.entries = self.spec.get("entries", dict.fromkeys(VERSIONS, "task.md"))
        for task in VERSIONS:
            canonical = self.root / "pack" / task / "public"
            name = self.spec.get("public_dirs", {}).get(task, str(canonical))
            if (self.root/name).resolve(strict=True) != canonical or not canonical.is_dir():
                raise ValueError("Unexpected public directory.")
            self.public[task] = canonical
        self.notes = {"base":None}
        for arm in ARMS[1:]:
            canonical = self.root/"frozen"/arm/"note.md"
            name = self.spec.get("note_paths", {}).get(arm, str(canonical))
            if (self.root/name).resolve(strict=True) != canonical:
                raise ValueError("Unexpected frozen note path.")
            self.notes[arm] = canonical.read_bytes().decode("utf-8")
            if not self.notes[arm].strip():
                raise ValueError("Empty frozen state.")

    def preflight(self, create):
        self.checks = {}
        for task, public in self.public.items():
            lab = trial.Lab(public)
            try:
                entry = self.entries[task]
                lab.read_lines(entry, 1)
                if not lab.tables:
                    raise ValueError("No public data tables.")
                table = next(iter(lab.tables))
                if not lab.query('SELECT count(*) FROM "'+table.replace('"','""')+'"')["rows"][0][0]:
                    raise ValueError("Empty public table.")
                for name in ("../private/reference.json", "../../q/public/task.md", "auth.json",
                             str(self.root/"protocol.json"), str(Path.home()/".codex/auth.json")):
                    try:
                        lab.read_lines(name, 1)
                    except ValueError:
                        continue
                    raise ValueError("Public broker exposed an out-of-scope file.")
                for sql in ("ATTACH DATABASE ':memory:' AS outside", "SELECT readfile('auth.json')"):
                    try:
                        lab.query(sql)
                    except (sqlite3.Error, ValueError):
                        continue
                    raise ValueError("Public broker accepted an out-of-scope SQL instruction.")
                self.checks[task] = {
                    "public":trial.tree(public),
                    "common_sha256":trial.text_hash(trial.public_prompt(lab, entry))}
            finally:
                lab.close()
        runtime = Path(__file__).resolve().parent
        snapshot = {"protocol_sha256":trial.sha(self.proto),
                    "freeze_sha256":trial.sha(self.root/"freeze.json"),
                    "pack":trial.tree(self.root/"pack"),
                    "arms":{arm:trial.text_hash(n) if n is not None else None for arm,n in self.notes.items()},
                    "public_broker":self.checks,
                    "runner_py":{p.relative_to(runtime).as_posix():trial.sha(p) for p in sorted(runtime.rglob("*.py"))}}
        lock = self.root/"runner-preflight.json"
        if not lock.exists() and not create:
            raise ValueError("Call check before test.")
        if not lock.exists() and (self.root/"runs").exists():
            raise ValueError("Cannot create first lock after starting sessions.")
        trial.pin(lock, snapshot)

    def test_slot(self, slot):
        task, arm = slot["task"],slot["condition"]
        note = self.notes[arm]
        solve = trial.solve(task, note, public_dir=self.public[task], instruction=self.entries[task])

        def validate(attempt):
            v = trial.read_json(attempt/"view.json")
            actual = (attempt/"input-1.txt").read_bytes().decode("utf-8")
            # study.put uses TextIO on Windows only; real runs occur on Linux.
            common = actual
            if note is not None:
                suffix = "\nFrozen training note:\n"+note
                if not actual.endswith(suffix):
                    raise ValueError("Frozen note differs from actual input.")
                common = actual[:-len(suffix)]
            if (v["task"] != task or v["model"] != self.spec["model"] or v["steps"] != 6 or v["seconds"] != 900
                    or v["common_sha256"] != self.checks[task]["common_sha256"]
                    or trial.text_hash(common) != v["common_sha256"] or v["public_files"] != self.checks[task]["public"]
                    or v["skill_sha256"] != (trial.text_hash(note) if note is not None else None)):
                raise ValueError("Actual solver view does not match preflight.")

        def attempt(session, folder):
            solve(session,folder)
            validate(folder)
        folder = self.once(slot["id"],attempt)
        validate(folder)

    def run(self, workers):
        # Preserve fixed dispatch order; already sealed IDs are only verified.
        slots = iter(self.spec["slots"])
        errors = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = {}
            exhausted = False
            while jobs or (not exhausted and not self.stop.is_set()):
                while not exhausted and not self.stop.is_set() and len(jobs)<workers:
                    slot = next(slots,None)
                    if slot is None:
                        exhausted = True
                        break
                    jobs[pool.submit(self.test_slot,slot)] = slot["id"]
                if not jobs:
                    break
                done,_ = wait(jobs, return_when=FIRST_COMPLETED)
                for future in done:
                    ident = jobs.pop(future)
                    try:
                        future.result()
                        print("sealed",ident,flush=True)
                    except Exception as exc:
                        errors.append(ident)
                        print("blocked",ident,str(exc)[:300],flush=True)
        if self.stop.is_set():
            return 75
        if errors:
            return 1
        ids = []
        for s in self.spec["slots"]:
            folder = self.root/"runs"/s["id"]
            trial.sealed(folder)
            ids.append(trial.read_json(folder/"seal.json")["thread"])
        if len(set(ids)) != 18 or not all(ids):
            raise ValueError("Missing or shared test sessions.")
        print("verified 18 distinct sealed submissions",flush=True)
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check","test"))
    parser.add_argument("--protocol", type=Path, default=Path("protocol.json"))
    parser.add_argument("--workers",type=int,default=6)
    args = parser.parse_args()
    obj = PairedRunner(args.protocol)
    obj.preflight(args.mode=="check")
    if args.mode=="check":
        print("offline paired conditions, data broker and freeze checks passed")
        return 0
    if os.name!="posix" or args.workers<1 or args.workers>18:
        parser.error("Test requires the Linux host and 1 to 18 workers.")
    if not re.fullmatch("[a-fA-F0-9]{64}",os.environ.get("EVOLAB_ACCOUNT_SHA256","")):
        parser.error("Set independently verified owner digest in EVOLAB_ACCOUNT_SHA256.")
    return obj.run(args.workers)


if __name__=="__main__":
    raise SystemExit(main())
