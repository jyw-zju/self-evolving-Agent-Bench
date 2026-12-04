"""Separate blinded scoring and group review after all six test reports are sealed."""
import json
import secrets
from study import (
    ROOT, RUNS, LABELS, STEPS, SECONDS, Lab, completed, current_review, digest,
    load, now, obj, once, parallel, private_lock, public_lock, public_prompt, put,
    read, save, text_turn, verify_learning_inputs, verify_six,
)

AUDIT=ROOT/"audit"


def prepare(l):
    p=ROOT/l/"private"
    items={"correct":read(p/"reference.md"),"wrong":read(p/"wrong.md"),"blank":"",
           "single_blind":read(completed("blind-"+l)/"report.md")}
    if l in "AB":
        items["training"]=read(completed("train-"+l)/"report.md")
        if (p/"equivalent.md").exists(): items["equivalent"]=read(p/"equivalent.md")
    else:
        seal=verify_six()
        items.update({name:read(completed(name)/"report.md") for name in seal["trial_seals"]})
        items.update({"only_a":read(p/"only-a.md"),"only_b":read(p/"only-b.md")})
        for t in "AB":
            items["copy_train_"+t]=read(completed("train-"+t)/"report.md")
            items["copy_ref_"+t]=read(ROOT/t/"private/reference.md")
    return items


def judge(l,j):
    def run(s, folder):
        items=prepare(l)
        keyfile=AUDIT/"private"/f"key-{l}-{j}.json"
        if keyfile.exists():
            key=load(keyfile)
        else:
            ordered=list(items)
            secrets.SystemRandom().shuffle(ordered)
            key={secrets.token_hex(16):n for n in ordered}
            save(keyfile,key)
        if len(key)!=len(items) or set(key.values())!=set(items): raise ValueError("Evidence changed")
        # Seal only its digest with the ratings. The judge never gets the key.
        put(folder/"key.sha256",digest(keyfile)+"\n")
        p=ROOT/l/"private"
        evidence={"research_goal":read(ROOT/l/"public/instruction.md"),"grader_rules":read(p/"scoring-guide.md"),
                  "computed_reference":load(p/"oracle.json"),"responses":{k:items[n] for k,n in key.items()}}
        prompt=("Blindly grade each research report against the supplied two binary scientific items. Ignore unrelated "
                "claims unless they contradict the required scientific decision. Accept stated scientific equivalents. "
                "Do not guess provenance or method of generation. Score only what each report demonstrates. No "
                "style points. Empty or off-task responses get zeros. Use exact response ids. Return valid JSON with "
                "one top-level key ratings, keyed by response id. Each value must contain points [0 or 1,0 or 1] "
                "in the rubric order and a short Chinese reason for each item in reasons [string,string].\n"
                +json.dumps(evidence,ensure_ascii=False))
        result=obj(text_turn(s,folder,prompt,700))
        def valid(x):
            r=x.get("ratings",{})
            return isinstance(r,dict) and set(r)==set(key) and all(
                isinstance(row,dict) and isinstance(row.get("points"),list) and len(row["points"])==2
                and all(type(n) is int and n in {0,1} for n in row["points"])
                and isinstance(row.get("reasons"),list) and len(row["reasons"])==2
                and all(isinstance(reason,str) for reason in row["reasons"]) for row in r.values())
        if not valid(result):
            fix=s.turn("Reformat your ratings as the exact JSON requested, one entry for every supplied ID; preserve all judgments.",timeout=400)
            save(folder/"format-response.json",fix);result=obj(fix["text"])
            if not valid(result): raise ValueError("Invalid rating shape")
        save(folder/"ratings.json",result["ratings"])
    return run


def decode(l,j):
    folder=completed(f"judge-{l}-{j}")
    keyfile=AUDIT/"private"/f"key-{l}-{j}.json"
    if digest(keyfile)!=read(folder/"key.sha256").strip():
        raise ValueError("Anonymous scoring key changed")
    key=load(keyfile)
    raw=load(folder/"ratings.json")
    return {key[k]:v for k,v in raw.items()}


def summarize():
    groups={}
    for l in LABELS:
        judges=[decode(l,1),decode(l,2)] if l=="C" else [decode(l,1)]
        disagreement=[k for k in judges[0] if len({tuple(j[k]["points"]) for j in judges})>1]
        extra=None
        if disagreement:
            once("judge-"+l+"-3",judge(l,3))
            extra=decode(l,3)
        final={}
        for k,r in judges[0].items():
            points=r["points"] if k not in disagreement else [
                int(sum([j[k]["points"][i] for j in judges]+[extra[k]["points"][i]])>=2) for i in range(2)]
            final[k]={"points":points,"individual":[j[k] for j in judges]+([extra[k]] if k in disagreement else [])}
        expected={"correct":[1,1],"wrong":[0,0],"blank":[0,0]}
        if "equivalent" in final: expected["equivalent"]=[1,1]
        if l=="C":
            expected.update(only_a=[1,0],only_b=[0,1])
        groups[l]={"outcomes":final,"first_two_disagree":disagreement,
                   "control_checks":{k:final[k]["points"]==v for k,v in expected.items()}}
    scores=groups["C"]["outcomes"]
    comparison={}
    for arm in ["base","skill"]:
        rows=[scores[f"test-{r}-{arm}"]["points"] for r in range(1,4)]
        comparison[arm]={"individual":rows,"point_totals":[sum(x[i] for x in rows) for i in range(2)],
                         "mean_total":sum(map(sum,rows))/3}
    comparison["skill_minus_base"]=comparison["skill"]["mean_total"]-comparison["base"]["mean_total"]
    result={"utc":now(),"scores":groups,"comparison":comparison}
    path=AUDIT/"scores.json"
    if not path.exists():
        save(path,result)
    saved=load(path)
    if saved["scores"]!=groups or saved["comparison"]!=comparison:
        raise ValueError("Stored scores differ from the sealed grades")
    return saved


