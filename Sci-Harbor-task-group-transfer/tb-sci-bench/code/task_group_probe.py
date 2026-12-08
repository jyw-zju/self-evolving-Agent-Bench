"""Replay byte-identical training deliverables against a test verifier before group review."""
from __future__ import annotations

import argparse
from itertools import product
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import sys
import tempfile
import uuid

import task_group as group
import summarize_run

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/task-group"
FIXTURES = (
    ("copy_probe_fixture.py", EXAMPLES / "offline_verifier.py"),
    ("test_outputs.py", EXAMPLES / "real-example/test_outputs.py"),
    ("test_outputs.py", EXAMPLES / "real-example/split_rules_grader.py"),
)


def relative(value):
    path = PurePosixPath(value)
    group.require(bool(path.parts) and "\\" not in value and ".." not in path.parts
                  and not path.is_absolute() and not PureWindowsPath(value).drive
                  and path.as_posix() == value, f"expected a relative POSIX file path: {value!r}")
    return path


def inputs(lock, base, train_id, test_id):
    tasks = group.task_map(lock)
    train, test = tasks[train_id], tasks[test_id]
    # An answer from any training task can accidentally satisfy a point, even
    # one whose intended learning opportunity came from a different task.
    targets = sorted({row["score_point"] for row in lock["design"]["coverage"]
                      if row["test_task"] == test_id})
    group.require(train["role"] == "train" and test["role"] == "test" and targets,
                  "expected a training answer and a test with predefined transfer targets")
    train_pack, test_pack = (group.resolve(base, task["pack"]) for task in (train, test))
    group.require(train_pack.is_dir() and test_pack.is_dir(), "training or test package is missing")
    mapping = test.get("copy_submissions", {}).get(train_id)
    group.require(isinstance(mapping, dict) and mapping, "no copy_submissions mapping for this pair")
    approved = {item["path"] for item in train["skill_inputs"] if item["kind"] == "answer"}
    rows = []
    destinations = set()
    for source, dest in sorted(mapping.items()):
        rel = relative(source)
        group.require(rel.parts[0] == "solution" and source in approved, f"unapproved training answer: {source}")
        dest = relative(dest).as_posix()
        group.require(dest not in destinations, f"duplicate test submission destination: {dest}")
        destinations.add(dest)
        file = train_pack / rel
        group.require(file.is_file() and file.resolve().is_relative_to(train_pack), f"missing or unsafe training answer: {source}")
        rows.append({"source": source, "destination": dest, "sha256": group.digest(file)})
    fingerprint = {
        "design_sha256": lock["design_sha256"], "train_sha256": group.digest(train_pack),
        "test_sha256": group.digest(test_pack), "files": rows, "targets": targets,
    }
    return train_pack, test_pack, fingerprint


def capture(command, cwd, log):
    with log.open("wb") as stream:
        process = subprocess.run(command, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT, check=False)
    group.require(process.returncode == 0, f"{Path(command[0]).name} exited {process.returncode} (see {log.name})")


def run_fixture(test_pack, attempt):
    matches = [test_pack / "tests" / filename for filename, canonical in FIXTURES
               if canonical.is_file() and (test_pack / "tests" / filename).is_file()
               and group.digest(test_pack / "tests" / filename) == group.digest(canonical)]
    group.require(len(matches) == 1, "python-fixture needs one exact repository example verifier; run other verifiers with Harbor")
    trial = attempt / "fixture"
    verifier = trial / "verifier"
    verifier.mkdir(parents=True)
    capture([sys.executable, "-I", "-B", str(matches[0]), str(attempt / "submitted"), str(verifier)],
            test_pack, attempt / "fixture.log")
    return trial


