"""Run the preregistered v2 study, with resumable stages and sealed fresh trials."""
import fcntl
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def now():
    return datetime.now(timezone.utc).isoformat()


def write_status(info):
    temp = ROOT / ".status.tmp"
    temp.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    temp.replace(ROOT / "status.json")


def main():
    os.chdir(ROOT)
    lock = (ROOT / "schedule.lockfile").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Another supervisor owns this version.", flush=True)
        return
    path = ROOT / "status.json"
    if path.exists() and json.loads(path.read_bytes()).get("state") == "completed":
        return
    info = {"state":"running", "pid":os.getpid(), "start":now(), "stages":[]}
    logs = ROOT / "stage-logs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    logs.mkdir(parents=True)

    def stage(name, script, *args):
        log = logs / (name + ".log")
        row = {"stage":name, "start":now(), "log":log.relative_to(ROOT).as_posix()}
        info["stage"] = name
        info["stages"].append(row)
        write_status(info)
        with log.open("xb") as out:
            run = subprocess.run([sys.executable, "-Bu", "code/"+script+".py", *args],
                                 cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        row.update(end=now(), exit_code=run.returncode)
        write_status(info)
        if run.returncode:
            raise RuntimeError(f"{name} exited with status {run.returncode}")

    try:
        for rel, checksum in json.loads((ROOT/"sources-lock.json").read_bytes()).items():
            if hashlib.sha256((ROOT/rel).read_bytes()).hexdigest() != checksum:
                raise ValueError("Input changed: "+rel)
        stage("public-and-isolation","solve_v2","check")
        stage("native-controls","score_v2","--controls")
        stage("learning-sources","learn_v2","check")
        stage("retrieval-regression","rb_v2","regression","--root",".")
        stage("prior-05","learn_v2","freeze","--group","05")
        stage("prior-15","learn_v2","freeze","--group","15","--arm","old-skill")
        stage("retrieve-05","rb_v2","select","--root",".","--group","05")
        stage("train-15","learn_v2","train","--group","15")
        stage("freeze-15","learn_v2","freeze","--group","15","--workers","3")
        stage("retrieve-15","rb_v2","select","--root",".","--group","15")
        stage("blind-51","solve_v2","test","--workers","5")
        stage("score","score_v2")
        stage("server-replay","score_v2","--verify")
        info.update(state="completed", end=now())
    except Exception as error:
        info.update(state="paused", end=now(), error=str(error))
        write_status(info)
        raise
    write_status(info)


if __name__ == "__main__":
    main()
