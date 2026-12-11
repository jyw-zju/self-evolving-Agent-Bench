"""Offline scoring, coverage and byte-for-byte replay. Run from any working directory."""
import argparse
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from native import artifacts, score
from trial import read_json as read, sha, sealed, text_hash, tree, write_atomic


ROOT = Path(__file__).resolve().parents[1]
ARMS = ("base", "skill", "rule")
HISTORICAL = {"05": ["05-C1", "05-C2"], "11": ["11-C"], "13": ["13-C"], "15": ["15-C"]}
CLAIMS = [("绝对量桥接", "BB", "G21"), ("共同标尺比值", "DD", "H08"), ("缺桥接时保留未定", "EE", "K32")]
COLS = ("id","task","condition","rep","status","raw","maximum","primary","parts","model","effort","cli","seconds",
        "tokens","cached_input_tokens","decisions","tools","thread","answer","seal","score","reason","fault_evidence")


def jsonb(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def csvb(rows, columns):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: (json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else v)
                         for k, v in row.items()})
    return buf.getvalue().encode("utf-8-sig")


def rel(path, base):
    return path.relative_to(base).as_posix()


def latest_usage(attempt):
    calls = sorted(attempt.glob("response*.json"), key=lambda p: (int((re.findall(r"\d+", p.stem) or [0])[-1]), p.name))
    if not calls:
        return {}
    return read(calls[-1]).get("thread_usage_total") or {}


def inventory_line(d, spec, note):
    final = read(d/"final-missing.json") if (d/"final-missing.json").exists() else {}
    if set(final) - {s["id"] for s in spec["slots"]}:
        raise ValueError("unrecognized run in final-missing.json")
    rows = []
    for slot in spec["slots"]:
        key = slot["id"]
        folder = d/"runs"/key
        if (folder/"seal.json").is_file():
            if key in final:
                raise ValueError("same position both sealed and declared missing: " + key)
            rows.append(dict(slot, status="sealed", reason="", fault_evidence=""))
        elif key in final:
            why = final[key]
            evidence = (d/why["evidence"]).resolve()
            if not evidence.is_relative_to(d) or not evidence.is_file() or not str(why["reason"]).strip():
                raise ValueError("missing final fault evidence: " + key)
            rows.append(dict(slot, status="technical_missing", reason=why["reason"], fault_evidence=rel(evidence,d)))
        else:
            fs = sorted(folder.glob("attempt-*/failure.json"))
            message = read(fs[-1]).get("reason") if fs else note
            state = "attempted_unsealed" if fs else "pending"
            rows.append(dict(slot, status=state, reason=message or "尚无最终封存记录", fault_evidence=rel(fs[-1], d) if fs else ""))
    return rows


def attest(d, key, arm, att, pre, proto, t):
    meta, seal = read(att/"session.json"), read(att.parent/"seal.json")
    view = read(att/"view.json")
    if (not meta.get("account_owner_matched") or meta.get("model") != proto["model"] or
        meta.get("effort") != proto["effort"] or meta.get("history_turns") != 0 or
        meta.get("network_access") is not False or not meta.get("read_only") or
        not seal.get("thread") or meta.get("thread_id") != seal["thread"]):
        raise ValueError("solver provenance mismatch: " + key)
    if (view.get("task") != t or view.get("steps") != proto["tool_budget"] or
        view.get("seconds") != proto["seconds"] or
        view["common_sha256"] != pre["checks"][t]["public_prompt_sha256"]):
        raise ValueError("solver public view mismatch: " + key)
    note = None
    if arm != "base":
        f = d/"frozen"/(t[:2]+"-"+arm)/"note.md"
        if t == "15-R":
            expected = pre["replication_initial_notes"][arm]
        else:
            lock = read(f.with_name("lock.json"))
            expected = lock["bytes_sha256"]
            learn_seal = d/"runs"/lock["learning_run"]/"seal.json"
            if sha(learn_seal) != lock["source_seal_sha256"]:
                raise ValueError("learning provenance mismatch: " + key)
        if sha(f) != expected:
            raise ValueError("frozen state changed: " + key)
        note = f.read_text("utf-8")
    digest = text_hash(note) if note is not None else None
    initial = (att/"input-1.txt").read_text("utf-8")
    if initial.endswith("\nFinal decision: submit your report now."):
        raise ValueError("unexpected first-turn termination hint")
    if note is not None:
        suffix = "\nFrozen training note:\n" + note
        if not initial.endswith(suffix):
            raise ValueError("frozen state absent from actual first input: " + key)
        initial = initial[:-len(suffix)]
    if view["skill_sha256"] != digest or text_hash(initial) != view["common_sha256"]:
        raise ValueError("actual first input differs from protocol: " + key)
    return meta, seal


