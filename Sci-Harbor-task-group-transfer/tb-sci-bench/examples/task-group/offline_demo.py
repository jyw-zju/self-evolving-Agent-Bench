#!/usr/bin/env python3
"""Generate a synthetic task group and exercise the offline calibration plumbing."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
CODE = HERE.parents[1] / "code" / "task_group.py"


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def json_write(path, obj):
    write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def command(*args):
    return subprocess.run([sys.executable, str(CODE), *map(str, args)], check=True)


def example(work):
    packs = work / "packs"
    # Invented records used only to test the plumbing. Event E1 has two
    # measurements; they refer to one independent event.
    records = {
        "train-a": [("A1", "A1-1"), ("A1", "A1-2"), ("A2", "A2-1")],
        "train-b": [("B1", "B1-1"), ("B2", "B2-1"), ("B2", "B2-2"), ("B3", "B3-1")],
        "test-c": [("C1", "C1-1"), ("C1", "C1-2"), ("C2", "C2-1"), ("C3", "C3-1"), ("C3", "C3-2")],
    }
    for task, rows in records.items():
        pack = packs / task
        write(pack / "task.toml", '[task]\nname = "' + task + '"\nversion = "0.0.1"\n')
        write(pack / "instruction.md", "Count independent experimental events using the public event identifier.\n")
        write(pack / "environment/data/records.csv", "event_id,measurement_id\n" + "".join(f"{e},{m}\n" for e, m in rows))
        write(pack / "solution/answer.md", f"Independent events: {len(set(e for e, _ in rows))}. Method: count distinct event_id.\n")
        json_write(pack / "solution/answer.json", {"unique_events": len(set(e for e, _ in rows))})
        write(pack / "tests/expected.json", json.dumps({"unique_events": len(set(e for e, _ in rows))}))
        shutil.copyfile(HERE / "offline_verifier.py", pack / "tests/copy_probe_fixture.py")
    design = {
        "group_id": "synthetic-independent-events",
        "source": "invented records for software testing",
        "usage": "development",
        "reviewers": 1,
        "tasks": [
            {"id": task, "role": "test" if task == "test-c" else "train",
             "pack": str(packs / task),
             "authoring_requirement": "Determine independent events from repeated measurement records.",
             **({"skill_inputs": [{"kind": "public", "path": "instruction.md"}, {"kind": "public", "path": "environment/data/records.csv"}, {"kind": "answer", "path": "solution/answer.md"}, {"kind": "answer", "path": "solution/answer.json"}]}
                if task != "test-c" else {"copy_submissions": {tid: {"solution/answer.json": "answer.json"} for tid in ("train-a", "train-b")}})}
            for task in records],
        "coverage": [
            {"test_task": "test-c", "score_point": "independent_events", "train_task": task,
             "train_evidence": "Training reference compares distinct event identifiers with measurement rows.",
             "method": "Count distinct event identifiers.", "reassess": "Inspect the test identifiers and calculate a new count."}
            for task in ("train-a", "train-b")],
    }
    json_write(work / "design.json", design)
    return design


def make_trial(work, condition, repeat):
    pack = work / "packs/test-c"
    # Simulated solver chooses a simple strategy; the same private grader
    # scores both conditions. These are not model runs.
    rows = (pack / "environment/data/records.csv").read_text(encoding="utf-8").splitlines()[1:]
    if condition == "base":
        prediction = len(rows)
    else:
        skill = (work / "group/private/skill/SKILL.md").read_text(encoding="utf-8")
        prediction = len({row.split(",")[0] for row in rows}) if "distinct event_id" in skill else len(rows)
    trial = work / "offline_trials" / condition / str(repeat)
    json_write(trial / "artifacts/manifest.json", [{"source": "/app/output/answer.json", "status": "ok"}])
    json_write(trial / "artifacts/answer.json", {"unique_events": prediction})
    verifier = trial / "verifier"
    verifier.mkdir()
    subprocess.run([sys.executable, str(pack / "tests/copy_probe_fixture.py"), str(trial / "artifacts"), str(verifier)], check=True)
    reward = json.loads((verifier / "reward.json").read_text(encoding="utf-8"))
    json_write(trial / "result.json", {"id": f"{condition}-{repeat}", "verifier_result": {"rewards": reward}})
    return trial


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True, help="new empty directory")
    args = parser.parse_args()
    work = Path(args.work).resolve()
    if work.exists():
        raise SystemExit(f"work directory already exists: {work}")
    work.mkdir(parents=True)
    example(work)
    group = work / "group"
    stage = work / "skill-stage"
    command("prepare", work / "design.json", "--output", group)
    command("validate", group)
    command("stage-skill", group, "--output", stage)
    train_answers = [p.read_text(encoding="utf-8") for p in sorted((stage / "train").glob("*/solution/answer.md"))]
    if len(train_answers) != 2 or not all("distinct event_id" in answer for answer in train_answers):
        raise SystemExit("training evidence does not support the sample skill")
    skill = work / "offline-generated/SKILL.md"
    write(skill, "Count distinct event_id to avoid treating repeated measurements as independent events.\n")
    command("freeze-skill", group, "--stage", stage, "--skill", skill,
            "--generator", "deterministic offline example", "--isolation", "offline-unverified")
    for condition in ("base", "skill"):
        for repeat in range(1, 4):
            trial = make_trial(work, condition, repeat)
            command("collect", group, "--task", "test-c", "--condition", condition,
                    "--repeat", repeat, "--trial", trial, "--stage", "offline",
                    "--model", "offline-simulation", "--budget", "offline",
                    "--mode", "offline")
    for train in ("train-a", "train-b"):
        result = subprocess.run([sys.executable, str(CODE.with_name("task_group_probe.py")), str(group),
                                 "--train", train, "--test", "test-c", "--backend", "python-fixture"])
        if result.returncode not in (0, 1):
            raise RuntimeError(f"copy probe failed to execute for {train}")
    command("report", group)
    print("Offline-only report:", group / "report.md")


if __name__ == "__main__":
    main()
