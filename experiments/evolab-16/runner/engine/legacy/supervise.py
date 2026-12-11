"""Start with python3 -Bu engine/supervise.py round15|coverage. Add --resume only after resolving a shared service pause."""
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

import trial

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
PAUSE = ROOT / "service-pause.json"
LINES = ("round15", "coverage")


def utc():
    return datetime.now(timezone.utc).isoformat()


@contextlib.contextmanager
def lock(path, blocking=True):
    import fcntl
    with path.open("a+") as stream:
        flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        fcntl.flock(stream, flags)
        yield


def request_pause(line, reason):
    with lock(ROOT / ".service-pause.lock"):
        if not PAUSE.exists():
            trial.save(PAUSE, {"utc": utc(), "line": line, "reason": reason[:500]})


def resume_pause(line):
    with lock(ROOT / ".service-pause.lock"):
        if PAUSE.exists():
            archive = ROOT / "service-pauses"
            archive.mkdir(exist_ok=True)
            os.replace(PAUSE, archive / f"resumed-by-{line}-{uuid.uuid4().hex}.json")


def is_network_error(message):
    return any(term in message.lower() for term in (
        "network", "disconnected", "transport", "broken pipe", "operation exceeded",
        "request timed out", "resource temporarily unavailable", "connection reset", "stream ended"))


def stage_main(line, stage):
    # Keep the original runner and freeze intact. This wrapper only adds a
    # synchronized service circuit; neither task material nor grading changes.
    stage_guard = threading.Lock()
    consecutive_network_ids = []
    class GuardedRunner(trial.Runner):
        def once(self, run_id, fn):
            if PAUSE.exists():
                self.stop.set()
                raise trial.ServiceBlocked("shared service pause active")
            already_sealed = (self.root / "runs" / run_id / "seal.json").is_file()
            try:
                value = super().once(run_id, fn)
            except trial.ServiceBlocked as exc:
                self.stop.set()
                request_pause(line, f"{run_id}: {exc}")
                raise
            except (RuntimeError, OSError, TimeoutError) as exc:
                with stage_guard:
                    if is_network_error(str(exc)) or isinstance(exc, TimeoutError):
                        if run_id not in consecutive_network_ids:
                            consecutive_network_ids.append(run_id)
                        if len(consecutive_network_ids) >= 2:
                            ids = ",".join(consecutive_network_ids)
                            request_pause(line, "consecutive exhausted network failures: " + ids)
                            self.stop.set()
                            raise trial.ServiceBlocked("shared network pause: " + ids) from exc
                    else:
                        consecutive_network_ids.clear()
                raise
            if not already_sealed:
                with stage_guard:
                    consecutive_network_ids.clear()
            return value
    trial.Runner = GuardedRunner
    sys.argv = ["trial.py", stage, "--protocol", str(ROOT / line / "protocol.json"), "--workers", "5"]
    trial.main()


