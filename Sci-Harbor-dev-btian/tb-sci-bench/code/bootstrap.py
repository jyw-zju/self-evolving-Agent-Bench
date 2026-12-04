#!/usr/bin/env python3
"""Create the run-time record files under a project's experiments directory.

The skill carries only methodology. Iteration records, batch progress and the
prior table belong to the project that is running the skill, so they are
created on first use rather than shipped inside it.

Usage:
  python3 -I bootstrap.py --project <project-root> [--force]

Existing files are left untouched unless --force is given: a second call
must not overwrite records that are already being maintained.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "self-evolving" / "templates"

FILES = (
    "log.md",
    "validation.md",
    "roadmap.md",
    "priors.json",
    "methods-effective.md",
    "hard-items.md",
    "negative-results.md",
    "defect-catalog.md",
    "accepted.md",
    "withdrawn.md",
    "data-selection-notes.md",
    "framework-evidence.md",
    "environment.md",
    "model-records.md",
    "method-ledger.md",
    "run-stats.md",
    "bank-v3/T1-error-clusters/EXPERIENCE.md",
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, help="project root that holds experiments/")
    ap.add_argument("--force", action="store_true", help="overwrite existing records")
    args = ap.parse_args()

    if not TEMPLATES.is_dir():
        print(f"templates not found at {TEMPLATES}", file=sys.stderr)
        return 2

    target = Path(args.project).resolve() / "experiments"
    target.mkdir(parents=True, exist_ok=True)
    for sub in ("bank", "briefs", "traps", "state", "iteration", "tools"):
        (target / sub).mkdir(exist_ok=True)

    created, skipped = 0, 0
    for name in FILES:
        src, dst = TEMPLATES / name, target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and not args.force:
            print(f"skip    {dst}")
            skipped += 1
            continue
        shutil.copyfile(src, dst)
        print(f"create  {dst}")
        created += 1

    print(f"\n{created} created, {skipped} skipped under {target}")
    if skipped:
        print("existing records were kept; pass --force only to reset them deliberately")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