def collect_usage(d, proto):
    out = []
    ids = {s["id"] for s in proto["slots"]}
    for attempt in sorted((d/"runs").glob("*/attempt-*")):
        if not attempt.is_dir():
            continue
        key = attempt.parent.name
        mark = attempt.parent/"seal.json"
        phase = "test" if key in ids else "train" if key.endswith("-train") else "note"
        success = mark.exists() and read(mark)["attempt"] == attempt.name
        if success and phase != "test":
            sealed(attempt.parent)
        usage = latest_usage(attempt)
        failure = attempt/"failure.json"
        out.append({"id":key, "attempt":attempt.name, "phase":phase, "sealed":success,
                    "recorded_thread_usage":usage, "fault":read(failure) if failure.exists() else None,
                    "path":rel(attempt,d)})
    return out


def usage_totals(log):
    result = {}
    for phase in ("train","note","test"):
        entries = [x for x in log if x["phase"] == phase]
        known = [x["recorded_thread_usage"]["totalTokens"] for x in entries if "totalTokens" in x["recorded_thread_usage"]]
        result[phase] = {"attempts":len(entries),"known_tokens":sum(known),"missing_usage":len(entries)-len(known),
                         "includes_failed_attempts":sum(not x["sealed"] for x in entries)}
    return result


def score_row(line, d, row, proto, pre):
    run_id, task, arm = row["id"], row["task"], row["condition"]
    case = (d/proto["case_paths"][task]).resolve()
    att = sealed(d/"runs"/run_id)
    meta, receipt = attest(d,run_id,arm,att,pre,proto,task)
    body = att/"report.md"
    if line == "round15":
        s = subprocess.run([sys.executable, "-B", str(case/"private/grade.py"), str(body)], capture_output=True,
                           encoding="utf8", cwd=case, timeout=120, check=True)
        result = json.loads(s.stdout)
        primary, details, maximum = result["primary"], result["detail"], result["maximum"]
    else:
        result = score(case, task, att)
        details = result["round2_diagnostics"]
        primary, maximum = details["primary"], details["native_maximum"]
    calls = read(att/"actions.json")
    counts = Counter()
    for act in calls:
        a = act.get("action")
        counts[a.get("action","invalid") if isinstance(a,dict) and isinstance(a.get("action"),str)
               else a if isinstance(a,str) else "invalid"] += 1
    u = latest_usage(att)
    row.update(raw=result["total"],maximum=maximum,primary=primary,parts=details,model=meta["model"],effort=meta["effort"],
               cli=meta["cli"],seconds=receipt["seconds"],tokens=u.get("totalTokens"),
               cached_input_tokens=u.get("cachedInputTokens"), decisions=len(calls),tools=dict(counts),thread=receipt["thread"],
               answer=rel(body,d),seal=rel(att.parent/"seal.json",d),score=f"scores/{run_id}.json")
    files = {row["score"]:jsonb(dict(native=result, sealed_answer_sha256=sha(body),usage=u))}
    if task in {"02-C","03-C"}:
        for name, content in artifacts(task, body.read_text("utf-8")).items():
            files[f"deliverables/{run_id}/{name}"] = content.encode("utf8")
    return files


def compare_label(base, arm):
    if len(base) != 3 or len(arm) != 3:
        return "有效重复不足"
    a, b = sum(x["primary"] for x in base), sum(x["primary"] for x in arm)
    return ("改善" if b>a else "负向" if b<a else "持平") + ("，基线主项天花板" if a==3 else "")


