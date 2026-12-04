#!/usr/bin/env python3
"""Check the delivery review table. The reviewer verifies the evidence itself."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

if __package__:
    from .evaluate import STAGE_RE, find_pack, scan_rollouts
    from .rollout_manifest import harbor_checksum
else:
    from evaluate import STAGE_RE, find_pack, scan_rollouts
    from rollout_manifest import harbor_checksum

HEADING = "## 交付补充核验"
ITEMS = (
    "实质性科学判断",
    "难度说明与样本",
    "新颖性与题面",
    "运行有效性与轨迹",
    "独立防捷径验证",
    "真值来源与数据异常",
    "标准与交付一致性",
)
CHAPTERS = (
    ("## 一、Terminal-Bench Science 官方评审", (
        "官方静态与相似度",
        "任务实现 Harbor check",
        "官方提案、提示与防作弊",
        "官方正式轨迹与评分回执",
    )),
    ("## 二、Science 泛化数据要求", (
        "交付契约与定性标准",
        "Oracle 与 NOP",
        "正式模型与金银铜",
    )),
    ("## 三、项目补充验收核验", ITEMS),
)
AFTER_MODEL = {"官方正式轨迹与评分回执", "正式模型与金银铜", "运行有效性与轨迹"}
IMPLEMENTATION_DIR = "official-implementation"
IMPLEMENTATION_FILES = ("rubric.toml", "check-result.json", "harbor.log", "schema-validation.log")
STATES = {"通过", "待证", "返修"}
CHECKSUM = re.compile(r"[0-9a-f]{64}")
REFERENCE_REWARDS = {"oracle1": 1.0, "oracle2": 1.0, "oracle3": 1.0, "nop": 0.0}


def review_issues(text: str, checksum: str | None = "", *, recorded_only: bool = False,
                  pre_model: bool = False) -> list[str]:
    headings = list(re.finditer(r"^## [^\n]+$", text, re.M))
    sections: dict[str, list[tuple[int, str]]] = {}
    for index, entry in enumerate(headings):
        following = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        sections.setdefault(entry.group().strip(), []).append((entry.start(), text[entry.end():following]))

    if recorded_only:
        chapter = CHAPTERS[-1][0] if CHAPTERS[-1][0] in sections else HEADING
        requested = ((chapter, ITEMS),)
        binding_text = text
    else:
        requested = CHAPTERS
        binding_text = text
    issues = []
    binding = re.findall(r"^- 题包指纹：(.+)$", binding_text, re.M)
    if len(binding) != 1 or not binding[0].strip():
        issues.append("expected exactly one 题包指纹 line")
    elif not recorded_only:
        if not isinstance(checksum, str) or not CHECKSUM.fullmatch(checksum):
            issues.append("metadata lacks a full task_checksum")
        elif binding[0].strip() != f"`{checksum}`":
            issues.append("review fingerprint does not match metadata task_checksum")

    order = []
    for heading, items in requested:
        matches = sections.get(heading, [])
        if len(matches) != 1:
            issues.append(f"expected exactly one {heading} section")
            continue
        position, body = matches[0]
        order.append(position)
        for item in items:
            rows = [line.strip() for line in body.splitlines()
                    if re.match(rf"\|\s*{re.escape(item)}\s*\|", line.strip())]
            if len(rows) != 1:
                issues.append(f"{item}: expected one review row")
                continue
            fields = re.split(r"(?<!\\)\|", rows[0])
            if len(fields) != 5 or fields[-1] or not fields[3].strip():
                issues.append(f"{item}: missing or malformed evidence")
                continue
            state = fields[2].strip()
            deferred = pre_model and item in AFTER_MODEL and state == "待正式运行"
            if state not in STATES and not deferred:
                issues.append(f"{item}: invalid status {state!r}")
            elif not recorded_only and state != "通过" and not deferred:
                issues.append(f"{item}: {state}")
    if order != sorted(order):
        issues.append("review chapters must follow the prescribed order")
    return issues


def implementation_issues(folder: Path, checksum: str | None, *,
                          official_rubric: Path | None = None, slug: str = "") -> list[str]:
    """Verify the receipt and raw outcome from the same task revision."""
    import tomllib

    try:
        receipt = json.loads((folder / "receipt.json").read_text(encoding="utf-8"))
        if not CHECKSUM.fullmatch(checksum or "") or receipt["task_checksum"] != checksum:
            return ["Harbor check receipt task_checksum does not match the task"]
        fields = ("harbor_version", "agent", "model", "command")
        if any(not isinstance(receipt[key], str) or not receipt[key].strip() for key in fields):
            return ["Harbor check receipt is missing the command, Harbor version or reviewer configuration"]
        if not re.fullmatch(r"[0-9a-f]{40}", receipt["rubric_commit"]):
            return ["Harbor check receipt is missing the upstream rubric commit"]
        stored_hashes = receipt["sha256"]
        for name in IMPLEMENTATION_FILES:
            path = folder / name
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != stored_hashes[name]:
                return [f"Harbor check artifact does not match its recorded hash: {name}"]
        rubric = (folder / "rubric.toml").read_text(encoding="utf-8")
        if official_rubric is not None:
            source = official_rubric.read_text(encoding="utf-8")
            commit = json.loads((official_rubric.parents[1] / "SOURCE.json").read_text())["commit"]
            if receipt["rubric_commit"] != commit or rubric != source.replace("{{TASK_SLUG}}", slug):
                return ["Harbor check receipt does not use the pinned official rubric"]
        names = [row["name"] for row in tomllib.loads(rubric)["criteria"]]
        judgment = json.loads((folder / "check-result.json").read_text(encoding="utf-8"))
        if len(names) != 40 or len(set(names)) != len(names) or set(judgment) != set(names):
            return ["Harbor check judgment does not contain all 40 official criteria"]
        validation = receipt["schema_validation"]
        if type(validation["exit_code"]) is not int or validation["exit_code"] != 0:
            return ["Harbor check judgment did not pass the official validator"]
        exit_code = receipt["harbor_exit"]
        trial_errors = receipt["trial_errors"]
        if type(exit_code) is not int or not isinstance(trial_errors, list):
            return ["Harbor check receipt is missing its CLI or trial status"]
        normal = exit_code == 0 and not trial_errors and validation["mode"] == "harbor-verifier"
        recovered = (trial_errors == ["DownloadVerifierDirError"] and
                     validation["mode"] in {"isolated-verifier", "host-verifier"})
        if not (normal or recovered):
            return ["Harbor check command or trial failed without independently verified recovery"]
        issues = []
        for name in names:
            item = judgment[name]
            outcome = item["outcome"]
            explanation = item["explanation"]
            if (outcome not in {"pass", "not_applicable", "fail"}
                    or not isinstance(explanation, str) or not explanation.strip()):
                issues.append(f"Harbor rubric invalid result: {name}")
            elif outcome == "fail":
                issues.append(f"Harbor rubric FAIL: {name}")
        return issues
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"Missing or invalid Harbor check receipt/artifacts ({IMPLEMENTATION_DIR}): {exc}"]


def pack_issues(root: Path, slug: str, checksum: str | None) -> list[str]:
    pack = find_pack(root, slug)
    if pack is None:
        return ["expected exactly one delivered task pack"]
    actual = harbor_checksum(pack, os.environ.get("HARBOR_PYTHON", ""))
    if actual is None:
        return ["could not compute the task checksum; use the Harbor Python or set HARBOR_PYTHON"]
    if actual != checksum:
        return [f"delivered task checksum {actual[:12]} does not match metadata task_checksum"]
    return []


def rollout_issues(root: Path, slug: str, checksum: str | None) -> list[str]:
    runs, _ = scan_rollouts(root / "rollouts" / slug, 1.0)
    issues = []
    for stage, reward in REFERENCE_REWARDS.items():
        trials = [run for run in runs if run["stage"] == stage]
        if len(trials) != 1 or trials[0]["status"] != "valid" or trials[0]["reward"] != reward:
            issues.append(f"{stage}: expected one valid archived result with reward {reward:g}")
    issues.extend(f"{run['stage']}: archived result task_checksum does not match the delivered pack"
                  for run in runs if run["status"] == "valid" and run["task_checksum"] != checksum)
    return issues



def model_issues(root: Path, slug: str, checksum: str | None) -> list[str]:
    """Check the three model families' minimum valid same-version coverage."""
    runs, _ = scan_rollouts(root / "rollouts" / slug, 1.0)
    issues = []
    for family in ("qwen", "opus", "sol"):
        model_trials: dict[str, set[str]] = {}
        for row in runs:
            stage = STAGE_RE.fullmatch(row["stage"])
            if (stage and stage.group(1) == family and row["status"] == "valid"
                    and row.get("task_checksum") == checksum and row.get("model")
                    and row.get("reasoning_effort") == "max"):
                model_trials.setdefault(row["model"], set()).add(row["trial_id"])
        count = max((len(ids) for ids in model_trials.values()), default=0)
        if count < 3:
            issues.append(f"{family}: expected at least 3 valid max-effort trials on this task_checksum (found {count})")
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--recorded-only", action="store_true",
                        help="check historical table coverage without an acceptance verdict")
    parser.add_argument("slugs", metavar="slug", nargs="*", help="tasks to check; omit for all metadata")
    args = parser.parse_args()
    metadata_dir = args.root / "metadata"
    slugs = args.slugs or [path.stem for path in sorted(metadata_dir.glob("*.json"))]
    if not slugs:
        parser.error("no tasks selected")

    failed = 0
    for slug in slugs:
        meta = metadata_dir / f"{slug}.json"
        review = args.root / "reviews" / f"{slug}.md"
        try:
            checksum = json.loads(meta.read_text(encoding="utf-8")).get("task_checksum", "")
            issues = review_issues(review.read_text(encoding="utf-8"), checksum,
                                   recorded_only=args.recorded_only)
            if not args.recorded_only:
                issues.extend(pack_issues(args.root, slug, checksum))
                issues.extend(rollout_issues(args.root, slug, checksum))
                issues.extend(model_issues(args.root, slug, checksum))
                proof = args.root / "rollouts" / slug / "verification" / IMPLEMENTATION_DIR
                issues.extend(implementation_issues(proof, checksum))
        except (OSError, ValueError, AttributeError) as exc:
            issues = [str(exc)]
        if issues:
            failed += 1
            for issue in issues:
                print(f"{slug}: {issue}")
    print(f"Review checks: {len(slugs) - failed}/{len(slugs)} passed"
          + (" (historical coverage only)" if args.recorded_only else ""))
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