class Supervisor:
    def __init__(self, line):
        self.line = line
        self.directory = ROOT / line
        self.protocol = trial.read_json(self.directory / "protocol.json")
        self.ids = [slot["id"] for slot in self.protocol["slots"]]
        self.tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
        self.logs = self.directory / "supervisor-runs" / self.tag
        self.logs.mkdir(parents=True)
        self.status = {"line": line, "invocation": self.tag, "pid": os.getpid(), "started_utc": utc(),
                       "max_workers": 5, "planned": len(self.ids), "stages": [], "returncode": None}

    def update(self, state, **kwargs):
        self.status.update(kwargs)
        self.status.update(state=state, updated_utc=utc(),
                           sealed=sum((self.directory / "runs" / k / "seal.json").is_file() for k in self.ids))
        trial.save(self.directory / "status.json", self.status)
        trial.save(self.logs / "status.json", self.status)

    def command(self, stage, extra=()):
        if stage in ("check", "train", "test"):
            command = [sys.executable, "-Bu", str(Path(__file__).resolve()), "_stage", self.line, stage]
        else:
            command = [sys.executable, "-Bu", str(ENGINE / "results_round.py"), self.line, *extra]
        for attempt in (1, 2):
            logfile = self.logs / f"{stage}-{attempt}.log"
            event = {"stage": stage, "attempt": attempt, "started_utc": utc(),
                     "log": logfile.relative_to(self.directory).as_posix()}
            self.status["stages"].append(event)
            self.update("running", active_stage=stage)
            print(utc(), self.line, stage, "started", flush=True)
            with logfile.open("x", encoding="utf-8") as log:
                with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as proc:
                    for line in proc.stdout:
                        log.write(line)
                        log.flush()
                        print(line.rstrip(), flush=True)
                        if line.startswith(("completed ", "blocked ")):
                            self.update("running", active_stage=stage)
                    code = proc.wait()
            event.update(ended_utc=utc(), returncode=code, sha256=trial.sha(logfile))
            self.update("running", active_stage=stage)
            if code >= 0 or attempt == 2 or PAUSE.exists():
                return code, logfile
            # Children interrupted by a signal may resume from their sealed slots.
            time.sleep(2)

    def incomplete(self, state, reason, primary_code):
        self.update(state, reason=reason, returncode=primary_code)
        if (ENGINE / "results_round.py").is_file():
            code, _ = self.command("incomplete", ("--incomplete", "--reason", reason))
            self.status["incomplete_snapshot_code"] = code
        self.update(state, reason=reason, returncode=primary_code, active_stage=None)
        return primary_code

    def work(self):
        self.update("starting")
        for required in ("trial.py", "results_round.py"):
            if not (ENGINE / required).is_file():
                return self.incomplete("blocked", "missing runner component: " + required, 1)
        for stage in (["check", "train", "test"] if self.line == "coverage" else ["check", "test"]):
            if PAUSE.exists():
                return self.incomplete("paused", trial.read_json(PAUSE)["reason"], 75)
            code, log = self.command(stage)
            if code == 75 or PAUSE.exists():
                if not PAUSE.exists():
                    request_pause(self.line, stage + " returned 75")
                return self.incomplete("paused", trial.read_json(PAUSE)["reason"], 75)
            if code == 0:
                continue
            if stage == "check" or code != 1:
                return self.incomplete("blocked", stage + f" exited {code}; see {log.name}", 1)
            failures = {}
            for entry in log.read_text("utf-8").splitlines():
                if entry.startswith("blocked "):
                    _, key, why = entry.split(" ", 2)
                    failures[key] = {"reason": why, "evidence": log.relative_to(self.directory).as_posix()}
            if not failures:
                return self.incomplete("blocked", stage + " crashed before declaring independent faults", 1)
            if stage == "train":
                self.status["training_issues"] = failures
                continue
            missing = {k for k in self.ids if not (self.directory / "runs" / k / "seal.json").is_file()}
            if not missing <= failures.keys():
                return self.incomplete("blocked", "some unsealed slots have no terminal fault evidence", 1)
            path = self.directory / "final-missing.json"
            trial.save(path, {k: failures[k] for k in sorted(missing)})
        missing = [k for k in self.ids if not (self.directory / "runs" / k / "seal.json").is_file()]
        if missing:
            listing = self.directory / "final-missing.json"
            if not listing.is_file() or set(missing) != set(trial.read_json(listing)):
                return self.incomplete("blocked", "incomplete batch: terminal records still missing", 1)
        elif (self.directory / "final-missing.json").exists():
            # Preserve prior classification with this invocation; every slot now sealed.
            os.replace(self.directory / "final-missing.json", self.logs / "prior-final-missing.json")
        code, _ = self.command("score")
        state = "scored_with_missing" if missing else "completed"
        self.update(state if code == 0 else "blocked", missing=len(missing), active_stage=None, returncode=code)
        return code


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "_stage" and sys.argv[2] in LINES and sys.argv[3] in ("check", "train", "test"):
        stage_main(sys.argv[2], sys.argv[3])
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("line", choices=LINES)
    parser.add_argument("--resume", action="store_true", help="archive an existing shared pause after fixing its cause")
    args = parser.parse_args()
    folder = ROOT / args.line
    try:
        with lock(folder / ".supervisor.lock", blocking=False):
            if args.resume:
                resume_pause(args.line)
            supervisor = Supervisor(args.line)
            try:
                return supervisor.work()
            except Exception as exc:
                supervisor.update("blocked", reason=repr(exc)[:500], returncode=1, active_stage=None)
                raise
    except BlockingIOError:
        print("supervisor already running for", args.line, flush=True)
        return 73


if __name__ == "__main__":
    raise SystemExit(main())
