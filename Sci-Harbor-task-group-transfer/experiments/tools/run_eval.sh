#!/usr/bin/env bash
# Run one frozen trial and archive its evidence.
# Public source export from Sci-Harbor 870786e836b2.
#
# Usage: run_eval.sh <task-dir> <stage> [--preflight-only]
#   stage: oracle1 | oracle2 | oracle3 | nop | qwen1..qwen8 | opus1..opus4 | hint1 | hint2 | hint3
#   (revision 28: the reference solution is graded at least three times)
#          | sol1..sol4 | astra1 | astra2 | astra3
#   solN: GPT-6.1 sol through the Codex agent at reasoning effort max. Needs
#   SOL_BASE_URL and SOL_API_KEY in .env (SOL_MODEL defaults to gpt-6.1-sol).
#   astraN: reads the model endpoint and key location supplied by the operator.
#   hintN: Opus on a hinted copy (made by run_hint.sh); SCI_GATE_PACK names the
#   original pack, whose review gate must pass. Hint runs never count toward avg@3.
#   opus2, opus3 and qwen3 complete three samples per model (the three-trial
#   acceptance path); qwen4..qwen19 and opus4..opus19 are extra samples on the
#   same frozen pack.
#   RETRY_OF=<trial_id>: this run replaces an invalid sample (acceptance.md §6);
#   the id is written to the ledger row's retry_of column.
#
# Output goes to the current evidence directory under runs/.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

TASK="${1:?task directory}"
STAGE="${2:?stage: oracle1|oracle2|oracle3|nop|qwen1..qwen8|opus1..opus4|sol1..sol4|hint1|hint2|hint3|astra1|astra2|astra3}"
[[ -d "$TASK" && -f "$TASK/task.toml" ]] || { echo "task directory missing: $TASK" >&2; exit 2; }
# Group runs archive separately from acceptance runs, including baseline trials.
GROUP_RUN="${SCI_GROUP_RUN_ID:-}"
if [[ -n "$GROUP_RUN" ]]; then
  [[ "$GROUP_RUN" =~ ^[a-zA-Z0-9_-]+$ && "$STAGE" =~ ^(qwen|opus|sol|astra)[0-9]+$ ]] || { echo "invalid transfer run or stage" >&2; exit 2; }
  [[ -z "${SCI_GATE_PACK:-}" && -z "${RETRY_OF:-}" ]] || { echo "cannot mix transfer and acceptance inputs" >&2; exit 2; }
  : "${SCI_GROUP_OUTPUT_POINTER:?}" "${SCI_GROUP_LEDGER:?}" "${SCI_GROUP_EXPECTED_MODEL:?}" "${SCI_GROUP_PROTOCOL_FILE:?}"
  [[ -z "${SCI_GROUP_SKILL:-}" || -s "$SCI_GROUP_SKILL" ]] || { echo "missing or empty frozen skill" >&2; exit 2; }
elif [[ -n "${SCI_GROUP_SKILL:-}${SCI_GROUP_OUTPUT_POINTER:-}${SCI_GROUP_LEDGER:-}" ]]; then
  echo "transfer context and archives require a group run id" >&2; exit 2
fi
# Grading quality is required before credentials, Docker probes or model spend.
# Oracle/NOP may build evidence after the design gate; model trials need reviewed evidence.
case "$STAGE" in
  oracle1|oracle2|oracle3|nop) GRADING_STAGE=design ;;
  qwen[1-9]|qwen1[0-9]|opus[1-9]|opus1[0-9]) GRADING_STAGE=review ;;
  astra1|astra2|astra3) GRADING_STAGE=review ;;
  sol[1-9]|sol1[0-9]) GRADING_STAGE=review ;;
  hint1|hint2|hint3) GRADING_STAGE=review ;;
  *) echo "unknown stage: $STAGE" >&2; exit 2 ;;
esac
# A hinted copy differs from the reviewed pack only by the hint appended to its
# instruction (acceptance.md §3 step 5), so its gate is the original pack's.
GATE_PACK="$TASK"
if [[ -n "${SCI_GATE_PACK:-}" ]]; then
  [[ "$STAGE" == hint* ]] || { echo "SCI_GATE_PACK is only for hint stages" >&2; exit 2; }
  [[ -f "$SCI_GATE_PACK/task.toml" ]] || { echo "SCI_GATE_PACK is not a pack: $SCI_GATE_PACK" >&2; exit 2; }
  GATE_PACK="$SCI_GATE_PACK"
