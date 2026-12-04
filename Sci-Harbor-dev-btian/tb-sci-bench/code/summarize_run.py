#!/usr/bin/env python3
"""Read finished trials from one run archive and append rows to the ledger.

Validity is decided from evidence, not from the presence of one file. A trial
is a valid sample only when the run completed, produced a finite reward
inside [0, 1], and had its declared artifacts collected. Everything else is
recorded with a status and a reason and kept out of the sample count:

  valid         completed, finite reward, artifacts collected.
                reward == 1 -> complete_success 1
                reward <  1 -> a real failure, still a valid sample
  invalid       the run is not evidence of model behaviour: an exception was
                raised, the reward was damaged or outside the scoring
                contract, or artifact collection failed
  undetermined  evidence is missing (no result.json, no rewards block), so
                the run cannot be classified until the archive is completed

Raw reward, complete-success flag, failed gates and the evidence path are kept
for every row. Missing values stay missing.

Usage:
  summarize_run.py --archive <run-dir> --case <case> --task <task-dir> \
                   --version 1.0.0 --stage qwen1 --model qwen4-max \
                   [--ledger experiments/results.csv] [--trial <name>] \
                   [--all-trials] [--sample-id X] [--retry-of Y] [--dry-run]

With more than one trial in an archive the tool lists them and exits rather
than guessing; pass --trial <name> or --all-trials.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

LEDGER_FIELDS = [
    "case", "task", "version", "stage", "agent", "agent_model_name",
    "reward", "complete_success", "failed_gates", "assistant_messages",
    "tool_calls", "valid", "status", "invalid_reason", "evidence",
    "trial_id", "task_checksum", "sample_id", "retry_of",
    "started_at", "finished_at", "sha256", "run_json", "note",
    "reasoning_effort",
]

MECHANICAL = re.compile(r"^\s*(sleep|tail|pgrep|ps|watch|top)\b|fig_check|matplotlib.*tight_layout")
READING = re.compile(r"^\s*(cat|head|less|ls|wc|grep|find|file)\b")
WRITING = re.compile(r"^\s*(apply_patch|tee)\b")
COMPUTING = re.compile(r"(^|\s)(python3?|Rscript|julia|node)(\s|$)")


@dataclass
class Assessment:
    status: str
    reason: str = ""
    reward: float | None = None
    complete_success: int | None = None
    evidence: str = ""
    trial_id: str = ""
    task_checksum: str = ""
    started_at: str = ""
    finished_at: str = ""
    turns: int = 0
    calls: int = 0
    kinds: dict[str, int] = field(default_factory=dict)


def sha256_tree(path: Path) -> str:
    digest = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file():
            digest.update(p.relative_to(path).as_posix().encode())
            digest.update(p.read_bytes())
    return digest.hexdigest()


def find_trials(archive: Path) -> list[Path]:
    trials = []
    for job in sorted(archive.glob("jobs/*")):
        if job.is_dir():
            for trial in sorted(job.iterdir()):
                if trial.is_dir():
                    trials.append(trial)
    return trials


def load_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def read_trajectory(trial: Path) -> dict | None:
    for name in ("agent/trajectory.json", "trajectory.json"):
        p = trial / name
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None
    p = trial / "agent/trajectory.json.gz"
    if p.is_file():
        try:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None
    return None


def classify(cmd: str) -> str:
    if MECHANICAL.search(cmd):
        return "mechanical"
    if COMPUTING.search(cmd):
        return "computing"
    if WRITING.search(cmd):
        return "writing"
    if READING.search(cmd):
        return "reading"
    return "other"


def summarise(traj: dict | None) -> tuple[int, int, dict[str, int]]:
    kinds = {"reading": 0, "computing": 0, "writing": 0, "mechanical": 0, "other": 0}
    if not traj:
        return 0, 0, kinds
    steps = traj.get("steps") or []
    turns = sum(1 for s in steps if s.get("source") == "agent")
    calls = 0
    for s in steps:
        for call in s.get("tool_calls") or []:
            calls += 1
            raw = call.get("input") or call.get("arguments") or {}
            cmd = raw.get("command", "") if isinstance(raw, dict) else str(raw)
            kinds[classify(cmd)] += 1
    return turns, calls, kinds


def artifacts_ok(trial: Path) -> tuple[bool, str]:
    """Every artifact the task declared must have been collected."""
    manifest = trial / "artifacts" / "manifest.json"
    if not manifest.is_file():
        return False, "artifacts/manifest.json missing"
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False, "artifacts/manifest.json unreadable"
    if not isinstance(entries, list) or not entries:
        return False, "artifacts/manifest.json empty"
    bad = [e for e in entries if str(e.get("status", "")).lower() not in {"ok", "success", ""}]
    if bad:
        names = ", ".join(str(e.get("source", "?")) for e in bad[:3])
        return False, f"artifact collection failed for {names}"
    return True, ""


def numeric(value) -> float | None:
    """Finite float or None. Booleans and non-numeric strings are rejected."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
    elif isinstance(value, str):
        try:
            v = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return v if math.isfinite(v) else None


