"""Run in an isolated version directory under sci-harbor-trials, python -B."""
import concurrent.futures as cf
import csv, fcntl, io, json, sys, threading
from pathlib import Path
CODE=Path(__file__).resolve().parent
ROOT=CODE.parent
BASE=ROOT.parent
PREV=BASE/"abc-trajectory-8arm-20261212-r1"
LEGACY=BASE/"five12-20261210-7921fe13/engine/legacy"
sys.path.insert(0,str(LEGACY))
import trial
import ablation as aa, feedback, shutil
TRAIN=BASE/aa.TRAIN
import casebook as cb
import solver_adapter as adapter
import solver_adapter_check as smoke
import verify_casebook as vc
from health import main as service_check

read=trial.read_json
pin=trial.pin
spec=aa.plan(ROOT.name)
CAT={k:v for k,v in cb.catalog(BASE).items() if k in {j["task"] for j in spec["training"]+spec["slots"]}}
def require(ok,reason):
    if not ok: raise ValueError(reason)
def keep(path,data):
    if path.exists():require(path.read_bytes()==data,"frozen mismatch: "+str(path))
    else: trial.write_atomic(path,data)
def pin_text(path,text):keep(path,text.encode("utf8"))
def pin_json(path,obj):keep(path,trial.json_bytes(obj))
def csvfile(p,rows):
    s=io.StringIO()
    w=csv.DictWriter(s,fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    keep(p,s.getvalue().encode("utf-8-sig"))

def prepare():
    pin_json(ROOT/"protocol.json",spec)
    previous=read(PREV/"source-lock.json")
    sources=trial.tree(CODE)
    for name in ("solver_adapter.py","casebook.py","health.py","verify_casebook.py","solver_adapter_check.py"):
        require(sources[name]==previous["code"][name],"historical adapter mismatch "+name)
    for p,h in previous["reused"].items(): require(trial.sha(BASE/p)==h,"old source drift "+p)
    used=[LEGACY/"runner_legacy/public_lab.py",LEGACY/"native_contracts.json",PREV/"source-lock.json",PREV/"case-lock.json",PREV/"preflight.json"]
    pin_json(ROOT/"source-lock.json",dict(code=sources,reused=previous["reused"],dependencies={str(p.relative_to(BASE)):trial.sha(p) for p in used}))
    cases=read(PREV/"case-lock.json")
    checks=read(PREV/"preflight.json")
    require(len(CAT)==18,"catalog")
    verify={}
    controls=[]
    for k,i in CAT.items():
        require(trial.tree(i["case"])==cases[k]["files"],"original pack differs "+k)
        verify[k]=adapter.preflight_case(i["public"],i["entry"],i["hint"])
        require(verify[k]==checks[k] and verify[k]["public"]==i["public_hashes"],"public mismatch "+k)
        controls.extend([(i,"reference",json.dumps(cb.reference(i),ensure_ascii=False)),(i,"blank","{}")])
        if i["family"]=="five12":
            neg=next(a["negative"] for a in read(vc.bucket(i)/"pack/index.json")["tasks"] if a["id"]==k)
        else:neg="targeted-error.json"
        controls.append((i,"targeted",(i["case"]/"private"/neg).read_text("utf-8-sig")))
    pin_json(ROOT/"case-lock.json",{k:cases[k] for k in CAT})
    with cf.ThreadPoolExecutor(4) as pool: outcomes=list(pool.map(vc.control,controls))
    results={i["key"]+"/"+n:x for (i,n,_),x in zip(controls,outcomes)}
    for (i,n,_),x in zip(controls,outcomes):
        if n=="targeted":require(x["raw"]<x["max"],"undetected targeted wrong answer: "+i["key"])
    pin_json(ROOT/"preflight.json",dict(views=verify,controls=results,broker=smoke.controls(),design=aa.checks()))
    rows=feedback.derive(TRAIN,CAT,spec)
    pin_json(ROOT/"feedback-lock.json",rows)
    ids=sorted({v["block"] for v in rows.values() if v["category"]=="format_only"})
    require(len(ids)==9,"format subgroup mismatch")
    pin_json(ROOT/"strata.json",dict(format_only_in_pair=ids,other=sorted({r["block"] for r in rows.values()}-set(ids))))
    for j in spec["training"]:
        src=TRAIN/"train/runs"/j["id"]
        dest=ROOT/"train/runs"/j["id"]
        a=trial.sealed(src)
        for p in [src/"seal.json",*a.iterdir()]:
            if p.is_file():keep(dest/p.relative_to(src),p.read_bytes())
        at("train",j["id"])
    for block in sorted({j["block"] for j in spec["training"]}):
        rr=records(block)
        for arm,previous_arm in [("F0","E3"),("F1","E4")]:
            vv=aa.project(rr,arm)
            require(vv==read(TRAIN/"views"/(block+"-"+previous_arm+".json")),"view differs from identical training context")
            require(aa.prompt(vv).encode()==(trial.sealed(TRAIN/"learning/runs"/(block+"-"+previous_arm))/"input.txt").read_bytes(),"prompt drift")
        for k,v in aa.project(rr,"F2").items():
            require({f:v[f] for f in aa.FIELDS["F1"]}==aa.project(rr,"F1")[k],"feedback nesting")
    print("Protocol locked, 18 exact packets, 54 scorer controls, broker and view boundaries checked.")

def runner(stage):
    r=trial.Runner.__new__(trial.Runner)
    r.root=ROOT/stage
    r.stop=stop
    return r

def solve(k,note):
    i=CAT[k]
    return adapter.solve(k,note,public_dir=i["public"],instruction=i["entry"],submission_hint=i["hint"])

def at(stage,ident):
    return trial.sealed(ROOT/stage/"runs"/ident)
def records(block):
    g,r=block.split("-")
    result={}
    for role in "AB":
        k=g+"-"+role
        i=CAT[k]
        a=at("train",k+"-"+r)
        adapter.verify_attempt(a)
        grade=cb.score(i,a)
        pin_json(ROOT/"train/feedback"/(k+"-"+r+".json"),grade)
        public={p.relative_to(i["public"]).as_posix():trial.read_public(p)
            for p in sorted(i["public"].rglob("*")) if p.is_file()}
        result[role]=dict(public=public,own_submission=(a/"report.md").read_bytes().decode(),
                          tools=aa.tool_events(read(a/"actions.json")),**read(ROOT/"feedback-lock.json")[k+"-"+r]["labels"])
    return result

def learn(job):
    ident=job["id"]
    view=aa.project(examples[job["block"]],job["condition"])
    pin_json(ROOT/"views"/(ident+".json"),view)
    prompt=aa.prompt(view)
    def one(session,p):
        msg=trial.text_turn(session,p,prompt,seconds=500)
        pin_text(p/"note-full.md",msg)
    a=runner("learning").once(ident,one)
    require((a/"input.txt").read_bytes()==prompt.encode(),"writer prompt drift")
    raw=(a/"note-full.md").read_bytes().decode()
    pin_text(ROOT/"frozen"/(ident+".md"),aa.frozen(raw))
    print("sealed",ident,flush=True)

def note(job):
    if job["condition"] not in aa.ARMS: raise ValueError("arm")
    path=ROOT/"frozen"/(job["block"]+"-"+job["condition"]+".md")
    value=path.read_bytes().decode()
    require(trial.text_hash(value)==states[path.stem]["note"],"changed note")
    return value

def test(job):
    text=note(job)
    def call(session,p):
        pin_json(p/"treatment.json",dict(**job,sha256=None if text is None else trial.text_hash(text)))
        solve(job["task"],text)(session,p)
    runner("tests").once(job["id"],call)
    print("sealed",job["id"],flush=True)

def status(phase,**extra):
    trial.save(ROOT/"status.json",dict(phase=phase,utc=trial.now(),counts={s:len(list((ROOT/s/"runs").glob("*/seal.json"))) for s in ("train","learning","tests")},**extra))

stop=threading.Event()
examples={}
states={}
def batch(stage,jobs,fn):
    status(stage)
    errors={}
    with cf.ThreadPoolExecutor(aa.WORKERS) as pool:
        def work(j):
            if stop.is_set():return
            try:fn(j)
            except Exception as e:
                if "account/read: rpc_error_-32603" in str(e) and not stop.is_set():
                    from pre_session import recover
                    if recover(ROOT,stage,j,aa,trial,at,solve,note,pin_json,pin_text,examples):
                        print("recovered",j["id"],flush=True)
                        return
                errors[j["id"]]=type(e).__name__+": "+str(e)[:320]
                if isinstance(e,trial.ServiceBlocked) or trial.global_fault(str(e)):stop.set()
        fs=[pool.submit(work,j) for j in jobs]
        for f in cf.as_completed(fs):f.result()
    if errors or stop.is_set():
        trial.save(ROOT/("pause-"+stage+".json"),dict(utc=trial.now(),errors=errors))
        status("paused",stage=stage,errors=list(errors))
        raise RuntimeError("Stage paused, see sanitized error file "+stage)
    for j in jobs: at(stage,j["id"])

def execute():
    prepare()
    status("health")
    service_check()
    for block in sorted({x["block"] for x in spec["training"]}):
        examples[block]=records(block)
    batch("learning",spec["learning"],learn)
    for j in spec["learning"]:
        ident=j["id"]
        p=at("learning",ident)
        raw=(p/"note-full.md").read_bytes().decode()
        states[ident]=dict(prompt=trial.sha(p/"input.txt"),view=trial.sha(ROOT/"views"/(ident+".json")),
            note=trial.text_hash(aa.frozen(raw)),length=len(aa.frozen(raw)),truncated=len(raw.strip())>aa.CAP)
    pin_json(ROOT/"state-lock.json",states)
    batch("tests",spec["slots"],test)
    status("scoring")
    score()

def score():
    for j in spec["slots"]:at("tests",j["id"])
    states.update(read(ROOT/"state-lock.json"))
    checks=read(ROOT/"preflight.json")["views"]
    rows=[]
    charges=[]
    seen=set()
    for stage,key in [("train","training"),("learning","learning"),("tests","slots")]:
        for j in spec[key]:
            p=at(stage,j["id"])
            receipt=read(p.parent/"seal.json")
            meta=read(p/"session.json")
            require(meta["model"]==spec["model"] and meta["effort"]==spec["effort"] and meta["account_owner_matched"] and meta["ephemeral"] and not meta["history_turns"] and not meta["network_access"] and meta["read_only"] and not meta["mcp_servers"] and not meta["dynamic_tools"] and not meta["instruction_sources"],"session contract")
            require(meta["thread_id"] not in seen,"reused session")
            seen.add(meta["thread_id"])
            toks=[(read(f).get("thread_usage_total") or {}).get("totalTokens") for f in p.glob("response*.json")]
            cost=max([i for i in toks if isinstance(i,int)],default=None)
            charges.append(dict(stage=stage,id=j["id"],tokens=cost,seconds=receipt["seconds"],attempt=p.name))
            if stage=="learning":continue
            k=j["task"]
            text=note(j) if stage=="tests" else None
            v=read(p/"view.json")
            require(v["common_sha256"]==checks[k]["public_prompt_sha256"] and v["skill_sha256"]==(trial.text_hash(text) if text is not None else None),"invalid injection")
            charges[-1]["tools"]=adapter.replay_tools(CAT[k]["public"],p)
            grade=cb.score(CAT[k],p)
            if stage=="train":
                require(grade==read(ROOT/"train/feedback"/(j["id"]+".json")),"training grade drift")
                continue
            pin_json(ROOT/"scores"/(j["id"]+".json"),grade)
            rows.append(dict(**j,raw=grade["raw"],maximum=grade["max"],primary=int(grade["primary"]),
                tokens=cost,seconds=receipt["seconds"],tools=charges[-1]["tools"],termination=read(p/"trace-summary.json")["termination"],
                answer=(p/"report.md").relative_to(ROOT).as_posix(),trace=(p/"trace.jsonl").relative_to(ROOT).as_posix()))
    pin_json(ROOT/"usage.json",charges)
    csvfile(ROOT/"results.csv",rows)
    status("complete",unique_threads=len(seen),new_threads=len(seen)-36,operations=sum(c.get("tools",0) for c in charges))
    print("All three phases replayed and scored.",flush=True)

if __name__=="__main__":
    mode=sys.argv[1]
    with (ROOT/".run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if mode=="plan":prepare()
        elif mode=="execute":execute()
        elif mode=="replay":score()
        else:raise ValueError(mode)
