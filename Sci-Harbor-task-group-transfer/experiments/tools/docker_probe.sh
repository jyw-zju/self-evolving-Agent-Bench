#!/usr/bin/env bash
# Is the docker daemon able to write a layer, reliably?
#
# The fault this guards against (D-82) is intermittent, so one passing build
# proves little: PROBE_N builds (default 3) must all pass. Exit 0: all passed.
# Exit 75: a build returned an I/O error. Exit 1: another build failure, which
# this probe does not judge. Exit 76: the default address pools are used up, so
# `docker compose up` cannot create a network (D-559); no build is tried.
set -uo pipefail
dir="$(mktemp -d)" || exit 1
trap 'rm -rf -- "$dir"' EXIT
probe_id="$(basename "$dir")"
net="tb-eval-probe-$probe_id"
if net_out="$(docker network create "$net" 2>&1)"; then
  docker network rm "$net" >/dev/null 2>&1 || exit 1
elif grep -qi 'address pools' <<<"$net_out"; then
  echo "Docker network address pools exhausted" >&2
  exit 76
else
  printf '%s\n' "$net_out" >&2
  exit 1
fi
n="${PROBE_N:-3}"
for ((i = 1; i <= n; i++)); do
  tag="tb-eval-probe:$probe_id-$i"
  printf 'FROM python:3.12-slim\nRUN echo %s-%s > /p\n' "$$" "$i" > "$dir/Dockerfile"
  out="$(timeout 120 docker build --no-cache -q -t "$tag" "$dir" 2>&1)"; rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "$out" | tail -1 | cut -c1-200 >&2
    if grep -qiE 'input/output error|Errno 5' <<<"$out"; then exit 75; fi
    exit 1
  fi
  docker rmi -f "$tag" >/dev/null 2>&1
done
exit 0
