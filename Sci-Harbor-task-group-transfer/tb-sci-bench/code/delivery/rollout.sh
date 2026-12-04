#!/usr/bin/env bash
# 对交付目录里的一道题跑一次 rollout，产物与轨迹写进 rollouts/<task_id>/<阶段>/。
#
# 用法:
#   tooling/rollout.sh <task_id> <阶段> [-- <额外的 harbor run 参数>...]
#
# 阶段:
#   oracle, oracle1..oracle9   参考解（solution/solve.sh），不调模型
#   nop                        空提交，不调模型
#   qwen1..qwenN               qwen4-max，Harbor claude-code 智能体，只支持 API 密钥
#   opus1..opusN               Opus 5.5（claude-opus-5-5），Harbor claude-code 智能体
#   sol1..solN                 GPT-6.1 sol（gpt-6.1-sol），Harbor codex 智能体
#
# 模型阶段的推理强度一律为 max，不可改。认证方式见 tooling/README.md。
# 只依赖 Docker、Harbor 0.25 和本交付目录；不读交付目录以外的任何文件。
set -euo pipefail

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; }

[[ $# -ge 2 ]] || { usage >&2; exit 2; }
TASK_ID="$1"; STAGE="$2"; shift 2
EXTRA_ARGS=()
if [[ $# -gt 0 ]]; then
  [[ "$1" == "--" ]] || { echo "多余的参数：$*（额外的 harbor 参数请写在 -- 之后）" >&2; exit 2; }
  shift; EXTRA_ARGS=("$@")
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${DELIVERY_ROOT:-$(cd "$HERE/.." && pwd)}"
ROLLOUTS="${ROLLOUTS_DIR:-$ROOT/rollouts}"
EFFORT=max
REQUIRED_HARBOR=0.25.0

# ---- 题包 -------------------------------------------------------------------
TASK=""
if [[ -f "$TASK_ID/task.toml" ]]; then
  TASK="$(cd "$TASK_ID" && pwd)"; TASK_ID="$(basename "$TASK")"
else
  while IFS= read -r d; do
    [[ -z "$TASK" ]] || { echo "tasks/ 下有不止一个名为 $TASK_ID 的题包" >&2; exit 2; }
    TASK="$d"
  done < <(find "$ROOT/tasks" -mindepth 3 -maxdepth 3 -type d -name "$TASK_ID" 2>/dev/null)
fi
[[ -n "$TASK" && -f "$TASK/task.toml" ]] || { echo "找不到题包：$ROOT/tasks/<domain>/<field>/$TASK_ID/task.toml" >&2; exit 2; }

# ---- 阶段 → 智能体与模型 -----------------------------------------------------
AUTH_MODE="${AUTH_MODE:-api}"
[[ "$AUTH_MODE" == api || "$AUTH_MODE" == subscription ]] || { echo "AUTH_MODE 只能是 api 或 subscription" >&2; exit 2; }
AGENT=""; MODEL=""; HARBOR_MODEL=""; FAMILY=""; KEY_NAME=""; BASE_URL=""
MODEL_ARGS=()
case "$STAGE" in
  oracle|oracle[1-9]) AGENT=oracle; FAMILY=oracle ;;
  nop) AGENT=nop; FAMILY=nop ;;
  qwen[1-9]|qwen[1-9][0-9])
    FAMILY=qwen; AGENT=claude-code; MODEL="${QWEN_MODEL:-qwen4-max}"
    [[ "$AUTH_MODE" == api ]] || { echo "qwen 没有订阅登录方式，只能用 API 密钥（AUTH_MODE=api）" >&2; exit 2; }
    [[ -n "${QWEN_BASE_URL:-}" ]] || { echo "设置 QWEN_BASE_URL（qwen 的 Anthropic 兼容端点）" >&2; exit 2; }
    BASE_URL="$QWEN_BASE_URL"
    [[ -n "${QWEN_API_KEY:-}" ]] || { echo "设置 QWEN_API_KEY" >&2; exit 2; }
    KEY_NAME=QWEN_API_KEY
    MODEL_ARGS=(--base-url "$BASE_URL" --api-key-name "$KEY_NAME")
    ;;
  opus[1-9]|opus[1-9][0-9])
    FAMILY=opus; AGENT=claude-code; MODEL="${OPUS_MODEL:-claude-opus-5-5}"
    if [[ "$AUTH_MODE" == subscription ]]; then
      # Harbor 0.25 不读宿主的 ~/.claude；订阅只能通过 CLAUDE_CODE_OAUTH_TOKEN 传入容器。
      [[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]] || {
        echo "订阅模式需要 CLAUDE_CODE_OAUTH_TOKEN：在本机已登录的 Claude Code 里运行一次 'claude setup-token'，把输出的令牌 export 成这个变量" >&2; exit 2; }
      export CLAUDE_FORCE_OAUTH=1
      unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL OPUS_API_KEY OPUS_BASE_URL
    else
      if [[ -n "${OPUS_API_KEY:-}" ]]; then KEY_NAME=OPUS_API_KEY
      elif [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then KEY_NAME=ANTHROPIC_API_KEY
      else echo "设置 OPUS_API_KEY（或 ANTHROPIC_API_KEY）；用订阅登录请设 AUTH_MODE=subscription" >&2; exit 2; fi
      MODEL_ARGS=(--api-key-name "$KEY_NAME")
      if [[ -n "${OPUS_BASE_URL:-}" ]]; then
        # Claude Code 自己在端点后面拼 /v1/messages，端点若以 /v1 结尾会变成 /v1/v1/messages。
        BASE_URL="${OPUS_BASE_URL%/}"; BASE_URL="${BASE_URL%/v1}"
        MODEL_ARGS+=(--base-url "$BASE_URL")
      fi
      unset CLAUDE_FORCE_OAUTH
    fi
    ;;
  sol[1-9]|sol[1-9][0-9])
    FAMILY=sol; AGENT=codex; MODEL="${SOL_MODEL:-gpt-6.1-sol}"
    if [[ "$AUTH_MODE" == subscription ]]; then
      # Harbor 把 ~/.codex/auth.json（或 CODEX_AUTH_JSON_PATH 指的文件）拷进容器。
      if [[ -n "${CODEX_AUTH_JSON_PATH:-}" ]]; then
        [[ -f "$CODEX_AUTH_JSON_PATH" ]] || { echo "CODEX_AUTH_JSON_PATH 指向的文件不存在" >&2; exit 2; }
      else
        [[ -f "$HOME/.codex/auth.json" ]] || { echo "订阅模式需要本机已登录 Codex（~/.codex/auth.json），先运行 'codex login'" >&2; exit 2; }
        export CODEX_FORCE_AUTH_JSON=1
      fi
      unset OPENAI_API_KEY CODEX_API_KEY OPENAI_BASE_URL SOL_API_KEY SOL_BASE_URL
      MODEL_ARGS=()
      HARBOR_MODEL="openai/$MODEL"
    else
      if [[ -n "${SOL_API_KEY:-}" ]]; then KEY_NAME=SOL_API_KEY
      elif [[ -n "${OPENAI_API_KEY:-}" ]]; then KEY_NAME=OPENAI_API_KEY
      else echo "设置 SOL_API_KEY（或 OPENAI_API_KEY）；用订阅登录请设 AUTH_MODE=subscription" >&2; exit 2; fi
      MODEL_ARGS=(--api-key-name "$KEY_NAME")
      if [[ -n "${SOL_BASE_URL:-}" ]]; then
        BASE_URL="$SOL_BASE_URL"
        MODEL_ARGS+=(--base-url "$BASE_URL" --api-format openai_responses)
      fi
      unset CODEX_FORCE_AUTH_JSON CODEX_AUTH_JSON_PATH
    fi
    ;;
  *) echo "未知阶段：$STAGE（oracle、nop、qwenN、opusN、solN）" >&2; exit 2 ;;
