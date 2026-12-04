#!/usr/bin/env python3
"""Run TB-Science's official static checks on one task pack, the way CI does.

    python3 -I official_checks.py <task-dir> [--json] [--keep]

The 26 checks are the list in the official `.github/workflows/static-checks.yml`
at the vendored commit, run in the same order, with the same invocation
(`bash ci_checks/<script> tasks/<domain>/<field>/<slug>` from the repository
root, `PYTHONSAFEPATH=1`) and the same reading of the result: a non-zero exit is
a failure, `FAIL ` lines say why, `WARN ` lines are advisory.

The scripts expect the official tree, so the pack is staged under a scratch
root as `tasks/<domain>/<field>/<slug>/` next to the vendored support files.
`<domain>` and `<field>` come from `[metadata]`, `<slug>` from `[task].name`
(`terminal-bench-science/<slug>`), falling back to the directory name. Files are
hard-linked where the filesystem allows, so multi-GB inputs are not copied.

Before anything runs, every vendored file is checked against
`vendor/terminal-bench-science/SOURCE-ci_checks.json`. Our own checks live in
check_task.py; this program adds none, so a PASS here means what it means in
official CI and nothing more.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

VENDOR = Path(__file__).resolve().parents[1] / "vendor" / "terminal-bench-science"
RECEIPT = VENDOR / "SOURCE-ci_checks.json"

# static-checks.yml, CHECKS=( ... ), in order.
CHECKS = [
    ("Canary strings", "check-canary.sh"),
    ("Dockerfile refs", "check-dockerfile-references.sh"),
    ("Dockerfile sanity", "check-dockerfile-sanity.sh"),
    ("Dockerfile platform", "check-dockerfile-platform.sh"),
    ("Absolute paths", "check-task-absolute-path.sh"),
    ("Test refs", "check-test-file-references.sh"),
    ("test.sh sanity", "check-test-sh-sanity.sh"),
    ("Task fields", "check-task-fields.sh"),
    ("Task path", "check-task-path.sh"),
    ("Task structure", "check-task-structure.sh"),
    ("Task timeout cap", "check-task-timeout.sh"),
    ("Instruction suffix", "check-instruction-suffix.sh"),
    ("GPU types", "check-gpu-types.sh"),
    ("Task resources", "check-task-resources.sh"),
    ("Network policy", "check-allow-internet.sh"),
    ("Verifier resources", "check-verifier-resources.sh"),
    ("Task slug length", "check-task-slug.sh"),
    ("Separate verifier", "check-separate-verifier.sh"),
    ("Verifier tooling baked", "check-verifier-tooling-baked.sh"),
    ("Trial network fetch", "check-trial-network-fetch.sh"),
    ("Pip pinning", "check-pip-pinning.sh"),
    ("Pytest version pin", "check-pytest-version.sh"),
    ("Nproc usage", "check-nproc.sh"),
    ("Compose host binds", "check-compose-host-binds.sh"),
    ("Binary reward", "check-binary-reward.sh"),
    ("Task README", "check-task-readme.sh"),
]
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SKIP = {"__pycache__", ".pytest_cache"}


def verify_vendor() -> dict:
    receipt = json.loads(RECEIPT.read_text())
    for name, expected in receipt["files"].items():
        got = hashlib.sha256((VENDOR / name).read_bytes()).hexdigest()
        if got != expected:
            raise SystemExit(f"vendored file drifted from {receipt['commit'][:12]}: {name}")
    return receipt


def placement(task: Path) -> tuple[str, str, str]:
    data = tomllib.loads((task / "task.toml").read_text(encoding="utf-8"))
    meta = data.get("metadata") or {}
    name = str((data.get("task") or {}).get("name") or "")
    slug = name.split("/", 1)[1] if name.startswith("terminal-bench-science/") else task.name
    domain = str(meta.get("domain") or "missing-domain")
    field = str(meta.get("field") or "missing-field")
    return domain, field, slug


def link_tree(src: Path, dst: Path) -> None:
    for path in sorted(src.rglob("*")):
        if SKIP & set(path.relative_to(src).parts):
            continue
        target = dst / path.relative_to(src)
        if path.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(path), target)
        elif path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(path, target)
            except OSError:
                shutil.copy2(path, target)


def stage(task: Path, root: Path, rel: str) -> None:
    receipt = json.loads(RECEIPT.read_text())
    for name in receipt["files"]:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(VENDOR / name, target)
    link_tree(task, root / rel)


def run(task: Path, keep: bool) -> tuple[list[dict], str, str]:
    receipt = verify_vendor()
    domain, field, slug = placement(task)
    rel = f"tasks/{domain}/{field}/{slug}"
    base = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    root = Path(tempfile.mkdtemp(prefix="tbs-official-", dir=base))
    try:
        stage(task, root, rel)
        env = dict(os.environ, PYTHONSAFEPATH="1")
        env.pop("GITHUB_WORKSPACE", None)
        rows = []
        for label, script in CHECKS:
            try:
                proc = subprocess.run(["bash", f"ci_checks/{script}", rel], cwd=root, env=env,
                                      capture_output=True, text=True, timeout=600)
                out, rc = ANSI.sub("", proc.stdout + proc.stderr), proc.returncode
            except subprocess.TimeoutExpired:
                out, rc = "timed out after 600 s", 124
            fails = [ln[5:] for ln in out.splitlines() if ln.startswith("FAIL ")]
            warns = [ln[5:] for ln in out.splitlines() if ln.startswith("WARN ")]
            status = "FAIL" if rc != 0 else ("WARN" if warns else "PASS")
            rows.append({"check": label, "script": script, "status": status, "exit": rc,
                         "fail": fails or ([out.strip()[-400:]] if rc else []), "warn": warns})
    finally:
        if keep:
            print(f"staged tree kept at {root}", file=sys.stderr)
        else:
            shutil.rmtree(root, ignore_errors=True)
    return rows, rel, receipt["commit"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("task", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the staged tree for inspection")
    a = ap.parse_args()
    task = a.task.resolve()
    if not (task / "task.toml").is_file():
        print(f"no task.toml in {task}", file=sys.stderr)
        return 2
    rows, rel, commit = run(task, a.keep)
    failed = [r for r in rows if r["status"] == "FAIL"]
    # The pack's own location should already be the official one; the checks
    # above only saw the staged copy.
    here = "/".join(task.parts[-3:])
    placed = here == "/".join(rel.split("/")[1:])
    if a.json:
        print(json.dumps({"commit": commit, "staged_as": rel, "placed_as_official": placed,
                          "passed": len(rows) - len(failed), "failed": len(failed), "checks": rows},
                         indent=2))
    else:
        print(f"official static checks @ {commit[:12]} on {rel}")
        for r in rows:
            print(f"{r['status']:4}  {r['check']}")
            for line in r["fail"]:
                print(f"        {line}")
            for line in r["warn"]:
                print(f"        warn: {line}")
        if not placed:
            print(f"NOTE  pack directory ends in {here}, official placement is {rel}")
        print(f"{len(rows) - len(failed)}/{len(rows)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
