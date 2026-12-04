#!/usr/bin/env python3
"""Replay trusted authored fixtures through test.sh; NOT a container or an adversarial agent trial.

Use Harbor /oracle and NOP for environment validation, /run for model trials,
and /cheat for adversarial trials. This local replay checks verifier behavior only.

The record is filed in the pack (authoring/evidence/calibration/), which is
published, so it names no host path: each case keeps its live details.json and
ctrf.json inline under `reports`, and the manifest is named by file name and
sha256. Official no_extraneous_files failed a record that pointed at the
author's scratch folders (0923).
"""
from __future__ import annotations
import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_contract import validate, pack_hashes, component_contract
import pack_paths
import programmatic_verification
from pipeline_gate import design_hash, CONTRACT

def locate_failed(details):
    return sorted(k for k,v in details.get("items", {}).items()
                  if v.get("status") in ("fail", "failed", "own", "blocked", "error"))

def measured_of(details):
    return {k: {f:v.get(f) for f in ("measured", "threshold")}
            for k,v in details.get("items", {}).items()}

def missing_measured(details, failed):
    return [k for k in failed if details.get("items", {}).get(k, {}).get("measured") in (None, "")]

def score(pack, submission, work, timeout, programmatic=False, components=None):
    verifier = work / "verifier"
    verifier.mkdir(parents=True, exist_ok=True)
    for name in ("reward.json", "reward.txt", "details.json", "ctrf.json"):
        (verifier / name).unlink(missing_ok=True)
    env = dict(os.environ, SCI_OUTPUT_DIR=str(submission), SCI_TESTS_DIR=str(pack / "tests"),
               SCI_GOLD_DIR=str(pack / "tests" / "private" / "gold"), SCI_VERIFIER_DIR=str(verifier),
               TZ="UTC", OMP_NUM_THREADS="4", OPENBLAS_NUM_THREADS="4", MKL_NUM_THREADS="4",
               NUMEXPR_NUM_THREADS="4", PYTHONDONTWRITEBYTECODE="1")
    start = time.monotonic()
    out = {"scorer_fault": False}
    with (work / "stdout.log").open("w") as stdout, (work / "stderr.log").open("w") as stderr:
        proc = subprocess.Popen(["bash", str(pack / "tests" / "test.sh")], cwd=pack,
                                env=env, stdout=stdout, stderr=stderr, start_new_session=True)
        try:
            out["exit"] = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Only the process group created by this invocation.
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            out.update(exit=None, scorer_fault=True, error="verifier timeout")
    out["seconds"] = round(time.monotonic()-start, 3)
    if out["exit"] != 0:
        out.update(scorer_fault=True, error=out.get("error", "verifier nonzero exit"))
        return out
    try:
        path = verifier / "details.json"
        details = json.loads(path.read_text()) if path.is_file() or not programmatic else None
        reward = float((verifier/"reward.txt").read_text().strip())
        ctrf = json.loads((verifier/"ctrf.json").read_text())
        if programmatic:
            failed = programmatic_verification.report_failures(reward, ctrf, details, components)
            errors = []
        else:
            rubric = json.loads(pack_paths.rubric_path(pack).read_text())
            ids = [rubric["core_judgement"]["id"]] + [g["id"] for g in rubric["gates"]] + [s["id"] for s in rubric.get("side_tasks", [])]
            contract_path = pack_paths.authoring_file(pack, CONTRACT)
            contract = json.loads(contract_path.read_text()) if contract_path.is_file() else {}
            errors = validate(reward, details, ctrf, ids, component_contract(contract))
            failed = locate_failed(details)
        if (verifier/"reward.json").exists():
            rj = json.loads((verifier/"reward.json").read_text())
            if rj.get("reward") != reward or any(type(v) not in (int,float) for v in rj.values()):
                errors.append("reward.json differs from reward.txt or contains non-numbers")
        out.update(reward=reward, complete_success=(details or {}).get("complete_success"),
                   failed=failed, measured=measured_of(details or {}),
                   report_errors=errors, has_ctrf=True,
                   reports={"details": details, "ctrf": ctrf})
    except (OSError, ValueError, TypeError, KeyError) as exc:
        out.update(scorer_fault=True, error=f"unreadable verifier outputs: {exc}")
    return out

