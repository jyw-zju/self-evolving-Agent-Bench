"""Offline release checks and a per-case summary of the already public scores."""
import argparse
import ast
from collections import defaultdict
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import subprocess
import sys

from prepare import ROOT, sha256, sources


def digest(rows):
    return sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


def require(test, message):
    if not test:
        raise ValueError(message)


def check_runs(rows, spec):
    """Validate the exact multiset of (task, arm, repeat) before aggregating."""
    slots = []
    groups = defaultdict(dict)
    scales = {}
    for row in rows:
        key = row["task"], row["condition"]
        rep = int(row["rep"])
        require(rep not in groups[key], f"Duplicate {key} r{rep}")
        require(row["status"] == "sealed", f"Unsealed run {key} r{rep}")
        require(row["primary"] in ("True", "False"), f"Missing primary {key} r{rep}")
        try:
            raw, maximum = Decimal(row["raw"]), Decimal(row["maximum"])
        except InvalidOperation as exc:
            raise ValueError(f"Invalid score for {key} r{rep}") from exc
        require(raw.is_finite() and maximum.is_finite() and maximum > 0 and 0 <= raw <= maximum,
                f"Out-of-range score for {key} r{rep}")
        require(scales.setdefault(key[0], maximum) == maximum, f"Inconsistent maximum for {key}")
        # The native primary is an independent field. It need not equal full marks.
        groups[key][rep] = (row["primary"] == "True", row["raw"], row["maximum"])
        slots.append([*key, rep, ""])
    require(len(slots) == spec["slots"] and digest(sorted(slots)) == spec["positions_sha256"],
            "Missing, unexpected or misassigned test position")
    return groups


def scores(plans):
    batches = {}
    for batch, plan in plans.items():
        if "scores" not in plan:
            continue
        filename = batch + ".csv"
        require(plan["scores"] == filename and Path(filename).name == filename, "Bad CSV name")
        path = ROOT.parent / filename
        require(sha256(path.read_bytes().replace(b"\r\n", b"\n")) == plan["csv_lf_sha256"],
                f"Published scores changed in {filename}")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            batches[batch] = check_runs(csv.DictReader(stream), plan)
    return batches


def table(batches):
    yield "| 批次 | 题号 | 条件 | 主项通过 | 三次原分 | 满分 |"
    yield "|---|---|---|---:|---|---:|"
    for batch, groups in sorted(batches.items()):
        for (task, arm), reps in sorted(groups.items()):
            values = [reps[r] for r in sorted(reps)]
            hits = sum(t[0] for t in values)
            raw = "、".join(t[1] for t in values)
            yield f"| {batch} | {task} | {arm} | {hits}/{len(reps)} | {raw} | {values[0][2]} |"


def trajectory_plan(plans):
    # run.py normally loads a private catalog on import. Run its exact plan()
    # in isolation using just the published case IDs and the two v2 IDs.
    cases = {"05-C-v2", "15-C-v2"}
    for batch, groups in scores(plans).items():
        if batch.startswith("five-"):
            cases.update(task for task, _ in groups)
    path = ROOT / "studies/trajectory/run.py"
    tree = ast.parse(path.read_bytes(), filename=str(path))
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in {"group", "plan"}:
            selected.append(node)
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in {"ARMS", "GROUPS"}:
                selected.append(node)
    context = {"ROOT": ROOT / plans["trajectory"]["version"], "TASKS": sorted(cases)}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), context)
    return context["plan"]()


def local_check(name, plans):
    """Called in an isolated process because the original scripts share module names."""
    sys.path[:0] = [str(ROOT / "studies" / name), str(ROOT / "engine/legacy"),
                    str(ROOT / "studies/trajectory"), str(ROOT / "studies/information")]
    if name == "broker":
        from solver_adapter_check import controls
        result = controls()
        require(result and all(result.values()), "Broker controls failed")
        return f"{len(result)} offline broker controls"
    spec = plans[name]
    if name == "trajectory":
        generated = trajectory_plan(plans)
    elif name in ("information", "feedback"):
        import ablation
        ablation.checks()
        generated = ablation.plan(spec["version"])
    elif name == "dual-scope":
        import design
        generated = design.plan()
    elif name == "decision-pairs":
        import design
        generated = design.make(spec["version"])
    else:
        raise ValueError(name)
    slots = [[s["task"], s.get("condition", s.get("arm")), s["rep"], s.get("line", "")]
             for s in generated["slots"]]
    require(len(slots) == spec["slots"] and digest(slots) == spec["ordered_sha256"],
            f"Protocol mismatch for {name}")
    return f"{name} - {len(slots)} scheduled positions, exact order"


def main():
    if not __debug__:
        raise SystemExit("Run without -O so historical assertion checks stay active.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", action="store_true", help="Print the public Markdown score table")
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    plans = json.loads((ROOT / "plans.json").read_bytes())
    files, layout = sources()
    require(set(layout) == {v["version"] for v in plans.values()}, "Missing source layout")
    if args.worker:
        print(local_check(args.worker, plans))
        return
    batches = scores(plans)
    if args.table:
        sys.stdout.buffer.write(("\n".join(table(batches)) + "\n").encode("utf8"))
        return
    positions = sum(len(r) for groups in batches.values() for r in groups.values())
    print(f"{len(files)} locked sources, {len(layout)} layouts, {len(batches)} CSVs, "
          f"{positions} sealed score rows", flush=True)
    for name in ("trajectory", "information", "feedback", "dual-scope", "decision-pairs", "broker"):
        subprocess.run([sys.executable, "-E", "-s", "-B", str(Path(__file__).resolve()),
                        "--worker", name], check=True)
    print("Offline checks passed. No model calls or private regrading.")


if __name__ == "__main__":
    main()