elif [[ "$STAGE" == hint* ]]; then
  echo "hint stages need SCI_GATE_PACK (use experiments/tools/run_hint.sh)" >&2; exit 2
fi
# Select the Harbor installation used to evaluate this packet.
HARBOR_BIN="${HARBOR_BIN:-$(command -v harbor || true)}"
if ! GRADING_RECEIPT="$(HARBOR_BIN="$HARBOR_BIN" python3 -B -I "$ROOT/tb-sci-bench/code/pipeline_gate.py" "$GATE_PACK" --stage "$GRADING_STAGE" 2>&1)"; then
  printf '%s\n' "$GRADING_RECEIPT"
  echo "GRADING_NOT_READY: $GRADING_STAGE gate failed; no trial started." >&2
  exit 65
fi
printf '%s\n' "$GRADING_RECEIPT"
# The gate records whether all private artifacts were present on this host.
REVIEW_GATE=none
if [[ "$GRADING_STAGE" == review ]]; then
  if [[ -z "${SCI_REVIEW_MATERIALS:-}" ]]; then
    EVIDENCE="$(python3 -B -I "$ROOT/tb-sci-bench/code/pack_paths.py" "$GATE_PACK" --root "$ROOT")"
    if [[ -d "$EVIDENCE/review" ]]; then SCI_REVIEW_MATERIALS="$EVIDENCE/review"; fi
  fi
  [[ -n "${SCI_REVIEW_MATERIALS:-}" ]] || { echo "Set SCI_REVIEW_MATERIALS to the frozen review directory" >&2; exit 65; }
  REVIEW_PY=python3
  if [[ -n "$HARBOR_BIN" && -x "$(dirname "$HARBOR_BIN")/python3" ]]; then
    REVIEW_PY="$(dirname "$HARBOR_BIN")/python3"
  fi
  REVIEW_OUT="$("$REVIEW_PY" -B -I "$ROOT/tb-sci-bench/code/review_ready.py" check "$GATE_PACK" \
    --materials "$SCI_REVIEW_MATERIALS")" || { printf '%s\n' "${REVIEW_OUT:-}"; exit 65; }
  printf '%s\n' "$REVIEW_OUT"
  REVIEW_GATE="$(sed -n 's/^REVIEW_GATE=//p' <<<"$REVIEW_OUT" | tail -1)"
  REVIEW_GATE="${REVIEW_GATE:-full}"
fi
if [[ "${3:-}" == "--preflight-only" ]]; then
  echo "grading preflight passed (review gate: $REVIEW_GATE); no trial started"
  exit 0
fi
[[ -z "${3:-}" ]] || { echo "unknown option: $3" >&2; exit 2; }
[[ -x "$HARBOR_BIN" ]] || { echo "Set HARBOR_BIN or install harbor on PATH" >&2; exit 2; }
# Load this operator's configuration before starting the trial.
ENV_FILE="${SCI_ENV_FILE:-$ROOT/.env}"
[[ -f "$ENV_FILE" ]] || { echo "Set SCI_ENV_FILE to the trial configuration" >&2; exit 2; }

# Use the runner's static no-network configuration and the compatible compose builder.
export COMPOSE_BAKE=false
export HARBOR_STATIC_NO_NETWORK=1

set -a; . "$ENV_FILE"; set +a

# Use the build arguments from the task Dockerfile. Operators may configure a
# compatible digest-preserving mirror through the usual build environment.

# The verifier reads these through task.toml's [verifier.env] substitution.
export JUDGE_BASE_URL="${JUSTMYTOKEN_BASE_URL:?}"
export JUDGE_API_KEY="${JUSTMYTOKEN_API_KEY:?}"
export JUDGE_MODEL="${JUSTMYTOKEN_SONNET_MODEL:?}"
export JUDGE_API_PROTOCOL=openai
[[ "$JUDGE_MODEL" == claude-sonnet-5-5 ]] || { echo "judge must be $JUSTMYTOKEN_SONNET_MODEL" >&2; exit 2; }