esac
HARBOR_MODEL="${HARBOR_MODEL:-$MODEL}"
[[ "$AGENT" == oracle || "$AGENT" == nop ]] && AUTH_MODE=none

# ---- Harbor 与 Docker --------------------------------------------------------
HARBOR_BIN="${HARBOR_BIN:-$(command -v harbor || true)}"
[[ -n "$HARBOR_BIN" && -x "$HARBOR_BIN" ]] || { echo "找不到 harbor；装 harbor==$REQUIRED_HARBOR，或用 HARBOR_BIN 指向它" >&2; exit 2; }
HARBOR_VERSION="$("$HARBOR_BIN" --version 2>/dev/null | tail -1 | tr -d '[:space:]' || true)"
if [[ "$HARBOR_VERSION" != "$REQUIRED_HARBOR" ]]; then
  echo "提示：harbor 版本是 '${HARBOR_VERSION:-未知}'，这些题包按 $REQUIRED_HARBOR 验证" >&2
fi
# harbor 所在的 Python，用来算 Harbor 自己的题包哈希（与 result.json 的 task_checksum 同一算法）。
HARBOR_PY="${HARBOR_PYTHON:-}"
if [[ -z "$HARBOR_PY" ]]; then
  shebang="$(head -1 "$HARBOR_BIN" 2>/dev/null || true)"
  if [[ "$shebang" == '#!'*python* ]]; then HARBOR_PY="${shebang#\#!}"; HARBOR_PY="${HARBOR_PY%% *}"; fi