def run_harbor(test_pack, attempt, files, executable):
    # Only the oracle solution is replaced. Its sole action is copying bytes;
    # the original test environment, instructions and verifier remain identical.
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    with (test_pack / "task.toml").open("rb") as stream:
        artifacts = tomllib.load(stream).get("artifacts", [])
    group.require(artifacts and set(artifacts) == {"/app/output/" + row["destination"] for row in files},
                  "copy_submissions must cover exactly the declared /app/output artifacts for a Harbor probe")
    with tempfile.TemporaryDirectory(prefix="tbs-copy-probe-") as workspace:
        pack = Path(workspace) / test_pack.name
        shutil.copytree(test_pack, pack, ignore=lambda parent, names: ["solution"] if Path(parent) == test_pack else [])
        solution = pack / "solution"
        solution.mkdir()
        shutil.copytree(attempt / "submitted", solution / "copy")
        entrypoint = solution / "solve.sh"
        entrypoint.write_bytes(b"#!/bin/bash\nset -eu\nmkdir -p /app/output\ncp -R /solution/copy/. /app/output/\n")
        entrypoint.chmod(0o755)
        command = [executable, "run", "-y", "-p", str(pack), "-a", "oracle", "-o", str(attempt / "jobs"),
                   "--job-name", "copy-probe-" + attempt.name]
        capture(command, attempt, attempt / "harbor.log")
    trials = summarize_run.find_trials(attempt)
    group.require(len(trials) == 1, "Harbor did not produce exactly one trial")
    assessment = summarize_run.assess(trials[0], "oracle")
    group.require(assessment.status == "valid", f"invalid Harbor verifier trial: {assessment.reason}")
    return trials[0]


def verify_artifacts(trial, files):
    artifacts = trial / "artifacts"
    for row in files:
        rel = Path(row["destination"])
        collected = [p for p in artifacts.rglob("*") if p.is_file() and p.name == rel.name
                     and p.relative_to(artifacts).parts[-len(rel.parts):] == rel.parts]
        group.require(any(group.digest(p) == row["sha256"] for p in collected),
                      f"Harbor artifact missing or differs from the training bytes: {rel}")


def inspect(trial, fingerprint, backend):
    if backend == "harbor":
        assessment = summarize_run.assess(trial, "oracle")
        group.require(assessment.status == "valid", assessment.reason)
        verify_artifacts(trial, fingerprint["files"])
    reward_file = trial / "verifier/reward.json"
    if backend == "harbor" and not reward_file.exists():
        reward_file = trial / "verifier/reward.txt"
        value = summarize_run.numeric(reward_file.read_text(encoding="utf-8"))
    else:
        reward = group.read(reward_file)
        group.require(isinstance(reward, dict) and reward.get("judge_ok") != 0
                      and not reward.get("error") and not reward.get("truth_error"), "invalid verifier reward")
        value = summarize_run.numeric(reward.get("reward"))
    group.require(value is not None and 0 <= value <= 1, "missing or invalid verifier reward")
    if backend == "harbor":
        group.require(value == assessment.reward, f"{reward_file.name} and Harbor reward differ")
    details = trial / "verifier/details.json"
    group.require(details.is_file(), "missing verifier/details.json; total reward is insufficient")
    points = {point: group.get_point(trial, point) for point in fingerprint["targets"]}
    evidence = {"reward": group.digest(reward_file), "details": group.digest(details)}
    return points, evidence