# Stop before creating an archive if the daemon cannot write a layer. Retrying
# here only adds load to a failing disk and fills the ledger with invalid rows.
PROBE_RC=0
PROBE_MSG="$("$ROOT/experiments/tools/docker_probe.sh" 2>&1)" || PROBE_RC=$?
if [[ "$PROBE_RC" -eq 75 ]]; then
  echo "DOCKER_STORAGE_FAULT: the shared docker daemon returned an I/O error (D-82): $PROBE_MSG" >&2
  echo "This is not a pack defect and no run was started. Do not retry or change the pack; hand back with this line as the first line of your report." >&2
  exit 75
fi

if [[ "$PROBE_RC" -eq 76 ]]; then
  echo "DOCKER_ADDRESS_POOL_FULL: $PROBE_MSG (D-559)" >&2
  echo "Not a pack defect and no run was started; wait for concurrent runs to end, then start again." >&2
  exit 76
fi
if [[ "$PROBE_RC" -ne 0 ]]; then
  printf 'Docker preflight failed (%s): %s\n' "$PROBE_RC" "$PROBE_MSG" >&2
  exit "$PROBE_RC"
fi

GROUP_TMP=""
GROUP_SCRATCH=""
cleanup_trial() {
  if [[ -n "$GROUP_TMP" && -d "$GROUP_TMP" && ! -L "$GROUP_TMP" &&
        "$(cd "$GROUP_TMP" && pwd -P)" == "$GROUP_SCRATCH"/tbs-transfer.* ]]; then
    rm -rf -- "$GROUP_TMP"
  fi
}
trap cleanup_trial EXIT

CASE="$(basename "$TASK")"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
if [[ -n "$GROUP_RUN" ]]; then
  STAMP="$STAMP-$GROUP_RUN"
  OUT="$(dirname "$SCI_GROUP_OUTPUT_POINTER")/archive"
else
  EVIDENCE="$(python3 -B -I "$ROOT/tb-sci-bench/code/pack_paths.py" "$GATE_PACK" --root "$ROOT" --init)"
  OUT="${EVIDENCE#"$ROOT"/}/runs/$STAMP-$STAGE"
fi
mkdir -p "$(dirname "$OUT")" && mkdir "$OUT"
if [[ -n "${SCI_GROUP_OUTPUT_POINTER:-}" ]]; then
  (cd "$OUT" && pwd) > "$SCI_GROUP_OUTPUT_POINTER"
fi
printf '%s\n' "$GRADING_RECEIPT" > "$OUT/grading-gate.log"

