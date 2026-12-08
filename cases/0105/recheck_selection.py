"""Replay an authorized local 0105 author's frozen method plan against this checkout."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("author", type=Path, help="original author directory for v1 or v2")
    args = parser.parse_args()
    root = args.author.resolve()
    private = root / "private"
    code = Path(__file__).resolve().parents[2] / "Sci-Harbor-task-group-transfer/tb-sci-bench/code/task_group.py"
    common = [str(root / "design.json"), "--probe-protocol", str(private / "probes.json")]
    with tempfile.TemporaryDirectory() as directory:
        lock = str(Path(directory) / "methods.lock.json")
        audit = Path(directory) / "audit.json"
        cmd = [sys.executable, "-B", str(code)]
        subprocess.run(cmd + ["freeze-methods", *common, "--plan", str(private / "plan.json"), "--output", lock], check=True)
        subprocess.run(cmd + ["audit-design", *common, "--method-lock", lock, "--output", str(audit)], check=True)
        status = json.loads(audit.read_text(encoding="utf8"))["status"]
        print(status)
        return int(status != "covered_by_regular_method")


if __name__ == "__main__":
    raise SystemExit(main())
