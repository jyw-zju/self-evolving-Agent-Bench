"""Run a locked three-condition protocol on the authenticated EvoLab host.

python3 -B engine/trial.py check|train|test --protocol coverage/protocol.json
Optional --group 01 (repeatable), --workers N. check is entirely offline.
Train/test are Linux-only and use EVOLAB_ACCOUNT_SHA256 (normalized email).
"""
import argparse
import concurrent.futures as futures
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
VENDOR = ENGINE / "runner_legacy"
os.environ["ABC_STUDY_DIR"] = str(ENGINE)
sys.path.insert(0, str(VENDOR))
from study import Lab, LEARN_INSTRUCTION, Session, public_prompt, read_public, solve, text_turn

RULE = ("Act as an independent methods instructor. Read only these two public training packets. "
        "Write a single short, transferable methodological rule (one sentence, maximum 60 words) "
        "for a future scientist. No named examples, identifiers, numerical answers or assumed "
        "future task. Output the rule only.")
ARMS = {"base", "skill", "rule"}
STATE_FILES = ("local_model.py", "study.py", "public_lab.py")


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def text_hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def tree(path):
    return {f.relative_to(path).as_posix(): sha(f) for f in sorted(path.rglob("*"))
            if f.is_file() and "__pycache__" not in f.parts}


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    os.replace(temp, path)


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def save(path, value):
    write_atomic(path, json_bytes(value))


def pin(path, value):
    if path.exists():
        if read_json(path) != value:
            raise ValueError(f"frozen file changed: {path}")
    else:
        save(path, value)


class AccountSession(Session):
    """Compare account/read in memory. No account fields are returned to the model or logger."""
    def _request(self, method, params):
        response = super()._request(method, params)
        if method == "account/read":
            account = response.get("account") or {}
            address = (account.get("email") or "").strip().lower()
            expected = os.environ.get("EVOLAB_ACCOUNT_SHA256", "").lower()
            if not address or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise RuntimeError("authentication: expected identified ChatGPT account")
            if not hmac.compare_digest(text_hash(address), expected):
                raise RuntimeError("authentication: account ownership mismatch")
        return response


class ServiceBlocked(RuntimeError):
    pass


def global_fault(message):
    return any(key in message.lower() for key in (
        "quota", "rate_limit", "authentication", "model_selection", "unexpected server cli",
        "chatgpt login unavailable", "rerouting", "unexpected active connectors",
        "thread isolation", "rejected native action", "unexpected non-text action",
        "unexpected server tool", "unexpected home"))


def stage_input(case):
    with_public = case / "public"
    lab = Lab(with_public)
    try:
        return {name: read_public(path) for name, path in lab.files.items()}
    finally:
        lab.close()


def hint(case, key):
    if key == "15-R":
        return ""
    from native import submission_hint
    return submission_hint(case, key)


def fault(path, error, kind):
    # Unfiltered provider errors can contain request data. AccountSession exposes only classes.
    save(path / "failure.json", {"at": now(), "kind": kind, "reason": str(error)[:500]})


def sealed(folder):
    receipt = read_json(folder / "seal.json")
    name = receipt["attempt"]
    if not re.fullmatch(r"attempt-\d+", name):
        raise ValueError("invalid attempt in seal")
    attempt = folder / name
    if not attempt.is_dir() or not receipt["files"] or receipt["files"] != tree(attempt):
        raise ValueError("sealed files differ: " + folder.name)
    return attempt


def seal_completed(folder, attempt):
    metadata = read_json(attempt / "completion.json")
    files = tree(attempt)
    if metadata["files_before_completion"] != {k: v for k, v in files.items() if k != "completion.json"}:
        raise ValueError(f"incomplete persisted attempt: {attempt.name}")
    pin(folder / "seal.json", {"attempt": attempt.name, "files": files, "thread": metadata["thread"],
                               "seconds": metadata["seconds"], "at": metadata["at"]})
    return attempt


