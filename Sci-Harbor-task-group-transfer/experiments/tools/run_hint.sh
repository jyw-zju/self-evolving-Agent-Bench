#!/usr/bin/env bash
# Hint trial for acceptance step 5 (tb-sci-bench/knowledge/acceptance.md §3).
#
# Usage: run_hint.sh <task-dir> <level 1|2|3>
#
# Builds a copy of the pack in the scratch area whose instruction.md has hints
# 1..level from the frozen review materials appended (canary and guidance comments
# stripped, as the official render does), then runs Opus on that copy through
# run_eval.sh with stage hint<level>. The review gate is checked on the
# original pack (SCI_GATE_PACK), since the copy differs only by the hint.
#
# The copy's directory is <case>-hint<level>, so its archive and its rows in
# experiments/results.csv carry that case name and never mix into the original
# pack's avg@3.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

TASK="${1:?task directory}"
LEVEL="${2:?hint level 1|2|3}"
[[ "$LEVEL" =~ ^[123]$ ]] || { echo "level must be 1, 2 or 3" >&2; exit 2; }
TASK="$(cd "$TASK" && pwd)"
if [[ -z "${SCI_REVIEW_MATERIALS:-}" ]]; then
  EVIDENCE="$(python3 -B -I "$ROOT/tb-sci-bench/code/pack_paths.py" "$TASK" --root "$ROOT")"
  if [[ -d "$EVIDENCE/review" ]]; then export SCI_REVIEW_MATERIALS="$EVIDENCE/review"; fi
fi
[[ -n "${SCI_REVIEW_MATERIALS:-}" ]] || { echo "Set SCI_REVIEW_MATERIALS to the frozen review directory" >&2; exit 65; }
HINT="$SCI_REVIEW_MATERIALS/authoring/hint.md"
[[ -f "$HINT" ]] || { echo "missing $HINT (template: tb-sci-bench/vendor/terminal-bench-science/task-hint-template.md)" >&2; exit 2; }

SCRATCH="${SCI_HINT_SCRATCH:-${TMPDIR:-/tmp}}"
CASE="$(basename "$TASK")"
mkdir -p -- "$SCRATCH"
TRIAL_DIR="$(mktemp -d "$SCRATCH/tbs-hint.XXXXXXXX")"
trap 'rm -rf -- "$TRIAL_DIR"' EXIT
COPY="$TRIAL_DIR/$CASE-hint$LEVEL"
cp -a -- "$TASK" "$COPY"

python3 -I - "$HINT" "$LEVEL" "$COPY/instruction.md" <<'PY'
import re, sys
from pathlib import Path
hint, level, instr = Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])
text = re.sub(r"<!--.*?-->", "", hint.read_text(encoding="utf-8"), flags=re.S)
parts = re.split(r"^## Hint (\d+)\s*$", text, flags=re.M)
hints = {int(parts[i]): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
missing = [n for n in range(1, level + 1) if not hints.get(n)]
if missing:
    sys.exit(f"hint.md has no text for hint(s) {missing}")
block = "\n\n".join(hints[n] for n in range(1, level + 1))
body = instr.read_text(encoding="utf-8").rstrip("\n")
instr.write_text(body + "\n\n## Hint\n\n" + block + "\n", encoding="utf-8")
PY

SCI_GATE_PACK="$TASK" "$ROOT/experiments/tools/run_eval.sh" "$COPY" "hint$LEVEL"