fi
docker info >/dev/null 2>&1 || { echo "Docker 不可用（docker info 失败）" >&2; exit 2; }
# LiteLLM 启动时会去 GitHub 拉模型价目表，拉不到要等几十秒；用 Harbor 自带的那份。
export LITELLM_LOCAL_MODEL_COST_MAP="${LITELLM_LOCAL_MODEL_COST_MAP:-True}"
# 没有 buildx 插件时 Compose 默认的 Bake 构建会直接失败，改用经典构建器，产出的镜像相同。
if ! docker buildx version >/dev/null 2>&1; then export COMPOSE_BAKE=false; fi

# ---- 输出目录 ----------------------------------------------------------------
OUT="$ROLLOUTS/$TASK_ID/$STAGE"
if [[ -e "$OUT" ]] && [[ -n "$(ls -A "$OUT" 2>/dev/null)" ]]; then
  echo "$OUT 已存在且非空，不覆盖已交付的运行。另选阶段号，或用 ROLLOUTS_DIR=<新目录> 把这一组新运行写到别处" >&2
  exit 3
fi
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
JOB="$TASK_ID-$STAGE-$STAMP"

# ---- 可选换源：只在设置了变量时生效，默认用题包 Dockerfile 自带的公网值 ----------------
OVERLAY_ARGS=()
if [[ -n "${BASE_IMAGE:-}${PIP_INDEX_URL:-}${PIP_TRUSTED_HOST:-}" ]]; then
  rc=0; python3 -I "$HERE/rollout_manifest.py" overlay "$OUT/build-args.compose.yaml" --harbor-python "$HARBOR_PY" || rc=$?
  if [[ "$rc" -eq 0 ]]; then OVERLAY_ARGS=(--extra-docker-compose "$OUT/build-args.compose.yaml")
  elif [[ "$rc" -ne 10 ]]; then echo "写构建参数覆盖文件失败" >&2; exit 2; fi
fi

RUN_EFFORT=""; [[ -z "$MODEL" ]] || RUN_EFFORT="$EFFORT"
python3 -I "$HERE/rollout_manifest.py" start "$OUT/manifest.json" \
  --task "$TASK" --root "$ROOT" --stage "$STAGE" --family "$FAMILY" --agent "$AGENT" \
  --model "$MODEL" --harbor-model "$HARBOR_MODEL" --effort "$RUN_EFFORT" \
  --auth-mode "$AUTH_MODE" --base-url "$BASE_URL" --api-key-name "$KEY_NAME" \
  --harbor-version "$HARBOR_VERSION" --harbor-python "$HARBOR_PY" --job "$JOB"

CMD=("$HARBOR_BIN" run -y -p "$TASK" -a "$AGENT")
if [[ -n "$MODEL" ]]; then CMD+=(-m "$HARBOR_MODEL" "${MODEL_ARGS[@]}" --effort "$EFFORT"); fi
CMD+=(--agent-setup-timeout-multiplier 3 --environment-build-timeout-multiplier 4)
CMD+=("${OVERLAY_ARGS[@]}" -o "$OUT/jobs" --job-name "$JOB" "${EXTRA_ARGS[@]}")

{
  printf 'Task: tasks/%s\n' "${TASK#"$ROOT"/tasks/}"
  printf 'Stage: %s\nModel: %s\nEffort: %s\nAuth: %s\nHarbor: %s\n' \
    "$STAGE" "${MODEL:-none}" "${RUN_EFFORT:-none}" "$AUTH_MODE" "${HARBOR_VERSION:-unknown}"
  printf 'Command: harbor'; printf ' %q' "${CMD[@]:1}" | sed "s#$ROOT/##g"; printf '\n'
} | tee "$OUT/launch.txt"

set +e
"${CMD[@]}" >"$OUT/harbor.log" 2>&1
STATUS=$?
set -e
printf '%s\n' "$STATUS" > "$OUT/exit-code.txt"

TRIAL_RC=0
python3 -I "$HERE/rollout_manifest.py" finish "$OUT/manifest.json" --exit-code "$STATUS" || TRIAL_RC=$?

# 运行记录里不留本机绝对路径：交付目录内的路径改成相对路径。
python3 -I "$HERE/rollout_manifest.py" relativize "$OUT" --root "$ROOT" --harbor-bin "$HARBOR_BIN" || true

if [[ "$STATUS" -ne 0 ]]; then
  echo "harbor 退出码 $STATUS，见 ${OUT#"$ROOT"/}/harbor.log" >&2
  exit "$STATUS"
fi
# harbor 在 trial 抛异常时也返回 0；没有有效 reward 的运行用退出码 4 报出来。
if [[ "$TRIAL_RC" -ne 0 ]]; then
  echo "运行没有得到有效 reward，见 ${OUT#"$ROOT"/}/jobs/" >&2
  exit 4
fi
echo "完成：${OUT#"$ROOT"/}"
