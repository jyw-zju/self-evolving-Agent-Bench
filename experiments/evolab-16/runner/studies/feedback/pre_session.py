"""One extra account initialization, limited to verified pre-session outages."""
import fcntl,time
def recover(root,stage,j,aa,trial,at,solve,note,pin_json,pin_text,examples):
    folder=root/stage/"runs"/j["id"]
    with (folder/".worker.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        previous=sorted(folder.glob("attempt-*"))
        if len(previous)!=2 or (folder/"seal.json").exists():return False
        for a in previous:
            if {f.name for f in a.iterdir()}!={"failure.json"}:return False
            if trial.read_json(a/"failure.json")["reason"]!="account/read: rpc_error_-32603":return False
        pin_json(root/"recovery"/(j["id"]+".json"),dict(id=j["id"],time=trial.now(),files=[trial.sha(a/"failure.json") for a in previous]))
        time.sleep(5)
        p=folder/"attempt-3"
        p.mkdir()
        start=time.monotonic()
        try:
            with trial.AccountSession(model="gpt-5.6-luna",effort="medium",development_model=True) as sess:
                sess.preflight["account_owner_matched"]=True
                trial.save(p/"session.json",sess.preflight)
                if stage=="tests":
                    value=note(j)
                    pin_json(p/"treatment.json",dict(**j,sha256=trial.text_hash(value)))
                    solve(j["task"],value)(sess,p)
                elif stage=="learning":
                    view=aa.project(examples[j["block"]],j["condition"])
                    msg=trial.text_turn(sess,p,aa.prompt(view),seconds=500)
                    pin_text(p/"note-full.md",msg)
                else: raise ValueError(stage)
            trial.save(p/"completion.json",dict(at=trial.now(),thread=sess.thread_id,seconds=round(time.monotonic()-start,3),files_before_completion=trial.tree(p)))
            trial.seal_completed(folder,p)
            if stage=="learning":pin_text(root/"frozen"/(j["id"]+".md"),aa.frozen(msg))
            return True
        except Exception as exc:
            trial.fault(p,exc,"pre_session_recovery")
            raise