def run(group_path, train, test, backend, executable):
    root, lock, base = group.context(group_path)
    train_pack, test_pack, fingerprint = inputs(lock, base, train, test)
    attempt = root / "private/copy-probes" / test / train / uuid.uuid4().hex
    submitted = attempt / "submitted"
    submitted.mkdir(parents=True)
    record = {"backend": backend, "train_task": train, "test_task": test, "fingerprint": fingerprint}
    receipt = attempt / "receipt.json"
    try:
        for row in fingerprint["files"]:
            dest = submitted / row["destination"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(train_pack / row["source"], dest)
            group.require(group.digest(dest) == row["sha256"], "training answer changed during copy")
        trial = (run_fixture(test_pack, attempt) if backend == "python-fixture"
                 else run_harbor(test_pack, attempt, fingerprint["files"], executable))
        points, evidence = inspect(trial, fingerprint, backend)
        record.update(trial=trial.relative_to(attempt).as_posix(), points=points, evidence_hashes=evidence)
        group.require(inputs(lock, base, train, test)[2] == fingerprint, "group package changed during probe")
    except (OSError, ValueError, KeyError, ImportError) as exc:
        record["error"] = str(exc)
    group.write(receipt, record)
    print(receipt)
    if record.get("error"):
        print(record["error"], file=sys.stderr)
        return 2
    return 0


def evaluate_pair(root, fingerprint, test, train):
    result = {"train_task": train, "test_task": test, "status": "pending", "points": {}, "backend": None,
              "evidence": "", "reason": "no copy probe for the current versions", "accepted_for_quality": False}
    # A demonstrated shortcut remains visible even if another attempt fails or
    # a stochastic judge later assigns a lower score to the same copied answer.
    ranking = 0
    for receipt in sorted((root / "private/copy-probes" / test / train).glob("*/receipt.json")):
        try:
            record = group.read(receipt)
            if record.get("fingerprint") != fingerprint:
                continue
            backend = record["backend"]
            group.require(backend in ("harbor", "python-fixture"), "unrecognized probe backend")
            group.require(not record.get("error"), record.get("error", "invalid attempt"))
            trial = receipt.parent / relative(record["trial"])
            group.require(trial.resolve().is_relative_to(receipt.parent), "invalid probe archive")
            if backend == "harbor":
                group.require(trial in summarize_run.find_trials(receipt.parent), "Harbor archive missing")
            for row in fingerprint["files"]:
                copied = receipt.parent / "submitted" / row["destination"]
                group.require(copied.is_file() and group.digest(copied) == row["sha256"], "submitted bytes changed")
            points, hashes = inspect(trial, fingerprint, backend)
            group.require(hashes == record.get("evidence_hashes") and points == record.get("points"), "recorded evidence changed")
            full = [p for p, v in points.items() if v == 1]
            partial = [f"{p}={v:g}" for p, v in points.items() if v is not None and 0 < v < 1]
            missing = [p for p, v in points.items() if v is None]
            remarks = []
            if full:
                remarks.append("full credit from a copied answer: " + ", ".join(full))
            if partial:
                remarks.append("partial overlap requires independent review: " + ", ".join(partial))
            if missing:
                remarks.append("missing target evidence: " + ", ".join(missing))
            reason = "; ".join(remarks) or "copied answer received zero on every test target"
            if full:
                status, rank = "leak", 6
            elif missing:
                status, rank = "pending", 4 if partial else 1
            elif partial:
                status, rank = "partial", 5
            else:
                status, rank = "pass", 3 if backend == "harbor" else 2
        except (OSError, ValueError, KeyError, TypeError) as exc:
            backend, status, points, reason, rank = None, "pending", {}, str(exc), 1
        if rank >= ranking:
            ranking = rank
            result.update(status=status, points=points, backend=backend, reason=reason,
                          evidence=str(receipt.relative_to(root)), accepted_for_quality=status == "pass" and backend == "harbor")
    return result


def evaluate_probes(root, lock, base):
    rows = []
    tests = sorted(t["id"] for t in lock["design"]["tasks"] if t["role"] == "test")
    trains = sorted(t["id"] for t in lock["design"]["tasks"] if t["role"] == "train")
    for test, train in product(tests, trains):
        try:
            _, _, fingerprint = inputs(lock, base, train, test)
            rows.append(evaluate_pair(root, fingerprint, test, train))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            rows.append({"train_task": train, "test_task": test, "status": "pending", "points": {},
                         "backend": None, "evidence": "", "reason": str(exc), "accepted_for_quality": False})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group")
    parser.add_argument("--train", required=True)
    parser.add_argument("--test", required=True)
    parser.add_argument("--backend", choices=("harbor", "python-fixture"), default="harbor")
    parser.add_argument("--harbor", default=os.environ.get("HARBOR_BIN", "harbor"))
    args = parser.parse_args()
    try:
        return run(args.group, args.train, args.test, args.backend, args.harbor)
    except (OSError, ValueError, KeyError) as exc:
        print(f"copy probe: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
