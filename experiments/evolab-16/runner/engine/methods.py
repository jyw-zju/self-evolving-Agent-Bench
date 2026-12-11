"""Generate and freeze the four preregistered training states without solver calls.

Commands: check, learn, retrieve. Selection can be narrowed with --group and
--arm. Each generator sees only the appropriate paired A/B view. Retrieval is
the later, read-only step that sees the current question.
"""
import argparse
import concurrent.futures
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import runpy
import sys
import tempfile
import threading
import uuid
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
GROUPS = ("01", "02", "03", "04", "06", "07", "08", "09", "10", "12", "14", "16")
ARMS = ("demo-summary", "gdpevo-creator", "trace-summary", "reasoningbank")
CREATOR = "evaluation/eval_workspace/codex_skill_creator_comparison"
COMMITS = {"Prism-Shadow/GDPevo": "5082a777379156a048881e94940d640702e5e09a",
           "google-research/reasoning-bank": "ed80611788292ea739f1effd31f16c53823b8a0d"}
GENERIC = ("Write one concise reusable scientific field note (at most 450 words) for an unknown "
           "future task, using only the training material below. Explain when evidence warrants "
           "a check and what decision follows. Omit example-specific names, identifiers and "
           "numerical answers. Return only the note.")
BRIDGE = ("The isolated file interface stages the following virtual file map. Produce files in one "
          "response as a JSON object mapping paths relative to /work/skill to exact UTF-8 contents. "
          "The host writes them once. Every relative attachment must exist. The test environment reads "
          "UTF-8 text and supports read-only SQLite; give standalone instructions or readable supporting "
          "Markdown, JSON or SQL. No shell, Python runtime, network calls or independent tools are offered "
          "to the solver.")


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_data(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def pin(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("immutable content changed: " + str(path))
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        # On Windows rename and on POSIX link refuse to replace an existing file.
        try:
            if os.name=="nt":
                os.rename(tmp,path)
            else:
                os.link(tmp, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError("inconsistent parallel write: " + str(path))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def all_digests(folder):
    if not folder.is_dir():
        raise FileNotFoundError(folder)
    return {p.relative_to(folder).as_posix(): digest(p.read_bytes())
            for p in sorted(folder.rglob("*")) if p.is_file() and p != folder/"state-lock.json"}


def verify_state(folder):
    wanted = read(folder/"state-lock.json")
    if not wanted or wanted != all_digests(folder):
        raise ValueError("state lock mismatch: " + str(folder))
    return wanted


def state_path(root, task, arm):
    if arm == "base":
        return None
    if arm not in ARMS or not re.fullmatch(r"(?:0[1-9]|1[0-6])-C(?:1|2)?", task):
        raise ValueError("unknown test state")
    folder = Path(root)/"frozen"/task[:2]/arm
    return (Path(root)/"retrieval"/task if arm == "reasoningbank" else folder)/"note.md"


def test_note(root, task, arm):
    path = state_path(root, task, arm)
    if path is None:
        return None
    folder = Path(root)/"frozen"/task[:2]/arm
    verify_state(folder)
    if arm == "reasoningbank":
        verify_state(path.parent)
        log = read(path.parent/"retrieval.json")
        index_file = folder/"training-index.json"
        memory = read(index_file)[log["selected"]]["memory"]
        if (log["index_sha256"] != digest(index_file.read_bytes())
                or memory.encode() != path.read_bytes() or log["injected"] != memory):
            raise ValueError("selected memory inconsistent with locked index")
    if not path.read_bytes().strip():
        raise ValueError("empty frozen state")
    return path.read_bytes().decode("utf8")


def verify_sources(root):
    up = root/"reference_f/upstream"
    files = {}
    for repo, commit, name, blob in read(up/"sources.json"):
        if COMMITS.get(repo) != commit:
            raise ValueError("unexpected upstream revision: " + repo)
        p = up/repo.split("/")[1]/name
        contents = p.read_bytes()
        if hashlib.sha1(b"blob " + str(len(contents)).encode()+b"\0"+contents).hexdigest() != blob:
            raise ValueError("upstream blob mismatch: " + name)
        files[p.relative_to(up).as_posix()] = digest(contents)
    return files


def training_prompts(root, group, arm):
    base = root/"training-views"/group
    kind = "demo" if arm in ("demo-summary","gdpevo-creator") else "trace"
    source_file = base/(kind+".json")
    records = read(source_file)
    items = {r["id"]:r for r in read(root/"pack/index.json")["tasks"]}
    entries = {role:items[f"{group}-{role}"]["public_entry"] for role in ("A","B")}
    if set(records) != {"A","B"}:
        raise ValueError("expected exactly two training records")
    encode = lambda obj: json.dumps(obj,ensure_ascii=False,allow_nan=False)
    if arm in ("demo-summary","trace-summary"):
        return {"summary": GENERIC+"\n"+encode(records)}, {}
    up = root/"reference_f/upstream"
    if arm == "reasoningbank":
        tpl_path = up/"reasoning-bank/WebArena/prompts/memory_instruction.py"
        tpl = runpy.run_path(str(tpl_path))
        out = {}
        for role,x in records.items():
            if x["status"] not in ("success","failure"):
                raise ValueError("invalid training supervision")
            s = tpl["SUCCESSFUL_SI" if x["status"] == "success" else "FAILED_SI"]
            adapted = s.replace("expert in web navigation","expert in scientific data analysis")
            out[role] = adapted+"\nReturn only the requested memory items.\n"+encode(x)
        return out, {"upstream_template": str(tpl_path.relative_to(up)), "scientific_domain_substitution": True}
    if arm != "gdpevo-creator":
        raise ValueError(arm)
    path = up/"GDPevo"/CREATOR
    guide = (path/"guides/agent_prompts.md").read_text("utf8")
    template = guide.split("## Fewshot Skill Generation",1)[1].split("```text\n",1)[1].split("\n```",1)[0]
    opaque = str(uuid.uuid5(uuid.NAMESPACE_URL, "evolab/five-transfer/"+group))
    template = template.replace("<opaque_uuid>",opaque).replace("<model_profile_id>","gpt56luna_medium")
    contract = (path/"creators/COMMON_CONTRACT.md").read_text("utf8")
    adapted = template.replace("train_005","train_002").replace("five","two")
    short_contract = contract.replace("five","two")
    material = {"creator_contract.md":short_contract}
    creator = path/"creators/codex/upstream"
    for f in sorted(creator.rglob("*")):
        if f.is_file():
            material["creator/"+f.relative_to(creator).as_posix()] = f.read_text("utf8")
    for idx,role in enumerate(("A","B"),1):
        x = records[role]
        tag = f"train_{idx:03}"
        material[f"train_tasks/{tag}/input/prompt.txt"] = x["public"][entries[role]]
        for name, val in x["public"].items():
            material[f"train_tasks/{tag}/input/payloads/{name}"] = val
        material[f"train_answers/{tag}/answer.json"] = x["standard_answer"]
    before = template+"\n"+contract
    after = adapted+"\n"+short_contract+"\n"+BRIDGE
    delta = "".join(difflib.unified_diff(before.splitlines(True),after.splitlines(True),
                                         fromfile="upstream-five",tofile="server-two"))
    return {"creator":adapted+"\n"+BRIDGE+"\n"+encode(material)}, {"creator_diff":delta}


def package(text):
    plain = text.strip()
    if plain.startswith("```"):
        match = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```",plain,re.S|re.I)
        if match is None:
            raise ValueError("invalid creator response wrapper")
        plain = match[1]
    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError("duplicate generated path")
        return dict(pairs)
    obj = json.loads(plain,object_pairs_hook=unique)
    if not isinstance(obj,dict) or not isinstance(obj.get("SKILL.md"),str) or not obj["SKILL.md"].strip():
        raise ValueError("creator package has no usable SKILL.md")
    for n,t in obj.items():
        q=PurePosixPath(n)
        if (not isinstance(t,str) or q.as_posix()!=n or q.is_absolute() or ".." in q.parts
                or "\\" in n or ":" in n or "\0" in n+t or q.suffix not in (".md",".txt",".json",".sql")):
            raise ValueError("incompatible skill package member")
        if any(parent.as_posix() in obj for parent in q.parents):
            raise ValueError("skill file conflicts with directory")
    if len({n.casefold() for n in obj})!=len(obj):
        raise ValueError("case-insensitive path collision")
    for n,t in obj.items():
        links = re.findall(r"\[[^\]]*\]\(([^)\s]+)\)",t)
        links += re.findall(r"`((?:references|assets|scripts)/[\w./-]+)`", t)
        for link in links:
            if link.startswith("#"): continue
            url=urlsplit(link)
            p=unquote(url.path)
            resolved=posixpath.normpath(posixpath.join(posixpath.dirname(n),p))
            if url.netloc or url.scheme or not p or resolved not in obj:
                raise ValueError("unavailable skill attachment: "+link[:180])
    joined=obj["SKILL.md"]+"".join("\n\nFrozen attachment "+n+"\n"+obj[n] for n in sorted(obj) if n!="SKILL.md")
    files={"note.md":joined.encode(), **{"skill/"+n:s.encode() for n,s in obj.items()}}
    files["manifest.json"]=json_data({n:{"sha256":digest(t.encode()),"size":len(t.encode())} for n,t in obj.items()})
    return files


def build(root, group, arm, jobs):
    import trial
    target=root/"frozen"/group/arm
    prompts, adaptation=training_prompts(root,group,arm)
    outputs={}
    seals={}
    for role,prompt in prompts.items():
        run=f"{group}-{arm}-{role}"
        def once(session,attempt):
            text=trial.text_turn(session,attempt,prompt)
            (attempt/"note.md").write_bytes((text.strip()+"\n").encode())
        attempt=jobs.once(run,once)
        if (attempt/"input.txt").read_text("utf8")!=prompt:
            raise ValueError("prior learning attempt had a different authorized prompt")
        outputs[role]=(attempt/"note.md").read_bytes().decode()
        if not outputs[role].strip():
            raise ValueError("model returned an empty state")
        seals[role]=digest((attempt.parent/"seal.json").read_bytes())
    if arm=="reasoningbank":
        items={r["id"]:r for r in read(root/"pack/index.json")["tasks"]}
        records=read(root/"training-views"/group/"trace.json")
        index={k:{"task":records[k]["public"][items[group+"-"+k]["public_entry"]],"memory":v} for k,v in outputs.items()}
        files={"training-index.json":json_data(index), **{"memories/"+k+".md":v.encode() for k,v in outputs.items()}}
    elif arm=="gdpevo-creator":
        files=package(outputs["creator"])
    else:
        files={"note.md":outputs["summary"].encode()}
    kind="demo" if arm in ("demo-summary","gdpevo-creator") else "trace"
    files["provenance.json"]=json_data({"group":group,"arm":arm,"view":kind,
        "view_sha256":digest((root/"training-views"/group/(kind+".json")).read_bytes()),
        "learning_seals":seals, "prompt_hashes":{k:digest(v.encode()) for k,v in prompts.items()}, **adaptation})
    for name,val in files.items():
        pin(target/name,val)
    pin(target/"state-lock.json",json_data({n:digest(v) for n,v in sorted(files.items())}))
    verify_state(target)


def render_plan(root,groups):
    stats={}
    for group in groups:
        stats[group]={}
        for arm in ARMS:
            prompts,_=training_prompts(root,group,arm)
            stats[group][arm]={key:{"utf8_bytes":len(msg.encode()),"characters":len(msg),"sha256":digest(msg.encode())} for key,msg in prompts.items()}
    return stats


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["check","learn","retrieve"])
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--group",choices=GROUPS,action="append")
    parser.add_argument("--arm",choices=ARMS,action="append")
    parser.add_argument("--workers",type=int,default=4)
    args=parser.parse_args()
    root=args.root.resolve()
    sys.path.insert(0,str(root/"engine/legacy"))
    import retrieve_five
    groups=args.group or list(GROUPS)
    if args.mode=="check":
        verify=verify_sources(root)
        retrieve_five.prepare_views(root)
        stats=render_plan(root,list(GROUPS))
        plan={"upstream":verify,"commits":COMMITS,"model":"gpt-5.6-luna","effort":"medium",
              "single_turn_learning_timeout_seconds":500,"groups":stats,"truncation":"No content removed; model API rejection is recorded as a failure."}
        pin(root/"learning/protocol-lock.json",json_data(plan))
        print("Verified",len(stats),"training groups;",sum(len(v) for g in stats.values() for v in g.values()),"learning prompts",flush=True)
        return
    failures={}
    if args.mode=="retrieve":
        tasks=[r["id"] for r in read(root/"pack/index.json")["tasks"] if r["id"][:2] in groups and r["role"].startswith("C")]
        for task in tasks:
            try:
                verify_state(root/"frozen"/task[:2]/"reasoningbank")
                retrieve_five.retrieve_one(root,task)
                test_note(root,task,"reasoningbank")
            except Exception as error:
                failures[task]=str(error)
    else:
        import trial
        pre=read(root/"learning/protocol-lock.json")
        if verify_sources(root)!=pre["upstream"] or any(pre["groups"][k]!=v for k,v in render_plan(root,groups).items()):
            raise ValueError("training prompt or source differs from the checked plan")
        # Use the same independent fresh-thread, account verification, seal and
        # transport retry logic as the second-round trial.
        class Jobs:
            once=trial.Runner.once
        jobs=Jobs()
        jobs.root=root/"learning"
        jobs.stop=threading.Event()
        pending={}
        schedule=iter((g,a) for g in groups for a in (args.arm or ARMS))
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            while True:
                while len(pending)<args.workers and not jobs.stop.is_set():
                    pair=next(schedule,None)
                    if pair is None:break
                    pending[pool.submit(build,root,*pair,jobs)]=pair
                if not pending:break
                ready,_=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
                for job in ready:
                    key="/".join(pending.pop(job))
                    try:
                        job.result()
                        print("frozen",key,flush=True)
                    except Exception as error:
                        failures[key]=str(error)
                        print("blocked",key,str(error)[:250],flush=True)
        if jobs.stop.is_set():
            print("Service paused; sealed calls can be resumed.",flush=True)
            raise SystemExit(75)
    if failures:
        for key,why in failures.items():
            print("incomplete",key,why[:300],flush=True)
        raise SystemExit(1)


if __name__=="__main__":
    main()