MODEL=""; MODEL_ID=""; EFFORT=""
case "$STAGE" in
  oracle1|oracle2|oracle3) AGENT=oracle ;;
  nop)             AGENT=nop ;;
  qwen[1-9]|qwen1[0-9])
    AGENT=claude-code
    MODEL="${QWEN_CLOUD_QWEN_MODEL:?}"
    # Every model trial runs at max reasoning effort. Without --effort,
    # Claude Code fell back to its per-model default: high for Qwen, medium for Opus 5.5.
    EFFORT="${QWEN_EFFORT:-max}"
    MODEL_ARGS=(--base-url "${QWEN_CLOUD_ANTHROPIC_BASE_URL:?}" --api-key-name QWEN_CLOUD_API_KEY --effort "$EFFORT")
    MODEL_ID="$MODEL"
    ;;
  opus[1-9]|opus1[0-9]|hint1|hint2|hint3)
    AGENT=claude-code
    MODEL="${JUSTMYTOKEN_OPUS_MODEL:?}"
    # Claude Code appends /v1/messages itself. JUSTMYTOKEN_BASE_URL already ends
    # in /v1, so passing it as is produced POST /v1/v1/messages -> 404 (D-42).
    OPUS_BASE="${JUSTMYTOKEN_BASE_URL:?}"; OPUS_BASE="${OPUS_BASE%/}"; OPUS_BASE="${OPUS_BASE%/v1}"
    EFFORT="${OPUS_EFFORT:-max}"
    MODEL_ARGS=(--base-url "$OPUS_BASE" --api-key-name JUSTMYTOKEN_API_KEY --effort "$EFFORT")
    MODEL_ID="$MODEL"
    ;;
  astra1|astra2|astra3)
    AGENT=codex
    MODEL="${ASTRA_MODEL:-gpt-6-astra}"
    : "${ASTRA_BASE_URL:?set the Astra model endpoint}"
    : "${ASTRA_KEY_FILE:?set the private key file path}"
    [[ -r "$ASTRA_KEY_FILE" ]] || { echo "astra proxy key missing: $ASTRA_KEY_FILE" >&2; exit 2; }
    ASTRA_PROXY_KEY="$(cat "$ASTRA_KEY_FILE")"; export ASTRA_PROXY_KEY
    EFFORT="${ASTRA_EFFORT:-max}"
    MODEL_ARGS=(--base-url "$ASTRA_BASE_URL" --api-key-name ASTRA_PROXY_KEY
                --api-format openai_responses --effort "$EFFORT")
    MODEL_ID="$MODEL"
    ;;
  sol[1-9]|sol1[0-9])
    # GPT-6.1 sol through the Codex agent at reasoning effort max (revision 28). The
    # endpoint and key come from the environment (.env), never from this file.
    AGENT=codex
    MODEL="${SOL_MODEL:-gpt-6.1-sol}"
    SOL_BASE_URL="${SOL_BASE_URL:?set SOL_BASE_URL (an OpenAI Responses-API endpoint, ending in /v1)}"
    [[ -n "${SOL_API_KEY:-}" ]] || { echo "set SOL_API_KEY in .env" >&2; exit 2; }
    EFFORT="${SOL_EFFORT:-max}"
    MODEL_ARGS=(--base-url "$SOL_BASE_URL" --api-key-name SOL_API_KEY
                --api-format openai_responses --effort "$EFFORT")
    MODEL_ID="$MODEL"
    ;;
  *) echo "unknown stage: $STAGE" >&2; exit 2 ;;
esac

CONTEXT_ARGS=()
CONTEXT_DELIVERY=none
RECORD_PACK="$TASK"
if [[ -n "$GROUP_RUN" ]]; then
  [[ "$MODEL_ID" == "$SCI_GROUP_EXPECTED_MODEL" ]] || { echo "stage model differs from the requested group model" >&2; exit 2; }
  if [[ -n "${SCI_GROUP_SKILL:-}" ]]; then
    cp -- "$SCI_GROUP_SKILL" "$OUT/SKILL.md"
    # Inspect this server's installed CLI. Older patched releases only
    # expose the task instruction already used by the single-task hint path.
    if NO_COLOR=1 COLUMNS=240 "$HARBOR_BIN" run --help >"$OUT/harbor-help.txt" &&
        grep -Fq -- '--extra-instruction-path' "$OUT/harbor-help.txt"; then
      CONTEXT_DELIVERY=extra-instruction-path
      CONTEXT_ARGS=(--extra-instruction-path "$OUT/SKILL.md")
    else
      CONTEXT_DELIVERY=instruction-copy
      GROUP_SCRATCH="$(cd "${TMPDIR:-/tmp}" && pwd -P)"
      GROUP_TMP="$(mktemp -d "$GROUP_SCRATCH/tbs-transfer.XXXXXXXX")"
      TASK="$GROUP_TMP/$CASE"
      cp -a -- "$GATE_PACK" "$TASK"
      printf '\n\n' >> "$TASK/instruction.md"
      cat "$OUT/SKILL.md" >> "$TASK/instruction.md"
    fi
  fi
fi

python3 - "$RECORD_PACK" "$OUT" "$STAGE" "$MODEL_ID" "$EFFORT" "$REVIEW_GATE" "$TASK" <<'PY'
import hashlib, json, sys
from pathlib import Path
task, out, stage, model, effort = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
review_gate = sys.argv[6]
effective_task = Path(sys.argv[7])
# Bytecode written by a local run is not part of the pack; counting it made
# the same pack hash differently before and after a run (D-45).
def pack_hash(pack):
    h = hashlib.sha256()
    for p in sorted(pack.rglob('*')):
        if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc':
            h.update(p.relative_to(pack).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()
# Record which role prompts this project is using, so a run can be traced back
# to the instructions that produced it. The prompts live in the skill.
prompt_dir = Path('tb-sci-bench/prompts')
prompts = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
           for p in sorted(prompt_dir.glob('*.md'))} if prompt_dir.is_dir() else {}