def report(line, rows, usage, d):
    md=["# "+("第 15 组跨项目复验" if line=="round15" else "12 组补全实验")+" · 开发校准","",
        "同一题、同一条件计划 3 次独立会话。表内为预登记主项命中/有效数，有效重复数另列；不同题采用各自原生满分。","",
        "|留出题|条件|主项命中/有效|有效/计划|原始分/满分|相对基线的命中次数变化|答卷|",
        "|---|---|---:|---:|---|---|---|"]
    groups = sorted({x["task"] for x in rows})
    summaries = []
    for task in groups:
        base = [x for x in rows if x["task"]==task and x["condition"]=="base" and x["status"]=="sealed"]
        for arm in ARMS:
            group=[x for x in rows if x["task"]==task and x["condition"]==arm and x["status"]=="sealed"]
            count=sum(x["primary"] for x in group)
            change=compare_label(base,group) if arm!="base" else "基线"
            sums="、".join(f"{x['raw']}/{x['maximum']}" for x in group)
            links=" ".join(f"[r{x['rep']}]({x['answer']})" for x in group)
            summaries.append({"task":task,"condition":arm,"planned":3,"sealed":len(group),"primary_passed":count,
                              "raw":[x["raw"] for x in group],"comparison":change})
            md.append(f"|{task}|{arm}|{count}/{len(group)}|{len(group)}/3|{sums or '—'}|{change}|{links or '—'}|")
    if line=="round15":
        hist=read(d/"old-15.json")["rows"]
        md+=["","## 原 15-C 历史对照","","|条件|联合主项命中/有效|原始分（各 /12）|","|---|---:|---|"]
        for arm in ARMS:
            old=[x for x in hist if x["condition"]==arm and x["status"]=="sealed"]
            md.append(f"|{arm}|{sum(x['primary']=='True' for x in old)}/{len(old)}|"+", ".join(x["raw"] for x in old)+"|")
        md+=["","## 哪项判断在新项目重现","",
             "每格按同一资料的证据与决定均正确计数。末列比较有经验组相对各自基线的变化方向。新旧题的测量量、单位和证据要求不同。","",
             "|判断|经验条件|旧基线|旧条件|新基线|新条件|两边方向|","|---|---|---:|---:|---:|---:|---|"]
        for label,old_key,new_key in CLAIMS:
            for arm in ("skill","rule"):
                def old_metric(a):
                    rr=[r for r in hist if r["status"]=="sealed" and r["condition"]==a]
                    return (sum(json.loads(r["detail"])[old_key]["joint"] for r in rr),len(rr))
                def new_metric(a):
                    rr=[r for r in rows if r["status"]=="sealed" and r["condition"]==a]
                    return (sum(r["parts"][new_key]["joint"] for r in rr),len(rr))
                ob,oa,nb,na=old_metric("base"),old_metric(arm),new_metric("base"),new_metric(arm)
                delta=lambda x,y:"正向" if x>y else "负向" if x<y else "持平"
                how=(delta(oa[0],ob[0])+" → "+delta(na[0],nb[0])) if all(z[1]==3 for z in (ob,oa,nb,na)) else "有效重复不足"
                md.append("|"+"|".join([label,arm]+[f"{n}/{den}" for n,den in (ob,oa,nb,na)]+[how])+"|")
        md+=["","[旧题逐次证据与冻结笔记核验](old-15.json) · [新项目数据来源及构造记录](../replication15/15-R/private/provenance.json)"]
    md+=["","## 消耗与缺项","","|阶段|尝试数|已报告 tokens 合计|缺用量尝试|","|---|---:|---:|---:|"]
    for phase,v in usage_totals(usage).items():
        md.append(f"|{phase}|{v['attempts']}|{v['known_tokens']}|{v['missing_usage']}|")
    missing=[r for r in rows if r["status"]!="sealed"]
    if missing:
        md+=["","技术缺失 "+str(len(missing))+" 个。逐项原因与故障证据见 results.csv。"]
    md+=["","这些结果来自开发题，每条件最多 3 次。两份训练经历共同形成一个冻结状态；归因以具体答卷和工具记录为准。",
         "逐项分数和原答路径见 [results.csv](results.csv)，各次尝试的完整累计用量、训练与笔记开销见 [usage.json](usage.json)。"]
    return ("\n".join(md)+"\n").encode("utf8"), summaries


def publish(root, outputs, verify):
    if verify:
        bad=[n for n,b in outputs.items() if not (root/n).is_file() or (root/n).read_bytes()!=b]
        if bad:
            raise ValueError(f"Persisted files differ from independent replay: {bad[:8]}")
    else:
        for name, data in outputs.items():
            write_atomic(root/name,data)


