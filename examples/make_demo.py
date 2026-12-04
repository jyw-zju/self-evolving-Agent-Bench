"""Create a disposable, fully invented A/B/C study using two toy ledgers."""

import argparse
import json
from pathlib import Path
from textwrap import dedent


PULSE_RULE = "For each IN row add its ticks. For each OUT row subtract its ticks."
POCKET_RULE = (
    "Keep the row with the largest revision number for each pocket, "
    "then sum the tokens in those rows. Each pocket has a unique largest revision."
)

# Each item holds a requested field, its rule, its expected value and a distractor.
CASES = {
    "A": {
        "files": {"pulses.csv": "direction,ticks\nIN,8\nOUT,3\nOUT,5\nIN,2"},
        "items": [
            ("net_ticks", PULSE_RULE, 2, 18),
            ("outgoing_ticks", "Sum the ticks in OUT rows as positive numbers.", 8, 2),
        ],
    },
    "B": {
        "files": {
            "pockets.csv": "pocket,revision,tokens\nblue,2,4\nblue,1,9\ngold,1,3\ngray,3,7\ngray,1,5"
        },
        "items": [
            ("pocket_count", "Count distinct pockets in the ledger.", 3, 5),
            ("latest_total", POCKET_RULE, 14, 28),
        ],
    },
    "C": {
        "files": {
            "pulses.csv": "direction,ticks\nIN,3\nOUT,8\nIN,4\nOUT,5",
            "pockets.csv": "pocket,revision,tokens\nsea,1,9\nviolet,1,1\nsea,3,6\nviolet,4,8\nlime,2,4",
        },
        "items": [
            ("net_ticks", PULSE_RULE, -6, 20),
            ("latest_total", POCKET_RULE, 18, 28),
        ],
    },
}

# Each generated private/oracle.py can be run directly using the standard library.
ORACLE_SOURCE = '''\
"""Recompute the two answers for this invented case from its public ledgers."""

import csv
import json
from pathlib import Path


def recompute():
    public = Path(__file__).resolve().parents[1] / "public"
    answers = {}
    pulses = public / "pulses.csv"
    pockets = public / "pockets.csv"
    if pulses.exists():
        with pulses.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        incoming = sum(int(row["ticks"]) for row in rows if row["direction"] == "IN")
        outgoing = sum(int(row["ticks"]) for row in rows if row["direction"] == "OUT")
        answers["net_ticks"] = incoming - outgoing
        if not pockets.exists():
            answers["outgoing_ticks"] = outgoing
    if pockets.exists():
        latest = {}
        with pockets.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                name = row["pocket"]
                if name not in latest or int(row["revision"]) > latest[name][0]:
                    latest[name] = (int(row["revision"]), int(row["tokens"]))
        if not pulses.exists():
            answers["pocket_count"] = len(latest)
        answers["latest_total"] = sum(tokens for revision, tokens in latest.values())
    return answers


if __name__ == "__main__":
    print(json.dumps(recompute(), indent=2))
'''

DESIGN = """\
    # Toy ledger study

    All records, cases and answers were invented for this software example.
    Case A teaches signed tick accounting. Case B teaches latest-revision selection.
    The first point in C uses signed ticks and the second uses latest revisions.
    Both ledgers in C have fresh values. Its single-skill anchors solve one point each.
    This fixture exercises the file and scoring interfaces. It has no measured
    difficulty, baseline headroom or transfer result.
    """


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(content.rstrip() + "\n")


def create_study(out):
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError(f"Choose an empty directory. {out} already contains files.")
    write(out / "design.md", dedent(DESIGN))
    for case, spec in CASES.items():
        public = out / case / "public"
        private = out / case / "private"
        for name, contents in spec["files"].items():
            write(public / name, contents)
        items = spec["items"]
        fields = "\n".join(f"- `{field}`. {rule}" for field, rule, _, _ in items)
        write(public / "instruction.md", f"# Toy ledger\n\nUse the supplied CSV files to report two integers.\n\n{fields}")
        expected = {field: value for field, _, value, _ in items}
        write(private / "oracle.json", json.dumps(expected, indent=2))
        write(private / "oracle.py", ORACLE_SOURCE)
        rubric = ["Award one binary point per requested value, in the order below. Equivalent wording is acceptable."]
        for i, (field, rule, value, _) in enumerate(items, start=1):
            rubric.append(f"{i}. `{field}` equals {value}. {rule} Award zero for a missing or incorrect value.")
        write(private / "scoring-guide.md", "\n\n".join(rubric))

        anchors = {"reference": (True, True), "wrong": (False, False)}
        if case == "C":
            anchors.update({"only-a": (True, False), "only-b": (False, True)})
        for name, correct in anchors.items():
            answers = []
            for (field, _, value, distractor), use_correct in zip(items, correct):
                answers.append(f"- `{field}` = {value if use_correct else distractor}")
            write(private / f"{name}.md", "\n".join(answers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New or empty study directory")
    args = parser.parse_args()
    try:
        create_study(args.out)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(args.out.resolve())


if __name__ == "__main__":
    main()
