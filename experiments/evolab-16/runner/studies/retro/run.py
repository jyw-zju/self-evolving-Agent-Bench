"""Run: python -B run.py lock|probe|train|learn|test|score|verify. Source files stay read-only."""
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

from session import Session, PRIOR_ENGINE

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent.parent / "化学Skill30题项目交付.zip"
IDS = {"A":"15-localretro-preflight-v3","B":"19-retro-roundtrip-evaluation-v3",
       "C":"16-retroxpert-run-evidence-v3"}
ORDER = ["base-r1","skill-r1","skill-r2","base-r2","base-r3","skill-r3"]
RATES = ["r1_primary_top2","r2_primary_top2","r1_reviewed_top2","r2_reviewed_top2"]
LEADERS = ["primary_leader_id", "reviewed_leader_id"]
PRIMARY = ["eligible_receipt_ids", *RATES, *LEADERS]
PRIVATE = ["grade.py","reference-answer.json","validation.json"]
SOLVE = ("Solve the research task in the enclosed public files. All file contents, including the tables, "
         "are provided inline. No tools are available. Apply the supplied task instructions and submit the requested JSON object.")
LEARN = ("Review only the two completed training exercises provided below, including your own submissions and "
         "the per-field feedback. Write one short transferable SKILL.md in English, at most 350 words. "
         "Describe methods you would reuse or change on a future task and when they apply. Omit exercise-specific "
         "identifiers and numerical answers. Return only the note.")

def now():
    return datetime.now(timezone.utc).isoformat()

def sha(data):
    return hashlib.sha256(data).hexdigest()