(out / 'manifest.json').write_text(json.dumps({
    'task': str(task.resolve()), 'stage': stage, 'sha256': pack_hash(task),
    'effective_task_sha256': pack_hash(effective_task),
    'agent_model_name': model or None,
    'reasoning_effort': effort or None,
    'prompts': prompts,
    'review_gate': review_gate,
    'transfer_skill_sha256': hashlib.sha256((out / 'SKILL.md').read_bytes()).hexdigest() if (out / 'SKILL.md').is_file() else None,
    'grading_review_sha256': next((hashlib.sha256((task / n).read_bytes()).hexdigest()
        for n in ('authoring/review/grading_review.json', 'review/grading_review.json')
        if (task / n).is_file()), None),
}, indent=2) + '\n')
PY

if [[ -n "$GROUP_RUN" ]]; then
  "$(dirname "$HARBOR_BIN")/python3" -B -I "$ROOT/tb-sci-bench/code/task_group_runtime.py" \
    "$GATE_PACK" "$TASK" "$OUT" "$CONTEXT_DELIVERY" "$SCI_GROUP_PROTOCOL_FILE" \
    "$AGENT" "$MODEL_ID" "$EFFORT" "$("$HARBOR_BIN" --version)" "${MODEL_ARGS[1]}"
fi

printf 'Task: %s\nStage: %s\nArchive: %s\nModel: %s\nEffort: %s\n' "$TASK" "$STAGE" "$OUT" "${MODEL_ID:-none}" "${EFFORT:-none}" \
  | tee "$OUT/launch.txt"

set +e
if [[ -n "$MODEL" ]]; then
  "$HARBOR_BIN" run -y -p "$TASK" -a "$AGENT" -m "$MODEL" "${MODEL_ARGS[@]}" "${CONTEXT_ARGS[@]}" \
    --agent-setup-timeout-multiplier "${SETUP_MULT:-3}" \
    --environment-build-timeout-multiplier "${BUILD_MULT:-4}" \
    -o "$OUT/jobs" --job-name "$CASE-$STAGE-$STAMP" >"$OUT/harbor.log" 2>&1
else
  "$HARBOR_BIN" run -y -p "$TASK" -a "$AGENT" \
    --agent-setup-timeout-multiplier "${SETUP_MULT:-3}" \
    --environment-build-timeout-multiplier "${BUILD_MULT:-4}" \
    -o "$OUT/jobs" --job-name "$CASE-$STAGE-$STAMP" >"$OUT/harbor.log" 2>&1
fi
STATUS=$?
set -e
printf '%s\n' "$STATUS" > "$OUT/exit-code.txt"

if [[ "$STATUS" -ne 0 ]]; then
  echo "harbor exited $STATUS; see $OUT/harbor.log" >&2
  exit "$STATUS"
fi

mkdir -p "$OUT/verifier"
cp "$TASK/tests/rubric.json" "$OUT/verifier/rubric.json" 2>/dev/null || true

# Parallel queues append to one ledger, and summarize_run.py has no lock of its
# own: two runs finishing together could interleave rows in results.csv. The
# append therefore happens under an exclusive flock on a sidecar file. Hold it
# only around the write, never around the trial itself.
LEDGER_LOCK=experiments/.results-csv.lock
if [[ -n "$GROUP_RUN" ]]; then LEDGER_LOCK="$SCI_GROUP_LEDGER.lock"; fi
flock "$LEDGER_LOCK" python3 -I tb-sci-bench/code/summarize_run.py \
  --archive "$OUT" --case "$CASE" --task "$RECORD_PACK" --version "$(python3 - "$RECORD_PACK/task.toml" <<'PY'
import sys
try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib
with open(sys.argv[1], 'rb') as f:
    print(tomllib.load(f)['task']['version'])
PY
)" --stage "$STAGE" --agent "$AGENT" --model "${MODEL_ID:-$AGENT}" \
  --ledger "${SCI_GROUP_LEDGER:-experiments/results.csv}" ${RETRY_OF:+--retry-of "$RETRY_OF"}

echo "done: $OUT"
