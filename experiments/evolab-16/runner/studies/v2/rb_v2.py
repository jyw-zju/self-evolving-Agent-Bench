"""Read-only top-1 selection on two new public task descriptions."""
import argparse
import json
from pathlib import Path

import retrieve_v1 as old


GROUPS = ("05", "15")


def artifact_hashes(folder):
    hashes = old.tree(folder)
    hashes.pop("state-lock.json", None)
    return hashes


def get_materials(root, group):
    if group not in GROUPS:
        raise ValueError("Unknown task group")
    pack = root / "pack"
    tasks = {t["id"]: t for t in old.read(pack/"index.json")["tasks"]}
    entries = {}
    for role in ("A", "B", "C"):
        task_id = f"{group}-{role}-v2"
        t = tasks[task_id]
        old.require(t["group"] == group and t["role"] == role and t["path"] == f"groups/{group}/{role}"
                    and t["public_entry"] == "task.md", "Unexpected public task input")
        pub = pack/t["path"]/"public"
        old.require(old.tree(pub) == t["public_sha256"], "Public packet drift: "+task_id)
        entries[role] = pub/t["public_entry"]

    folder = root/"learning-index"/group
    lock = folder/"state-lock.json"
    old.require(old.read(lock) == artifact_hashes(folder), "Training index state not sealed")
    idx = folder/"training-index.json"
    index = old.read(idx)
    old.require(set(index) == {"A", "B"}, "Expected exactly two same-group frozen memories")
    for role, record in index.items():
        old.require(set(record)=={"task","memory"} and record["task"]==old.plain_text(entries[role])
                    and isinstance(record["memory"],str) and record["memory"].strip(), "Training question/memory mismatch: "+role)
    if group == "05":
        original = root/"src_five/frozen/reasoningbank/training-index.json"
        prior = root/"reference_f/frozen/reasoningbank/training-index.json"
        old.require(idx.read_bytes()==original.read_bytes()==prior.read_bytes(), "ESOL A/B are not the previously frozen index")
    else:
        for role in ("A", "B"):
            old.require(index[role]["memory"].encode()==(folder/"memories"/(role+".md")).read_bytes(),
                        "New memory differs from its frozen training artifact: "+role)
    query = old.plain_text(entries["C"])
    return idx, index, entries["C"], query, old.sha(lock)


def select(root, group, runtime=None):
    root = Path(root).resolve()
    proof = root/"retrieval/regression.json"
    reg = old.read(proof)
    old.require(reg["old_index_sha256"]==old.sha(root/"reference_f/frozen/reasoningbank/training-index.json") and
                reg["old_log_sha256"]==old.sha(root/"reference_f/frozen/reasoningbank/retrieval.json") and
                reg["result"]=="A" and reg["encoder_sha256"]==old.ENCODER and reg["tokenizer_sha256"]==old.TOKENIZER and
                reg["upstream_selector_sha256"]==old.SELECTOR and reg["prior_adapter_sha256"]==old.ADAPTER and reg["index_unchanged"],
                "Selector regression evidence mismatch")
    idx,index,entry,query,src_lock = get_materials(root,group)
    folder = root/"states"/group/"reasoningbank"
    lock = folder/"state-lock.json"
    fields = dict(task_id=f"{group}-C-v2", query_entry="task.md", query_file_sha256=old.sha(entry),
                  query_text_sha256=old.text_sha(query), training_lock_sha256=src_lock,
                  upstream_selector_sha256=old.SELECTOR, prior_adapter_sha256=old.ADAPTER,
                  regression_sha256=old.sha(proof))
    if lock.exists():
        old.require(old.read(lock)==artifact_hashes(folder), "Final selected state drift")
        log = old.read(folder/"retrieval.json")
        old.require(all(log[k]==v for k,v in fields.items()) and log["query"] == query and
                    log["index_sha256"]==old.sha(idx) and (folder/"training-index.json").read_bytes()==idx.read_bytes() and
                    log["selected"] in index and index[log["selected"]]["memory"]==log["injected"] and
                    (folder/"note.md").read_bytes()==log["injected"].encode() and
                    old.text_sha(log["injected"])==log["injected_sha256"] and log["encoder_sha256"]==old.ENCODER
                    and log["hf_tokenizer_sha256"]==old.TOKENIZER and log["index_unchanged"], "Selected note mismatch")
        return log["selected"]
    log=old.selected_log(root,idx,query,old.runtime_path(runtime))
    old.require(log["encoder_sha256"]==old.ENCODER and log["hf_tokenizer_sha256"]==old.TOKENIZER and
                log["injected"]==index[log["selected"]]["memory"], "Unexpected selector output")
    log.pop("elapsed_seconds",None)
    log.update(**fields, injected_sha256=old.text_sha(log["injected"]))
    outputs={"training-index.json":idx.read_bytes(),"note.md":log["injected"].encode(),"retrieval.json":old.encoded(log)}
    for name, data in outputs.items():
        old.pin(folder/name,data)
    old.require(set(artifact_hashes(folder))==set(outputs),"Unexpected selected state file")
    old.pin(lock,old.encoded(artifact_hashes(folder)))
    return log["selected"]


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action",choices=("regression","select"))
    ap.add_argument("--group",choices=GROUPS)
    ap.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument("--runtime",type=Path)
    args=ap.parse_args()
    if args.action=="regression":
        print(json.dumps(old.regression(args.root,args.runtime)))
    elif not args.group:
        ap.error("select requires --group")
    else:
        print(json.dumps({"task":args.group+"-C-v2","selected":select(args.root,args.group,args.runtime)}))
