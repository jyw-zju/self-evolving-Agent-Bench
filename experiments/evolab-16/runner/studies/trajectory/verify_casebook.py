"""Offline pack checks and replay of prior frozen scoring endpoints. No model calls."""
import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile

from casebook import catalog, reference, score


def bucket(info):
    case = info["case"]
    return case.parents[1] if info["family"] == "esol" else case.parents[3]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def control(row):
    info, name, text = row
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out/"report.md").write_text(text, encoding="utf8")
        (out/"actions.json").write_text('[{"action":"submit","decision":1}]', encoding="utf8")
        (out/"response-1.json").write_text(json.dumps({"text": text}), encoding="utf8")
        got = score(info, out)
    if name == "reference" and (got["raw"] != got["max"] or not got["primary"]):
        raise ValueError((info["key"], name, got))
    if name == "blank" and got["primary"]:
        raise ValueError((info["key"], name, got))
    return {k: got[k] for k in ("raw", "max", "primary")}


def check(base, workers=4):
    cases = catalog(base)
    controls = []
    for info in cases.values():
        actual = {p.relative_to(info["public"]).as_posix(): digest(p)
                  for p in info["public"].rglob("*") if p.is_file()}
        if actual != info["public_hashes"]:
            raise ValueError("Public packet hash mismatch: " + info["key"])
        case = info["case"]
        key = info["key"]
        controls.append((info, "reference", json.dumps(reference(info), ensure_ascii=False)))
        controls.append((info, "blank", "{}"))
        if info["family"] == "five12":
            index = json.loads((bucket(info)/"pack/index.json").read_bytes())
            negative = next(row["negative"] for row in index["tasks"] if row["id"] == key)
        else:
            negative = "targeted-error.json"
        controls.append((info, "targeted", (case/"private"/negative).read_text(encoding="utf-8-sig")))
    archives = {bucket(cases[k]) for k in ("01-A","05-C1","05-C-v2")}
    positions = []
    for root in sorted(archives):
        with (root/"results.csv").open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                if row.get("status", "sealed") == "sealed":
                    positions.append((root, row))
    def compare(item):
        root, row = item
        actual = score(cases[row["task"]], (root / row["answer"]).parent)
        expected = (float(row["raw"]), row["primary"].lower() in {"true", "1"}, float(row["maximum"]))
        observed = (actual["raw"], actual["primary"], actual["max"])
        if observed != expected:
            raise ValueError((row["id"], observed, expected))
        return row["id"]
    with ThreadPoolExecutor(workers) as pool:
        outcomes = list(pool.map(control, controls))
        matches = list(pool.map(compare, positions))
    return {"public_manifests_verified":len(cases), "controls":{info["key"]+"/"+name:outcome
            for (info,name,_),outcome in zip(controls,outcomes)}, "prior_positions_reproduced":len(matches),
            "prior_positions":matches}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("trials_or_desktop", type=Path)
    ap.add_argument("--output", type=Path)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    result = check(args.trials_or_desktop, args.workers)
    if args.output:
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print("Verified",result["public_manifests_verified"],"public packets,",len(result["controls"]),
          "controls and",result["prior_positions_reproduced"],"prior positions.")
