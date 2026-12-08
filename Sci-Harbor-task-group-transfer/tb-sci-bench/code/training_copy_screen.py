"""Score frozen training reference files at development point selection, before package assembly."""
import hashlib
import json
from pathlib import Path

from development_probes import point_scorer, require


def distinct_fields(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate JSON field: {key}")
        obj[key] = value
    return obj


def submission(files):
    """Preserve each artifact as a whole. Never choose a winning value on a conflict."""
    targets, fields = {}, {}
    for target, checksum, content in files:
        if target in targets and targets[target] != checksum:
            return None, f"distinct files target the same output: {target}"
        targets[target] = checksum
        for key, value in content.items():
            if key in fields and json.dumps(fields[key], sort_keys=True) != json.dumps(value, sort_keys=True):
                return None, f"conflicting values for scored input field: {key}"
            fields[key] = value
    return fields, None


def score_task(task, spec, baseline, links, directory):
    declared = spec.get("training_answer_files", {})
    training = spec["training"]
    require(isinstance(declared, dict) and set(declared) <= set(training.values()),
            "unexpected training answer source")
    missing = [k for k in training.values() if not declared.get(k)]
    if missing:
        return {"status":"pending_training_copies", "summary":"待补训练参考文件：" + "、".join(missing)}
    rules, score = point_scorer(task, spec, baseline, links)
    by_role, provenance = {}, {}
    for role, train in training.items():
        artifacts = declared[train]
        require(isinstance(artifacts, list), "training_answer_files must list frozen artifacts")
        files = []
        expected = task.get("copy_submissions", {}).get(train)
        for item in artifacts:
            path = (directory / item["path"]).resolve()
            require(path.is_relative_to(directory) and path.is_file(), f"missing or out-of-scope training file: {train}")
            raw = path.read_bytes()
            checksum = hashlib.sha256(raw).hexdigest()
            require(checksum == item["sha256"], f"training answer changed: {train}")
            target = item["target"]
            require(isinstance(target, str) and target and target == Path(target).as_posix()
                    and not Path(target).anchor and ".." not in Path(target).parts, "invalid C output path")
            value = json.loads(raw, object_pairs_hook=distinct_fields)
            require(isinstance(value, dict), "expected a JSON object in the training answer")
            files.append((target, checksum, value))
        if expected:
            require({t for t, _, _ in files} == set(expected.values()), f"C output mapping differs: {train}")
        by_role[role] = files
        provenance[train] = artifacts
    runs = {}
    for label, files in (("A", by_role["a"]), ("B", by_role["b"]), ("A+B", by_role["a"] + by_role["b"])):
        values, conflict = submission(files)
        if conflict:
            runs[label] = {"status":"incompatible_outputs", "reason":conflict}
            continue
        points = score(values)
        runs[label] = {"status":"scored","scores":points,"earned":sum(p["passed"] for p in points.values())}
    tested = [r for r in runs.values() if r["status"] == "scored"]
    targets = list(dict.fromkeys([*spec["points"].values(), spec.get("reassessment_point", spec["points"]["b"])]))
    uncovered = [p for p in targets if not any(r["scores"][p]["passed"] for r in tested)]
    n = len(targets)
    complete = [label for label, r in runs.items() if r.get("earned") == n]
    pending = len(tested) != 3
    status = "reselect_training_copy" if complete else ("pending_training_copies" if pending else "continue_checks")
    line = "；".join(f"{label} {r['earned']}/{n}" if "earned" in r else f"{label} 待核对输出冲突"
                    for label, r in runs.items())
    if complete:
        conclusion = "已有一份照搬提交得满分，必须读 C 才能得分的项目：0 项。退回重选。"
    elif pending:
        conclusion = "照搬对照不完整，尚不能判定剩余项目。"
    elif uncovered:
        conclusion = "三种照搬均未答对、仍待验证是否必须看 C 数据：" + "、".join(uncovered) + "。"
    else:
        conclusion = "每项都曾被照搬命中，但没有一份完整提交拿满分；仍须核对整题。"
    return {"status":status, "summary":line + "。" + conclusion, "files":provenance, "runs":runs,
            "full_credit_submissions":complete, "not_hit_by_tested_copies":uncovered}


def evaluate(design, design_hash, protocol, directory):
    tasks = {t["id"]:t for t in design["tasks"] if t["role"] == "test"}
    require(protocol.get("version") == 1 and set(tasks) == set(protocol["tasks"]),
            "copy screen requires a matching development protocol")
    results = {}
    for key, task in tasks.items():
        links = {(c["train_task"], c["score_point"]) for c in design["coverage"] if c["test_task"] == key}
        results[key] = score_task(task, protocol["tasks"][key], design_hash == protocol["baseline_sha256"],
                                  links, directory)
    statuses = {r["status"] for r in results.values()}
    status = next((s for s in ("reselect_training_copy","pending_training_copies") if s in statuses),"continue_checks")
    return {"status":status, "tasks":results}