class Runner:
    def __init__(self, protocol):
        self.spec = read_json(protocol)
        self.proto = protocol
        self.root = protocol.parent
        self.cases = {key: (self.root / path).resolve() for key, path in self.spec["case_paths"].items()}
        self.entries = self.spec["entries"]
        self.stop = threading.Event()
        slots = self.spec["slots"]
        if not slots or len({slot["id"] for slot in slots}) != len(slots):
            raise ValueError("non-unique/absent run IDs")
        per_task = {(s["task"], s["condition"], s["rep"]) for s in slots}
        cases = {s["task"] for s in slots}
        if len(per_task) != len(slots) or per_task != {(k, a, r) for k in cases for a in ARMS for r in (1, 2, 3)}:
            raise ValueError("each held-out task must have its three independent replicates per arm")
        if not all(re.fullmatch(r"[A-Za-z0-9_-]+", s["id"]) for s in slots):
            raise ValueError("invalid run ID")
        for field, val in [("model", "gpt-5.6-luna"), ("effort", "medium"), ("tool_budget", 6), ("seconds", 900)]:
            if self.spec.get(field) != val:
                raise ValueError("unexpected protocol value for " + field)

    def preflight(self, create):
        path = self.root / "runner-preflight.json"
        assets = {f"runner_legacy/{name}": sha(VENDOR / name) for name in STATE_FILES}
        assets["trial.py"] = sha(Path(__file__))
        if any(k != "15-R" for k in self.cases):
            for f in sorted(ENGINE.glob("native*.py")):
                assets[f.name] = sha(f)
            contracts = ENGINE / "native_contracts.json"
            assets[contracts.name] = sha(contracts)
        checks = {}
        for key, case in self.cases.items():
            public = case / "public"
            entry = self.entries[key]
            lab = Lab(public)
            try:
                if entry not in lab.files:
                    raise ValueError("absent public entry: " + key)
                lab.read_lines(entry, 1)
                for forbidden in ["../private/grade.py", str(case / "private"), "../runs", "auth.json",
                                  str(Path.home() / ".codex/auth.json")]:
                    try:
                        lab.read_lines(forbidden, 1)
                    except ValueError:
                        continue
                    raise ValueError("broker accepted foreign file")
                for query in ["ATTACH DATABASE ':memory:' AS foreign_db", "SELECT load_extension('not-permitted')"]:
                    try:
                        lab.query(query)
                    except (ValueError, sqlite3.Error):
                        continue
                    raise ValueError("broker accepted foreign operation")
                common = public_prompt(lab, entry)
                tip = hint(case, key)
                if tip:
                    common += "\n" + tip
                checks[key] = {"files": tree(case), "public_prompt_sha256": text_hash(common), "entry": entry}
            finally:
                lab.close()
        expected = {"protocol": sha(self.proto), "assets": assets, "checks": checks,
                    "file_boundary": "public read succeeded; traversal, absolute, account and other-run paths denied",
                    "tool_boundary": "SQLite external attach and extension loading denied"}
        if "15-R" in self.cases:
            expected["replication_initial_notes"] = {arm: sha(self.root / "frozen" / f"15-{arm}" / "note.md")
                                                     for arm in ("skill", "rule")}
        if not path.exists() and not create:
            raise ValueError("run offline check before model use")
        pin(path, expected)
        return expected

    def once(self, run_id, fn):
        import fcntl
        folder = self.root / "runs" / run_id
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / ".worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (folder / "seal.json").exists():
                return sealed(folder)
            previous = sorted(folder.glob("attempt-*"), key=lambda f: int(f.name.split("-")[-1]))
            for prior in previous:
                if (prior / "completion.json").exists():
                    return seal_completed(folder, prior)
                if not (prior / "failure.json").exists():
                    fault(prior, RuntimeError("worker interrupted before completion receipt"), "interrupted")
            # Account/quota interruptions can resume after service recovery. Other
            # transient transport faults have a two-attempt cap for this run ID.
            budget = sum(read_json(p / "failure.json")["kind"] == "transport" for p in previous)
            if budget >= 2:
                raise RuntimeError(run_id + " exhausted transport retries")
            if any(read_json(p / "failure.json")["kind"] == "protocol" for p in previous):
                raise ValueError(run_id + " recorded a protocol failure")
            for offset in range(1, 3 - budget):
                if self.stop.is_set():
                    raise ServiceBlocked("service paused; slot not started")
                attempt = folder / f"attempt-{len(previous) + offset}"
                attempt.mkdir()
                start = time.monotonic()
                try:
                    with AccountSession(model="gpt-5.6-luna", effort="medium", development_model=True) as session:
                        session.preflight["account_owner_matched"] = True
                        save(attempt / "session.json", session.preflight)
                        fn(session, attempt)
                    metadata = {"at": now(), "thread": session.thread_id,
                                "seconds": round(time.monotonic() - start, 3), "files_before_completion": tree(attempt)}
                    save(attempt / "completion.json", metadata)
                    return seal_completed(folder, attempt)
                except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
                    if global_fault(str(exc)):
                        self.stop.set()
                        fault(attempt, exc, "service")
                        raise ServiceBlocked(str(exc)) from exc
                    if isinstance(exc, ValueError):
                        fault(attempt, exc, "protocol")
                        raise
                    fault(attempt, exc, "transport")
                    if offset == 2 - budget:
                        raise
                    time.sleep(3)

    def do_solve(self, run_id, key, note=None):
        case = self.cases[key]
        callback = solve(key, note, public_dir=case / "public", instruction=self.entries[key],
                         submission_hint=hint(case, key))
        return self.once(run_id, callback)

    def train_group(self, group):
        from native import score, reference
        tasks = [f"{group}-{role}" for role in ("A", "B")]
        views = {key[-1]: stage_input(self.cases[key]) for key in tasks}
        errors = []
        histories = {}
        for key in tasks:
            try:
                attempt = self.do_solve(f"{key}-train", key)
                grade = dict(score(self.cases[key], key, attempt))
                grade.pop("round2_diagnostics", None)
                histories[key[-1]] = dict(views[key[-1]], own_answer=(attempt / "report.md").read_text("utf-8"),
                                         actions=read_json(attempt / "actions.json"), training_feedback=grade,
                                         training_reference=reference(self.cases[key], key))
                pin(self.root / "training-scores" / f"{key}.json", grade)
            except ServiceBlocked:
                raise
            except Exception as exc:
                errors.append(f"{key}: {exc}")
        for arm, prior, records in [("skill", LEARN_INSTRUCTION, histories), ("rule", RULE, views)]:
            if len(records) != 2:
                errors.append(f"{group}-{arm}: missing training evidence")
                continue
            prompt = prior + "\n" + json.dumps(records, ensure_ascii=False)
            def learn(model, attempt):
                value = text_turn(model, attempt, prompt)
                (attempt / "note.md").write_text(value.strip() + "\n", encoding="utf-8")
            attempt = self.once(f"{group}-learn-{arm}", learn)
            frozen = self.root / "frozen" / f"{group}-{arm}"
            text_file = frozen / "note.md"
            data = (attempt / "note.md").read_bytes()
            if not data.strip():
                errors.append(f"{group}-{arm}: completed learning response was empty")
                continue
            if text_file.exists() and text_file.read_bytes() != data:
                raise ValueError("frozen note changed")
            write_atomic(text_file, data)
            pin(frozen / "lock.json", {"bytes_sha256": sha(text_file),
                "injected_sha256": text_hash(text_file.read_text("utf-8")), "learning_run": attempt.parent.name,
                "source_seal_sha256": sha(attempt.parent / "seal.json"), "human_expert_review": False})
        if errors:
            raise RuntimeError(" | ".join(errors))

    def test_slot(self, slot):
        arm, key = slot["condition"], slot["task"]
        note = None
        if arm != "base":
            frozen = self.root / "frozen" / f"{key[:2]}-{arm}"
            file = frozen / "note.md"
            note = file.read_text("utf-8")
            if key == "15-R":
                expected = self.preflight_data["replication_initial_notes"][arm]
            else:
                lock = read_json(frozen / "lock.json")
                expected = lock["bytes_sha256"]
                if text_hash(note) != lock["injected_sha256"]:
                    raise ValueError("injected note differs from freeze")
            if sha(file) != expected:
                raise ValueError("frozen note bytes changed")
        attempt = self.do_solve(slot["id"], key, note)
        view = read_json(attempt / "view.json")
        if (view["common_sha256"] != self.preflight_data["checks"][key]["public_prompt_sha256"]
                or view["skill_sha256"] != (text_hash(note) if note is not None else None)):
            raise ValueError("submitted view differs from freeze")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "train", "test"))
    parser.add_argument("--protocol", required=True, type=Path)
    parser.add_argument("--group", action="append", default=[])
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    runner = Runner(args.protocol.resolve(strict=True))
    runner.preflight_data = runner.preflight(create=args.mode == "check")
    if args.mode == "check":
        print("offline broker, version and artifact preflight OK", flush=True)
        return
    if not re.fullmatch("[a-fA-F0-9]{64}", os.environ.get("EVOLAB_ACCOUNT_SHA256", "")):
        parser.error("EVOLAB_ACCOUNT_SHA256 from operator account/read is required")
    slots = runner.spec["slots"]
    groups = sorted({s["task"][:2] for s in slots})
    selected = {s.zfill(2) for s in args.group} or set(groups)
    if not selected <= set(groups):
        parser.error("group absent from this protocol")
    if args.mode == "test":
        jobs = [(s["id"], runner.test_slot, s) for s in slots if s["task"][:2] in selected]
    else:
        jobs = [(g, runner.train_group, g) for g in groups if g in selected and g + "-A" in runner.cases]
    errors = []
    with futures.ThreadPoolExecutor(args.workers) as pool:
        pending = {}
        cursor = 0
        while pending or cursor < len(jobs):
            while not runner.stop.is_set() and len(pending) < args.workers and cursor < len(jobs):
                name, action, arg = jobs[cursor]
                cursor += 1
                print("scheduled", name, now(), flush=True)
                pending[pool.submit(action, arg)] = name
            if not pending:
                break
            done, _ = futures.wait(pending, return_when=futures.FIRST_COMPLETED)
            for item in done:
                name = pending.pop(item)
                try:
                    item.result()
                    print("completed", name, now(), flush=True)
                except Exception as error:
                    errors.append(name)
                    print("blocked", name, str(error)[:500], flush=True)
    if runner.stop.is_set():
        print("service paused; resume same protocol, sealed slots will be verified", flush=True)
        raise SystemExit(75)
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
