"""Organizer-only no-model preflight. Never writes to the bundle or previous runs."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json

import native


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(obj, path):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf8")


def preflight(pack):
    pack = pack.resolve()
    items = native.load_pack(pack)
    lock = native.read(pack / "SHA256.json")
    for name, expected in lock.items():
        path = (pack / name).resolve()
        if not path.is_relative_to(pack) or file_sha(path) != expected:
            raise ValueError("Bundle hash mismatch: " + name)
    manifest = {}
    shared = defaultdict(list)
    organizer = {}
    old_validation = native.read(pack / "validation.json")["tasks"]
    for label, item in items.items():
        case = native.case_dir(pack, item)
        actual_public = {f.relative_to(case / "public").as_posix(): file_sha(f)
                         for f in sorted((case / "public").rglob("*")) if f.is_file()}
        if actual_public != item["public_hashes"] or item["public_entry"] not in actual_public:
            raise ValueError("Public material/entrypoint mismatch: " + label)
        if native._maxima()[label] != item["maximum"]:
            raise ValueError("Native maximum mismatch: " + label)
        if item["role"] in ("A", "B"):
            for name, h in actual_public.items():
                shared[h].append((label, name))
        note = (case.parent / "组织者说明.md").relative_to(pack).as_posix()
        organizer[note] = lock[note]
        manifest[label] = {
            "entry": item["public_entry"], "path": item["path"], "public": actual_public,
            "private": {str(f.relative_to(case).as_posix()): file_sha(f) for f in sorted((case / "private").rglob("*"))
                        if f.is_file() and "__pycache__" not in f.parts}, "maximum": item["maximum"]}
    if len(items) != 40 or len(organizer) != 12 or sum(i["role"].startswith("C") for i in items.values()) != 16:
        raise ValueError("Unexpected selection")
    def roundtrip(pair):
        label, item = pair
        case = native.case_dir(pack, item)
        checks = {}
        for name, raw in (("reference", (case / "private/reference-answer.json").read_text(encoding="utf-8-sig")),
                          ("blank", ""), ("targeted", (case / "private" / item["negative"]).read_text(encoding="utf-8-sig"))):
            score = native._score(case, label, raw)
            if score["total"] != old_validation[label][name]:
                raise ValueError((label, name, score["total"], old_validation[label][name]))
            checks[name] = score
        if not checks["reference"]["round2_diagnostics"]["primary"] or checks["blank"]["round2_diagnostics"]["primary"]:
            raise ValueError((label, "Unexpected primary baseline"))
        return label, checks
    with ThreadPoolExecutor(max_workers=4) as pool:
        probes = dict(pool.map(roundtrip, items.items()))

    item = items["02-C"]
    case = native.case_dir(pack, item)
    gold = native.reference(case, "02-C")
    memo = "Offline transport control only.\nTwo lines retained verbatim."
    as_text = json.dumps(gold) + "\n" + memo
    wrapped = json.dumps({"files": {"answer.json": gold, "memo.md": memo}})
    checks = {}
    for form, raw in [("flat_plus_memo", as_text), ("two_files", wrapped), ("ambiguous_second_answer", as_text + "\n{}"),
                      ("foreign_file", json.dumps({"files": {"../bad": "x", "answer.json": gold}}))]:
        result = native._score(case, "02-C", raw)
        files = native.artifacts("02-C", raw)
        if form in ("flat_plus_memo", "two_files"):
            assert result["total"] == item["maximum"] and files["memo.md"] == memo and json.loads(files["answer.json"]) == gold
        else:
            assert result["total"] == 0
        checks[form] = {"score": result, "decoded_filenames": sorted(files)}
    item = items["03-C"]
    case = native.case_dir(pack, item)
    sql = native.reference(case, "03-C")
    raw = json.dumps(sql)
    files = native.artifacts("03-C", raw)
    assert files["evidence.sql"] == sql["evidence_sql"] and files["verdict.sql"] == sql["verdict_sql"]
    scored = probes["03-C"]["reference"]
    assert scored["pass"] and scored["B_self"] == 1 and scored["submitted_evidence_count"] > 0
    checks["two_sql_programs"] = {"total": scored["total"], "delivered": scored["round2_diagnostics"]["files"],
                                  "own_evidence_rows": scored["submitted_evidence_count"], "end_to_end": scored["pass"]}
    for label in ("08-C1", "08-C2"):
        case = native.case_dir(pack, items[label])
        obj = native.reference(case, label)
        for key in ("ref_X", "ref_Y"):
            if obj[key] is not None:
                obj[key] = [obj[key]]
        good = native._score(case, label, json.dumps(obj))
        assert good["total"] == items[label]["maximum"] and all(good["round2_diagnostics"]["correct_by_field"].values())
        checks[label + "_singleton_equivalence"] = good["total"]
    case = native.case_dir(pack, items["16-C"])
    obj = native.reference(case, "16-C")
    for row in obj.values():
        row["evidence"].append(row["decision"])
    good = native._score(case, "16-C", json.dumps(obj))
    assert good["total"] == items["16-C"]["maximum"]
    checks["16-C_consistent_repeated_label"] = good["total"]
    return {"package_edition": native.read(pack / "index.json")["edition"],
            "bundle_files_verified": len(lock), "bundle_manifest_sha256": file_sha(pack / "SHA256.json"),
            "bundle_index_sha256": file_sha(pack / "index.json"), "position_count": len(items),
            "heldout_count": 16, "organizer_notes": organizer,
            "native_contracts_sha256": file_sha(Path(native.__file__).with_name("native_contracts.json")),
            "native_adapter_sha256": file_sha(Path(native.__file__)),
            "case_materials": manifest,
            "reused_training_file_hashes": {h: v for h, v in shared.items() if len({x[0].split("-")[0] for x in v}) > 1},
            "checks": probes, "transport_controls": checks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pack", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    report = preflight(args.pack)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    dump(report, args.report)
    print(f"{report['position_count']} cases, 3 controls each; {report['heldout_count']} heldouts; "
          f"{report['bundle_files_verified']} original hashes; transport, SQL and compatibility controls passed.")
