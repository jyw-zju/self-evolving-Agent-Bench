#!/usr/bin/env python3
"""Check a bank entry before its task is built.

The framework's difficulty mechanisms (M1..M10) used to live only in a table,
so whether a task actually used them depended on whoever wrote it. This program
turns that table into a per-entry checklist: every task that enters the bank
must declare which mechanisms it uses, and the declaration must agree with the
pack on disk.

Usage:
  python3 -I bank_check.py <bank-entry.json> [--pack <task-dir>]

Exit status 0 means the entry may be built. Non-zero lists what is missing.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_paths  # noqa: E402  (sibling module)

REQUIRED_FIELDS = (
    "case", "core_judgement", "units", "batchable_pairs", "artifacts",
    "gate_bearing_surfaces", "side_tasks", "mechanisms",
)
# Turns follow the number of sub-problems that each need their own check, not
# the cost of any one computation: over 47 reference trajectories, compute steps
# correlate +0.89 with turns and the median duration of a compute step -0.19.
# The earlier gate, R_design x kappa >= target, only rescaled the design count
# (six observed points all between 0.35 and 0.61) and could not tell a long task
# from a short one, so it is gone. Two structural conditions replace it:
#   1. at least MIN_SUBPROBLEM_UNITS independent units, each verified on its own
#      data by at least MIN_CRITERIA_PER_UNIT criteria that share no intermediate;
#   2. at least one artifact that the verifier recomputes from an upstream file.
STRUCTURE_FIELDS = ("subproblems", "artifact_chain")
MIN_SUBPROBLEM_UNITS = 5  # revision 20 (user 2026-11-15): was 10
MIN_CRITERIA_PER_UNIT = 3
UNIT_KEYS = ("id", "criteria", "derived")
INJECTION_KEYS = ("stage", "kind", "script", "seed", "units")
INJECTION_KINDS = ("defect", "decoy")
# Entries that exist to measure one variable are not benchmark items; their turn
# count is the measurement, so the structural conditions do not apply to them.
EXEMPT_KINDS = ("calibration", "calibration-transfer", "control")
# A method task (kind "method") is judged on one runnable artifact scored on
# private held-out data, like the official koopman-mfg-id; splitting it into an
# upstream/downstream pair would add work unrelated to the core judgement
# (pipeline §5.1.1). Its chain still lists the artifact, but needs no link
# (user 2026-11-19, math-0092).
CHAIN_LINK_EXEMPT_KINDS = ("method",)
# The paper's extra conclusions travel with the task as scored side tasks: each
# is a conclusion that can be recomputed, each is judged on its own, and each one
# that is wrong makes the run 0. They are what lets one task cover a whole paper.
SIDE_KEYS = ("id", "conclusion", "field", "rule", "kind")
# A side task either needs its own algorithm or is the same algorithm under a
# different field name. Only the first kind costs turns; measuring 29/39/49
# same-algorithm side tasks gave 18/16/18 turns, so the second kind does not.
SIDE_KINDS = ("换算法", "换字段")
# A 换算法 side task needs its own algorithm, so it must also stand as its own
# non-batchable unit; otherwise the work it creates would not be counted. A
# 换字段 side task rides on an existing unit and is checked for that instead.

# M1 and M2 are the two mechanisms with a track record; a task that uses
# neither has no basis for being hard.
MANDATORY = ("M1", "M2")

MECHANISMS = {
    "M1": "现成结果答非所问：环境里放一份本身算得对、但回答不了本题的结果",
    "M2": "逐组单独考核的必过项：整体过线不能救任何一条分组",
    "M3": "可执行交付物：verifier 复跑模型交的程序",
    "M4": "方法学草稿操作：草稿提出站不住的操作让模型反驳",
    "M5": "校准参考：能自行对齐算法的参照值，不含答案",
    "M6": "增加可复算维度：对难度无效，对轮次有效",
    "M7": "撤掉题面提示：两个目标都无效",
    "M8": "加长草稿：对难度无效，对轮次有效但让题面变长",
    "M9": "堆自建模拟：轮次不能算工作量",
    "M10": "交程序 + 隐藏划分：对难度无效，对轮次有效",
}
# Two goals, judged separately. A mechanism may be effective on one and not the
# other; that is not a contradiction. "有效" on either axis needs evidence.
GOALS = ("difficulty", "turns")
VERDICTS = ("有效", "无效", "中性", "未测")
# Measured both ways and failed both: declaring it effective is a factual error.
NEVER_EFFECTIVE = ("M7",)


def non_batchable_units(entry: dict) -> int:
    return sum(1 for u in entry.get("units", []) if not u.get("batchable", False))


def check_subproblems(sp) -> list[str]:
    """Condition 1: enough units, each checked on its own data."""
    if not isinstance(sp, dict):
        return ["subproblems must be an object with `units`, `independence` "
                "and optional `injections`"]
    fails: list[str] = []
    units = sp.get("units") or []
    if not isinstance(units, list):
        return ["subproblems.units must be a list"]
    if len(units) < MIN_SUBPROBLEM_UNITS:
        fails.append(f"subproblems.units has {len(units)}; at least "
                     f"{MIN_SUBPROBLEM_UNITS} units must each be verified on their own data")
    ids = []
    for i, u in enumerate(units):
        if not isinstance(u, dict):
            fails.append(f"subproblems.units[{i}] must be an object")
            continue
        missing = [k for k in UNIT_KEYS if not u.get(k)]
        if missing:
            fails.append(f"subproblems.units[{i}] missing {', '.join(missing)}")
        crit = u.get("criteria") or []
        if isinstance(crit, list) and 0 < len(crit) < MIN_CRITERIA_PER_UNIT:
            fails.append(f"subproblems.units[{i}] ({u.get('id')}) has {len(crit)} criteria; "
                         f"each unit needs at least {MIN_CRITERIA_PER_UNIT}")
        if isinstance(crit, list) and len(set(map(str, crit))) != len(crit):
            fails.append(f"subproblems.units[{i}] ({u.get('id')}) repeats a criterion")
        ids.append(u.get("id"))
    if len(set(ids)) != len(ids):
        fails.append("subproblems.units repeat an id")
    if not sp.get("independence"):
        fails.append("subproblems.independence missing: say why no two criteria share one "
                     "intermediate, or one piece of code would settle every unit at once")
    known = set(ids)
    for j, inj in enumerate(sp.get("injections") or []):
        missing = [k for k in INJECTION_KEYS if inj.get(k) in (None, "", [])]
        if missing:
            fails.append(f"subproblems.injections[{j}] missing {', '.join(missing)}")
        if inj.get("kind") and inj["kind"] not in INJECTION_KINDS:
            fails.append(f"subproblems.injections[{j}].kind is {inj['kind']!r}; "
                         f"expected one of {', '.join(INJECTION_KINDS)}")
        stray = [x for x in inj.get("units") or [] if x not in known]
        if stray:
            fails.append(f"subproblems.injections[{j}] names units not in subproblems.units: "
                         f"{', '.join(map(str, stray))}")
    return fails


def check_chain(chain, require_link: bool = True) -> list[str]:
    """Condition 2: at least one artifact recomputed from an upstream file.

    With require_link False (method tasks) the chain must still be a well-formed,
    non-empty list, but a single unlinked artifact is enough."""
    if not isinstance(chain, list) or not chain:
        return ["artifact_chain must be a non-empty list of {file, depends_on, recompute}"]
    fails: list[str] = []
    files = [a.get("file") for a in chain if isinstance(a, dict)]
    if len(set(files)) != len(files) or None in files:
        fails.append("artifact_chain items need a unique `file`")
    linked = 0
    for a in chain:
        if not isinstance(a, dict):
            continue
        deps = a.get("depends_on") or []
        for dep in deps:
            if dep not in files:
                fails.append(f"artifact_chain: {a.get('file')} depends on {dep!r}, "
                             "which is not in the chain")
            if dep == a.get("file"):
                fails.append(f"artifact_chain: {dep} depends on itself")
        if deps:
            linked += 1
            if not a.get("recompute"):
                fails.append(f"artifact_chain: {a.get('file')} depends on "
                             f"{', '.join(map(str, deps))} but does not say how the verifier "
                             "recomputes it from that file (`recompute`)")
    if linked == 0 and require_link:
        fails.append("artifact_chain has no link: at least one artifact must be recomputed "
                     "from an upstream file the program wrote")
    return fails


def check_entry(entry: dict, pack: Path | None) -> tuple[bool, list[str]]:
    fails: list[str] = []
    for field in REQUIRED_FIELDS:
        if field not in entry:
            fails.append(f"missing field: {field}")
    if fails:
        return False, fails

    used = entry.get("mechanisms") or {}
    if not isinstance(used, dict):
        fails.append("mechanisms must be an object keyed by M1..M10")
        used = {}
    for mid in used:
        if mid not in MECHANISMS:
            fails.append(f"unknown mechanism {mid}")
    for mid in MANDATORY:
        if mid not in used:
            fails.append(f"{mid} not declared ({MECHANISMS[mid]}); it has a track record and cannot be skipped")
    for mid, spec in used.items():
        if not isinstance(spec, dict):
            fails.append(f"{mid} must be an object with `used`, `effect` and `evidence`, got {spec!r}")
            continue
        if mid not in MECHANISMS or not spec.get("used"):
            continue
        verdicts = spec.get("effect") or {}
        if not isinstance(verdicts, dict):
            fails.append(f"{mid} must state its effect per goal, e.g. "
                         '{"difficulty": "无效", "turns": "有效"}')
            continue
        for goal in GOALS:
            v = verdicts.get(goal)
            if v not in VERDICTS:
                fails.append(f"{mid} is missing a verdict for {goal} "
                             f"(one of {', '.join(VERDICTS)})")
        claimed = [g for g in GOALS if verdicts.get(g) == "有效"]
        if claimed and not spec.get("evidence"):
            fails.append(f"{mid} claims 有效 on {', '.join(claimed)} without evidence")
        if mid in NEVER_EFFECTIVE and claimed:
            fails.append(f"{mid} was measured on both goals and moved neither; "
                         "it cannot be declared 有效")

    sides = entry.get("side_tasks") or []
    for i, item in enumerate(sides):
        missing = [k for k in SIDE_KEYS if not item.get(k)]
        if missing:
            fails.append(f"side_tasks[{i}] missing {', '.join(missing)}")
        if item.get("pooled_with_core"):
            fails.append(f"side_tasks[{i}] shares an upstream error with the core judgement; "
                         "it would count the same failure twice")
        kind = item.get("kind")
        if kind and kind not in SIDE_KINDS:
            fails.append(f"side_tasks[{i}].kind is {kind!r}; expected one of {', '.join(SIDE_KINDS)}")
        if kind == "换算法":
            uid = item.get("unit")
            by_id = {u.get("id"): u for u in entry.get("units") or []}
            if not uid:
                fails.append(f"side_tasks[{i}] is 换算法 but names no unit; "
                             "give it `unit` = the step that computes it, so turns are counted")
            elif uid not in by_id:
                fails.append(f"side_tasks[{i}].unit {uid!r} is not in units")
            elif by_id[uid].get("batchable", False):
                fails.append(f"side_tasks[{i}].unit {uid} is marked batchable; "
                             "a 换算法 side task cannot ride on another step")

    n = non_batchable_units(entry)
    if n < 4:
        fails.append(f"only {n} non-batchable units; the floor is 4")

    if entry.get("kind") not in EXEMPT_KINDS:
        for field in STRUCTURE_FIELDS:
            if field not in entry:
                fails.append(f"missing field: {field}")
        if "subproblems" in entry:
            fails.extend(check_subproblems(entry["subproblems"]))
        if "artifact_chain" in entry:
            fails.extend(check_chain(entry["artifact_chain"],
                                     require_link=entry.get("kind") not in CHAIN_LINK_EXEMPT_KINDS))

    if pack is not None:
        fails.extend(check_pack(entry, {k: v for k, v in used.items() if isinstance(v, dict)}, pack))
    return (not fails), fails


def check_pack(entry: dict, used: dict, pack: Path) -> list[str]:
    """Confirm the declarations match what the pack actually ships."""
    fails: list[str] = []
    if not (pack / "task.toml").is_file():
        return [f"{pack} is not a task pack"]

    instruction = (pack / "instruction.md").read_text(errors="ignore") if (pack / "instruction.md").is_file() else ""
    root = pack / "environment" / "input"
    inputs = [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()] if root.is_dir() else []

    if used.get("M1", {}).get("used"):
        # The entry may name the ready-made result. Checking that path beats
        # guessing from the name: a result delivered at the path it really
        # belongs in, under the name the study gave it, matches no keyword and
        # the keyword test then reports a file that is sitting right there.
        declared = str((used.get("M1") or {}).get("file") or "").split("（")[0].strip()
        if declared:
            rel = declared[len("environment/input/"):] if declared.startswith("environment/input/") else declared
            if not (pack / declared).is_file() and rel not in inputs:
                fails.append(f"M1 declares {declared} but the pack has no such file")
        else:
            ready = [i for i in inputs if re.search(
                r"prior|benchmark|summary|ranking|partition|calibration", i, re.I)]
            if not ready:
                fails.append("M1 declared but the pack ships no ready-made result file "
                             "(and the entry names none in mechanisms.M1.file)")

    if used.get("M3", {}).get("used"):
        if not re.search(r"analysis\.py|submission\.py|\.py", instruction):
            fails.append("M3 declared but the instruction does not ask for a program")

    if used.get("M4", {}).get("used"):
        if not re.search(r"draft|reviewer note|manuscript excerpt", instruction, re.I):
            fails.append("M4 declared but the statement contains no draft to rebut")

    rubric = pack_paths.rubric_path(pack)
    if rubric.is_file():
        data = json.loads(rubric.read_text())
        gates = data.get("gates", [])
        if used.get("M2", {}).get("used") and not gates:
            fails.append("M2 declared but the rubric has no gates")
        if len(gates) < 1:
            fails.append("rubric has no gates; at least one is required")
    else:
        fails.append("rubric.json missing, so M2 cannot be verified")

    # Injected defects and decoys are the sub-problem ledger; it has to exist in
    # the pack, not only in the bank entry.
    injections = (entry.get("subproblems") or {}).get("injections") or [] \
        if isinstance(entry.get("subproblems"), dict) else []
    if injections:
        if not pack_paths.authoring_file(pack, "authoring/provenance/README.md").is_file():
            fails.append("injections declared but authoring/provenance/README.md "
                         "(the stage table) is missing")
        for inj in injections:
            script = inj.get("script")
            if script and not (pack / script).is_file():
                fails.append(f"injection script {script} is not in the pack")
    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("entry", help="bank entry JSON")
    ap.add_argument("--pack", help="task directory to cross-check against")
    args = ap.parse_args()

    entry = json.loads(Path(args.entry).read_text())
    pack = Path(args.pack).resolve() if args.pack else None
    ok, fails = check_entry(entry, pack)
    for f in fails:
        print(f"FAIL  {f}")
    if ok:
        sp = entry.get("subproblems") if isinstance(entry.get("subproblems"), dict) else {}
        chain = entry.get("artifact_chain") if isinstance(entry.get("artifact_chain"), list) else []
        print(f"PASS  {args.entry}: {len(entry.get('mechanisms', {}))} mechanisms declared, "
              f"{non_batchable_units(entry)} non-batchable units, "
              f"{len(sp.get('units') or [])} sub-problem units, "
              f"{sum(1 for a in chain if isinstance(a, dict) and a.get('depends_on'))} chain links")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
