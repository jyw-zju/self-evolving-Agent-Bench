"""Local development calibration. Native model tools are disabled; broker only exposes one public folder."""
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import os
import re
import sqlite3
import time

from local_model import Session
from public_lab import Lab, digest, read_public

CODE = Path(__file__).resolve().parent
if not os.environ.get("ABC_STUDY_DIR"):
    raise SystemExit("Set ABC_STUDY_DIR to an existing study directory containing design.md and A, B, C.")
ROOT = Path(os.environ["ABC_STUDY_DIR"]).expanduser().resolve(strict=True)
RUNS = ROOT / "runs"
STEPS = 6
SECONDS = 900
LABELS = "ABC"
TRIALS = [("base", "skill"), ("skill", "base"), ("base", "skill")]
TRIAL_NAMES = {f"test-{i}-{arm}" for i, arms in enumerate(TRIALS, 1) for arm in arms}
ENGINE_FILES = {f"engine/{name}.py": CODE / f"{name}.py"
                for name in ("local_model", "public_lab", "study", "audit")}
LEARN_INSTRUCTION = (
    "You completed the two training tasks below. From only those tasks, your attempts and "
    "training reference feedback, write a reusable scientific field note (max 450 words) for an unknown "
    "future task. Explain what evidence triggers a check and what decision follows. Omit study-specific "
    "names, identifiers and numeric answers. Return only Markdown."
)


def now():
    return datetime.now(timezone.utc).isoformat()


def put(p, value):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("x", encoding="utf-8", newline="\n") as f:
        f.write(value)


def save(p, value):
    put(p, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n")


def load(p):
    return json.loads(p.read_bytes())


def read(p):
    return p.read_text(encoding="utf-8-sig")


def inventory(paths):
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(paths) if p.is_file() and "__pycache__" not in p.parts}


def freeze(kind, paths, engine_names, create):
    p = ROOT / "locks" / (kind+".json")
    files = inventory(paths)
    files.update({name: digest(ENGINE_FILES[name]) for name in engine_names})
    if not p.exists():
        if not create or (RUNS.exists() and any(RUNS.iterdir())):
            raise RuntimeError("Missing preblind lock: "+kind)
        save(p, {"utc":now(),"files":files})
    if load(p)["files"] != files:
        raise RuntimeError("Lock mismatch: "+kind)


def public_lock(create=False):
    paths = [ROOT/"design.md"]
    if not paths[0].is_file():
        raise ValueError("Missing private preregistration: design.md")
    for label in LABELS:
        paths.extend((ROOT/label/"public").rglob("*"))
        if not (ROOT/label/"public/instruction.md").is_file():
            raise ValueError("Missing objective: "+label)
    freeze("public",paths,("engine/local_model.py","engine/public_lab.py"),create)


def private_lock(create=False):
    paths = []
    for label in LABELS:
        p = ROOT/label/"private"
        for name in ["oracle.json","oracle.py","scoring-guide.md","reference.md","wrong.md"] + (["only-a.md","only-b.md"] if label=="C" else []):
            if not (p/name).is_file():
                raise ValueError(f"Missing {label}/{name}")
        paths.extend(p.rglob("*"))
    freeze("grading",paths,("engine/study.py","engine/audit.py"),create)


def once(name, callback):
    folder = RUNS/name
    marker = folder/"seal.json"
    if marker.exists():
        return completed(name)
    for idx in range(1,4):
        p=folder/f"attempt-{idx}"
        if (p/"invalid.json").exists():
            raise ValueError("Recorded protocol failure in "+name)
        if p.exists():
            continue
        p.mkdir(parents=True)
        try:
            with Session() as model:
                save(p/"session.json",model.preflight)
                callback(model,p)
        except (OSError,TimeoutError,RuntimeError) as e:
            save(p/"error.json",{"utc":now(),"kind":type(e).__name__,"message":str(e)[:350]})
            print(name,"service/runner failure",str(e)[:200],flush=True)
            if idx==3: raise
            time.sleep(2)
            continue
        except ValueError as e:
            save(p/"invalid.json",{"utc":now(),"message":str(e)[:350]})
            raise
        save(marker,{"utc":now(),"attempt":p.name,"files":inventory(p.rglob("*"))})
        print(name,"sealed",flush=True)
        return p
    raise RuntimeError("No completed attempt: "+name)


