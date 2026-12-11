"""Score only after all prespecified C slots are sealed or have a documented terminal fault."""
import argparse
from collections import Counter
from pathlib import Path
import statistics

from solve_five import ARMS, FiveRunner, native, state_inputs, trial, validate_evidence
import results_round as legacy


def accepted(run, slot):
    run_id, task, arm = slot["id"], slot["task"], slot["condition"]
    attempt = trial.sealed(run.root/"runs"/run_id)
    seal = trial.read_json(attempt.parent/"seal.json")
    session = trial.read_json(attempt/"session.json")
    if (str(session.get("thread_id") or "") != seal.get("thread") or not seal["thread"] or
            session.get("model")!=run.spec["model"] or session.get("effort")!=run.spec["effort"] or
            session.get("history_turns")!=0 or not session.get("ephemeral") or
            not session.get("read_only") or session.get("network_access") is not False or
            not session.get("account_owner_matched")):
        raise ValueError("unverified session or model: "+run_id)
    note, state = state_inputs(run.root,task,arm)
    validate_evidence(attempt,task,state,note,run.checks[task])
    score = native.score(run.cases[task],task,attempt)
    diag = score["round2_diagnostics"]
    body = attempt/"report.md"
    usage = legacy.latest_usage(attempt)
    calls = trial.read_json(attempt/"actions.json")
    tools = Counter()
    for call in calls:
        action = call.get("action")
        kind = action.get("action") if isinstance(action,dict) else action
        tools[kind if isinstance(kind,str) else "invalid"]+=1
    slot.update(raw=score["total"],maximum=diag["native_maximum"],primary=diag["primary"],parts=diag,
                model=session["model"],effort=session["effort"],cli=session["cli"],seconds=seal["seconds"],
                tokens=usage.get("totalTokens"),cached_input_tokens=usage.get("cachedInputTokens"),
                decisions=len(calls),tools=dict(tools),thread=seal["thread"],
                answer=legacy.rel(body,run.root),seal=legacy.rel(attempt.parent/"seal.json",run.root),
                score=f"scores/{run_id}.json",note_path=state["note_path"],note_sha256=state["injected_sha256"])
    outputs = {slot["score"]:legacy.jsonb({"native":score,"sealed_answer_sha256":trial.sha(body),
                                         "state":state,"thread_usage":usage})}
    if task in ("02-C","03-C"):
        for name, data in native.artifacts(task,body.read_text("utf-8")).items():
            outputs[f"deliverables/{run_id}/{name}"]=data.encode("utf-8")
    return outputs


def learning_usage(root):
    rows=[]
    path=root/"learning"
    if not path.is_dir():
        return []
    for attempt in sorted(path.rglob("attempt-*")):
        if not attempt.is_dir(): continue
        response_files=list(attempt.glob("response*.json"))
        receipt=attempt.parent/"seal.json"
        sealed = receipt.is_file() and trial.read_json(receipt)["attempt"]==attempt.name
        if sealed:
            trial.sealed(attempt.parent)
        usage=legacy.latest_usage(attempt) if response_files else {}
        rows.append({"path":legacy.rel(attempt,root),"phase":"note","sealed":sealed,"recorded_thread_usage":usage})
    return rows