def scorer_crashed(trial: Path) -> bool:
    """A 0 that came from a test.sh fallback, not from scoring.

    Many packs write reward 0 when reward.json is missing, so a crash in
    checks.py looks like a failed run. details.json is only written once scoring
    finished, so no details plus a traceback in the scorer's output is a crash.
    A traceback alone is not: scorers quote the stderr of a submitted program.
    """
    verifier = Path(trial) / "verifier"
    if (verifier / "details.json").is_file():
        return False
    for name in ("test-stdout.txt", "score.log"):
        path = verifier / name
        if path.is_file() and "Traceback (most recent call last)" in path.read_text(errors="ignore"):
            return True
    return False


def assess(trial: Path, stage: str = "") -> Assessment:
    traj = read_trajectory(trial)
    turns, calls, kinds = summarise(traj)
    a = Assessment(status="undetermined", turns=turns, calls=calls, kinds=kinds, evidence=str(trial))

    result = load_json(trial / "result.json")
    if result is None:
        a.reason = "result.json missing or unreadable"
        return a

    a.trial_id = str(result.get("id") or result.get("trial_name") or trial.name)
    a.task_checksum = str(result.get("task_checksum") or "")
    a.started_at = str(result.get("started_at") or "")
    a.finished_at = str(result.get("finished_at") or "")

    exc = result.get("exception_info")
    if exc:
        a.status = "invalid"
        if isinstance(exc, dict):
            kind = exc.get("type") or exc.get("name") or exc.get("message") or "exception"
        else:
            kind = exc
        a.reason = f"run raised {str(kind)[:120]}"
        return a

    verifier = result.get("verifier_result") or {}
    rewards = verifier.get("rewards") if isinstance(verifier, dict) else None
    if not isinstance(rewards, dict):
        a.reason = "verifier produced no rewards (scoring did not run)"
        return a

    raw = rewards.get("reward")
    if raw is None:
        a.reason = "reward missing"
        return a
    reward = numeric(raw)
    if reward is None:
        a.status = "invalid"
        a.reason = f"reward not a finite number: {raw!r}"
        return a
    if not (0.0 <= reward <= 1.0):
        a.status = "invalid"
        a.reason = f"reward outside [0, 1]: {reward}"
        return a

    if reward == 0.0 and scorer_crashed(trial):
        a.status = "invalid"
        a.reason = "scorer crashed; reward 0 is a test.sh fallback, not a result"
        a.reward = reward
        return a

    # A NOP agent writes nothing, so a failed artifact collection is the
    # expected outcome of that stage, not a broken run. Every other stage
    # must deliver what the task declared.
    ok, why = artifacts_ok(trial)
    if not ok and stage != "nop":
        a.status = "invalid"
        a.reason = why
        a.reward = reward
        return a

    a.status = "valid"
    a.reward = reward
    cs = numeric(rewards.get("complete_success"))
    a.complete_success = int(cs == 1.0) if cs is not None else int(reward == 1.0)
    return a


def failed_gates(trial: Path) -> str:
    """Names of the scored items that failed.

    grading.md asks every pack for a top-level `failed_gates` list in
    verifier/details.json. Packs written before that report in other shapes, so
    these are read too: a `failed_items` list; items under `gates` / `items` /
    `side_tasks` / `core` / `checks` whose `passed` is false, whose `status` is
    a failure word, or whose `value` is 0; and 0 entries in the rewards.
    """
    trial = Path(trial)
    bad: set[str] = set()
    details = load_json(trial / "verifier" / "details.json") or {}
    for key in ("failed_gates", "failed_items"):
        listed = details.get(key) if isinstance(details, dict) else None
        if isinstance(listed, list):
            bad.update(str(x) for x in listed)
    if isinstance(details, dict):
        for section in ("gates", "items", "side_tasks", "core", "checks"):
            items = details.get(section)
            if not isinstance(items, dict):
                continue
            # Some packs give `core` as one summary object, `{passed: bool,
            # detail: ...}`, rather than as a map from item name to item. Its
            # keys are fields of that summary, not scored items, so a false
            # `passed` there used to be reported as an item literally named
            # "passed". Treat the object as the section's verdict and
            # report it under the section's own name.
            if section == "core" and "passed" in items and not any(
                    isinstance(v, dict) for v in items.values()):
                if items.get("passed") is False:
                    bad.add(section)
                continue
            for name, item in items.items():
                if isinstance(item, dict):
                    status = str(item.get("status", "")).lower()
                    if (item.get("passed") is False or numeric(item.get("value")) == 0.0
                            or status in {"fail", "failed", "false", "error"}):
                        bad.add(str(name))
                elif item is False or (numeric(item) == 0.0 and not isinstance(item, bool)):
                    bad.add(str(name))
    result = load_json(trial / "result.json") or {}
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    if isinstance(rewards, dict):
        skip = {"reward", "complete_success", "judge_ok"}
        bad.update(k for k, v in rewards.items() if k not in skip and numeric(v) == 0.0)
    return ";".join(sorted(bad))