def obj(text):
    s=text.strip()
    if s.startswith("```"):
        s=re.sub(r"^```[^\n]*\n","",s)
    try:
        v,_=json.JSONDecoder().raw_decode(s.lstrip())
        return v if isinstance(v,dict) else {}
    except ValueError:
        return {}


def submitted_report(text, action):
    if action.get("action") == "submit":
        report = action.get("report")
        if isinstance(report, dict):
            return json.dumps(report, ensure_ascii=False)
        if not isinstance(report, str):
            return None
        text = report.strip()
    elif "action" in action:
        return None
    if text:
        fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, flags=re.DOTALL | re.IGNORECASE)
        body = fenced.group(1) if fenced else text
        try:
            if isinstance(json.loads(body), dict):
                return body
        except ValueError:
            pass
    if action.get("action") == "submit" or not text.startswith(("{", "```json")):
        return text
    return None


def text_turn(model,p,prompt,seconds=500):
    put(p/"input.txt",prompt)
    result=model.turn(prompt,timeout=seconds)
    save(p/"response.json",result)
    return result["text"]


def public_prompt(lab, instruction="instruction.md"):
    examples = {key:read_public(p) for key,p in lab.files.items() if p.suffix.lower()==".csv" and p.stat().st_size<=1300}
    return (f"Independently answer the research objective in {instruction}. Use only this public packet. "
        "All records are available. You have six decisions including final submission and up to 900 seconds. "
        "For a calculation send a JSON object with action=query, sql=<one read-only SQLite SELECT or WITH>. "
        "SQLite includes standard aggregates, windows, math, JSON, and corr(x,y) and spearman(x,y). "
        "The preview caps at 80 rows; aggregate or page as needed. All original files are also readable using "
        "action=read, file=<listed path>, line=<1-based first line>. To submit send action=submit, report=<research report>. "
        "A plain text final report is also acceptable. CSV blank/NA cells map to NULL; case-colliding names in SQLite "
        "are disambiguated below and raw-file names remain intact. You choose your method.\n"
        +json.dumps({"documents":lab.docs,"tables":lab.tables,"small_csv_text":examples},ensure_ascii=False))


def solve(label,skill=None, *, public_dir=None, instruction="instruction.md", submission_hint=""):
    def run(model,p):
        lab=Lab(public_dir if public_dir is not None else ROOT/label/"public")
        try:
            common=public_prompt(lab,instruction)
            if submission_hint:
                common += "\n" + submission_hint
            prompt=common if skill is None else common+"\nFrozen training note:\n"+skill
            save(p/"view.json",{"model":model.model,"task":label,
                "common_sha256":hashlib.sha256(common.encode()).hexdigest(),
                "skill_sha256":hashlib.sha256(skill.encode()).hexdigest() if skill is not None else None,
                "public_files":{k:digest(v) for k,v in lab.files.items()},"steps":STEPS,"seconds":SECONDS})
            deadline=time.monotonic()+SECONDS
            trail=[]
            for i in range(1,STEPS+1):
                remaining = int(deadline-time.monotonic())
                if remaining <= 0:
                    break
                if i==STEPS: prompt+="\nFinal decision: submit your report now."
                put(p/f"input-{i}.txt",prompt)
                result=model.turn(prompt,timeout=remaining)
                save(p/f"response-{i}.json",result)
                text=result["text"].strip()
                action=obj(text)
                report=submitted_report(text, action)
                # A native two-file submission may be a JSON answer followed by
                # a separate memo; preserve the complete final raw response.
                if submission_hint and report is None and "action" not in action and action:
                    report = text
                if report is not None:
                    trail.append({"decision":i,"action":"submit"})
                    put(p/"report.md",report+"\n")
                    break
                try:
                    if action.get("action")=="query":
                        feedback=lab.query(action.get("sql"))
                    elif action.get("action")=="read":
                        feedback=lab.read_lines(action.get("file"),action.get("line",1))
                    else:
                        raise ValueError("Unknown action. Use query, read or submit.")
                except (ValueError,sqlite3.Error) as e:
                    feedback={"error":str(e)}
                trail.append({"decision":i,"action":action,"response":feedback})
                prompt=json.dumps({"public_tool_response":feedback,"next_decision":i+1},ensure_ascii=False)
            if not (p/"report.md").exists():
                put(p/"report.md","")
            save(p/"actions.json",trail)
        finally:
            lab.close()
    return run


def parallel(jobs,workers=3):
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        fs={k:pool.submit(once,k,v) for k,v in jobs.items()}
        return {k:f.result() for k,f in fs.items()}


