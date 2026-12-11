"""Verify sealed A/B learning views and apply the previous five-arm frozen top-1 selector."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import sys

GROUPS = ("01", "02", "03", "04", "06", "07", "08", "09", "10", "12", "14", "16")
REV = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
ENCODER = "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21"
TOKENIZER = "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"
SELECTOR = "35b8b800180024f3446c4a295fe9d7c19d4aa2cddd0b2f2a44b6680e4d6bc4f9"
ADAPTER = "af3e6f9fb7e5aed664fa25724450bf4ae7dca1d77d08b8364105cb55f918c100"
DEFAULT_RUNTIME = Path("/home/evolab-runner/sci-harbor-trials/frozen-16-20261210-fA5ZLg7I/runtime")


def read(path):
    return json.loads(path.read_bytes())


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def text_sha(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def tree(path):
    return {f.relative_to(path).as_posix(): sha(f) for f in sorted(path.rglob("*")) if f.is_file() and "__pycache__" not in f.parts}


def require(value, message):
    if not value:
        raise ValueError(message)


def pin(path, data):
    if path.exists():
        require(path.read_bytes() == data, "Frozen data drift: " + str(path))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(data)
    os.replace(stream.name, path)


def plain_text(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


def prepare_views(root, pack=None, prior=None):
    root = Path(root).resolve()
    pack = Path(pack or root / "pack").resolve()
    prior = Path(prior or root / "prior_coverage").resolve()
    legacy = root / "engine/legacy"
    sys.path.insert(0, str(legacy))
    import native
    old = read(prior / "runner-preflight.json")
    require(old["protocol"] == sha(prior / "protocol.json"), "Prior protocol hash mismatch")
    for code in ["native.py", "native_contracts.json"]:
        require(sha(legacy / code) == old["assets"][code], "Prior grading adapter drift")
    tasks = {t["id"]: t for t in read(pack/"index.json")["tasks"]}
    source = read(prior/"protocol.json")
    inventory = {}
    threads = set()
    for group in GROUPS:
        demo, trace, audit = {}, {}, {}
        folder = root/"training-views"/group
        for role in ("A", "B"):
            key = group + "-" + role
            item = tasks[key]
            case = (pack/item["path"]).resolve()
            require(case.is_relative_to(pack), "Invalid case path")
            require(tree(case) == old["checks"][key]["files"], "Source case drift: "+key)
            run = prior/"runs"/(key+"-train")
            seal = read(run/"seal.json")
            require(bool(re.fullmatch(r"attempt-[1-9][0-9]*", seal["attempt"])), "Invalid attempt name")
            attempt = run/seal["attempt"]
            require(tree(attempt) == seal["files"], "Broken seal: "+key)
            s, v = read(attempt/"session.json"), read(attempt/"view.json")
            require(s["thread_id"] == seal["thread"] and s["thread_id"] not in threads, "Duplicate or unsealed thread")
            threads.add(s["thread_id"])
            require(s["model"] == "gpt-5.6-luna" and s["effort"] == "medium" and s["auth_type"] == "chatgpt"
                    and s["history_turns"] == 0 and s["ephemeral"] and s["read_only"] and not s["network_access"]
                    and not s["instruction_sources"] and not s["dynamic_tools"] and not s["mcp_servers"]
                    and s.get("account_owner_matched") and not s.get("provider_fallback_allowed"), "Training session drift: "+key)
            require(v["task"] == key and v["skill_sha256"] is None and v["steps"] == 6 and v["seconds"] == 900
                    and v["public_files"] == item["public_hashes"] == tree(case/"public"), "Training public view drift: "+key)
            require(text_sha((attempt/"input-1.txt").read_text("utf8")) == v["common_sha256"] == old["checks"][key]["public_prompt_sha256"],
                    "Training injected prompt drift: "+key)
            entry = item["public_entry"]
            require(source["entries"][key] == old["checks"][key]["entry"] == entry, "Public entry differs")
            public = {name: plain_text(case/"public"/name) for name in sorted(item["public_hashes"])}
            original_grade = read(prior/"training-scores"/(key+".json"))
            grade = native.score(case, key, attempt)
            grade.pop("round2_diagnostics", None)
            require(grade == original_grade, "Native training grade does not replay: "+key)
            label = "success" if grade["total"] == item["maximum"] else "failure"
            demo[role] = {"public":public, "standard_answer":native.reference(case,key)}
            trace[role] = {"public":public, "observable_actions_and_returns":read(attempt/"actions.json"),
                           "own_submission":(attempt/"report.md").read_text("utf8"), "status":label}
            audit[role] = {"task":key, "run_id":run.name, "thread":s["thread_id"], "attempt":seal["attempt"],
                           "seal_sha256":sha(run/"seal.json"), "injected_sha256":v["common_sha256"],"public_entry":entry,
                           "actual_grade_sha256":sha(prior/"training-scores"/(key+".json")), "reference_sha256":sha(case/"private/reference-answer.json"),
                           "raw_score":grade["total"],"maximum":item["maximum"],"training_label":label,"public_hashes":item["public_hashes"],
                           "actions_sha256":sha(attempt/"actions.json"),"own_submit_sha256":sha(attempt/"report.md")}
        for name, view in [("demo",demo),("trace",trace),("audit",audit)]:
            pin(folder/(name+".json"), encoded(view))
        inventory[group] = {"labels":{k:v["training_label"] for k,v in audit.items()},
                            "views":{name:sha(folder/name) for name in ("demo.json","trace.json","audit.json")}}
    pin(root/"training-views/inventory.json",encoded(inventory))
    return inventory


def selector_materials(root, runtime):
    adapter=root/"reference_f/replay/retrieval.py"
    upstream=root/"reference_f/upstream/reasoning-bank/WebArena/memory_management.py"
    require(sha(adapter)==ADAPTER and sha(upstream)==SELECTOR, "Selector implementation drift")
    require(sha(runtime/"encoder.onnx")==ENCODER and sha(runtime/"tokenizer.json")==TOKENIZER, "MiniLM assets drift")
    source=adapter.read_text("utf8")
    original="(runtime.parent/'upstream/reasoning-bank/WebArena/memory_management.py').read_text()"
    require(source.count(original)==1, "Selector source-path binding mismatch")
    ns={"upstream_path":upstream}
    exec(compile(source.replace(original, "upstream_path.read_text(encoding='utf-8')"),str(adapter),"exec"),ns)
    return ns["select"]


def selected_log(root, index, query, runtime):
    with tempfile.TemporaryDirectory(prefix="retrieval-proof-") as name:
        out=Path(name)
        selector=selector_materials(root,runtime)
        selector(index,query,runtime,out)
        log=read(out/"retrieval.json")
    require(log["index_sha256"] == sha(index) and log["index_unchanged"] and log["query"]==query and
            log["revision"]==REV and log["runtime"]=="1.20.1" and log["remote_model_calls"]==0, "Retrieval contract failed")
    require(sorted(row[0] for row in log["scores"]) == ["A","B"], "Candidate set is not the frozen training pair")
    return log


def runtime_path(runtime):
    return Path(runtime or os.environ.get("EVOLAB_EMBED_RUNTIME",DEFAULT_RUNTIME)).resolve()


def regression(root, runtime=None):
    root=Path(root).resolve()
    frozen=root/"reference_f/frozen/reasoningbank"
    known=read(frozen/"retrieval.json")
    reproduced=selected_log(root,frozen/"training-index.json",known["query"],runtime_path(runtime))
    require(known["selected"]==reproduced["selected"]=="A" and known["injected"]==reproduced["injected"],
            "Prior ESOL selector failed regression")
    for (a,x),(b,y) in zip(known["scores"],reproduced["scores"],strict=True):
        require(a==b and abs(x-y)<=1e-4,"Prior ESOL cosine scores drift")
    result={"source":"previous ESOL-C1 selector replay; organiser-only, zero solver calls",
            "old_index_sha256":sha(frozen/"training-index.json"), "old_log_sha256":sha(frozen/"retrieval.json"),
            "index_unchanged":True,"result":reproduced["selected"],"scores":reproduced["scores"],
            "runtime":reproduced["runtime"],"encoder_sha256":ENCODER,"tokenizer_sha256":TOKENIZER,
            "upstream_selector_sha256":SELECTOR,"prior_adapter_sha256":ADAPTER,"query_sha256":text_sha(known["query"])}
    pin(root/"retrieval/regression.json",encoded(result))
    return result


def retrieve_one(root, task_id, runtime=None):
    root=Path(root).resolve()
    items={i["id"]:i for i in read(root/"pack/index.json")["tasks"]}
    item=items[task_id]
    g=task_id[:2]
    require(g in GROUPS and item["role"] in ("C","C1","C2"),"Only held-out public queries allowed")
    entry=root/"pack"/item["path"]/"public"/item["public_entry"]
    require(sha(entry)==item["public_hashes"][item["public_entry"]],"Query material drift")
    query=plain_text(entry)
    dest=root/"retrieval"/task_id
    idx=root/"frozen"/g/"reasoningbank/training-index.json"
    train=read(idx)
    require(set(train)=={"A","B"}, "Expected two training memories")
    for role,record in train.items():
        t=items[g+"-"+role]
        require(set(record)=={"task","memory"} and record["task"]==plain_text(root/"pack"/t["path"]/"public"/t["public_entry"]) and
                isinstance(record["memory"],str) and record["memory"].strip(),"Invalid frozen training memory: "+role)
    lock=dest/"state-lock.json"
    if lock.is_file():
        pinned=read(lock)
        require(pinned=={k:sha(dest/k) for k in ["retrieval.json","note.md"]},"Frozen retrieval outputs drift: "+task_id)
        log=read(dest/"retrieval.json")
        require(log["query"]==query and log["index_sha256"]==sha(idx) and log["injected"]==train[log["selected"]]["memory"] and
                (dest/"note.md").read_bytes()==log["injected"].encode() and log["encoder_sha256"]==ENCODER,"Invalid prior retrieval")
        return log["selected"]
    log=selected_log(root,idx,query,runtime_path(runtime))
    injected=train[log["selected"]]["memory"]
    require(log["injected"]==injected,"Selector text differs from index")
    log.pop("elapsed_seconds",None)
    log.update(task_id=task_id,query_entry=item["public_entry"],query_file_sha256=sha(entry),
               injected_sha256=text_sha(injected),upstream_selector_sha256=SELECTOR, prior_adapter_sha256=ADAPTER)
    pin(dest/"retrieval.json",encoded(log))
    pin(dest/"note.md",injected.encode("utf8"))
    pin(lock, encoded({k:sha(dest/k) for k in ["retrieval.json","note.md"]}))
    return log["selected"]


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action",choices=("views","select","regression"))
    ap.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument("--pack",type=Path)
    ap.add_argument("--prior",type=Path)
    ap.add_argument("--runtime",type=Path)
    ap.add_argument("--task")
    args=ap.parse_args()
    if args.action=="views":
        info=prepare_views(args.root,args.pack,args.prior)
        print(json.dumps({k:v["labels"] for k,v in info.items()}))
    elif args.action=="regression":
        print(json.dumps(regression(args.root,args.runtime)))
    else:
        if not args.task:ap.error("select requires --task")
        print(args.task,retrieve_one(args.root,args.task,args.runtime))
