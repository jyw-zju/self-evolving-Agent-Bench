"""Server orchestration for the frozen eight-arm scientific transfer rerun."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import csv
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import threading

CODE=Path(__file__).resolve().parent
ROOT=CODE.parent
PARENT=ROOT.parent
OLD=PARENT/"five12-20261210-7921fe13"
RUNTIME=PARENT/"frozen-16-20261210-fA5ZLg7I"/"runtime"
sys.path.insert(0,str(OLD/"engine"))
sys.path.insert(0,str(OLD/"engine/legacy"))
import trial
import methods
import retrieve_five
import casebook
import solver_adapter
from new_methods import build_method

ARMS=("base","demo-summary","gdpevo-creator","trace-summary","reasoningbank",
      "clin-replay","ace-replay","dc-cumulative-replay")
EXTENDED=ARMS[5:]
CAT=casebook.catalog(PARENT)
TASKS=sorted(k for k,i in CAT.items() if i["role"].startswith("C"))
def group(k):
    return k[:2]+("-v2" if k.endswith("-v2") else "")
GROUPS=sorted({group(k) for k in TASKS})
def key(g,role):
    return g[:2]+"-"+role+("-v2" if g.endswith("-v2") else "")

def pin_file(p,data):
    methods.pin(p,data)
def dumps(o):
    return (json.dumps(o,indent=2,ensure_ascii=False,allow_nan=False,default=str)+"\n").encode()
def pin(p,obj):
    pin_file(p,dumps(obj))
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def tree(p):
    return {f.relative_to(p).as_posix():sha(f) for f in sorted(p.rglob("*"))
            if f.is_file() and "__pycache__" not in f.parts and not f.is_symlink()}
def read(p): return json.loads(p.read_bytes())

def plan():
    assert len(TASKS)==19 and len(GROUPS)==15,(TASKS,GROUPS)
    slots=[]
    for rep in range(3):
        for step in range(len(ARMS)):
            for i,t in enumerate(TASKS):
                a=ARMS[(i+step+rep)%len(ARMS)]
                slots.append(dict(id=f"C-{t}-{a}-{rep+1}",task=t,condition=a,rep=rep+1))
    return dict(version=ROOT.name, model="gpt-5.6-luna",effort="medium", max_decisions=6,
        deadline_seconds=900,workers=6,arms=ARMS,groups=GROUPS,heldouts=TASKS,slots=slots,
        planned_test=len(slots),planned_training=2*len(GROUPS),separate_cohorts=["original 12 groups + original ESOL C1", "v2 05-C and 15-C"],
        training="Fresh independent A and B in every cohort/group, no inherited experience; each learner sees same sealed training view for its information class.",
        methods={"demo-summary":"A/B public and training references, one neutral note","gdpevo-creator":"Original pinned two-demo adapter, same demo view, freeze skill files",
                 "trace-summary":"A/B public, own answers, observable actions and binary full-score labels; single neutral note",
                 "reasoningbank":"Same labeled experiences, separate success/failure prompts; pinned read-only MiniLM top-1",
                 "clin-replay":"CLIN-inspired conditional abstraction, offline fixed A then B, labeled shared trajectories; freeze",
                 "ace-replay":"ACE-inspired stepwise reflection and curation, fixed A then B as offline replay, no reference answers; freeze",
                 "dc-cumulative-replay":"Dynamic Cheatsheet cumulative rewrite, fixed A then B as offline replay; no labels, no references; descriptive comparison only"},
        primary="Unchanged task-native preregistered endpoint for each of 19 cases; report separate cohorts, same-task replicas, no pooling v2 with original.",
        comparisons=["GDPevo vs demo-summary","ReasoningBank, CLIN and ACE vs trace-summary; differences include train-time compute","DC vs base descriptive, no label-matched summary arm","all vs own new base"],
        evidence="Capture exact public input, public assistant action/return/final text, session and seal, training feedback, per-step learning prompts and outputs, retrieval, injected bytes, elapsed time and available usage. No unobservable reasoning.",
        inference="C isolated public broker only, independent fresh sessions, no test feedback or cross-test memory. Tool use optional; no made-up tool calls.",
        deviation_from_old="Public materials progressively accessible via a common broker; the historical baseline and new baseline must be tabulated separately.",
        ordering="Predeclared interleaved test order. All held-out positions sealed or explicitly missing before any scoring; no outcome-based retries or selection.",
        failures="At most two transport attempts per slot under existing trial.Runner; global service/quota pause is recoverable. Valid low/empty submissions retained. Missing state marked separately.",
        interpret="Training cost and token counts reported separately. Repetitions are on the same scientific item; condition effects are descriptive.")

def lock():
    spec=plan()
    pin(ROOT/"protocol.json",spec)
    records={}
    for k,v in CAT.items():
        case=Path(v["case"])
        records[k]={"source":str(case),"entry":v["entry"],"files":tree(case)}
    pin(ROOT/"case-lock.json",records)
    assets={str(x.relative_to(PARENT)):sha(x) for x in
        (OLD/"engine/methods.py",OLD/"engine/retrieve_five.py",OLD/"engine/legacy/trial.py",
         OLD/"engine/legacy/native.py",OLD/"engine/legacy/runner_legacy/study.py",OLD/"engine/legacy/runner_legacy/local_model.py")}
    pin(ROOT/"source-lock.json",dict(code=tree(CODE),reused=assets,method_sources=methods.verify_sources(OLD)))
    checks={}
    for k,info in CAT.items():
        checks[k]=solver_adapter.preflight_case(Path(info["case"])/"public",info["entry"],info["hint"])
    pin(ROOT/"preflight.json",checks)
    return spec

def runner(path,stop):
    r=object.__new__(trial.Runner); r.root=path; r.stop=stop
    return r
def callback(k,note):
    info=CAT[k]
    return solver_adapter.solve(k,note,public_dir=Path(info["case"])/"public",instruction=info["entry"],submission_hint=info["hint"])

def prep_views(g):
    folder=ROOT/"groups"/g
    records={"trace":{},"demo":{}}
    items=[]
    for role in "AB":
        k=key(g,role); info=CAT[k]
        p=Path(info["case"])/"public"
        a=trial.sealed(ROOT/"train/runs"/k)
        grade=casebook.score(info,a)
        public={f.relative_to(p).as_posix():retrieve_five.plain_text(f) for f in sorted(p.rglob("*")) if f.is_file()}
        records["trace"][role]={"public":public,"own_submission":(a/"report.md").read_text("utf8"),
            "observable_actions_and_returns":read(a/"actions.json"),"status":"success" if grade["raw"]==grade["max"] else "failure"}
        records["demo"][role]={"public":public,"standard_answer":casebook.reference(info)}
        pin(ROOT/"train/feedback"/(k+".json"),grade)
        items.append(dict(id=g[:2]+"-"+role,public_entry=info["entry"]))
    for name,view in records.items():pin(folder/"training-views"/g[:2]/(name+".json"),view)
    pin(folder/"pack/index.json",dict(tasks=items))
    reference=folder/"reference_f"
    if not reference.exists(): reference.symlink_to(OLD/"reference_f",target_is_directory=True)
    return folder

def learn(g,arm,stop):
    folder=ROOT/"groups"/g; state=folder/"frozen"/g[:2]/arm
    jobs=runner(folder/"learning",stop)
    if arm not in EXTENDED:
        methods.build(folder,g[:2],arm,jobs)
        if arm=="reasoningbank":
            idx=state/"training-index.json"
            for t in TASKS:
                if group(t)!=g: continue
                info=CAT[t]; query=retrieve_five.plain_text(Path(info["case"])/"public"/info["entry"])
                dest=folder/"retrieval"/t; target=dest/"retrieval.json"
                if not target.exists():
                    log=retrieve_five.selected_log(OLD,idx,query,RUNTIME)
                    log.pop("elapsed_seconds",None)
                    pin(target,log)
                log=read(target); actual=read(idx)[log["selected"]]["memory"]
                if log["injected"]!=actual or log["index_sha256"]!=sha(idx): raise ValueError("retrieval differs")
                pin_file(dest/"note.md",actual.encode())
        return
    trace=read(folder/"training-views"/g[:2]/"trace.json")
    def generate(prompt,step_dir):
        ident=arm+"-"+str(Path(step_dir).relative_to(state)).replace("/","-")
        def call(session,attempt):
            msg=trial.text_turn(session,attempt,prompt)
            (attempt/"note.md").write_bytes(msg.encode())
        a=jobs.once(ident,call)
        if (a/"input.txt").read_bytes()!=prompt.encode(): raise ValueError("learning prompt mismatch")
        return (a/"note.md").read_text("utf8")
    note=build_method(arm,trace,state,generate)
    if not isinstance(note,str) or not note.strip():raise ValueError("empty learned note")
    pin_file(folder/"injections"/(arm+".md"),note.encode())

def get_note(t,arm):
    if arm=="base":return None
    g=group(t); folder=ROOT/"groups"/g; state=folder/"frozen"/g[:2]/arm
    if arm in EXTENDED: p=folder/"injections"/(arm+".md")
    else:
        methods.verify_state(state)
        p=(folder/"retrieval"/t if arm=="reasoningbank" else state)/"note.md"
    return p.read_bytes().decode()

def status(phase,**extra):
    trial.save(ROOT/"status.json",{"utc":trial.now(),"phase":phase,"planned":456,**extra})

def batch(items,fn,workers,stop,errors):
    with ThreadPoolExecutor(workers) as pool:
        def guarded(i):
            if stop.is_set():return
            try:fn(i)
            except Exception as e:
                errors[str(i)]=f"{type(e).__name__}: {e}"[:800]
                if isinstance(e,trial.ServiceBlocked) or trial.global_fault(str(e)):stop.set()
        futures=[pool.submit(guarded,x) for x in items]
        for f in as_completed(futures):f.result()

def execute():
    spec=lock(); stop=threading.Event(); errors={}
    def checkpoint(phase):
        trial.save(ROOT/"technical.json",errors)
        if stop.is_set():
            status("service_blocked",stage=phase,errors=errors)
            raise RuntimeError("Provider or authentication blocked during "+phase)
    tr=runner(ROOT/"train",stop)
    status("training")
    batch([key(g,r) for r in "AB" for g in GROUPS],lambda k:tr.once(k,callback(k,None)),6,stop,errors)
    checkpoint("training")
    ready=[]
    for g in GROUPS:
        try:prep_views(g);ready.append(g)
        except Exception as e: errors["training-"+g]=str(e)
    status("learning",ready_groups=ready)
    batch([(g,a) for a in ARMS[1:] for g in ready],lambda v:learn(*v,stop),5,stop,errors)
    checkpoint("learning")
    states={}
    for t in TASKS:
        for arm in ARMS:
            try:states[t,arm]=get_note(t,arm)
            except Exception as e:errors["state-"+t+"-"+arm]=str(e)
    pin(ROOT/"groups/frozen-inputs.json",{t+"_"+a:trial.text_hash(s) if s is not None else None for (t,a),s in states.items()})
    status("testing",ready_cells=len(states),planned_cells=len(TASKS)*len(ARMS))
    ts=runner(ROOT/"tests",stop)
    def one(slot):
        note=states[slot["task"],slot["condition"]]; fn=callback(slot["task"],note)
        def sealed_call(session,p):
            pin(p/"treatment.json",dict(task=slot["task"],condition=slot["condition"],note_hash=trial.text_hash(note) if note is not None else None))
            fn(session,p)
        ts.once(slot["id"],sealed_call)
    batch([s for s in spec["slots"] if (s["task"],s["condition"]) in states],one,6,stop,errors)
    checkpoint("testing")
    score(spec,errors)

def as_csv(rows):
    b=io.StringIO(); w=csv.DictWriter(b,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows); return b.getvalue().encode("utf-8-sig")

def usage(p):
    values=[]
    for f in p.glob("response*.json"):
        rec=read(f); total=rec.get("thread_usage_total") or {}
        if isinstance(total.get("totalTokens"),int):values.append(total["totalTokens"])
    return max(values) if values else None

def score(spec,errors):
    rows=[]; evidence=[]; threads=set()
    def used(p):
        task=read(p/"session.json")
        thread=task["thread_id"]
        if thread in threads:raise ValueError("reused thread: "+thread)
        threads.add(thread)
        return usage(p)
    costs={}
    for name,base in (("train","train/runs/*/seal.json"),("learning","groups/*/learning/runs/*/seal.json")):
        vals=[used(trial.sealed(p.parent)) for p in ROOT.glob(base)]
        costs[name]={"sealed":len(vals),"known_tokens":sum(v for v in vals if v is not None),"unknown":vals.count(None)}
    for s in spec["slots"]:
        r=dict(**s,status="missing",raw=None,maximum=None,primary=None,tokens=None,seconds=None,answer="",trace="",reason="")
        loc=ROOT/"tests/runs"/s["id"]
        if (loc/"seal.json").exists():
            a=trial.sealed(loc)
            charge=used(a)
            solver_adapter.verify_attempt(a)
            note=get_note(s["task"],s["condition"])
            want=trial.text_hash(note) if note is not None else None
            if read(a/"treatment.json")["note_hash"]!=want:raise ValueError("frozen treatment drift")
            g=casebook.score(CAT[s["task"]],a)
            pin(ROOT/"scores"/(s["id"]+".json"),g)
            r.update(status="sealed",raw=g["raw"],maximum=g["max"],primary=int(g["primary"]),tokens=charge,seconds=read(loc/"seal.json")["seconds"],
                     answer=str((a/"report.md").relative_to(ROOT)),trace=str((a/"trace.jsonl").relative_to(ROOT)))
            events=read(a/"actions.json")
            evidence.append(dict(id=s["id"],task=s["task"],condition=s["condition"],decisions=len(events),
                actions=json.dumps([e.get("action") if isinstance(e.get("action"),str) else (e.get("action") or {}).get("action") if isinstance(e.get("action"),dict) else "invalid" for e in events]),trace=r["trace"],score="scores/"+s["id"]+".json"))
        else:
            r["reason"]=errors.get(str(s)) or errors.get("state-"+s["task"]+"-"+s["condition"]) or "see technical.json and run receipt"
        rows.append(r)
    valid=[r for r in rows if r["status"]=="sealed"]
    costs["tests"]={"sealed":len(valid),"known_tokens":sum(r["tokens"] or 0 for r in valid),"unknown":sum(r["tokens"] is None for r in valid)}
    pin_file(ROOT/"results.csv",as_csv(rows))
    if evidence:pin_file(ROOT/"process-evidence.csv",as_csv(evidence))
    pin(ROOT/"usage.json",costs)
    sums=[]
    for t in TASKS:
        for arm in ARMS:
            vals=[r for r in valid if r["task"]==t and r["condition"]==arm]
            sums.append({"task":t,"arm":arm,"valid":len(vals),"pass":sum(r["primary"] for r in vals),"raw":[r["raw"] for r in vals]})
    pin(ROOT/"summary.json",sums)
    lookup={(x["task"],x["arm"]):str(x["pass"])+"/"+str(x["valid"]) for x in sums}
    out=["# ABC 八条件轨迹复验","",f"本轮有效 {len(valid)}/{len(rows)} 份。各格为各题原定主项的通过数／有效数。每个位置均为独立会话。","","| 题 | "+" | ".join(ARMS)+" |","|---|"+"---:|"*len(ARMS)]
    for t in TASKS: out.append("| "+t+" | "+" | ".join(lookup[t,a] for a in ARMS)+" |")
    out+=["","原版与 v2 使用各自冻结的原生判据。三种新增方法均为训练轨迹离线适配。DC 未使用标签。","",
          "[逐次结果](results.csv) · [操作记录索引](process-evidence.csv) · [冻结材料](groups/) · [测试答卷和轨迹](tests/runs/) · [用量](usage.json)"]
    pin_file(ROOT/"实验结果.md",("\n".join(out)+"\n").encode())
    status("complete" if len(valid)==len(rows) else "incomplete",valid=len(valid),missing=len(rows)-len(valid))

if __name__=="__main__":
    mode=sys.argv[1]
    if mode=="plan": lock();print(len(TASKS),len(plan()["slots"]))
    elif mode=="execute":
        with (ROOT/".run.lock").open("a") as mutex:
            fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
            execute()
    elif mode=="replay":score(plan(),read(ROOT/"technical.json"))
    else:raise ValueError(mode)