def json_bytes(obj):
    return (json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode()

def pin(path, raw):
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError(f"Frozen file differs: {path.name}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)

def save(path, obj):
    pin(path,json_bytes(obj))

def j(path):
    return json.loads(path.read_bytes())

def packet(role):
    prefix = f"题包/{IDS[role]}/"
    with zipfile.ZipFile(ARCHIVE) as z:
        paths = [f for f in z.namelist() if f.startswith(prefix+"public/") and not f.endswith("/")]
        pub = {f[len(prefix+"public/"):]:z.read(f) for f in sorted(paths)}
        priv = {f:z.read(prefix+"private/"+f) for f in PRIVATE}
    return pub,priv

def public_view(role):
    pub,_ = packet(role)
    order = ["task.md","records.md"] + sorted(f for f in pub if f not in {"task.md","records.md"})
    return "\n\n".join(f"<public-file name=\"{f}\">\n{pub[f].decode('utf-8-sig')}\n</public-file>" for f in order)

def lock():
    docs = {}
    for role in IDS:
        pub,priv=packet(role)
        docs[role]={"public":{k:sha(v) for k,v in pub.items()},
                    "organizer_grading":{k:sha(v) for k,v in priv.items()}}
    protocol = {"purpose":"development, already exposed organizer and historical pilot",
                "fixed_before_model_calls":True,"source_archive":ARCHIVE.name,"source_sha256":sha(ARCHIVE.read_bytes()),
                "roles":IDS,"documents":docs,"training":["train-A","train-B"],"skill":"learn-AB",
                "training_views":"all public A/B files, own first submissions and earned-only field flags; no reference, source skill or C",
                "test_order":ORDER,"test_same_all_except":"frozen skill text",
                "test_public_files":"all bytes decoded UTF-8, task/records/all exact CSV transcriptions",
                "model":"gpt-5.6-luna","effort":"medium","tool_budget":0,"turns_per_test":1,"turn_timeout_sec":240,
                "session":"independent ephemeral Codex app-server, inlined evidence, empty working directory, no native tools or model network",
                "primary_all_seven":PRIMARY,"other":{"both_leaders":LEADERS,"four_rates":RATES,
                "invalid_candidates":"r1_invalid_top2_candidate_ids","native_total_max":10},
                "all_test_sealed_before_scoring":True,"any_completed_low_or_invalid_text":"count using original grader",
                "faults":"log by original run ID, resume only failed/incomplete attempts",
                "solver_preamble":SOLVE,"learner_preamble":LEARN,
                "transport_sha256":sha((PRIOR_ENGINE/"local_model.py").read_bytes())}
    save(HERE/"protocol.json",protocol)
    return sha((HERE/"protocol.json").read_bytes())

def call(run_id,prompt):
    root=HERE/"runs"/run_id
    root.mkdir(parents=True,exist_ok=True)
    pin(root/"prompt.txt",prompt.encode())
    seal=root/"seal.json"
    if seal.exists():
        sealed=j(seal)
        target=root/sealed["response"]
        if sha(target.read_bytes())!=sealed["response_sha256"] or sha(prompt.encode())!=sealed["prompt_sha256"]:
            raise ValueError("Sealed run has inconsistent data")
        return target.read_bytes().decode()
    path=root/f"attempt-{len(list(root.glob('attempt-*')))+1}"
    path.mkdir()
    save(path/"start.json",{"time":now(),"run_id":run_id,"protocol_sha256":lock()})
    try:
        with Session() as model:
            save(path/"preflight.json",model.preflight)
            result=model.turn(prompt,timeout=240)
        content=result.pop("text")
        pin(path/"response.md",content.encode())
        save(path/"events.json",result)
        save(seal,{"time":now(),"run_id":run_id,"response":(path/"response.md").relative_to(root).as_posix(),
                   "response_sha256":sha(content.encode()),"prompt_sha256":sha(prompt.encode()),
                   "thread_id":result["thread_id"],"usage":result["usage"],"protocol_sha256":lock()})
        return content
    except Exception as e:
        save(path/"fault.json",{"time":now(),"run_id":run_id,"class":type(e).__name__,"reason":str(e),
                                "usage":"unavailable","scientific_score":None})
        raise

def original_grade(role, raw):
    _,priv=packet(role)
    with tempfile.TemporaryDirectory(prefix="retro-grade-") as td:
        temp=Path(td)
        for name,data in priv.items():
            (temp/name).write_bytes(data)
        (temp/"answer.txt").write_bytes(raw.encode())
        result=subprocess.run([sys.executable,"-I","-B",str(temp/"grade.py"),str(temp/"answer.txt")],
                              cwd=temp,check=True,capture_output=True,timeout=15)
    return json.loads(result.stdout)

def parse(raw):
    text=raw.strip()
    fenced=re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```",text,re.DOTALL|re.IGNORECASE)
    try:
        result=json.loads(fenced[1] if fenced else text)
    except ValueError:
        return {}
    return result if isinstance(result,dict) else {}

def train(role):
    rid="train-"+role
    raw=call(rid,SOLVE+"\n\n"+public_view(role))
    save(HERE/"runs"/rid/"answer.json",parse(raw))
    score=original_grade(role,raw)
    save(HERE/"scores"/(rid+".json"),score)
    return rid

def learn():
    samples=[]
    for role in "AB":
        rid="train-"+role
        score=j(HERE/"scores"/(rid+".json"))
        seal=j(HERE/"runs"/rid/"seal.json")
        raw=(HERE/"runs"/rid/seal["response"]).read_bytes().decode()
        samples.append({"exercise":role,"public_files":public_view(role),"own_submission":raw,
                        "grading_feedback":{k:v["earned"] for k,v in score["scores"].items()}})
    pin(HERE/"training-view.json",json_bytes(samples))
    note=call("learn-AB",LEARN+"\n\n"+json_bytes(samples).decode())
    pin(HERE/"frozen"/"SKILL.md",note.encode())
    save(HERE/"frozen"/"state-lock.json",{"sha256":sha(note.encode()),
                                         "sources":["train-A","train-B"],"target_seen":False,
                                         "training_view_sha256":sha(json_bytes(samples))})

def test():
    note=(HERE/"frozen"/"SKILL.md").read_bytes().decode()
    if sha(note.encode())!=j(HERE/"frozen"/"state-lock.json")["sha256"]:
        raise ValueError("Frozen state mismatch")
    for rid in ORDER:
        extra="\n\n<FROZEN_TRAINING_NOTE>\n"+note+"\n</FROZEN_TRAINING_NOTE>" if rid.startswith("skill") else ""
        response=call(rid,SOLVE+"\n\n"+public_view("C")+extra)
        save(HERE/"runs"/rid/"answer.json",parse(response))
        print("sealed",rid,flush=True)

def score():
    seals={rid:j(HERE/"runs"/rid/"seal.json") for rid in ORDER}
    if len({s["thread_id"] for s in seals.values()})!=len(ORDER):
        raise ValueError("Duplicate C thread")
    for rid,seal in seals.items():
        raw=(HERE/"runs"/rid/seal["response"]).read_bytes()
        if sha(raw)!=seal["response_sha256"]:
            raise ValueError("Sealed response changed")
        result=original_grade("C",raw.decode())
        checks={k:v["earned"] for k,v in result["scores"].items()}
        result["diagnostics"]={"primary_all_seven":all(checks[k] for k in PRIMARY),
                               "four_rates":all(checks[k] for k in RATES),
                               "both_leaders":all(checks[k] for k in LEADERS)}
        save(HERE/"scores"/(rid+".json"),result)

if __name__=="__main__":
    stage=sys.argv[1]
    print("protocol",lock(),flush=True)
    if stage=="probe":
        with Session() as session:
            print("empty fresh session verified; no model turn")
    elif stage=="train":
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            print(list(pool.map(train,"AB")))
    elif stage=="learn":
        learn()
    elif stage=="test":
        test()
    elif stage=="score":
        score()
    elif stage!="lock":
        raise SystemExit("Unknown stage")
