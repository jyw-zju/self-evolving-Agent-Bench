"""Execute the frozen five-arm plan. Scores are inaccessible to the scheduler."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
ENGINE=ROOT/"engine"

def now():return datetime.now(timezone.utc).isoformat()
def read(p):return json.loads(p.read_bytes())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p,val):
    p.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as temp:temp.write((json.dumps(val,indent=2,ensure_ascii=False)+"\n").encode())
    os.replace(temp.name,p)
def check_bundle():
    for rel,expected in read(ROOT/"sources-lock.json").items():
        if sha(ROOT/rel)!=expected:raise ValueError("Input hash mismatch: "+rel)
    files={p.name:sha(p) for p in sorted(ENGINE.glob("*.py"))}
    files["protocol.json"]=sha(ROOT/"protocol.json")
    lock=ROOT/"execution-lock.json"
    if lock.exists() and read(lock)!=files:raise ValueError("Program bytes changed after launch")
    if not lock.exists():save(lock,files)

def main(resume):
    os.chdir(ROOT)
    lock=(ROOT/"driver.lockfile").open("a+")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    check_bundle()
    out=ROOT/"status.json"
    if out.exists():
        prev=read(out)
        if prev["state"]=="completed":return 0
        if not resume and prev["state"] in ("paused","blocked"):raise SystemExit("use --resume after resolving the recorded fault")
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    logs=ROOT/"stage-logs"/stamp
    logs.mkdir(parents=True)
    status={"started_utc":now(),"invocation":stamp,"pid":os.getpid(),"state":"running","stages":[]}
    def update(**changes):
        status.update(changes);status["updated_utc"]=now();save(out,status)
    def run(label,program,args):
        filename=logs/(label+".log")
        stage={"name":label,"start":now(),"log":filename.relative_to(ROOT).as_posix()}
        status["stages"].append(stage);update(stage=label);print(now(),label,"started",flush=True)
        with filename.open("x",encoding="utf-8") as stream:
            cmd=[sys.executable,"-Bu",str(ENGINE/program),*args]
            p=subprocess.run(cmd,stdout=stream,stderr=subprocess.STDOUT,cwd=ROOT)
        stage.update(end=now(),returncode=p.returncode,log_sha256=sha(filename));update()
        print(now(),label,"exit",p.returncode,flush=True)
        return p.returncode
    def stop(phase,code):
        update(state="paused" if code==75 else "blocked",stage=phase,returncode=code)
        return code
    for stage,program,args in [
            ("encoder-regression","retrieve_five.py",["regression"]),("learning-preflight","methods.py",["check"]),
            ("solver-preflight","solve_five.py",["check"])]:
        code=run(stage,program,args)
        if code:return stop(stage,code)
    code=run("learn","methods.py",["learn","--workers","5"])
    if code==75:return stop("learn",code)
    learning_code=code
    code=run("retrieve","methods.py",["retrieve"])
    if code==75:return stop("retrieve",code)
    retrieval_code=code
    # A failed method does not prevent the other predeclared conditions from running.
    code=run("test","solve_five.py",["test","--ready-only","--workers","6"])
    if code==75:return stop("test",code)
    slots=read(ROOT/"protocol.json")["slots"]
    missing=[s["id"] for s in slots if not (ROOT/"runs"/s["id"]/"seal.json").is_file()]
    update(planned=len(slots),sealed=len(slots)-len(missing),unfilled=missing,learn_code=learning_code,retrieve_code=retrieval_code)
    if missing:
        run("incomplete","score_five.py",["--incomplete"])
        return stop("review-unfilled",code or 1)
    code=run("score","score_five.py",[])
    if code:return stop("score",code)
    update(state="completed",stage="score",returncode=0)
    return 0

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--resume",action="store_true")
    sys.exit(main(parser.parse_args().resume))