def completed(name):
    p=RUNS/name
    m=load(p/"seal.json")
    attempt=p/m["attempt"]
    if not attempt.is_dir() or not m["files"] or inventory(attempt.rglob("*")) != m["files"]:
        raise ValueError("Sealed attempt changed: "+name)
    return attempt


def scientific_review(l):
    def run(s,p):
        priv=ROOT/l/"private"
        lab=Lab(ROOT/l/"public")
        try:
            item={"public_goal":read(ROOT/l/"public/instruction.md"),"public_docs":lab.docs,
                "schema":lab.tables,"blind_solution":read(completed("blind-"+l)/"report.md"),
                "private_ref":read(priv/"reference.md"),"rubric":read(priv/"scoring-guide.md"),
                "oracle":load(priv/"oracle.json")}
        finally:
            lab.close()
        prompt=("You independently review this development free-report task before calibration. The first blind "
         "solver got only public inputs. Reconcile its report with the frozen measurement evidence. Is the "
         "research decision answerable, scope scientifically defensible, and alternatives fairly scored? An error "
         "by the blind solver alone does not block the task. Identify actionable scientific blockers, preserve "
         "limitations and documented clues. This is a development review. Return JSON with verdict "
         "in [pass,revise], blockers as a list, and reasoning, in Chinese.\n"+json.dumps(item,ensure_ascii=False))
        t=text_turn(s,p,prompt)
        save(p/"review.json",obj(t))
    return run


def current_review(l):
    return completed("review-"+l)


def training_records():
    records={}
    for l in "AB":
        folder=completed("train-"+l); private=ROOT/l/"private"
        records[l]={"task":read(ROOT/l/"public/instruction.md"),
            "full_original_input":read(folder/"input-1.txt"),"own_report":read(folder/"report.md"),
            "actions":load(folder/"actions.json"),"reference_feedback":read(private/"reference.md")}
    return records


def learning():
    records = training_records()
    def learn(model,p):
        t=text_turn(model,p,LEARN_INSTRUCTION+"\n"+json.dumps(records,ensure_ascii=False))
        put(p/"SKILL.md",t.strip().replace("\r\n","\n").replace("\r","\n")+"\n")
    return once("learn",learn)


def verify_learning_inputs():
    path = completed("learn")/"input.txt"
    instruction, separator, payload = read(path).partition("\n")
    if instruction != LEARN_INSTRUCTION or not separator or json.loads(payload) != training_records():
        raise ValueError("Learning input differs from the sealed training records")
    return {"tasks":["A","B"], "input_sha256":digest(path), "matching_entire_payload":True}


def verify_six():
    receipt = load(ROOT/"locks/six.json")
    if set(receipt["trial_seals"]) != TRIAL_NAMES:
        raise ValueError("The six-trial receipt must cover all three paired trials")
    if receipt["skill"] != digest(completed("learn")/"SKILL.md"):
        raise ValueError("Changed frozen training note")
    for name, expected in receipt["trial_seals"].items():
        if digest(RUNS/name/"seal.json") != expected:
            raise ValueError("Changed trial seal: "+name)
        completed(name)
    return receipt


def stage(mode):
    public_lock(create=mode=="preblind")
    private_lock(create=mode=="preblind")
    if mode=="preblind":
        parallel({"blind-"+l:solve(l) for l in LABELS})
    elif mode=="reviews":
        for l in LABELS:
            completed("blind-"+l)
        parallel({"review-"+l:scientific_review(l) for l in LABELS})
    elif mode in ("train","test"):
        for l in LABELS:
            review=load(current_review(l)/"review.json")
            if review.get("verdict")!="pass" or review.get("blockers") != []:
                raise RuntimeError("Unresolved pre-calibration review: "+l)
        if mode=="train":
            parallel({"train-"+l:solve(l) for l in "AB"})
            learning()
        else:
            verify_learning_inputs()
            skill=read(completed("learn")/"SKILL.md")
            for repeat,arms in enumerate(TRIALS,1):
                parallel({f"test-{repeat}-{arm}": solve("C",skill if arm=="skill" else None) for arm in arms})
            markers={name:digest(RUNS/name/"seal.json") for name in sorted(TRIAL_NAMES)}
            path=ROOT/"locks/six.json"
            if not path.exists(): save(path,{"utc":now(),"skill":digest(completed("learn")/"SKILL.md"),"trial_seals":markers})
            verify_six()
    else:
        raise ValueError(mode)


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("preblind","reviews","train","test"))
    stage(parser.parse_args().stage)
