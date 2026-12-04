"""Verifier for the invented repeated-measurement example, shared by all conditions."""
import json
from pathlib import Path
import sys


def main(submission, verifier):
    expected = json.loads(Path(__file__).with_name("expected.json").read_text(encoding="utf-8"))
    answer = json.loads((submission / "answer.json").read_text(encoding="utf-8"))
    value = answer["unique_events"]
    if type(value) is not int:
        raise ValueError("unique_events must be an integer")
    passed = value == expected["unique_events"]
    verifier.mkdir(parents=True, exist_ok=True)
    (verifier / "details.json").write_text(
        json.dumps({"checks": {"independent_events": {"passed": passed}}}), encoding="utf-8")
    (verifier / "reward.json").write_text(json.dumps({"reward": int(passed)}), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
