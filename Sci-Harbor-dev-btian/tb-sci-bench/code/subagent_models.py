#!/usr/bin/env python3
"""Report the model each coordinator actually ran on, read from its transcript.

A coordinator is dispatched with a model alias (`opus`, `sonnet`), and the
alias does not pin a version. When a response trips the model's safety
classifier, Claude Code can fall back to an older model for the rest of the
session (`model_refusal_fallback`, scope: session) -- for the dispatcher and
every subagent it starts afterwards -- and nothing in a hand-back says so. A
subagent that trips the classifier on its own falls back silently: its
transcript records the refusal and the model changing mid-run, not a fallback
event. The transcript is the only place the real model is written, on every
assistant message, so author_model is read from here, never assumed.

Usage:
  subagent_models.py <subagents-dir> [--project DIR] [--since TS] [--check]
  subagent_models.py <subagents-dir> --fallbacks [--since TS]

<subagents-dir> is ~/.claude/projects/<project>/<session-id>/subagents; the
dispatcher's own transcript is <session-id>.jsonl next to it.
--check compares against author_model in <project>/experiments/validation.md
and experiments/state/<case>.json and prints only cases that disagree; exit 1
if any do. --project defaults to the current directory. A re-run (dispatch
whose first line says 这是重跑, coordinator.md §0.5) replaces the ledger row,
so the subagents of that case started before the latest re-run are dropped;
otherwise every re-run would read as a mid-run switch.
--fallbacks lists fallback events in the dispatcher session, and refusals or
mid-run model switches in subagents, with the case each belongs to; exit 1 if
any. Run it before each batch of dispatches and after each hand-back.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path.cwd()
CASE = (re.compile(r"案例：((?:(?:earth|physical|engineering|math)-)?\d{4})"), re.compile(r"Coordinator ((?:(?:earth|physical|engineering|math)-)?\d{4})"))
RERUN = "这是重跑"


def scan(subagents: Path, since: str) -> dict[str, tuple[str, set[str]]]:
    """case -> (first timestamp, set of models seen across its current run)."""
    runs: dict[str, list[tuple[str, set[str], bool]]] = defaultdict(list)
    for f in subagents.glob("*.jsonl"):
        case, first, models, rerun = "", "", set(), False
        with f.open(errors="ignore") as fh:
            for i, line in enumerate(fh):
                if not case and i < 6 and '"user"' in line:
                    for pat in CASE:
                        m = pat.search(line)
                        if m:
                            case = m.group(1)
                            rerun = RERUN in line
                            break
                if '"assistant"' not in line or '"model"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if o.get("type") != "assistant":
                    continue
                model = (o.get("message") or {}).get("model")
                if not model or model == "<synthetic>":
                    continue
                first = first or o.get("timestamp", "")
                models.add(model)
        if case and models and first[:16] >= since:
            runs[case].append((first, models, rerun))
    out = {}
    for case, rs in runs.items():
        start = max((r[0] for r in rs if r[2]), default="")
        kept = [r for r in rs if r[0] >= start]
        out[case] = (min(r[0] for r in kept), set().union(*(r[1] for r in kept)))
    return out


def recorded(case: str, ledger: str) -> tuple[str, str]:
    m = re.search(rf"^\| {case} \|.*$", ledger, re.M)
    in_ledger = (re.findall(r"`((?:claude|qwen)[^`]*)`", m.group(0)) or ["?"])[-1] if m else ""
    st = ROOT / "experiments" / "state" / f"{case}.json"
    in_state = json.loads(st.read_text()).get("author_model", "") if st.is_file() else ""
    return in_ledger, in_state


def label(models: set[str]) -> str:
    # A coordinator that started on one model and was moved to another mid-run
    # gets both, in order, so the comparison does not credit either alone.
    if len(models) == 1:
        return next(iter(models))
    order = ["claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"]
    return "→".join(sorted(models, key=lambda m: order.index(m) if m in order else 99))


def fallbacks(subagents: Path, since: str) -> list[tuple[str, str, str, str]]:
    """(timestamp, where, case, what) for each fallback, refusal or model switch.

    The dispatcher session records a model_refusal_fallback system event; a
    subagent that trips the classifier on its own does not, so subagents are
    checked for a refusal stop and for the model changing mid-run as well.
    Tool output that merely mentions the words does not count.
    """
    session = subagents.parent.with_suffix(".jsonl")
    files = ([session] if session.is_file() else []) + sorted(subagents.glob("*.jsonl"))
    out = []
    for f in files:
        case, prev = "", ""
        where = "dispatcher" if f == session else f.stem[:20]
        with f.open(errors="ignore") as fh:
            for i, line in enumerate(fh):
                if f != session and not case and i < 6 and '"user"' in line:
                    for pat in CASE:
                        m = pat.search(line)
                        if m:
                            case = m.group(1)
                            break
                if ('"model_refusal_fallback"' not in line and '"assistant"' not in line
                        and '"refusedMessageId"' not in line):
                    continue
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = o.get("timestamp", "")
                # A subagent whose reply was refused can carry the refusal only as a
                # user line with refusedMessageId; the assistant line never says
                # stop_reason "refusal", so without this it reads as a bare switch.
                if o.get("refusedMessageId") and f != session:
                    if ts[:16] >= since:
                        out.append((ts[:19], where, case or "-", "refusal (refusedMessageId)"))
                    continue
                if o.get("type") == "system" and o.get("subtype") == "model_refusal_fallback":
                    if ts[:16] >= since:
                        out.append((ts[:19], where, case or "-",
                                    f"fallback {o.get('originalModel', '?')}->{o.get('fallbackModel', '?')}"))
                    continue
                if o.get("type") != "assistant" or f == session:
                    continue
                msg = o.get("message") or {}
                model = msg.get("model")
                if not model or model == "<synthetic>":
                    continue
                if ts[:16] >= since:
                    if msg.get("stop_reason") == "refusal":
                        out.append((ts[:19], where, case or "-", f"refusal on {model}"))
                    if prev and model != prev:
                        out.append((ts[:19], where, case or "-", f"switch {prev}->{model}"))
                prev = model
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("subagents")
    ap.add_argument("--since", default="")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--fallbacks", action="store_true")
    ap.add_argument("--project", default=".")
    a = ap.parse_args()
    global ROOT
    ROOT = Path(a.project).resolve()

    if a.fallbacks:
        events = fallbacks(Path(a.subagents), a.since)
        for e in events:
            print("\t".join(e))
        return 1 if events else 0

    found = scan(Path(a.subagents), a.since)
    ledger = (ROOT / "experiments" / "validation.md").read_text()
    bad = 0
    for case in sorted(found):
        first, models = found[case]
        actual = label(models)
        in_ledger, in_state = recorded(case, ledger)
        agree = all(x in ("", actual) for x in (in_ledger, in_state))
        if a.check and agree:
            continue
        bad += not agree
        print(f"{case}\t{first[:16]}\t{actual}\tledger={in_ledger or '-'}\tstate={in_state or '-'}")
    return 1 if (a.check and bad) else 0


if __name__ == "__main__":
    raise SystemExit(main())
