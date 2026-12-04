#!/usr/bin/env python3
"""Compare the failures of several model runs on one pack (acceptance step 3).

Two runs that fail the same scored item with the same measured values are not
two pieces of evidence that the task is hard: independent solvers who keep
making the identical "mistake" usually point at a specification gap (official
`specification_completeness`). Before a 0 counts toward acceptance, this
script reports, for the failing runs given:

- which items each run failed, and which were only blocked by an upstream item;
- items failed by every run;
- whether the measured values on those shared items are identical across runs
  (compared after rounding to 6 significant digits, lists and dicts included).

Verdict:
- IDENTICAL: at least two runs fail the same item with identical measured
  values. Treat as an incomplete specification first; it does not count as
  difficulty until the hint trial (acceptance.md §3) clears it.
- SHARED_ITEM: runs fail the same item with different values. Normal for a
  hard core judgement; still look at what each run did.
- DISJOINT: the runs fail different items.
- BLOCKED_ONLY: a run's only "failures" are items marked blocked by another.

usage: failure_identity.py <trial_dir> <trial_dir> [...] [--json]
       a trial_dir is the Harbor trial folder holding verifier/details.json
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

FAIL_WORDS = {"fail", "failed", "false", "error"}
BLOCK_WORDS = {"blocked", "not_evaluated", "skipped"}


def _norm(v):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        if not math.isfinite(v):
            return str(v)
        return float(f"{v:.6g}")
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return str(v)


def read_items(trial: Path) -> tuple[dict, dict]:
    """Return ({item: measured} for failed items, {item: reason} for blocked)."""
    details = json.loads((Path(trial) / "verifier" / "details.json").read_text(encoding="utf-8"))
    failed, blocked = {}, {}
    for section in ("items", "gates", "checks", "side_tasks", "core"):
        items = details.get(section)
        if not isinstance(items, dict):
            continue
        for name, item in items.items():
            if not isinstance(item, dict):
                continue
            status = str(item.get("status", "")).lower()
            detail = str(item.get("detail", "")).lower()
            if status in BLOCK_WORDS or status.startswith("blocked") or "not evaluated" in detail:
                blocked[name] = item.get("status") or item.get("detail")
            elif status in FAIL_WORDS or item.get("passed") is False:
                failed[name] = _norm(item.get("measured"))
    for name in details.get("failed_gates", []) or []:
        if name not in blocked:
            failed.setdefault(str(name), None)
    return failed, blocked


def compare(trials: list[Path]) -> dict:
    runs = {}
    for t in trials:
        failed, blocked = read_items(t)
        runs[str(t)] = {"failed": sorted(failed), "blocked": sorted(blocked), "_measured": failed}
    failing = [r for r in runs.values() if r["failed"]]
    shared = sorted(set.intersection(*(set(r["failed"]) for r in failing))) if len(failing) >= 2 else []
    identical = []
    for item in shared:
        values = [json.dumps(r["_measured"].get(item), sort_keys=True) for r in failing]
        if len(set(values)) == 1 and values[0] != "null":
            identical.append(item)
    if any(not r["failed"] and r["blocked"] for r in runs.values()):
        verdict = "BLOCKED_ONLY"
    elif identical:
        verdict = "IDENTICAL"
    elif shared:
        verdict = "SHARED_ITEM"
    else:
        verdict = "DISJOINT"
    for r in runs.values():
        r.pop("_measured")
    return {"verdict": verdict, "shared_failed_items": shared,
            "identical_items": identical, "runs": runs}


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    paths = [Path(a) for a in argv if not a.startswith("--")]
    if len(paths) < 2:
        print(__doc__)
        return 2
    out = compare(paths)
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"verdict: {out['verdict']}")
        print(f"shared failed items: {', '.join(out['shared_failed_items']) or '-'}")
        print(f"identical measured values on: {', '.join(out['identical_items']) or '-'}")
        for name, r in out["runs"].items():
            print(f"  {name}: failed={','.join(r['failed']) or '-'} blocked={','.join(r['blocked']) or '-'}")
    return 1 if out["verdict"] in ("IDENTICAL", "BLOCKED_ONLY") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