def overview(root, note, dest=None):
    lines=["# 第 2 轮覆盖","","旧三条件与新三条件分列；15-R 为独立项目，不纳入原 16 组留出题的覆盖数。","",
           "|组|旧三条件|新计划（会话）|已封存|缺失或待跑|","|---|---|---:|---:|---:|"]
    totals=Counter()
    states=[]
    for line in ("coverage","round15"):
        d=root/line
        spec=read(d/"protocol.json")
        listed=inventory_line(d,spec,note)
        bytask=Counter(x["task"][:2] for x in listed)
        counts=Counter(x["task"][:2] for x in listed if x["status"]=="sealed")
        if line=="coverage":
            for i in range(1,17):
                g=f"{i:02d}"
                lines.append(f"|{g}|{', '.join(HISTORICAL.get(g,[])) or '—'}|{bytask[g]}|{counts[g]}|{bytask[g]-counts[g]}|")
        else:
            lines+=["",f"15-R 独立复验已封存 {counts['15']}/9。"]
        totals[line]=sum(counts.values())
        states.append(f"{line}：已封存 {sum(counts.values())}/{len(listed)}；协议 {d/'protocol.json'}；运行 {d/'runs'}；"
                      + (f"实际评分 {d/'results.csv'}；报告 {d/'实验结果.md'}" if (d/"results.csv").is_file() else "尚无统一评分"))
    lines+=["",f"本轮已封存 {sum(totals.values())}/153 个留出题会话。各线的 coverage.csv 单列每个缺项及可得原因。"]
    write_atomic(root/"覆盖表.md",("\n".join(lines)+"\n").encode("utf8"))
    if dest:
        if dest.name != "本轮交付.txt":
            raise ValueError("--delivery-file must name 本轮交付.txt")
        status=("完成" if sum(totals.values())==153 and all((root/l/"results.csv").is_file() for l in totals)
                else "未完成")
        txt=[f"实际版本目录：{root}",f"状态：{status}。已封存 {sum(totals.values())}/153。",
             f"覆盖表：{root/'覆盖表.md'}",*states]
        if note:
            txt+=["本次状态说明："+note]
        write_atomic(dest,("\n".join(txt)+"\n").encode("utf-8-sig"))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("line",choices=["round15","coverage"])
    ap.add_argument("--incomplete",action="store_true",help="count/log only; never score or read test answers")
    ap.add_argument("--reason",default="")
    ap.add_argument("--verify",action="store_true",help="recompute immutable scores and compare persisted outputs")
    ap.add_argument("--delivery-file",type=Path,help="optional local/remote handoff marker")
    args=ap.parse_args()
    if args.verify and (args.incomplete or args.delivery_file):
        ap.error("--verify is read-only and incompatible with incomplete or delivery-file")
    d=ROOT/args.line
    spec=read(d/"protocol.json")
    rows=inventory_line(d,spec,args.reason)
    open_slots=[r["id"] for r in rows if r["status"] not in ("sealed","technical_missing")]
    if args.incomplete:
        write_atomic(d/"coverage.csv",csvb(rows,("id","task","condition","rep","status","reason","fault_evidence")))
        overview(ROOT,args.reason,args.delivery_file)
        print(f"Coverage only, unpublished scores: {sum(r['status']=='sealed' for r in rows)}/{len(rows)} sealed.")
        return
    if open_slots:
        raise SystemExit(f"{len(open_slots)} non-final slots. Use --incomplete for counts; scoring remains closed.")
    pre=read(d/"runner-preflight.json")
    if sha(d/"protocol.json")!=pre["protocol"]:
        raise ValueError("protocol digest mismatch")
    for key, part in spec["case_paths"].items():
        if tree((d/part).resolve()) != pre["checks"][key]["files"]:
            raise ValueError("case hash mismatch: "+key)
    outputs={}
    seen=set()
    for row in rows:
        if row["status"]!="sealed":
            continue
        outputs.update(score_row(args.line,d,row,spec,pre))
        if row["thread"] in seen:
            raise ValueError("same underlying thread used twice")
        seen.add(row["thread"])
    usage=collect_usage(d,spec)
    body,summary=report(args.line,rows,usage,d)
    for r in rows:
        if r["status"]=="technical_missing":
            r.update(model=spec["model"],effort=spec["effort"])
    outputs.update({"results.csv":csvb(rows,COLS),"summary.json":jsonb(summary),
                    "usage.json":jsonb({"attempts":usage,"phases":usage_totals(usage)}),
                    "coverage.csv":csvb(rows,("id","task","condition","rep","status","reason","fault_evidence")),
                    "实验结果.md":body})
    outputs["SHA256-results.json"]=jsonb({k:hashlib.sha256(v).hexdigest() for k,v in sorted(outputs.items())})
    publish(d,outputs,args.verify)
    if not args.verify:
        overview(ROOT,args.reason,args.delivery_file)
    print(f"{'Verified' if args.verify else 'Scored'} {len(seen)}/{len(rows)} sealed positions in {args.line}.")


if __name__=="__main__":
    main()
