#!/usr/bin/env python3
"""Pass metrics and the gold / silver / bronze standards from the run ledger.

The acceptance standard (revision 28) is docs/science泛化数据需求.md §2:

  gold    correctness = 1; strong-model pass@4.avg <= 0.5 and Qwen pass@4.avg <= 0.5
  silver  correctness = 1; strong-model pass@4 > Qwen pass@4      (batch: p3 > 0.5)
  bronze  correctness = 1; 0 < Qwen success rate < 0.6        (batch: p4 > 0.4)

  correctness  = p_corr_pass_any | p_corr_human
  p_corr_pass_any: a strong model (Opus 5.5, GPT-6.1 sol) succeeded at least once
  p_corr_human:    authoring/authoring_note.md (checked by check_task, not here)
  "strong model" = whichever of Opus 5.5 / GPT-6.1 sol satisfies the clause.

Definitions, for one model on one task with n valid runs of which c succeeded:
  pass@k     = 1 - C(n-c, k) / C(n, k)    (unbiased; needs n >= k, else pending)
  pass@k.avg = c / n                      (per task; n >= k required)
  batch      p3 = mean_task(strong pass@4) - mean_task(Qwen pass@4)
             p4 = mean_task(Qwen pass@8)   - mean_task(Qwen pass@1)

Runs: Qwen qwen1..qwen8, Opus opus1..opus4, GPT-6.1 sol sol1..sol4. The family
is read from the stage prefix; hint, oracle and nop stages are not samples.

The statistical unit is (task content hash, model family, configuration). The
same pack is written in the ledger under two spellings — a draft row carries
`case = <case>-<slug>` and `task = testcopies/...`, a promoted row carries
`case = <slug>` and `task = tasks/...` — but both name the same bytes, so the
group key comes from `task_checksum` (Harbor's Task.checksum) and never from the
case or task columns. The case shown in output is the first spelling that starts
with a case number. Rows that cannot prove they share a group are reported, never
pooled:
  - one row per trial_id; a repeated trial_id is recorded once
  - invalid / undetermined / legacy rows are listed with their reason and excluded
  - a retry (retry_of set) replaces the sample it retries; it never adds one
A metric whose sample count is short is printed as "待补 n/k", never estimated.

Usage:
  pass_rate.py <ledger.csv>                       per-group table
  pass_rate.py <ledger.csv> --case <case> [--json] standards for one case
  pass_rate.py <ledger.csv> --batch [--roster F]  p3 / p4 over the batch
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from math import comb
from pathlib import Path

FAMILIES = {"qwen": "Qwen", "opus": "Opus 5.5", "sol": "GPT-6.1 sol", "astra": "GPT-6 Astra"}
STRONG = ("opus", "sol")
STAGE_RE = re.compile(r"^(qwen|opus|sol|astra)(\d+)$")
CASE_START = re.compile(r"^((?:(?:earth|physical|engineering|math)-)?[0-9]{4})-?")


def load(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def family(row: dict) -> str | None:
    m = STAGE_RE.match((row.get("stage") or "").strip())
    return m.group(1) if m else None


def case_label(row: dict) -> str:
    """The case column as written, but a bare slug is not a case id; callers keep the
    first label that carries a case number and fall back to the slug."""
    return (row.get("case", "") or "").strip()


def group_key(row: dict) -> tuple[str, str, str]:
    """(task content hash, model family, config). Empty fields make the row unusable.

    `task_checksum` is the same for a draft row and its promoted copy, so the two
    spellings of one pack land in one group; a row without it cannot prove it
    shares a pack and is excluded."""
    return (
        (row.get("task_checksum") or "").strip(),
        (row.get("agent_model_name") or "").strip(),
        (row.get("config_hash") or row.get("sha256") or "").strip(),
    )


def is_usable(row: dict) -> tuple[bool, str]:
    if family(row) is None:
        return False, ""
    if not row.get("trial_id"):
        return False, "no trial_id: cannot prove it is a distinct sample"
    key = group_key(row)
    if not key[0]:
        return False, "no task_checksum: cannot prove it ran on the same pack"
    if not key[1]:
        return False, "missing agent_model_name"
    status = (row.get("status") or "").strip()
    if status == "legacy":
        return False, "legacy row: validity was not re-judged"
    if status != "valid":
        return False, f"status={status or 'unset'} {row.get('invalid_reason', '')}".strip()
    return True, ""


def collect(rows: list[dict], slug_cases: dict[str, str] | None = None) -> dict:
    slug_cases = slug_cases or {}
    groups: dict[tuple, dict] = defaultdict(lambda: {"samples": {}, "excluded": [], "family": None,
                                                    "case": "", "version": "", "label": ""})
    seen: set[str] = set()
    for row in rows:
        ok, why = is_usable(row)
        trial = row.get("trial_id", "").strip()
        key = group_key(row)
        if not ok:
            if why:
                groups[key]["excluded"].append((trial or "-", why))
            continue
        if trial in seen:
            groups[key]["excluded"].append((trial, "duplicate trial_id in ledger"))
            continue
        seen.add(trial)
        groups[key]["family"] = family(row)
        lab = case_label(row)
        if not groups[key]["case"] or (CASE_START.match(lab) and not CASE_START.match(groups[key]["case"])):
            groups[key]["case"] = lab
        groups[key]["version"] = (row.get("version") or "").strip() or groups[key]["version"]
        groups[key]["label"] = (row.get("task") or "").strip().split("/")[0] or groups[key]["label"]
        sample = row.get("sample_id", "").strip() or trial
        retry_of = row.get("retry_of", "").strip()
        if retry_of:
            groups[key]["samples"][retry_of] = row
            groups[key]["excluded"].append((trial, f"retry, replaces sample {retry_of}"))
        else:
            groups[key]["samples"][sample] = row
    # One pack, one case: every group on a checksum takes the label that carries a case
    # number (a promoted run is logged under the bare slug).
    best: dict[str, str] = {}
    for (checksum, _m, _c), g in groups.items():
        if CASE_START.match(g["case"]) and checksum:
            best.setdefault(checksum, g["case"])
    for (checksum, _m, _c), g in groups.items():
        if checksum in best and not CASE_START.match(g["case"]):
            g["case"] = best[checksum]
        elif not CASE_START.match(g["case"]) and slug_cases.get(g["case"]):
            g["case"] = slug_cases[g["case"]]
    return groups


def slug_case_map(root: Path | None) -> dict[str, str]:
    """slug -> case id from the evidence and archive folder names (<case>-<slug>).

    Revision 29: evidence/ sits under before-delivery/ or, in the old layout, at the root;
    both are read, new layout first."""
    out: dict[str, str] = {}
    if root is None:
        return out
    for shelf in ("before-delivery/evidence", "evidence", "archive/experiments"):
        base = root / shelf
        if not base.is_dir():
            continue
        for d in base.iterdir():
            m = CASE_START.match(d.name)
            if m and d.is_dir():
                out.setdefault(d.name[m.end():], m.group(1))
    return out


def nc(samples: dict) -> tuple[int, int]:
    n = len(samples)
    return n, sum(1 for r in samples.values() if (r.get("complete_success") or "").strip() == "1")


def pass_at(n: int, c: int, k: int) -> float | None:
    if n < k:
        return None
    return 1.0 - comb(n - c, k) / comb(n, k)


def avg_at(n: int, c: int, k: int) -> float | None:
    return None if n < k else c / n


def fmt(v: float | None, n: int, k: int) -> str:
    return f"{v:.3f}" if v is not None else f"待补 {n}/{k}"


def metrics(n: int, c: int) -> dict:
    return {"n": n, "c": c,
            "pass@1": pass_at(n, c, 1), "pass@4": pass_at(n, c, 4), "pass@8": pass_at(n, c, 8),
            "pass@4.avg": avg_at(n, c, 4)}


def by_case(groups: dict) -> dict:
    """{(case, version): {family: metrics}}. Different models/configs of one family stay
    separate rows in the table; for the standards each family must have one group."""
    out: dict[tuple, dict] = defaultdict(dict)
    for (_checksum, _model, _cfg), g in groups.items():
        fam = g["family"]
        if not fam or not g["samples"]:
            continue
        m = CASE_START.match(g["case"])
        case = m.group(1) if m else g["case"]
        n, c = nc(g["samples"])
        prev = out[(case, g["version"])].get(fam)
        if prev is not None:   # two configs of one family: keep both visible, judge on the larger
            if prev["n"] >= n:
                continue
        out[(case, g["version"])][fam] = metrics(n, c)
    return out


HUMAN_RECORDS = ("authoring_note.md", "human_authoring.md", "human_gt.md", "human_review.md")


def judge(fams: dict, records: dict | None = None) -> dict:
    """`records` maps the authoring file names to present-or-not. With all of HUMAN_RECORDS
    present, p_corr_human holds (user 2026-11-20: model-drafted records, disclosed in
    provenance.json, count); a missing one is named, not left as "pending"."""
    q = fams.get("qwen")
    strong = {f: fams[f] for f in STRONG if f in fams}
    res: dict = {"strong_models": sorted(FAMILIES[f] for f in strong)}
    any_ok = any(m["c"] > 0 for m in strong.values())
    res["p_corr_pass_any"] = True if any_ok else (False if strong else None)
    missing = [n for n in HUMAN_RECORDS if records is not None and not records.get(n)]
    res["p_corr_human"] = None if records is None else not missing
    if any_ok:
        res["correctness"] = "满足（p_corr_pass_any）"
    elif records is None:
        res["correctness"] = "待核对人工记录（authoring/ 下 authoring_note.md 与三份 human_*.md）"
    elif not missing:
        res["correctness"] = "满足（p_corr_human：authoring_note.md 与三份 human_*.md 齐备）"
    else:
        res["correctness"] = "不满足（缺 " + "、".join(missing) + "）"

    def strong_clause(test) -> tuple[str, list[str]]:
        hits, pending = [], False
        for f, m in strong.items():
            r = test(m)
            if r is None:
                pending = True
            elif r:
                hits.append(FAMILIES[f])
        if hits:
            return "满足", hits
        return ("待补" if pending or not strong else "不满足"), []

    # gold
    if q is None or q["pass@4.avg"] is None:
        res["gold"] = ("待补", [])
    elif q["pass@4.avg"] > 0.5:
        res["gold"] = ("不满足", [])
    else:
        res["gold"] = strong_clause(lambda m: None if m["pass@4.avg"] is None else m["pass@4.avg"] <= 0.5)
    # silver
    if q is None or q["pass@4"] is None:
        res["silver"] = ("待补", [])
    else:
        res["silver"] = strong_clause(lambda m: None if m["pass@4"] is None else m["pass@4"] > q["pass@4"])
    # bronze (revision 42): the success rate with the non-zero clause, not the
    # unbiased pass@8 — with n = k = 8 that estimator only asks whether c = 0,
    # and §2.3 of the data requirement excludes an all-zero task.
    if q is None or q["pass@8"] is None:
        res["bronze"] = ("待补", [])
    elif q["c"] == 0:
        res["bronze"] = ("不满足", ["Qwen 八次全 0，属死题"])
    else:
        res["bronze"] = ("满足" if q["c"] / q["n"] < 0.6 else "不满足", [])
    return res


def print_table(groups: dict) -> None:
    print(f"{'case':<14}{'version':<9}{'model':<22}{'n':>3}{'c':>3}  "
          f"{'pass@1':<10}{'pass@4':<10}{'pass@8':<10}{'pass@4.avg':<10}")
    for key in sorted(groups, key=lambda k: (groups[k]["case"], groups[k]["version"], groups[k]["family"] or "")):
        g = groups[key]
        m0 = CASE_START.match(g["case"])
        case = m0.group(1) if m0 else g["case"]
        version, model = g["version"], key[1]
        if g["samples"]:
            n, c = nc(g["samples"])
            m = metrics(n, c)
            print(f"{case:<14}{version:<9}{model[:21]:<22}{n:>3}{c:>3}  "
                  f"{fmt(m['pass@1'], n, 1):<10}{fmt(m['pass@4'], n, 4):<10}"
                  f"{fmt(m['pass@8'], n, 8):<10}{fmt(m['pass@4.avg'], n, 4):<10}")
        for trial, why in g["excluded"]:
            print(f"    excluded {trial[:32]:<32} {why}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger")
    ap.add_argument("--case", default=None)
    ap.add_argument("--batch", action="store_true")
    ap.add_argument("--roster", default=None, help="file with one case id per line (batch scope)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    ledger = Path(args.ledger).resolve()
    root = ledger.parent.parent if ledger.parent.name == "experiments" else None
    groups = collect(load(args.ledger), slug_case_map(root))
    cases = by_case(groups)

    if args.case:
        sel = {k: v for k, v in cases.items() if k[0] == args.case}
        out = {f"{c}@{v}": {"metrics": fams, "standards": judge(fams)} for (c, v), fams in sorted(sel.items())}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        print_table({k: g for k, g in groups.items()
                     if (CASE_START.match(g["case"]).group(1) if CASE_START.match(g["case"]) else g["case"]) == args.case})
        for label, body in out.items():
            st = body["standards"]
            print(f"\n{label}  强模型：{', '.join(st['strong_models']) or '—'}")
            print(f"  正确性：{st['correctness']}")
            for name, zh in (("gold", "金"), ("silver", "银"), ("bronze", "铜")):
                verdict, who = st[name]
                print(f"  {zh}：{verdict}{'（' + '、'.join(who) + '）' if who else ''}")
        if not out:
            print(f"no usable model runs for case {args.case}")
        return 0

    if args.batch:
        scope = None
        if args.roster:
            with open(args.roster, encoding="utf-8") as fh:
                scope = {line.strip() for line in fh if line.strip()}
        rows = {k: v for k, v in cases.items() if scope is None or k[0] in scope}
        missing = sorted(scope - {k[0] for k in rows}) if scope else []
        def mean(xs):
            xs = [x for x in xs if x is not None]
            return sum(xs) / len(xs) if xs else None
        q4 = [f.get("qwen", {}).get("pass@4") for f in rows.values()]
        q8 = [f.get("qwen", {}).get("pass@8") for f in rows.values()]
        q1 = [f.get("qwen", {}).get("pass@1") for f in rows.values()]
        out = {"tasks": len(rows), "missing_from_ledger": missing}
        for s in STRONG:
            s4 = [f.get(s, {}).get("pass@4") for f in rows.values()]
            pairs = [(a, b) for a, b in zip(s4, q4) if a is not None and b is not None]
            out[f"p3[{FAMILIES[s]}]"] = (mean([a for a, _ in pairs]) - mean([b for _, b in pairs])
                                         if pairs else None)
            out[f"p3[{FAMILIES[s]}].tasks"] = len(pairs)
        pairs = [(a, b) for a, b in zip(q8, q1) if a is not None and b is not None]
        out["p4"] = mean([a for a, _ in pairs]) - mean([b for _, b in pairs]) if pairs else None
        out["p4.tasks"] = len(pairs)
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        for k, v in out.items():
            if isinstance(v, float):
                print(f"{k} = {v:.3f}")
            else:
                print(f"{k} = {v if v is not None else '待补'}")
        print("silver batch (p3 > 0.5), bronze batch (p4 > 0.4); a short sample count is 待补, not 0")
        return 0

    print_table(groups)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