def pack_hash(archive: Path) -> str:
    """The pack hash run_eval.sh recorded before the run; it identifies the
    version a sample belongs to. The archive's own hash differs on every run,
    so grouping on it could never put three samples together."""
    manifest = load_json(archive / "manifest.json") or {}
    return str(manifest.get("sha256") or sha256_tree(archive))


def existing_trial_ids(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    with path.open(newline="", encoding="utf-8") as fh:
        return {r.get("trial_id", "") for r in csv.DictReader(fh) if r.get("trial_id")}


def row_for(args, a: Assessment, archive: Path) -> dict:
    mech = a.kinds["mechanical"] / a.calls if a.calls else 0.0
    return {
        "case": args.case,
        "task": args.task,
        "version": args.version,
        "stage": args.stage,
        "agent": args.agent,
        "agent_model_name": args.model,
        # run_eval.sh writes the effort it passed into manifest.json (acceptance §2: max for every model).
        "reasoning_effort": manifest_effort(archive),
        "reward": "" if a.reward is None else a.reward,
        "complete_success": "" if a.complete_success is None else a.complete_success,
        "failed_gates": failed_gates(Path(a.evidence)) if a.evidence else "",
        "assistant_messages": a.turns,
        "tool_calls": a.calls,
        "valid": 1 if a.status == "valid" else 0,
        "status": a.status,
        "invalid_reason": a.reason,
        "evidence": a.evidence,
        "trial_id": a.trial_id,
        "task_checksum": a.task_checksum,
        "sample_id": args.sample_id or a.trial_id,
        "retry_of": args.retry_of,
        "started_at": a.started_at,
        "finished_at": a.finished_at,
        "sha256": pack_hash(archive),
        "run_json": str(archive / "manifest.json"),
        "note": (f"turns={a.turns} calls={a.calls} mechanical={mech:.2f} "
                 f"computing={a.kinds['computing']} reading={a.kinds['reading']}"),
    }


def migrate_ledger(path: Path) -> None:
    """Add the new columns to a ledger written before they existed.

    Old rows keep their recorded values. `valid` is not re-judged, because
    the evidence needed is not in the row; `status` is set to `legacy` so a
    summary can separate the two eras.
    """
    if not path.is_file():
        return
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return
    if set(LEDGER_FIELDS) <= set(rows[0].keys()):
        return
    for r in rows:
        for k in LEDGER_FIELDS:
            r.setdefault(k, "")
        if not r["status"]:
            r["status"] = "legacy"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def manifest_effort(archive: Path) -> str:
    try:
        return json.loads((archive / "manifest.json").read_text(encoding="utf-8")).get("reasoning_effort") or ""
    except (OSError, ValueError):
        return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True)
    ap.add_argument("--case", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--agent", default="claude-code")
    ap.add_argument("--ledger", default="experiments/results.csv")
    ap.add_argument("--trial", default=None)
    ap.add_argument("--all-trials", action="store_true")
    ap.add_argument("--sample-id", default="")
    ap.add_argument("--retry-of", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    archive = Path(args.archive)
    if not archive.is_dir():
        print(f"archive not found: {archive}", file=sys.stderr)
        return 2

    trials = find_trials(archive)
    if not trials:
        print(f"no job trials under this archive", file=sys.stderr)
        return 1

    if args.trial:
        picked = [t for t in trials if t.name == args.trial]
        if not picked:
            print(f"trial {args.trial!r} not found; available:", file=sys.stderr)
            for t in trials:
                print(f"  {t.name}", file=sys.stderr)
            return 2
    elif args.all_trials:
        picked = trials
    elif len(trials) == 1:
        picked = trials
    else:
        print(f"{len(trials)} trials in this archive; pass --trial <name> or --all-trials:",
              file=sys.stderr)
        for t in trials:
            print(f"  {t.name}", file=sys.stderr)
        return 2

    ledger = Path(args.ledger)
    seen = existing_trial_ids(ledger)
    rows = []
    for trial in picked:
        a = assess(trial, args.stage)
        if a.trial_id and a.trial_id in seen:
            print(f"skip {trial.name}: trial {a.trial_id} already in the ledger", file=sys.stderr)
            continue
        rows.append(row_for(args, a, archive))

    if not rows:
        print("nothing new to record", file=sys.stderr)
        return 1

    if not args.dry_run:
        new = not ledger.exists()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with ledger.open("a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, extrasaction="ignore")
            if new:
                writer.writeheader()
            writer.writerows(rows)

    for r in rows:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        if r["status"] != "valid":
            print(f"note: {r['status']} ({r['invalid_reason']}) excluded from samples",
                  file=sys.stderr)
        mech = r["note"].split("mechanical=")[1][:4]
        try:
            if float(mech) > 0.5:
                print("warning: more than half of tool calls are mechanical", file=sys.stderr)
        except (IndexError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