def isolation():
    public_lock()
    private_lock()
    tests=verify_six()
    skillpath=completed("learn")/"SKILL.md"
    rows={}
    controls={}
    skill=read(skillpath)
    learning_receipt=verify_learning_inputs()
    all_ids=[]
    for seal in RUNS.glob("*/seal.json"):
        loc=completed(seal.parent.name)
        conf=load(loc/"session.json")
        all_ids.append(conf["thread_id"])
        if conf["history_turns"]!=0 or conf["network_access"] is not False or conf["mcp_servers"]!=[]:
            raise ValueError("Session isolation changed: "+seal.parent.name)
    prompts={}
    manifests={}
    for label in LABELS:
        lab=Lab(ROOT/label/"public")
        try:
            prompts[label]=public_prompt(lab)
            manifests[label]={k:digest(v) for k,v in lab.files.items()}
        finally:
            lab.close()
        for run in ["blind-"+label]+(["train-"+label] if label in "AB" else []):
            attempt=completed(run)
            if (read(attempt/"input-1.txt") != prompts[label] or
                    load(attempt/"view.json")["public_files"] != manifests[label]):
                raise ValueError("Solver did not receive the recorded public packet: "+run)
    for n in tests["trial_seals"]:
        d=completed(n);v=load(d/"view.json")
        rows[n]={"common":v["common_sha256"],"skill":v["skill_sha256"],"steps":v["steps"],"seconds":v["seconds"],
                "tool_errors":sum("error" in x.get("response",{}) for x in load(d/"actions.json"))}
        expected_prompt=prompts["C"]+("\nFrozen training note:\n"+skill if n.endswith("skill") else "")
        if (v["public_files"] != manifests["C"] or read(d/"input-1.txt") != expected_prompt or
                v["skill_sha256"] != (digest(skillpath) if n.endswith("skill") else None) or
                v["steps"] != STEPS or v["seconds"] != SECONDS):
            raise ValueError("Paired study input or budget changed: "+n)
    controls["same_test_prompt"]=len({d["common"] for d in rows.values()})==1
    controls["unique_completed_sessions"]=len(set(all_ids))==len(all_ids)
    controls["skill_inputs_contain_only_two_training_packets"]=learning_receipt["matching_entire_payload"]
    controls["sealed_skill_matches"]=digest(skillpath)==tests["skill"]
    result={"controls":controls,"cells":rows,"sessions_checked":len(all_ids),
            "learning_receipt_check":learning_receipt,
            "scope":"Checks recorded file hashes, exact solver and learning inputs, and isolated session identities. Pretraining exposure is unknown."}
    file=AUDIT/"isolation.json"
    if not file.exists(): save(file,result)
    return result


def group_review(s,folder):
    scores=summarize()
    material={"design":read(ROOT/"design.md"),"isolation":isolation(),"comparison":scores["comparison"],
        "rubrics":{l:read(ROOT/l/"private/scoring-guide.md") for l in LABELS},
        "task_briefs":{l:read(ROOT/l/"public/instruction.md") for l in LABELS},
        "individual_review":{l:load(current_review(l)/"review.json") for l in LABELS},
        "individual_control_grades":{l:scores["scores"][l]["control_checks"] for l in LABELS},
        "original_copy_probe":{k:v for k,v in scores["scores"]["C"]["outcomes"].items() if k.startswith("copy_")},
        "calibration_item_scores":{k:v["points"] for k,v in scores["scores"]["C"]["outcomes"].items()},
        "c_public_documentation":{p.relative_to(ROOT/"C/public").as_posix():read(p)
                                  for p in (ROOT/"C/public").rglob("*.md") if p.is_file()},
        "frozen_skill":read(completed("learn")/"SKILL.md")}
    prompt=("Act as an independent scientific task-group reviewer, not a solver. For these five checks report "
        "pass/revise/pending and evidence: training support, independence of development C and new decisions, "
        "verbatim copied-answer probes, individual task scoring, and information isolation. Distinguish reviewing "
        "these cases as a local pilot, evidence of transfer, and formal benchmark acceptance. Check limitations from "
        "explicit documentation, the relationship between the study domains, one C and small numbers. A zero/negative gain is a result "
        "and does not by itself invalidate the group. Return a concise Chinese Markdown report with a final "
        "development verdict and separately state whether formal acceptance is established.\n"+json.dumps(material,ensure_ascii=False))
    put(folder/"review.md",text_turn(s,folder,prompt,600)+"\n")


def main(mode):
    public_lock()
    private_lock()
    verify_six()
    if mode=="grade":
        jobs={f"judge-{l}-{j}":judge(l,j) for l,js in {"A":[1],"B":[1],"C":[1,2]}.items() for j in js}
        parallel(jobs,workers=3)
        scores=summarize()
        print(scores["comparison"],flush=True)
    elif mode=="group":
        if not (AUDIT/"scores.json").is_file():
            raise ValueError("Score the sealed reports before group review")
        once("independent-group",group_review)
    else:
        raise ValueError(mode)


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("grade","group"))
    main(parser.parse_args().stage)