def process(run, verify=False):
    rows=legacy.inventory_line(run.root,run.spec,"")
    pending=[r["id"] for r in rows if r["status"] not in ("sealed","technical_missing")]
    if pending:
        raise ValueError(f"{len(pending)} open positions; all-position scoring has not started")
    run.preflight()
    outputs={}
    unique=set()
    for row in rows:
        if row["status"]!="sealed": continue
        outputs.update(accepted(run,row))
        if row["thread"] in unique: raise ValueError("duplicate scientific session")
        unique.add(row["thread"])
    # Keep even failed learning/test attempts in usage, and separate the old training spend.
    usage=legacy.collect_usage(run.root,run.spec)+learning_usage(run.root)
    historical={}
    for role in ("A","B"):
        for p in sorted((run.root/"prior_coverage/runs").glob("*-"+role+"-train/seal.json")):
            a=trial.sealed(p.parent)
            historical[p.parent.name]=legacy.latest_usage(a)
    if len(historical)!=2*len({t[:2] for t in run.cases}):
        raise ValueError("missing reused A/B training seals")
    for p in (run.root/"learning").rglob("seal.json"):
        learning_thread=trial.read_json(p).get("thread")
        if learning_thread in unique:raise ValueError("test thread inherited learning state")
    prior_ids={trial.read_json(p).get("thread") for p in (run.root/"prior_coverage/runs").glob("*/seal.json")}
    if unique & prior_ids:raise ValueError("test threads overlap historical training")
    summary=[]
    for task in sorted(run.cases):
        for arm in ARMS:
            group=[r for r in rows if r["task"]==task and r["condition"]==arm and r["status"]=="sealed"]
            summary.append({"task":task,"condition":arm,"valid":len(group),"planned":3,
                            "primary_passes":sum(r["primary"] for r in group),"raw":[r["raw"] for r in group],
                            "maximum":group[0]["maximum"] if group else None})
    table={(s["task"],s["condition"]):s for s in summary}
    comparisons=[]
    for task in sorted(run.cases):
        for method,compare in [("gdpevo-creator","demo-summary"),("reasoningbank","trace-summary"),
                               *((arm,"base") for arm in ARMS if arm!="base")]:
            x,y=table[task,method],table[task,compare]
            valid=(x["valid"]==y["valid"]==3)
            comparisons.append({"task":task,"condition":method,"comparator":compare,"method_n":x["valid"],
                    "comparator_n":y["valid"],"method_pass":x["primary_passes"],"comparator_pass":y["primary_passes"],
                    "hit_delta":(x["primary_passes"]-y["primary_passes"]) if valid else None,
                    "raw_mean_difference":round(statistics.mean(x["raw"])-statistics.mean(y["raw"]),6) if valid else None})
    text=["# 五条件迁移实验 · 12组开发题","","每题每条件计划 3 个独立会话，主项含义使用各题原定义。单元格为主项通过次数/有效答卷数。", "",
          "|题目|无经验|普通示范总结|GDPevo creator|普通轨迹总结|ReasoningBank|","|---|---:|---:|---:|---:|---:|"]
    for t in sorted(run.cases):
        text.append("|"+t+"|"+"|".join(f"{table[t,a]['primary_passes']}/{table[t,a]['valid']}" for a in ARMS)+"|")
    text+=["","## 同训练信息的比较",""]
    for method,baseline in [("gdpevo-creator","demo-summary"),("reasoningbank","trace-summary")]:
        xs=[v for v in comparisons if v["condition"]==method and v["comparator"]==baseline and v["hit_delta"] is not None]
        for label,fn in [("较高",lambda a:a>0),("相同",lambda a:a==0),("较低",lambda a:a<0)]:
            ids=[v["task"] for v in xs if fn(v["hit_delta"])]
            text.append(f"- {method} 相对 {baseline} 的主项通过次数{label}，{len(ids)} 道，"+("、".join(ids) or "无")+"。")
    costs=legacy.usage_totals(usage)
    text+=["","## 用量与可复算材料","",
           f"本轮有效测试 {len(unique)}/{len(rows)}；三次会话共享同一道题。GDPevo 及普通示范总结看到训练参考解，ReasoningBank 及普通轨迹总结看到同组既有 A/B 实际作答、可见动作和成功/失败标签。",
           f"测试已记录 {costs['test']['known_tokens']:,} tokens，{costs['test']['missing_usage']} 次尝试缺用量。经验生成已记录 {costs['note']['known_tokens']:,} tokens，{costs['note']['missing_usage']} 次尝试缺用量。历史 A/B 训练单独记录。",
           "[逐次原分、诊断与原答](results.csv) · [逐题方法对照](comparisons.csv) · [冻结经验](frozen/) · [检索证据](retrieval/) · [可重放协议](protocol.json) · [用量](usage.json)",
           "各条件冻结一次，每题每条件最多三次，方向差异为开发集描述。不同题的原分分别报告。"]
    outputs.update({"results.csv":legacy.csvb(rows,(*legacy.COLS,"note_path","note_sha256")),
                    "coverage.csv":legacy.csvb(rows,("id","task","condition","rep","status","reason","fault_evidence")),
                    "summary.json":legacy.jsonb(summary),"comparisons.csv":legacy.csvb(comparisons,tuple(comparisons[0])),
                    "usage.json":legacy.jsonb({"attempts":usage,"phases":costs,"training_reused":historical}),
                    "实验结果.md":("\n".join(text)+"\n").encode("utf-8")})
    import hashlib
    outputs["SHA256-results.json"]=legacy.jsonb({n:hashlib.sha256(v).hexdigest() for n,v in sorted(outputs.items())})
    legacy.publish(run.root,outputs,verify)
    print("Replayed" if verify else "Scored",len(unique),"/",len(rows),"valid held-out submissions.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol",type=Path,default=Path("protocol.json"))
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--verify",action="store_true")
    group.add_argument("--incomplete",action="store_true")
    args=parser.parse_args()
    run=FiveRunner(args.protocol)
    if args.incomplete:
        rows=legacy.inventory_line(run.root,run.spec,"")
        trial.write_atomic(run.root/"coverage.csv",legacy.csvb(rows,("id","task","condition","rep","status","reason","fault_evidence")))
        print(sum(r["status"]=="sealed" for r in rows),"/",len(rows),"sealed; no score inspected")
    else:
        process(run,args.verify)


if __name__=="__main__":
    main()