def install(pack, outpath):
    """Copy the finished record byte for byte to rubric.negative_matrix.file inside the pack.

    The record sits under authoring/evidence/, which is outside pack_hashes and design_hash,
    so installing it does not change the design the record was made against (D-380: a
    hand copy into the pack was refused by a permission check and cost a round trip).
    """
    rubric = json.loads(pack_paths.rubric_path(pack).read_text(encoding="utf-8"))
    rel = (rubric.get("negative_matrix") or {}).get("file")
    if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts or not rel.startswith("authoring/evidence/"):
        raise SystemExit(f"--install: rubric negative_matrix.file must be a path under authoring/evidence/, got {rel!r}")
    # Revision 28: once the rubric lives outside the pack, its records do too.
    outside = pack_paths.internal_dir(pack)
    rubric_outside = outside is not None and not (pack / "authoring" / "rubric.json").is_file() \
        and (outside / "authoring" / "rubric.json").is_file()
    dest = (outside / rel) if rubric_outside else (pack / rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = outpath.read_bytes()
    dest.write_bytes(data)
    assert hashlib.sha256(dest.read_bytes()).hexdigest() == hashlib.sha256(data).hexdigest()
    return f"{rel} sha256={hashlib.sha256(data).hexdigest()}"

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--work", required=True, help="Fresh user-owned directory; never uses shared /tmp")
    ap.add_argument("--only", default="")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--install", action="store_true",
                    help="after a full run with every case as expected, also write the record into the pack "
                         "at rubric.negative_matrix.file (D-380); --out still gets the same bytes")
    a = ap.parse_args()
    if a.install and a.only:
        ap.error("--install needs the full matrix; drop --only")
    pack, manifest_path, work = Path(a.task).resolve(), Path(a.manifest).resolve(), Path(a.work).resolve()
    manifest = json.loads(manifest_path.read_text())
    cases = manifest.get("cases", [])
    programmatic = pack_paths.verification_path(pack) is not None or not pack_paths.has_grading_contract(pack)
    components = manifest.get("ctrf_components") if programmatic else None
    task_checksum = None
    if programmatic:
        author = manifest.get("author_run_id")
        if a.install or Path(a.out).resolve().is_relative_to(pack):
            ap.error("programmatic replay records must stay outside the task pack")
        if not isinstance(author, str) or not author.strip():
            ap.error("programmatic replay manifest must specify author_run_id")
        task_checksum = programmatic_verification.task_checksum(pack)
    ids = [c.get("id") for c in cases]
    if not ids or any(not isinstance(i,str) or not i or "/" in i or i in (".","..") for i in ids) or len(set(ids)) != len(ids):
        ap.error("nonempty unique safe case IDs required")
    only = set(a.only.split(",")) if a.only else set(ids)
    if not only <= set(ids):
        ap.error("--only contains an unknown case")
    if work.exists() and any(work.iterdir()):
        ap.error("--work must be empty (prevents stale NOP/reward contamination)")
    work.mkdir(parents=True, exist_ok=True)
    outpath = Path(a.out).resolve()
    outpath.parent.mkdir(parents=True, exist_ok=True)
    record = {"schema_version": 1, "made_by": "tb-sci-bench/code/replay_pack.py",
              "mode": "trusted_local_replay", "created_utc": datetime.now(timezone.utc).isoformat().replace("+00:00","Z"),
              "task": pack.name, "manifest": manifest_path.name,
              "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
              "pack_hashes": pack_hashes(pack),
              "design_sha256": design_hash(pack) if pack_paths.authoring_file(pack, CONTRACT).is_file() else None,
              "all_as_expected": False, "cases": []}
    if programmatic:
        record.update(task_checksum=task_checksum, author_run_id=author, ctrf_components=components)
    for case in cases:
        cid = case["id"]
        if cid not in only:
            continue
        if case.get("submission") is None:
            sub = work/"empty"/cid
            sub.mkdir(parents=True)
        else:
            sub = (manifest_path.parent/Path(case["submission"])).resolve()
        want = case.get("expect_failed")
        expect = case.get("expect", "pass" if want == [] or want is None else "fail")
        if expect not in ("pass","fail"):
            ap.error(f"{cid}: expect must be pass/fail")
        run = score(pack,sub,work/"runs"/cid,a.timeout,programmatic,components) if sub.is_dir() else \
            {"scorer_fault": True,"error":f"submission missing: {case.get('submission')}"}
        problems = list(run.get("report_errors", []))
        if run.get("scorer_fault"):
            problems.append(run.get("error","scorer fault"))
        else:
            failed = run.get("failed",[])
            if run["reward"] != int(expect == "pass"):
                problems.append(f"expected {expect}, reward={run['reward']}")
            if want is not None and sorted(want) != failed:
                problems.append(f"expected failed={sorted(want)}, got={failed}")
            # Only an `isolated` case has to light exactly one item. A propagated
            # or multi case is allowed to light several: that is what an upstream
            # error does once downstream items recompute against the submission.
            if case.get("class") == "isolated" and len(failed) != 1:
                problems.append(f"isolated case lit {len(failed)} items")
        row = {"id":cid,"what":case.get("what",""),"expect":expect,"expect_failed":want,
               "single_change":bool(case.get("single_change")),"as_expected":not problems,"why":problems,
               **{k:case[k] for k in ("class","root","components","kind","mutates","policy_ids") if k in case}, **run}
        record["cases"].append(row)
        outpath.write_text(json.dumps(record,indent=2,allow_nan=False)+"\n")
        print(f"{cid}: reward={run.get('reward')} failed={run.get('failed')} {'OK' if not problems else problems}",flush=True)
    record["pack_unchanged"] = pack_hashes(pack) == record["pack_hashes"]
    record["design_unchanged"] = record["design_sha256"] == (design_hash(pack) if pack_paths.authoring_file(pack, CONTRACT).is_file() else None)
    if programmatic:
        record["pack_unchanged"] = record["pack_unchanged"] and task_checksum == programmatic_verification.task_checksum(pack)
    record["all_as_expected"] = (bool(record["cases"]) and (not programmatic or only == set(ids))
                                 and record["pack_unchanged"] and record["design_unchanged"]
                                 and all(c["as_expected"] for c in record["cases"]))
    record["completed_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00","Z")
    outpath.write_text(json.dumps(record,indent=2,allow_nan=False)+"\n")
    print(json.dumps({"all_as_expected":record["all_as_expected"],"n":len(record["cases"])}))
    if a.install:
        if not record["all_as_expected"]:
            print("not installed: some cases were not as expected", file=sys.stderr)
            return 1
        print("installed:", install(pack, outpath))
    return 0 if record["all_as_expected"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
