"""Review executable verifiers using bound fixture outputs and an independent receipt."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from report_contract import ctrf_items, same_value, validate

REPORT_FILES = {"ctrf.json", "reward.txt", "details.json"}
CASE_KINDS = {"oracle", "equivalent", "nop", "single_fault", "combined_fault",
              "missing", "invalid", "boundary"}
REQUIRED_CASES = {"oracle": {1}, "nop": {0}, "boundary": {0, 1}}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def path_with_digest(root, relative, expected):
    relative = Path(relative)
    resolved = (root / relative).resolve()
    require(not relative.is_absolute() and resolved.is_relative_to(root),
            "report path must stay within the verification evidence folder")
    require(sha(resolved) == expected, f"evidence digest mismatch: {relative}")
    return resolved


def task_checksum(pack):
    try:
        from harbor.models.task.task import Task
    except ImportError:
        python = os.environ.get("HARBOR_PYTHON")
        if not python:
            harbor = shutil.which(os.environ.get("HARBOR_BIN", "harbor"))
            python = str(Path(harbor).with_name("python3")) if harbor else None
        require(python, "use a Harbor Python or set HARBOR_PYTHON")
        command = "from harbor.models.task.task import Task; import sys; print(Task(sys.argv[1]).checksum)"
        result = subprocess.run([python, "-I", "-B", "-c", command, str(pack)],
                                capture_output=True, text=True)
        require(result.returncode == 0, "Harbor Python could not compute the task checksum")
        return result.stdout.strip()
    return Task(str(pack)).checksum


def report_failures(reward, ctrf, details=None, components=None):
    """Check a programmatic report even when the verifier emits only CTRF and reward."""
    require(type(reward) in (int, float) and reward in (0, 1), "expected a binary verifier reward")
    result = ctrf["results"]
    tests = result["tests"]
    names = [test["name"] for test in tests]
    require(tests and all(isinstance(name, str) and name.strip() for name in names)
            and len(names) == len(set(names)), "CTRF test names must be nonempty and unique")
    statuses = Counter(test["status"] for test in tests)
    require(statuses.keys() <= {"passed", "failed", "skipped", "pending", "other"},
            "unknown CTRF test status")
    summary = result["summary"]
    require(type(summary.get("tests")) is int and summary["tests"] == len(tests)
            and all(type(summary.get(status)) is int and summary[status] == statuses[status]
                    for status in ("passed", "failed", "skipped", "pending", "other")),
            "CTRF summary disagrees with tests")
    require(statuses["passed"] + statuses["failed"] > 0 and reward == int(not statuses["failed"]),
            "CTRF verdict disagrees with the reward")
    if details is None or "items" not in details:
        require(components is None, "versioned CTRF diagnostics require structured details.json")
        return sorted(test["name"] for test in tests if test["status"] == "failed")

    errors = validate(reward, details, ctrf, expected_components=components)
    require(not errors, "; ".join(errors))
    reporting = ctrf_items(details, components)
    for test in tests:
        payload = json.loads(test["message"])
        item = reporting[test["name"]]
        for values in (payload, test.get("extra", payload)):
            require(isinstance(values, dict) and all(field in values and same_value(values[field], item[field])
                    for field in ("measured", "threshold")), f"{test['name']}: CTRF measurement or threshold differs")
    return sorted(details["failed_gates"])


def validate_matrix(pack, record_path):
    """Check the observed outputs and case expectations against this frozen task."""
    record_path = record_path.resolve()
    require(not record_path.is_relative_to(pack.resolve()),
            "keep programmatic verification records outside the task pack")
    record = json.loads(record_path.read_text())
    require(type(record.get("schema_version")) is int and record["schema_version"] == 1,
            "programmatic verification schema_version must be 1")
    require(record["task_checksum"] == task_checksum(pack), "verification task checksum differs")
    require(record.get("all_as_expected") is True and record.get("pack_unchanged") is True
            and utc_timestamp(record.get("completed_utc")),
            "verification needs a completed execution record with an unchanged task")
    require(isinstance(record.get("author_run_id"), str) and record["author_run_id"].strip(),
            "record the task author or author run")
    cases = record["cases"]
    ids = [case["id"] for case in cases]
    require(cases and all(isinstance(case_id, str) and case_id.strip() for case_id in ids)
            and len(ids) == len(set(ids)), "verification case IDs must be nonempty and unique")
    seen_cases = set()
    seen_files = set()
    for case in cases:
        case_id, kind, want = case["id"], case["kind"], case["expect"]
        require(kind in CASE_KINDS and want in ("pass", "fail") and type(case.get("exit")) is int
                and case["exit"] == 0 and not case.get("scorer_fault") and not case.get("report_errors")
                and case.get("as_expected", True) is True, f"{case_id}: verifier did not complete as expected")
        reward = case["reward"]
        require(reward == int(want == "pass"), f"{case_id}: reward disagrees with the declared expectation")
        if "report_files" in case:
            refs = case["report_files"]
            require({"ctrf.json", "reward.txt"} <= refs.keys() <= REPORT_FILES and "reports" not in case,
                    f"{case_id}: declare CTRF and reward report files")
            files = {name: path_with_digest(record_path.parent, ref["path"], ref["sha256"])
                     for name, ref in refs.items()}
            require(not seen_files.intersection(files.values()),
                    f"{case_id}: report files were already used for another case")
            seen_files.update(files.values())
            require(float(files["reward.txt"].read_text()) == reward,
                    f"{case_id}: reward.txt differs from the execution record")
            ctrf = json.loads(files["ctrf.json"].read_text())
            details = json.loads(files["details.json"].read_text()) if "details.json" in files else None
        else:
            ctrf = case["reports"]["ctrf"]
            details = case["reports"].get("details")
        failures = report_failures(reward, ctrf, details, record.get("ctrf_components"))
        expected_failed = case.get("expect_failed")
        if expected_failed is not None:
            require(failures == sorted(expected_failed),
                    f"{case_id}: failed checks differ from the declared expectation")
        seen_cases.add((kind, reward))
    for kind, rewards in REQUIRED_CASES.items():
        require(any((kind, reward) in seen_cases for reward in rewards),
                f"a verified {kind} case is required")
    require(any((kind, 0) in seen_cases for kind in ("single_fault", "combined_fault")),
            "a scientific negative case must be rejected")
    for ref in record.get("source_records", []):
        path_with_digest(record_path.parent, ref["path"], ref["sha256"])
    return record


def utc_timestamp(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True
