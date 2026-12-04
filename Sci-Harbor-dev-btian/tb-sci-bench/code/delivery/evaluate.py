#!/usr/bin/env python3
"""从交付目录复算每题的 pass@k 与金银铜判定、整批 p3 / p4（只用标准库）。

只读本交付目录里的两样东西：
  metadata/<task_id>.json          出题方记下的判定与逐次运行明细（用来对账）
  rollouts/<task_id>/<阶段>/jobs/   每次运行的 Harbor 产物（result.json 等，用来复算）
不读别的账本，也不联网。tasks/<…>/<task_id>/authoring/authoring_note.md 只用来确认
p_corr_human 的佐证文件在不在。

口径（数据需求 §2）：
  一次运行的 n、c      有效运行数、其中完整成功（reward ≥ 判定阈值，默认 1.0）的次数
  pass@k               1 − C(n−c, k) / C(n, k)，无偏估计；n < k 记「待补」
  pass@k.avg           c / n（同样要求 n ≥ k）
  正确性               p_corr_pass_any（强模型至少一次完整成功）或 p_corr_human
  金   qwen pass@4.avg ≤ 0.5，且某个强模型 pass@4.avg ≤ 0.5
  银   某个强模型 pass@4 > qwen pass@4；整批 p3 = 强模型.pass@4.avg − qwen.pass@4.avg > 0.5
  铜   qwen 八次成功率 0 < c/n < 0.6（全 0 是死题，不算）；整批 p4 = qwen.pass@8 − qwen.pass@1 > 0.4
  强模型 = Opus 5.5（opusN）、GPT-6.1 sol（solN）；qwen = qwenN。oracle、nop 不计入样本。

有效运行（与出题方判分口径一致）：Harbor 正常结束、没有异常；verifier 给出 [0, 1]
内的有限 reward；判分器没有崩溃；题目声明的产物都收集到了（nop 例外）。同一 trial
只计一次；与本题多数运行的题包哈希不同的运行不计入，单独列出。

用法:
  evaluate.py                          全部题目，打印表格与对账结果
  evaluate.py --task <task_id> ...     只看这几道题（整批指标也只算这几道）
  evaluate.py --json out.json          另把完整结果写成 JSON（`--json -` 只打印 JSON）
  evaluate.py --rollouts <目录>        复算另一组运行（例如用 ROLLOUTS_DIR 新跑的一组）
退出码：0 复算与 metadata 一致；1 有对不上的地方（逐条列出）；2 用法或输入错误。
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from math import comb
from pathlib import Path

FAMILIES = {"qwen": "Qwen", "opus": "Opus 5.5", "sol": "GPT-6.1 sol"}
STRONG = ("opus", "sol")
STAGE_RE = re.compile(r"^(qwen|opus|sol)(\d+)$")
REF_RE = re.compile(r"^(oracle\d*|nop)$")
STANDARDS = (("gold", "金"), ("silver", "银"), ("bronze", "铜"))
EPS = 1e-9


# ---------------------------------------------------------------- 读运行 ----

def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def finite(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        v = float(value.strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def scorer_crashed(trial: Path) -> bool:
    """reward 0 却没有 details.json、输出里有 Traceback：是判分器崩了，不是做错。"""
    verifier = trial / "verifier"
    if (verifier / "details.json").is_file():
        return False
    for name in ("test-stdout.txt", "score.log"):
        p = verifier / name
        if p.is_file() and "Traceback (most recent call last)" in p.read_text(errors="ignore"):
            return True
    return False


def artifacts_ok(trial: Path) -> tuple[bool, str]:
    entries = load_json(trial / "artifacts" / "manifest.json")
    if entries is None:
        return False, "artifacts/manifest.json 缺失或读不了"
    if not isinstance(entries, list) or not entries:
        return False, "artifacts/manifest.json 为空"
    bad = [e for e in entries if str(e.get("status", "")).lower() not in {"ok", "success", ""}]
    if bad:
        return False, "产物收集失败：" + ", ".join(str(e.get("source", "?")) for e in bad[:3])
    return True, ""


def assess(trial: Path, stage: str, threshold: float) -> dict:
    run = {"stage": stage, "trial_dir": trial.name, "status": "undetermined", "reason": "",
           "trial_id": None, "task_checksum": None, "model": None, "reward": None,
           "complete_success": None}
    res = load_json(trial / "result.json")
    if not isinstance(res, dict):
        run["reason"] = "result.json 缺失或读不了"
        return run
    run["trial_id"] = str(res.get("id") or res.get("trial_name") or trial.name)
    run["task_checksum"] = res.get("task_checksum")
    model_info = (res.get("agent_info") or {}).get("model_info") or {}
    run["model"] = model_info.get("name") or ((res.get("config") or {}).get("agent") or {}).get("model_name")
    run["reasoning_effort"] = ((((res.get("config") or {}).get("agent") or {}).get("kwargs") or {})
                               .get("reasoning_effort"))
    exc = res.get("exception_info")
    if exc:
        kind = (exc.get("exception_type") or exc.get("type") or exc.get("message")) if isinstance(exc, dict) else exc
        run.update(status="invalid", reason=f"运行抛出异常：{str(kind)[:120]}")
        return run
    rewards = (res.get("verifier_result") or {}).get("rewards")
    if not isinstance(rewards, dict) or rewards.get("reward") is None:
        run["reason"] = "verifier 没有给出 reward"
        return run
    reward = finite(rewards.get("reward"))
    if reward is None or not (0.0 <= reward <= 1.0):
        run.update(status="invalid", reason=f"reward 不是 [0, 1] 内的有限数：{rewards.get('reward')!r}")
        return run
    run["reward"] = reward
    if reward == 0.0 and scorer_crashed(trial):
        run.update(status="invalid", reason="判分器崩溃，reward 0 是 test.sh 的兜底值")
        return run
    ok, why = artifacts_ok(trial)
    if not ok and stage != "nop":
        run.update(status="invalid", reason=why)
        return run
    cs = finite(rewards.get("complete_success"))
    run["status"] = "valid"
    run["complete_success"] = int(cs == 1.0) if cs is not None else int(reward >= threshold - EPS)
    return run


def scan_rollouts(task_dir: Path, threshold: float) -> tuple[list[dict], list[str]]:
    runs, other = [], []
    if not task_dir.is_dir():
        return runs, other
    for stage_dir in sorted(task_dir.iterdir()):
        if not stage_dir.is_dir():
            continue
        stage = stage_dir.name
        if not (STAGE_RE.match(stage) or REF_RE.match(stage)):
            other.append(stage)
            continue
        trials = sorted(p.parent for p in stage_dir.glob("jobs/*/*/result.json"))
        if not trials:
            runs.append({"stage": stage, "status": "undetermined", "reason": "没有 trial 的 result.json",
                         "trial_id": None, "task_checksum": None, "model": None, "reward": None,
                         "complete_success": None, "trial_dir": None})
        for trial in trials:
            run = assess(trial, stage, threshold)
            run["path"] = trial.relative_to(task_dir.parent.parent).as_posix() \
                if trial.is_relative_to(task_dir.parent.parent) else str(trial)
            runs.append(run)
    return runs, other


# ---------------------------------------------------------------- 指标 ------

def pass_at(n: int, c: int, k: int) -> float | None:
    return None if n < k else 1.0 - comb(n - c, k) / comb(n, k)


def avg_at(n: int, c: int, k: int) -> float | None:
    return None if n < k else c / n


def metrics(n: int, c: int) -> dict:
    return {"n": n, "c": c, "pass@1": pass_at(n, c, 1), "pass@4": pass_at(n, c, 4),
            "pass@8": pass_at(n, c, 8), "pass@4.avg": avg_at(n, c, 4)}


def judge(fams: dict) -> dict:
    """难度条款，与出题方 metadata 的写法一致（不含正确性；正确性另算）。"""
    q = fams.get("qwen")
    strong = {f: fams[f] for f in STRONG if f in fams}

    def strong_clause(test):
        hits, pending = [], False
        for f, m in strong.items():
            r = test(m)
            if r is None:
                pending = True
            elif r:
                hits.append(FAMILIES[f])
        if hits:
            return "满足", hits
        return ("待补" if pending or not strong else "不满足"), []

    out = {}
    if q is None or q["pass@4.avg"] is None:
        out["gold"] = ("待补", [])
    elif q["pass@4.avg"] > 0.5:
        out["gold"] = ("不满足", [])
    else:
        out["gold"] = strong_clause(lambda m: None if m["pass@4.avg"] is None else m["pass@4.avg"] <= 0.5)
    if q is None or q["pass@4"] is None:
        out["silver"] = ("待补", [])
    else:
        out["silver"] = strong_clause(lambda m: None if m["pass@4"] is None else m["pass@4"] > q["pass@4"] + EPS)
    # bronze (revision 42): the success rate with the non-zero clause; an all-zero
    # task is a dead task, not a bronze one (§2.3 of the data requirement).
    if q is None or q["pass@8"] is None:
        out["bronze"] = ("待补", [])
    elif q["c"] == 0:
        out["bronze"] = ("不满足", ["Qwen 八次全 0，属死题"])
    else:
        out["bronze"] = ("满足" if q["c"] / q["n"] < 0.6 else "不满足", [])
    return out


def standard_label(verdicts: dict) -> str:
    hits = [k for k, _ in STANDARDS if verdicts[k][0] == "满足"]
    if hits:
        return "+".join(hits)
    return "待补" if any(v[0] == "待补" for v in verdicts.values()) else "none"


# ---------------------------------------------------------------- 单题 ------

def find_pack(root: Path, task_id: str) -> Path | None:
    hits = [p for p in (root / "tasks").glob(f"*/*/{task_id}") if (p / "task.toml").is_file()]
    return hits[0] if len(hits) == 1 else None


def evaluate_task(task_id: str, root: Path, rollouts: Path, meta: dict | None) -> dict:
    threshold = finite(((meta or {}).get("test_config") or {}).get("pass_threshold")) or 1.0
    runs, other_dirs = scan_rollouts(rollouts / task_id, threshold)
    notes: list[str] = []

    # 统计单位是同一份题包字节：以 metadata 记的哈希为准，没有就取有效运行里最多的那个。
    meta_sums = Counter(r.get("task_checksum") for rows in ((meta or {}).get("runs") or {}).values()
                        for r in rows if r.get("task_checksum"))
    run_sums = Counter(r["task_checksum"] for r in runs if r["status"] == "valid" and r["task_checksum"])
    ref_sum = (meta_sums or run_sums).most_common(1)[0][0] if (meta_sums or run_sums) else None
    if len(meta_sums) > 1:
        notes.append(f"metadata 里的运行来自 {len(meta_sums)} 个不同的题包哈希")

    seen: set[str] = set()
    samples: dict[str, list[dict]] = {}
    excluded: list[dict] = []
    for r in runs:
        m = STAGE_RE.match(r["stage"])
        if not m:
            continue
        fam = m.group(1)
        if r["status"] != "valid":
            excluded.append({**r, "why": f"{r['status']}：{r['reason']}"})
            continue
        if r["trial_id"] in seen:
            excluded.append({**r, "why": "trial id 重复"})
            continue
        seen.add(r["trial_id"])
        if ref_sum and r["task_checksum"] != ref_sum:
            excluded.append({**r, "why": f"题包哈希 {str(r['task_checksum'])[:12]} 与本题 {ref_sum[:12]} 不同"})
            continue
        samples.setdefault(fam, []).append(r)

    fams: dict[str, dict] = {}
    models: dict[str, str] = {}
    for fam, rows in samples.items():
        by_model = Counter(r["model"] for r in rows)
        model, _ = by_model.most_common(1)[0]
        if len(by_model) > 1:
            for r in rows:
                if r["model"] != model:
                    excluded.append({**r, "why": f"同一家族里模型名不同（{r['model']} ≠ {model}）"})
            rows = [r for r in rows if r["model"] == model]
        efforts = {r.get("reasoning_effort") for r in rows}
        if efforts - {"max"}:
            notes.append(f"{fam} 有强度不是 max 的运行：{sorted(map(str, efforts))}")
        models[fam] = model
        fams[fam] = metrics(len(rows), sum(r["complete_success"] for r in rows))

    verdicts = judge(fams)
    strong_seen = [f for f in STRONG if f in fams]
    pass_any = True if any(fams[f]["c"] > 0 for f in strong_seen) else (False if strong_seen else None)
    pack = find_pack(root, task_id)
    note_file = pack / "authoring" / "authoring_note.md" if pack else None
    human_names = ("authoring_note.md", "human_authoring.md", "human_gt.md", "human_review.md")
    human_missing = [n for n in human_names if not (pack and (pack / "authoring" / n).is_file()
                                                    and (pack / "authoring" / n).stat().st_size > 0)]
    human_file = not human_missing
    human_meta = bool(((meta or {}).get("human_records") or {}).get("authoring_note.md"))
    if pass_any:
        correctness = "满足（p_corr_pass_any）"
    elif human_file:
        correctness = "满足（p_corr_human：authoring_note.md 与三份 human_*.md 齐备）"
    elif pass_any is None:
        correctness = "待补（还没有强模型运行）"
    else:
        correctness = "不满足（强模型没有完整成功，且缺 " + "、".join(human_missing) + "）"
    correct_ok = bool(pass_any or human_file)

    refs = [r for r in runs if REF_RE.match(r["stage"])]
    ref_summary = [{"stage": r["stage"], "status": r["status"], "reward": r["reward"], "reason": r["reason"]}
                   for r in refs]

    result = {
        "task_id": task_id,
        "pack": pack.relative_to(root).as_posix() if pack else None,
        "task_checksum": ref_sum,
        "pass_threshold": threshold,
        "models": models,
        "metrics": fams,
        "standards": {k: {"verdict": v[0], "strong_models": v[1]} for k, v in verdicts.items()},
        "standard_by_difficulty": standard_label(verdicts),
        "p_corr_pass_any": pass_any,
        "p_corr_human_file": human_file,
        "correctness": correctness,
        "standard": standard_label(verdicts) if correct_ok else
        ("待补" if pass_any is None else "none"),
        "runs": [{k: r.get(k) for k in ("stage", "trial_id", "model", "reward", "complete_success",
                                        "status", "reason", "task_checksum", "path")} for r in runs],
        "excluded": [{"stage": r["stage"], "trial_id": r.get("trial_id"), "why": r["why"]} for r in excluded],
        "reference_runs": ref_summary,
        "other_dirs": other_dirs,
        "notes": notes,
        "mismatches": [],
    }
    if human_meta != human_file and meta is not None:
        result["mismatches"].append(
            f"human_records.authoring_note.md 记 {human_meta}，题包里{'有' if human_file else '没有'}这个文件")
    if meta is not None:
        result["mismatches"] += compare(result, meta, runs)
    return result


def close(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= 1e-9


def compare(res: dict, meta: dict, runs: list[dict]) -> list[str]:
    out = []
    mm = meta.get("metrics") or {}
    for fam in sorted(set(mm) | set(res["metrics"])):
        a, b = res["metrics"].get(fam), mm.get(fam)
        if a is None or b is None:
            out.append(f"{fam}：metadata {'有' if b else '没有'}指标，复算{'有' if a else '没有'}")
            continue
        for key in ("n", "c", "pass@1", "pass@4", "pass@8", "pass@4.avg"):
            if not close(a.get(key), b.get(key)):
                out.append(f"{fam} {key}：metadata = {b.get(key)}，复算 = {a.get(key)}")
    ms = meta.get("standards") or {}
    for key, zh in STANDARDS:
        mv = (ms.get(key) or {}).get("verdict")
        rv = res["standards"][key]["verdict"]
        if mv != rv:
            out.append(f"{zh}标准：metadata = {mv}，复算 = {rv}")
        mw = sorted((ms.get(key) or {}).get("strong_models") or [])
        if mv == rv and mw != sorted(res["standards"][key]["strong_models"]):
            out.append(f"{zh}标准的强模型：metadata = {mw}，复算 = {res['standards'][key]['strong_models']}")
    if meta.get("standard") != res["standard_by_difficulty"]:
        out.append(f"standard：metadata = {meta.get('standard')}，复算 = {res['standard_by_difficulty']}")
    if meta.get("p_corr_pass_any") != res["p_corr_pass_any"]:
        out.append(f"p_corr_pass_any：metadata = {meta.get('p_corr_pass_any')}，复算 = {res['p_corr_pass_any']}")
    # 逐次运行：metadata 的每一行都要在 rollouts 里找到同一个 trial，结果相同。
    by_trial = {r["trial_id"]: r for r in runs if r.get("trial_id")}
    meta_ids = set()
    n_invalid_meta = 0
    for rows in (meta.get("runs") or {}).values():
        for row in rows:
            tid = row.get("trial_id")
            meta_ids.add(tid)
            r = by_trial.get(tid)
            if r is None:
                # 无效运行（如 API 报错后重跑）放在 rollouts/<task>/invalid/，不计入 pass@k，这里不逐条找。
                if (row.get("status") or "") == "invalid":
                    n_invalid_meta += 1
                    continue
                out.append(f"metadata 记的运行 {row.get('stage')}（trial {str(tid)[:8]}）在 rollouts/ 里找不到")
                continue
            if r["stage"] != row.get("stage"):
                out.append(f"trial {str(tid)[:8]}：metadata 记为 {row.get('stage')}，rollouts 里在 {r['stage']}")
            if (row.get("status") or "") != r["status"]:
                out.append(f"{r['stage']}：metadata 记 status = {row.get('status')}，复算 = {r['status']}")
            cs = row.get("complete_success")
            if cs not in (None, "") and r["complete_success"] is not None and int(cs) != r["complete_success"]:
                out.append(f"{r['stage']}：metadata 记 complete_success = {cs}，复算 = {r['complete_success']}")
    for r in runs:
        if STAGE_RE.match(r["stage"]) and r.get("trial_id") and r["trial_id"] not in meta_ids:
            out.append(f"rollouts 里的 {r['stage']}（trial {r['trial_id'][:8]}）metadata 没有记")
    declared = (meta.get("invalid_runs") or {}).get("count")
    if declared is not None and declared != n_invalid_meta:
        out.append(f"无效运行：metadata.invalid_runs 记 {declared} 次，runs 里标 invalid 的 {n_invalid_meta} 次")
    return out


# ---------------------------------------------------------------- 整批 ------

def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def batch(results: list[dict]) -> dict:
    out: dict = {"tasks": len(results)}
    q = [r["metrics"].get("qwen") or {} for r in results]
    for fam in STRONG:
        s = [r["metrics"].get(fam) or {} for r in results]
        for key, label in (("pass@4.avg", "p3"), ("pass@4", "p3[pass@4]")):
            pairs = [(a.get(key), b.get(key)) for a, b in zip(s, q)
                     if a.get(key) is not None and b.get(key) is not None]
            out[f"{label}[{FAMILIES[fam]}]"] = (mean([a for a, _ in pairs]) - mean([b for _, b in pairs])
                                                if pairs else None)
            out[f"{label}[{FAMILIES[fam]}].tasks"] = len(pairs)
    pairs = [(m.get("pass@8"), m.get("pass@1")) for m in q
             if m.get("pass@8") is not None and m.get("pass@1") is not None]
    out["p4"] = mean([a for a, _ in pairs]) - mean([b for _, b in pairs]) if pairs else None
    out["p4.tasks"] = len(pairs)
    return out


# ---------------------------------------------------------------- 输出 ------

def fmt(v, n=None, k=None) -> str:
    if v is None:
        return f"待补 {n}/{k}" if n is not None else "待补"
    return f"{v:.3f}"


def print_report(results: list[dict], b: dict) -> None:
    print(f"{'task':<24}{'模型':<14}{'n':>3}{'c':>3}  {'pass@1':<10}{'pass@4':<10}{'pass@8':<10}{'pass@4.avg':<10}")
    for r in results:
        for fam in ("qwen", "opus", "sol"):
            m = r["metrics"].get(fam)
            if not m:
                continue
            print(f"{r['task_id'][:23]:<24}{(r['models'].get(fam) or fam)[:13]:<14}{m['n']:>3}{m['c']:>3}  "
                  f"{fmt(m['pass@1'], m['n'], 1):<10}{fmt(m['pass@4'], m['n'], 4):<10}"
                  f"{fmt(m['pass@8'], m['n'], 8):<10}{fmt(m['pass@4.avg'], m['n'], 4):<10}")
    print()
    for r in results:
        print(f"== {r['task_id']}  题包哈希 {str(r['task_checksum'])[:12]}  判定阈值 reward ≥ {r['pass_threshold']}")
        print(f"   正确性：{r['correctness']}")
        for key, zh in STANDARDS:
            st = r["standards"][key]
            who = f"（{'、'.join(st['strong_models'])}）" if st["strong_models"] else ""
            print(f"   {zh}：{st['verdict']}{who}")
        print(f"   standard：{r['standard']}（只看难度条款：{r['standard_by_difficulty']}）")
        refs = r["reference_runs"]
        if refs:
            print("   参考解 / 空提交：" + "；".join(f"{x['stage']} reward={x['reward']} {x['status']}" for x in refs))
        else:
            print("   参考解 / 空提交：rollouts/ 里没有 oracle、nop 的运行")
        for e in r["excluded"]:
            print(f"   不计入 {e['stage']} {str(e['trial_id'] or '-')[:8]}：{e['why']}")
        for n in r["notes"]:
            print(f"   注意：{n}")
        if r["mismatches"]:
            print(f"   与 metadata 对不上（{len(r['mismatches'])} 处）：")
            for x in r["mismatches"]:
                print(f"     - {x}")
        else:
            print("   与 metadata 一致" if r.get("has_metadata") else "   没有 metadata/<task_id>.json，未对账")
    print()
    print(f"整批（{b['tasks']} 题）：")
    for k, v in b.items():
        if k == "tasks" or k.endswith(".tasks"):
            continue
        print(f"   {k} = {fmt(v)}（参与 {b[k + '.tasks']} 题）")
    print("   银标准整批要求 p3 > 0.5（p3 按数据需求原文用 pass@4.avg；p3[pass@4] 是按 pass@4 均值的另一种读法，"
          "仅供对照）；铜标准整批要求 p4 > 0.4。样本不足的题不参与，显示「待补」不等于 0。")


def main() -> int:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=here.parent, help="交付目录（默认 tooling/ 的上一级）")
    ap.add_argument("--rollouts", type=Path, default=None, help="运行目录（默认 <root>/rollouts）")
    ap.add_argument("--metadata", type=Path, default=None, help="metadata 目录（默认 <root>/metadata）")
    ap.add_argument("--task", action="append", default=None, help="只看这道题，可重复")
    ap.add_argument("--json", default=None, help="把完整结果写到这个文件；- 表示只打印 JSON")
    args = ap.parse_args()

    root = args.root.resolve()
    rollouts = (args.rollouts or root / "rollouts").resolve()
    metadir = (args.metadata or root / "metadata").resolve()
    if not rollouts.is_dir() and not metadir.is_dir():
        print(f"{root} 下既没有 rollouts/ 也没有 metadata/", file=sys.stderr)
        return 2
    ids = set(args.task or [])
    if not ids:
        ids |= {p.stem for p in metadir.glob("*.json")} if metadir.is_dir() else set()
        ids |= {p.name for p in rollouts.iterdir() if p.is_dir()} if rollouts.is_dir() else set()
    results = []
    for task_id in sorted(ids):
        meta = load_json(metadir / f"{task_id}.json")
        if meta is not None and not isinstance(meta, dict):
            meta = None
        r = evaluate_task(task_id, root, rollouts, meta)
        r["has_metadata"] = meta is not None
        if meta is None:
            r["mismatches"].append("没有 metadata/<task_id>.json")
        results.append(r)
    b = batch(results)
    report = {"root": ".", "tasks": results, "batch": b,
              "consistent": not any(r["mismatches"] for r in results)}
    if args.json == "-":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(results, b)
        if args.json:
            Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"\nJSON 写到 {args.json}")
    return 0 if report["consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
