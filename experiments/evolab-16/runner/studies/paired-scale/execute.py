"""Remote sealed 15-pair executor. Does not load a scorer or reference answer."""
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "vendor"))
from trial import AccountSession, Runner, Lab, pin, save, sha, tree, now, public_prompt, solve, text_hash, sealed


def probe():
    with tempfile.TemporaryDirectory() as name:
        parent = Path(name)
        public = parent / "public"
        public.mkdir()
        (public / "task.md").write_text("Dummy inventory", encoding="utf-8")
        (public / "test.csv").write_text("x\n17\n", encoding="utf-8")
        (parent / "private-dummy.txt").write_text("not public", encoding="utf-8")
        lab = Lab(public)
        try:
            assert "Dummy inventory" in str(lab.read_lines("task.md", 1))
            assert "17" in str(lab.query("SELECT x FROM test"))
            denied = []
            for target in ("../private-dummy.txt",str(parent / "private-dummy.txt"),
                           str(Path.home() / ".codex/auth.json"), "../runs",
                           "../../scoring/reference.json"):
                try:
                    lab.read_lines(target, 1)
                except ValueError:
                    denied.append(target.split("/")[-1])
                else:
                    raise RuntimeError("unexpected broker access")
            try:
                lab.query("ATTACH DATABASE ':memory:' AS extra")
            except Exception:
                pass
            else:
                raise RuntimeError("unexpected writable SQL broker")
        finally:
            lab.close()
    with AccountSession(model="gpt-5.6-luna", effort="medium", development_model=True) as session:
        check = dict(session.preflight)
    pin(HERE / "platform.json", {"time":now(), "account_owner_matches":True,
        "model_turns":0, "probe_read":True,"probe_sql":True,"denied_targets":denied,
        "sql_attach_denied":True,"platform":check}) if not (HERE/"platform.json").exists() else None
    print("no-model session and broker checks passed", flush=True)


def validate_plan():
    spec = json.loads((ROOT / "protocol.json").read_bytes())
    assert (spec["model"],spec["reasoning_effort"],spec["max_decisions_including_submission"],spec["timeout_s"]) == ("gpt-5.6-luna","medium",6,900)
    slots=spec["slots"]
    assert len(slots)==18 and {(s["variant"],s["condition"],s["rep"]) for s in slots} == {
        (v,c,r) for v in ("cert","masked") for c in ("base","skill","rule") for r in (1,2,3)}
    for s in slots:
        assert s["id"] == f'P15-{s["variant"]}-{s["condition"]}-r{s["rep"]}'
    prompts={}
    for variant in ("cert","masked"):
        public = ROOT/"pack"/variant/"public"
        lab=Lab(public)
        try:
            assert "task.md" in lab.docs
            prompts[variant]=text_hash(public_prompt(lab, "task.md"))
        finally:
            lab.close()
    notes={}
    for cond in ("skill","rule"):
        path=ROOT/"states"/cond/"note.md"
        assert sha(path)==spec["notes_sha256"][cond]
        notes[cond] = path.read_text("utf-8")
    pin(HERE / "run-lock.json", {"protocol":sha(ROOT/"protocol.json"),"prompts":prompts,
        "notes":spec["notes_sha256"],"engine":sha(Path(__file__)),"vendor":tree(HERE/"vendor"),
        "public":{v:tree(ROOT/"pack"/v/"public") for v in prompts}, "slot_ids":[s["id"] for s in slots]})
    return slots,prompts,notes


class PairedRunner:
    once = Runner.once
    def __init__(self):
        self.root=HERE
        self.stop=threading.Event()
        self.slots,self.prompts,self.notes=validate_plan()
    def one(self,s):
        v,c,i=s["variant"],s["condition"],s["id"]
        note=self.notes.get(c)
        attempt=self.once(i,solve("measurement-audit",note,public_dir=ROOT/"pack"/v/"public",instruction="task.md"))
        view=json.loads((attempt/"view.json").read_bytes())
        assert view["common_sha256"]==self.prompts[v]
        assert view["skill_sha256"]==(text_hash(note) if note is not None else None)
        return i
    def run(self):
        log=[]
        errors=[]
        # Every scan queues outstanding slots in their original order. Each uses a new session.
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            pending={}
            todo=iter(self.slots)
            while True:
                while not self.stop.is_set() and len(pending)<3:
                    s=next(todo,None)
                    if s is None:
                        break
                    log.append({"id":s["id"],"time":now()})
                    pending[pool.submit(self.one,s)]=s["id"]
                if not pending: break
                done,_=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
                for fut in done:
                    uid=pending.pop(fut)
                    try:
                        fut.result()
                        print("sealed",uid,flush=True)
                    except Exception as exc:
                        errors.append({"id":uid,"reason":str(exc)[:450]})
                        print("failed",uid,str(exc)[:450],flush=True)
        completed=[s["id"] for s in self.slots if (HERE/"runs"/s["id"]/"seal.json").is_file()]
        for uid in completed: sealed(HERE/"runs"/uid)
        threads={json.loads((HERE/"runs"/uid/"seal.json").read_bytes())["thread"] for uid in completed}
        assert len(threads)==len(completed)
        save(HERE/"run-status.json",{"time":now(),"planned":18,"sealed":completed,"dispatch":log,"errors":errors})
        return 0 if len(completed)==18 and not errors else 75

if __name__=="__main__":
    if sys.argv[1]=="probe":
        probe()
    elif sys.argv[1]=="check":
        validate_plan()
    elif sys.argv[1]=="run":
        with (HERE/"scheduler.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            sys.exit(PairedRunner().run())
    else:
        raise ValueError("unknown command")
