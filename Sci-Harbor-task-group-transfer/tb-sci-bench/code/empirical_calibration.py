"""Check the reproducibility of a task's external empirical calibration record."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import operator
from pathlib import Path

import pack_paths

COMPARISONS = {">=": operator.ge, ">": operator.gt, "<=": operator.le, "<": operator.lt,
               "==": operator.eq}
REPORT_FILES = ("details.json", "ctrf.json", "reward.txt")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def read_report(root, run):
    relative = Path(run["directory"])
    folder = (root / relative).resolve()
    require(not relative.is_absolute() and folder.is_relative_to(root),
            "report directories must stay within the calibration evidence folder")
    report = {}
    for name in REPORT_FILES:
        path = (folder / name).resolve()
        require(path.is_relative_to(folder), f"report file escapes its directory: {relative / name}")
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == run["sha256"][name],
                f"report digest mismatch: {relative / name}")
        report[name] = data
    details = json.loads(report["details.json"])
    ctrf = json.loads(report["ctrf.json"])["results"]
    tests = {test["name"]: test for test in ctrf["tests"]}
    passed = sum(test["status"] == "passed" for test in ctrf["tests"])
    failed = sum(test["status"] == "failed" for test in ctrf["tests"])
    summary = ctrf["summary"]
    require(len(tests) == len(ctrf["tests"]) == passed + failed == summary["tests"]
            and passed == summary["passed"] and failed == summary["failed"],
            f"inconsistent CTRF counts or duplicate tests: {relative}")
    reward = report["reward.txt"].strip()
    require(reward in (b"0", b"1") and details["complete_success"] == int(reward)
            and bool(failed) == (reward == b"0"), f"inconsistent binary reward: {relative}")
    return details.get("decision_components") or details["items"], tests, int(reward)


def verify(pack, record_path):
    """Return a summary after validating report bytes, thresholds and observed separation."""
    # Legacy workflows can still use the sigma-based route without importing Harbor.
    from harbor.models.task.task import Task

    record_path = record_path.resolve()
    require(not record_path.is_relative_to(pack.resolve()), "keep calibration records outside the Harbor task")
    record = json.loads(record_path.read_text())
    require(type(record["schema_version"]) is int and record["schema_version"] == 1,
            "empirical calibration schema_version must be 1")
    require(record["task_checksum"] == Task(str(pack)).checksum,
            "empirical calibration checksum does not match the Harbor task")
    for file in (pack / "tests/test.sh", pack_paths.scorer_path(pack)):
        name = file.relative_to(pack).as_posix()
        require(hashlib.sha256(file.read_bytes()).hexdigest() == record["scorer_sha256"][name],
                f"calibration scorer digest mismatch: {name}")
    require(text(record.get("rationale")) and text(record.get("limitations")),
            "record the threshold rationale and limits of generalization")

    methods = record["methods"]
    require(all(text(name) and m["role"] in ("reference", "independent", "baseline")
                for name, m in methods.items()), "unknown or unnamed calibration method")
    by_role = {role: [name for name, m in methods.items() if m["role"] == role]
               for role in ("reference", "independent", "baseline")}
    require(all(by_role.values()), "include reference, structurally independent and baseline methods")
    require(all(text(methods[name].get("structural_difference")) for name in by_role["independent"]),
            "describe how each independent implementation differs from the reference")

    draws = record["draws"]
    delivery = record["delivery_draws"]
    require(isinstance(draws, list) and all(map(text, draws)) and len(set(draws)) == len(draws)
            and isinstance(delivery, list) and delivery and all(map(text, delivery))
            and len(set(delivery)) == len(delivery) and set(delivery) <= set(draws),
            "declare distinct draws and mark the delivered draws")
    runs = record["runs"]
    keys = [(run["method"], run["draw"]) for run in runs]
    require(len(keys) == len(set(keys)) and set(keys) == set(itertools.product(methods, draws)),
            "include one report per method and declared draw, including failures")
    require(len({(record_path.parent / run["directory"]).resolve() for run in runs}) == len(runs),
            "use a distinct report directory for each run")
    criteria = record["criteria"]
    require(criteria and all(text(name) and finite(c["threshold"]) and c["comparison"] in COMPARISONS
                             for name, c in criteria.items()), "declare each numeric threshold and comparison")

    rewards = {}
    baseline_distinguished = False
    for run in runs:
        details, ctrf, reward = read_report(record_path.parent, run)
        key = (run["method"], run["draw"])
        rewards[key] = reward
        for name, criterion in criteria.items():
            raw = details[name]
            measured, threshold = raw["measured"], criterion["threshold"]
            comparison = criterion["comparison"]
            require(finite(measured) and finite(raw["threshold"]) and raw["threshold"] == threshold
                    and raw.get("comparison", comparison) == comparison,
                    f"{key} {name}: verifier measurement, comparison or threshold differs")
            passed = COMPARISONS[comparison](measured, threshold)
            test = ctrf[name]
            metric = test.get("extra") or json.loads(test["message"])
            require(raw["status"] == ("pass" if passed else "fail")
                    and test["status"] == ("passed" if passed else "failed")
                    and metric["measured"] == measured and metric["threshold"] == threshold,
                    f"{key} {name}: measured status or CTRF values differ")
            if (run["method"] in by_role["baseline"] and run["draw"] in delivery
                    and reward == 0 and not passed):
                baseline_distinguished = True

    for role in ("reference", "independent"):
        require(any(all(rewards[method, draw] == 1 for draw in delivery) for method in by_role[role]),
                f"a complete {role} submission must pass all delivery draws")
    require(baseline_distinguished, "at least one baseline must fail a declared threshold on delivery data")
    summary = ", ".join(f"{name}={sum(rewards[name, draw] for draw in draws)}/{len(draws)}"
                        for name in methods)
    return f"verified {len(runs)} reports and {len(criteria)} thresholds; whole-report passes: {summary}"
