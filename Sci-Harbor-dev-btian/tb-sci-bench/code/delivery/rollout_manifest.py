#!/usr/bin/env python3
"""rollout.sh 的辅助程序（只用标准库）。

  rollout_manifest.py overlay <out.yaml>
      把 BASE_IMAGE / PIP_INDEX_URL / PIP_TRUSTED_HOST 中已设置的变量写成一个
      Compose 覆盖文件，经 `harbor run --extra-docker-compose` 作为解题镜像的构建参数。
  rollout_manifest.py start <manifest.json> --task ... [其余见 --help]
      运行前写 manifest：模型、强度、认证方式、Harbor 版本、题包哈希、开始时间。
  rollout_manifest.py finish <manifest.json> --exit-code N
      运行后补上 trial 结果：trial id、实际模型、智能体版本、reward、结束时间。
  rollout_manifest.py relativize <stage-dir> --root <delivery-root>
      把运行记录里指向本交付目录的绝对路径改成相对路径。

manifest 只记密钥所在的环境变量名，从不记密钥的值。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

MIRROR_VARS = ("BASE_IMAGE", "PIP_INDEX_URL", "PIP_TRUSTED_HOST")


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def files_sha256(task: Path) -> str:
    """题包全部文件（相对路径 + 字节）的 sha256；不计 __pycache__ 与 .pyc。"""
    h = hashlib.sha256()
    for p in sorted(task.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            h.update(p.relative_to(task).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def harbor_checksum(task: Path, python: str) -> str | None:
    """Harbor 自己的题包哈希，与 trial result.json 的 task_checksum 同一算法。"""
    for py in [python, sys.executable]:
        if not py:
            continue
        try:
            out = subprocess.run(
                [py, "-I", "-W", "ignore", "-c",
                 "import sys;from harbor.models.task.task import Task;print(Task(sys.argv[1]).checksum)",
                 str(task)], capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip().splitlines()[-1]
    return None


def task_info(task: Path) -> dict:
    text = (task / "task.toml").read_text(encoding="utf-8")
    try:
        import tomllib
        cfg = tomllib.loads(text)
        return {"name": cfg.get("task", {}).get("name"), "version": cfg.get("task", {}).get("version")}
    except Exception:  # noqa: BLE001  tomllib 缺失（Python < 3.11）时退回正则
        name = re.search(r'^name\s*=\s*"([^"]+)"', text, re.M)
        ver = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
        return {"name": name and name.group(1), "version": ver and ver.group(1)}


def docker_version() -> str | None:
    try:
        out = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def harbor_forwards_build_args(python: str) -> bool:
    """这份 Harbor 的 Compose 构建模板是否已经自己转发这三个构建参数。

    官方 Harbor 0.25.0 的模板不转发，要靠 --extra-docker-compose 覆盖文件；有的安装
    改过模板、直接从进程环境转发，这时再加覆盖文件就是多余的（而且会让 Harbor 把
    环境当成「任务自带 Compose」处理）。"""
    if not python:
        return False
    try:
        out = subprocess.run([python, "-I", "-c", "import harbor,os;print(os.path.dirname(harbor.__file__))"],
                             capture_output=True, text=True, timeout=60)
        tpl = Path(out.stdout.strip()) / "environments" / "docker" / "docker-compose-build.yaml"
        text = tpl.read_text(encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired):
        return False
    return all(re.search(rf"^\s*-\s*{k}\s*$", text, re.M) for k in MIRROR_VARS)


def cmd_overlay(args) -> int:
    if harbor_forwards_build_args(args.harbor_python):
        print("build-args: 这份 Harbor 自己从环境转发构建参数，不加覆盖文件")
        return 10
    build_args = {k: os.environ[k] for k in MIRROR_VARS if os.environ.get(k)}
    # JSON 字符串也是合法的 YAML 标量；$ 写成 $$，免得 Compose 当成变量插值。
    lines = ["# rollout.sh 生成：只覆盖解题镜像的构建参数，题包本身不变", "services:", "  main:",
             "    build:", "      args:"]
    for k, v in build_args.items():
        lines.append(f"        {k}: {json.dumps(v.replace('$', '$$'))}")
    Path(args.path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


def cmd_start(args) -> int:
    task = Path(args.task).resolve()
    root = Path(args.root).resolve()
    info = task_info(task)
    manifest = {
        "task_id": task.name,
        "task_path": task.relative_to(root).as_posix() if task.is_relative_to(root) else task.name,
        "task_name": info["name"],
        "task_version": info["version"],
        "stage": args.stage,
        "family": args.family,
        "agent": args.agent,
        "agent_model_name": args.model or None,
        "harbor_model_arg": args.harbor_model or None,
        "reasoning_effort": args.effort or None,
        "auth_mode": args.auth_mode,
        "base_url": args.base_url or None,
        "api_key_env": args.api_key_name or None,
        "harbor_version": args.harbor_version or None,
        "docker_server_version": docker_version(),
        "job_name": args.job,
        "task_checksum": harbor_checksum(task, args.harbor_python),
        "task_files_sha256": files_sha256(task),
        "build_arg_overrides": {k: os.environ[k] for k in MIRROR_VARS if os.environ.get(k)},
        "started_at": now(),
        "finished_at": None,
        "exit_code": None,
        "trial": None,
    }
    Path(args.manifest).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
    return 0


def trial_dirs(stage_dir: Path) -> list[Path]:
    return sorted(p.parent for p in stage_dir.glob("jobs/*/*/result.json"))


def cmd_finish(args) -> int:
    path = Path(args.manifest)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["finished_at"] = now()
    manifest["exit_code"] = args.exit_code
    trials = []
    for trial in trial_dirs(path.parent):
        try:
            res = json.loads((trial / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            trials.append({"trial_dir": trial.name, "error": "result.json unreadable"})
            continue
        agent = res.get("agent_info") or {}
        model = agent.get("model_info") or {}
        exc = res.get("exception_info")
        rewards = (res.get("verifier_result") or {}).get("rewards")
        trials.append({
            "trial_dir": trial.name,
            "trial_id": res.get("id"),
            "task_checksum": res.get("task_checksum"),
            "agent": agent.get("name"),
            "agent_version": agent.get("version"),
            "model_name": model.get("name"),
            "model_provider": model.get("provider"),
            "reasoning_effort": (((res.get("config") or {}).get("agent") or {}).get("kwargs") or {})
            .get("reasoning_effort"),
            "rewards": rewards,
            "exception": (exc.get("exception_type") or exc.get("type") or str(exc)[:200])
            if isinstance(exc, dict) else exc,
            "started_at": res.get("started_at"),
            "finished_at": res.get("finished_at"),
        })
    manifest["trial"] = trials[0] if len(trials) == 1 else (trials or None)
    if trials and manifest.get("task_checksum"):
        manifest["checksum_matches_trial"] = all(
            t.get("task_checksum") == manifest["task_checksum"] for t in trials)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not trials:
        print("结果：没有 trial 的 result.json")
        return 4
    bad = 0
    for t in trials:
        reward = (t.get("rewards") or {}).get("reward") if isinstance(t.get("rewards"), dict) else None
        if t.get("exception") or reward is None:
            bad += 1
            print(f"结果：{t.get('trial_dir')} 没有有效 reward（异常：{t.get('exception') or '无'}；"
                  f"详情见 trial 目录的 exception.txt / trial.log）")
        else:
            print(f"结果：{t.get('trial_dir')} reward = {reward}，模型 = {t.get('model_name') or '无'}")
    return 4 if bad else 0


def cmd_relativize(args) -> int:
    root = str(Path(args.root).resolve())
    stage = Path(args.stage_dir)
    subs = [("file://" + root + "/", ""), (root + "/", ""), (root, ".")]
    if args.harbor_bin:
        env_dir = str(Path(args.harbor_bin).resolve().parent.parent)
        subs.append((env_dir, "<harbor-env>"))
    home = os.path.expanduser("~")
    if home and home != "/":
        subs.append((home + "/", "~/"))
    changed = 0
    for p in sorted(stage.rglob("*")):
        if not p.is_file() or p.is_symlink() or p.stat().st_size > 200 * 1024 * 1024:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new = text
        for old, rep in subs:
            new = new.replace(old, rep)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed += 1
    print(f"relativize: {changed} file(s) rewritten")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("overlay")
    o.add_argument("path")
    o.add_argument("--harbor-python", default="")
    s = sub.add_parser("start")
    s.add_argument("manifest")
    for name in ("task", "root", "stage", "family", "agent", "model", "harbor-model", "effort",
                 "auth-mode", "base-url", "api-key-name", "harbor-version", "harbor-python", "job"):
        s.add_argument(f"--{name}", default="")
    f = sub.add_parser("finish")
    f.add_argument("manifest")
    f.add_argument("--exit-code", type=int, required=True)
    r = sub.add_parser("relativize")
    r.add_argument("stage_dir")
    r.add_argument("--root", required=True)
    r.add_argument("--harbor-bin", default="")
    args = ap.parse_args()
    return {"overlay": cmd_overlay, "start": cmd_start, "finish": cmd_finish,
            "relativize": cmd_relativize}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
