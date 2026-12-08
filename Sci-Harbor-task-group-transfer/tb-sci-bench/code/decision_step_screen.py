"""Inspect registered public inputs, then omit one scientific operation at a time."""
import csv
import re
from pathlib import Path

from development_probes import point_scorer, require
from group_method_screen import fingerprint, public_file, run_task


STOP = {"pending_decision_steps", "reselect_decision_steps"}


def visibility(inputs, step):
    """The author maps a scientific decision to evidence; the checker verifies the table witness."""
    check = step["visibility"]
    require(step["judgment"].strip() and check["reason"].strip(), "describe the judgment and public evidence")
    table = check["table"]
    path = public_file(Path(inputs["public_root"]), inputs["tables"][table])
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t" if path.suffix == ".tsv" else ",")
        columns = reader.fieldnames or []
        require(check["observed_columns"] and set(check["observed_columns"]) <= set(columns),
                "declared input evidence is absent from the frozen public table")
        field = check["supplied_column"]
        labels = check["supplied_values"]
        require(isinstance(field, str) and field.strip() and isinstance(labels, list) and labels and
                all(isinstance(x, str) and x for x in labels), "register the column and values indicating a supplied decision")
        found = {row[field] for row in reader if row[field] in labels} if field in columns else set()
    state = "not_found" if field not in columns else ("supplied" if found == set(labels) else "unresolved")
    return {"state":state, "table":table, "file":inputs["tables"][table], "header":columns,
            "column":field, "values_seen":sorted(found), "reason":check["reason"]}


def assess_task(task, spec, baseline, coverage, directory):
    config = spec.get("decision_steps")
    if not config:
        return {"status":"pending_decision_steps", "summary":"缺少固定公开表及 A/B 单步省略对照。"}
    steps = config["steps"]
    require(set(steps) == {"a","b"}, "register both training steps")
    tables, hashes = config["tables"], config["file_sha256"]
    root = (directory / config["public_root"]).resolve(strict=True)
    require(tables and all(re.fullmatch("[A-Za-z][A-Za-z0-9_]*", t) for t in tables)
            and set(tables.values()) <= set(hashes), "invalid frozen public table declaration")
    for f, checksum in hashes.items():
        require(fingerprint(public_file(root, f).read_bytes()) == checksum, f"public input changed: {f}")
    rules, score = point_scorer(task, spec, baseline, coverage)
    inputs = {"public_root":str(root), "tables":tables, "hashes":hashes, "files":list(hashes),
              "required_outputs":sorted({f for fields in rules.values() for f in fields})}
    budget = config["sqlite_vm_steps"]
    require(type(budget) is int and 1000 <= budget <= 100_000_000, "invalid step screen budget")
    template = config["sql_template"]
    witnessed = {}
    for role, step in steps.items():
        point = spec["points"][role]
        require(step["conclusion_field"] in rules[point] and step["skip_reason"].strip(),
                "specify a scored scientific conclusion and plausible omission")
        choices = step["decision_labels"]
        require(isinstance(choices, list) and len(choices) >= 2 and all(isinstance(v, str) and v for v in choices)
                and len(choices) == len(set(choices)), "declare distinct scientific decision labels")
        require(template.count("{{"+role+"}}") == 1 and step["full"].strip() and step["skip"].strip()
                and step["full"].strip() != step["skip"].strip(), "expected one replaceable operation per role")
        witnessed[role] = visibility(inputs, step)
    methods = []
    for variant in ("full","skip_a","skip_b"):
        def replace(match):
            role = match.group(1)
            return steps[role]["skip" if variant == "skip_"+role else "full"]
        sql = re.sub(r"\{\{([ab])\}\}", replace, template)
        methods.append({"id":variant,"sql":{task["id"]:sql}})
    answers, errors = run_task(inputs, methods, task["id"], budget)
    scores = {key:score(answer) for key, answer in answers.items()}
    valid_ref = "full" in scores and all(p["passed"] for p in scores["full"].values())
    findings, lines = {}, []
    for role, step in steps.items():
        point, field = spec["points"][role], step["conclusion_field"]
        variant = "skip_"+role
        vis = witnessed[role]
        full = answers.get("full", {}).get(field)
        skipped = answers.get(variant, {}).get(field)
        lost = valid_ref and variant in scores and not scores[variant][point]["passed"]
        no_reference = any(d.get("reason") == "no conditional reference for submitted support"
                           for d in scores.get(variant, {}).get(point, {}).get("differences", []))
        if vis["state"] == "supplied":
            state, reason = "supplied_by_input", f"公开表 {vis['file']} 的 {vis['column']} 已给出这步判断"
        elif (not valid_ref or variant in errors or no_reference or vis["state"] == "unresolved"
              or full not in step["decision_labels"] or skipped not in step["decision_labels"]):
            state, reason = "pending", "输入证据、参考答案或对照计算待核验"
        elif full == skipped or not lost or score(dict(answers["full"], **{field:skipped}))[point]["passed"]:
            state, reason = "not_distinguished", "省略这一步后，目标分项无法区分两种做法"
        else:
            state, reason = "distinguished", "单独省略这一步改变了科学结论且丢失对应分数"
        findings[role] = {"training":spec["training"][role], "point":point, "field":field,
                          "judgment":step["judgment"], "skip_reason":step["skip_reason"],
                          "visibility":vis,"status":state,"full":full,"omitted":skipped}
        lines.append(f"{role.upper()}（{point}）：{step['judgment']} {reason}。"
                     f"{step['skip_reason']} 完整 → 省略：{full} → {skipped}。")
    states = {f["status"] for f in findings.values()}
    if states & {"supplied_by_input","not_distinguished"}:
        status = "reselect_decision_steps"
    elif errors or "pending" in states:
        status = "pending_decision_steps"
    else:
        status = "continue_checks"
    return {"status":status, "summary":"\n".join(lines), "steps":findings, "answers":answers,
            "scores":scores, "errors":errors, "reference_verified":valid_ref,"file_sha256":hashes}


def evaluate(design, design_hash, protocol, directory):
    tests = {t["id"]:t for t in design["tasks"] if t["role"] == "test"}
    require(protocol.get("version") == 1 and set(tests) == set(protocol["tasks"]), "step protocol membership changed")
    tasks = {}
    for tid, task in tests.items():
        coverage = {(c["train_task"],c["score_point"]) for c in design["coverage"] if c["test_task"] == tid}
        tasks[tid] = assess_task(task, protocol["tasks"][tid], design_hash == protocol["baseline_sha256"], coverage, directory)
    states = {t["status"] for t in tasks.values()}
    status = next((s for s in ("reselect_decision_steps","pending_decision_steps") if s in states),"continue_checks")
    return {"status":status,"tasks":tasks}
