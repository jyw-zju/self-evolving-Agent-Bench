#!/usr/bin/env python3
"""Copy a frozen task and its selected evidence to a standalone delivery directory."""
import argparse
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import official_checks
import delivery_hygiene
import pack_paths
import review_ready


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--case")
    parser.add_argument("--evidence", type=Path, help="Prepared final evidence directory")
    parser.add_argument("--report", required=True, type=Path, help="Final review in Markdown, with links relative to the export")
    parser.add_argument("--readme", required=True, type=Path, help="Delivery index in Markdown")
    args = parser.parse_args()
    task, output = args.task.resolve(), args.output.resolve()
    root = Path(__file__).resolve().parents[2]
    evidence = (args.evidence or pack_paths.evidence_dir(task, root, args.case)).resolve()
    review = evidence / "review"
    problems = review_ready.inspect(task, review)
    if problems:
        parser.error("; ".join(problems))
    receipt = review_ready.read_json(review / "freeze.json")
    receipt.get("review_files", {}).pop(review_ready.EXTERNAL_REVIEW, None)
    current = review_ready.receipt(task, review)
    if receipt != current:
        parser.error("freeze does not match the task and review materials")
    problems = review_ready.pre_model_checks(review, current)
    problems.extend(review_ready.review_acceptance.review_issues(
        args.report.read_text(encoding="utf-8"), current["task_checksum"]))
    if problems:
        parser.error(" | ".join(problems))
    if output.exists() or any(output.is_relative_to(p) for p in (task, evidence)):
        parser.error("output must be a new directory outside the source trees")
    if {p.name for p in evidence.iterdir()} != {"checks", "review", "runs"}:
        parser.error("evidence must contain only checks/, review/ and runs/")
    evidence_files = review_ready.files(evidence)
    domain, field, slug = official_checks.placement(task)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "delivery"
        target = stage / "tasks" / domain / field / slug
        shutil.copytree(task, target)
        shutil.copytree(evidence, stage / "evidence")
        shutil.copyfile(args.readme, stage / "README.md")
        shutil.copyfile(args.report, stage / "评审意见.md")
        if review_ready.receipt(target, stage / "evidence/review") != current:
            parser.error("export changed the frozen task or review files")
        if review_ready.files(stage / "evidence") != evidence_files:
            parser.error("export changed the evidence files")
        problems = delivery_hygiene.inspect(stage, links=True)
        if problems:
            parser.error("delivery hygiene failed:\n" + "\n".join(problems))
        stage.rename(output)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
