#!/usr/bin/env python3
"""Prepare and audit task groups and aggregate isolated calibration evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pack_paths
import summarize_run
import development_probes
import group_method_screen
import training_copy_screen
import decision_step_screen
import development_pilot


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def digest(path):
    path = Path(path)
    require(path.exists() and not path.is_symlink(), f"missing or linked path: {path}")
    h = hashlib.sha256()
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    for item in sorted(path.rglob("*")):
        if item.is_symlink():
            raise ValueError(f"symlink is not permitted: {item}")
        if item.is_file() and "__pycache__" not in item.parts and item.suffix != ".pyc":
            h.update(item.relative_to(path).as_posix().encode())
            h.update(item.read_bytes())
    return h.hexdigest()


def name(value):
    if not isinstance(value, str) or not value or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in value):
        raise ValueError(f"invalid identifier: {value!r}")
    return value


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decision_receipt(design_path, task, targets):
    """Check a private paired calculation. Scientific validity still needs review."""
    task_id = task["id"]
    check = task.get("decision_check")
    require(isinstance(check, dict), f"{task_id}: missing decision_check")
    for field in ("decision", "preferred_method", "alternative_method", "why_plausible",
                  "public_evidence", "calculation", "consequence"):
        require(isinstance(check.get(field), str) and check[field].strip(), f"{task_id}: missing {field}")
    require(check["preferred_method"].strip().casefold() != check["alternative_method"].strip().casefold(),
            f"{task_id}: methods must differ")
    require(check.get("score_point") in targets, f"{task_id}: decision must affect a covered score point")
    directory = design_path.parent / (design_path.name + ".evidence")
    receipt = directory / (name(check.get("receipt_id")) + ".json")
    require(not directory.is_symlink() and not receipt.is_symlink() and receipt.is_file()
            and receipt.resolve().parent == directory.absolute(), f"{task_id}: missing or unsafe calculation receipt")
    record = read(receipt)
    require(isinstance(record, dict) and isinstance(record.get("inputs"), (dict, list)) and record["inputs"]
            and isinstance(record.get("procedure"), str) and record["procedure"].strip(),
            f"{task_id}: receipt must identify inputs and calculation")
    rows = record.get("rows")
    require(isinstance(rows, list) and rows, f"{task_id}: empty paired results")
    cases = {}
    for row in rows:
        require(isinstance(row, list) and len(row) == 3, f"{task_id}: expected case, preferred and alternative")
        key, preferred, alternative = row
        require(isinstance(key, str) and key.strip() and key not in cases, f"{task_id}: ambiguous case id")
        for value in (preferred, alternative):
            require(isinstance(value, str) and value.strip(), f"{task_id}: decisions must be nonempty labels")
        cases[key] = (preferred.strip().casefold(), alternative.strip().casefold())
    witness = check.get("witness")
    require(isinstance(witness, list) and len(witness) == 3 and all(isinstance(v, str) for v in witness),
            f"{task_id}: missing witnessed change in a scored decision")
    pair = tuple(v.strip().casefold() for v in witness[1:])
    require(pair[0] != pair[1] and cases.get(witness[0]) == pair,
            f"{task_id}: claimed decision change absent from the paired calculation")
    try:
        float(pair[0])
        float(pair[1])
    except ValueError:
        pass
    else:
        raise ValueError(f"{task_id}: report the changed decision, not just two different numbers")
    return receipt


def load_design(path):
    path = Path(path).resolve()
    design = read(path)
    name(design["group_id"])
    if "development_pilot" in design:
        development_pilot.validate_design(design, path.parent)
    if "decision_step_version" in design:
        require(type(design["decision_step_version"]) is int and design["decision_step_version"] == 1,
                "unsupported decision step screen")
    if "training_copy_version" in design:
        require(type(design["training_copy_version"]) is int and design["training_copy_version"] == 1,
                "unsupported training copy screen")
    if "method_screen_version" in design:
        require(type(design["method_screen_version"]) is int and design["method_screen_version"] == 1,
                "unsupported regular-method screen")
    if "selection_check_version" in design:
        require(type(design["selection_check_version"]) is int and design["selection_check_version"] == 1,
                "unsupported development point selection check")
    require(design.get("usage", "development") in ("development", "holdout"), "usage must be development or holdout")
    required_reviews = design.get("reviewers", 1)
    require(type(required_reviews) is int and required_reviews >= 1, "reviewers must be a positive integer")
    tasks = design["tasks"]
    ids = [name(t["id"]) for t in tasks]
    require(len(ids) == len(set(ids)), "duplicate task id")
    require(any(t["role"] == "train" for t in tasks), "missing train task")
    require(any(t["role"] == "test" for t in tasks), "missing test task; keep as single task")
    for task in tasks:
        require(task["role"] in ("train", "test"), "unknown task role")
        require(bool(task.get("authoring_requirement")), f"missing requirement: {task['id']}")
        require(bool(task.get("pack")), f"missing package path: {task['id']}")
        guards = task.get("guard_points", [])
        require(isinstance(guards, list) and all(isinstance(p, str) and p.strip() for p in guards),
                f"invalid guard_points: {task['id']}")
    require(bool(design.get("coverage")), "missing transfer coverage")
    task_by_id = {t["id"]: t for t in tasks}
    seen = set()
    for c in design["coverage"]:
        require(c["test_task"] in task_by_id and task_by_id[c["test_task"]]["role"] == "test", "invalid test task")
        require(c["train_task"] in task_by_id and task_by_id[c["train_task"]]["role"] == "train", "invalid train task")
        for field in ("score_point", "train_evidence", "method", "reassess"):
            require(isinstance(c.get(field), str) and bool(c[field].strip()), f"missing {field}")
        key = (c["test_task"], c["score_point"], c["train_task"])
        require(key not in seen, f"duplicate coverage: {key}")
        seen.add(key)
    for task in tasks:
        if task["role"] == "test":
            require(any(c["test_task"] == task["id"] for c in design["coverage"]), f"test lacks coverage: {task['id']}")
            targets = {c["score_point"] for c in design["coverage"] if c["test_task"] == task["id"]}
            require(targets.isdisjoint(task.get("guard_points", [])), "a target point cannot also be a guard")
            if "decision_check_version" in design or "decision_check" in task:
                require(type(design.get("decision_check_version")) is int and design["decision_check_version"] == 1,
                        "unsupported decision check version")
                decision_receipt(path, task, targets)
    return path, design


def resolve(base, value):
    p = Path(value)
    return (p if p.is_absolute() else base / p).resolve()


def prepare(args):
    source, design = load_design(args.design)
    root = Path(args.output).resolve()
    require(not root.exists(), f"output already exists: {root}")
    protocol_path = getattr(args, "probe_protocol", None)
    receipt = source.with_name(source.name + ".probes.json")
    method_lock = getattr(args, "method_lock", None)
    require(not (getattr(args, "method_review", None) or getattr(args, "blind_run", None)) or method_lock,
            "blind comparison and reviews require a method lock")
    if method_lock or receipt.exists() or "decision_step_version" in design or "training_copy_version" in design or "method_screen_version" in design or "selection_check_version" in design or any("development_scoring" in t for t in design["tasks"]):
        require(protocol_path, "supply the frozen development protocol to prepare this design")
    development_report = None
    if protocol_path:
        development_report = screened_audit(source, protocol_path, method_lock, getattr(args, "blind_run", None),
                                           getattr(args, "method_review", None))
        require(development_report["status"] not in ("reselect_training_copy", "pending_training_copies"),
                development_report.get("summary", "training copy screen incomplete"))
        require(development_report["status"] not in decision_step_screen.STOP, development_report.get("summary", ""))
        if "method_screen" in development_report:
            gate = development_report["method_screen"]["status"]
            require(gate == "residual_supported", f"regular-method screen: {gate}; stop before group assembly")
        if receipt.exists():
            recorded = read(receipt)
            require(recorded["protocol_sha256"] == development_report["protocol_sha256"]
                    and recorded["design_sha256"] == development_report["design_sha256"],
                    "design or protocol differs from its development audit")
        require(development_report["status"] != "reselect", "shortcut earned credit; reselect the affected point")
        require(development_report["status"] != "pending_selection_evidence", "missing evidence for point selection")
        require(development_report["status"] == "ready_for_blind_pilot",
                "development probes failed; return this design for revision")
    for t in design["tasks"]:
        pack = resolve(source.parent, t["pack"])
        require(not root.is_relative_to(pack) and not pack.is_relative_to(root), "private group and task packages must be separate")
    revision = None
    if getattr(args, "calibrated_from", None):
        previous, parent, _ = context(args.calibrated_from)
        require(design.get("usage", "development") == "development", "calibration revisions must use development")
        revision = {"group": parent["design"]["group_id"], "design_sha256": parent["design_sha256"],
                    "private_run_records": len(list((previous / "private/runs").glob("*/*/*.json")))}
    root.mkdir(parents=True)
    lock = {"design": design, "design_source": str(source), "design_sha256": digest(source), "calibrated_from": revision}
    (root / "private").mkdir()
    if development_report is not None:
        write(root / "private/development-audit.json", development_report)
    shutil.copyfile(source, root / "private/design.source.json")
    if design.get("decision_check_version") == 1:
        lock["decision_receipt_hashes"] = {}
        for task in design["tasks"]:
            if task["role"] == "test":
                rid = name(task["decision_check"]["receipt_id"]) + ".json"
                dest = root / "private/design.source.json.evidence" / rid
                dest.parent.mkdir(exist_ok=True)
                shutil.copyfile(source.parent / (source.name + ".evidence") / rid, dest)
                lock["decision_receipt_hashes"][rid] = digest(dest)
    lock["brief_hashes"] = {}
    for task in design["tasks"]:
        relevant = [c for c in design["coverage"] if task["id"] in (c["train_task"], c["test_task"])]
        lines = [
            f"# 题组 {design['group_id']} 的单题任务书",
            f"题目：{task['id']}，角色：{task['role']}",
            f"素材：{task.get('source', design.get('source', ''))}",
            f"出题要求：{task['authoring_requirement']}",
            f"目标题包：{resolve(source.parent, task['pack'])}",
            "以下为出题及审核侧私有设计，不能放入求解者可见材料。",
            "本题完整构造参数（含可见材料、数据划分与交付约定）：\n```json\n"
            + json.dumps(task, ensure_ascii=False, indent=2) + "\n```",
        ]
        for c in relevant:
            lines.extend([
                f"测试题和评分点：{c['test_task']} / {c['score_point']}",
                f"训练题及依据：{c['train_task']} / {c['train_evidence']}",
                f"可迁移方法：{c['method']}",
                f"测试中重新判断：{c['reassess']}",
            ])
        dest = root / "private/briefs" / task["id"] / "task_group_brief.md"
        dest.parent.mkdir(parents=True)
        dest.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        lock["brief_hashes"][task["id"]] = digest(dest)
    write(root / "private/design.lock.json", lock)
    print(f"prepared {root}")


def context(root):
    root = Path(root).resolve()
    lock = read(root / "private/design.lock.json")
    snapshot = root / "private/design.source.json"
    # First pilot groups only recorded the external source.
    if not snapshot.exists():
        snapshot = Path(lock["design_source"])
    require(digest(snapshot) == lock["design_sha256"] and read(snapshot) == lock["design"], "locked design differs from its snapshot")
    for rid, expected in lock.get("decision_receipt_hashes", {}).items():
        receipt = snapshot.parent / (snapshot.name + ".evidence") / rid
        require(receipt.is_file() and digest(receipt) == expected, "locked decision receipt has changed")
    if "development_pilot" in lock["design"]:
        development_pilot.validate_design(lock["design"], Path(lock["design_source"]).parent)
    return root, lock, Path(lock["design_source"]).parent


def task_map(lock):
    return {t["id"]: t for t in lock["design"]["tasks"]}


def development_audit(source, protocol_path):
    path, design = load_design(source)
    require(design.get("usage","development") == "development", "development probes cannot inspect a formal holdout")
    protocol_path = Path(protocol_path).resolve()
    protocol = read(protocol_path)
    source_hash = digest(path)
    metadata = {"design_sha256": source_hash, "protocol_sha256": digest(protocol_path)}
    if "training_copy_version" in design or any("training_answer_files" in s for s in protocol["tasks"].values()):
        copy = training_copy_screen.evaluate(design, source_hash, protocol, protocol_path.parent)
        metadata["training_copy_screen"] = copy
        metadata["summary"] = "\n".join(k + "：" + v["summary"] for k, v in copy["tasks"].items())
        if copy["status"] != "continue_checks":
            return dict(metadata, status=copy["status"])
    if "decision_step_version" in design or any("decision_steps" in s for s in protocol["tasks"].values()):
        steps = decision_step_screen.evaluate(design, source_hash, protocol, protocol_path.parent)
        metadata["decision_step_screen"] = steps
        lines = [k + "：" + v["summary"] for k, v in steps["tasks"].items()]
        metadata["summary"] = "\n".join(filter(None, [metadata.get("summary"), *lines]))
        if steps["status"] != "continue_checks":
            return dict(metadata, status=steps["status"])
    result = development_probes.evaluate(design, source_hash, protocol)
    result.update(metadata)
    return result


def audit_design(args):
    require(not Path(args.output).exists(), "audit output already exists")
    result = screened_audit(args.design, args.probe_protocol, getattr(args, "method_lock", None),
                            getattr(args, "blind_run", None), getattr(args, "method_review", None))
    write(Path(args.output), result)
    print(result["status"])
    if "summary" in result:
        print(result["summary"])


def freeze_methods(args):
    source, design = load_design(args.design)
    require(design.get("usage", "development") == "development", "development methods cannot inspect a formal holdout")
    tests = {t["id"] for t in design["tasks"] if t["role"] == "test"}
    frozen = group_method_screen.freeze(args.plan, digest(source), digest(args.probe_protocol), tests)
    encoded = json.dumps(frozen, ensure_ascii=False, sort_keys=True).encode("utf8")
    frozen["lock_digest"] = hashlib.sha256(encoded).hexdigest()
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8") as stream:
        json.dump(frozen, stream, ensure_ascii=False, indent=2)
    print(f"frozen {len(frozen['plan']['methods'])} method(s): {frozen['lock_digest']}")


def blind_submission(run, lock):
    # Import the existing local blind runner's sealed Markdown, not an author's pass/fail label.
    root = Path(run)
    manifest = read(root / "freeze.json")
    require(manifest["design_sha256"] == lock["design_sha256"] and "skill" in manifest and manifest["skill"] is None,
            "blind run is for a different design or used a skill")
    require(len(lock["plan"]["tasks"]) == 1, "blind run importer expects one C")
    tid, task = next(iter(lock["plan"]["tasks"].items()))
    hashes = set()
    for p, checksum in manifest["files"].items():
        require(digest(root / p) == checksum, "blind input or prompt changed")
        hashes.add(checksum)
    require(set(task["hashes"].values()) <= hashes, "blind public inputs differ from method inputs")
    # Use the single effective trial, or the explicitly recorded transport recovery trial.
    evidence = root / "evidence"
    if (evidence / "transport-retry/seal.json").exists():
        evidence = evidence / "transport-retry"
        answer = root / "盲做报告.md"
    else:
        answer = root / "模型原答.md"
    session, seal = read(evidence / "session.json"), read(evidence / "seal.json")
    require(session["history_turns"] == 0 and session["thread_id"] == seal["thread_id"]
            and digest(answer) == seal["answer_sha256"], "blind answer or session does not match seal")
    blocks = re.findall(r"```json\s*(.*?)\s*```", answer.read_text(encoding="utf8"), re.I | re.S)
    require(len(blocks) == 1, "expected one sealed blind JSON answer")
    return {tid: json.loads(blocks[0])}, {"model": session["model"], "thread": session["thread_id"],
                                          "answer_sha256": seal["answer_sha256"], "trials": 1}


def screened_audit(source, protocol_path, lock_path, blind_run=None, review_path=None):
    result = development_audit(source, protocol_path)
    design = read(source)
    require(not (blind_run or review_path) or lock_path, "blind comparison and reviews require a method lock")
    if result["status"] in ("reselect_training_copy", "pending_training_copies") or result["status"] in decision_step_screen.STOP:
        return result
    if not lock_path:
        if "method_screen_version" in design:
            result["point_status"] = result["status"]
            result["method_screen"] = {"status": "pending_method_lock"}
            result["status"] = "pending_method_lock"
        return result
    lock = read(lock_path)
    checksum = lock.pop("lock_digest")
    require(hashlib.sha256(json.dumps(lock, ensure_ascii=False, sort_keys=True).encode("utf8")).hexdigest() == checksum,
            "frozen method plan changed")
    blind, provenance = blind_submission(blind_run, lock) if blind_run else (None, None)
    review = read(review_path) if review_path else {"lock_digest": checksum, "tasks": {}}
    require(review["lock_digest"] == checksum, "residual review belongs to another frozen method plan")
    group = group_method_screen.screen(lock, design, result["design_sha256"], read(protocol_path),
                                       result["protocol_sha256"], result, blind, review["tasks"])
    result["point_status"] = result["status"]
    result["method_screen"] = dict(group, lock_digest=checksum, blind_record=provenance,
                                   review_sha256=digest(review_path) if review_path else None)
    if group["status"] != "residual_supported":
        result["status"] = group["status"]
    return result


def revision_feedback(args):
    parent = Path(args.revise).resolve()
    report = development_audit(parent,args.probe_protocol)
    previous = read(Path(args.prior_audit))
    previous.pop("revised_from_sha256", None)  # provenance of an earlier round, outside its scoring inputs
    if "method_screen" in previous:
        require(previous["method_screen"]["status"] == "pending_method_lock",
                "use the group-level diagnosis before starting another scoring revision")
        previous.pop("method_screen")
        previous["status"] = previous.pop("point_status")
    require(report == previous, "prior report differs from replay of its design and protocol")
    require(report["status"] not in ("reselect_training_copy", "pending_training_copies"), report.get("summary", ""))
    require(report["status"] not in decision_step_screen.STOP, report.get("summary", ""))
    require(report["status"] != "reselect", "shortcut earned credit; review C observations and scoring")
    require(report["status"]=="rework", "no failed scoring probes to repair")
    protocol = read(Path(args.probe_protocol))
    contracts = {k:{f:spec[f] for f in ("scope","points","allowed_fields","core_fields")}
                 for k,spec in protocol["tasks"].items()}
    return ("\nThis is a private development revision. Retain the training tasks, tested population, "
            "scientific question and probe scope. Address the witnessed failures yourself. "
            "For each test declare development_scoring with scope and required_fields mapping each "
            "score-point ID to the fields jointly required for that point, consistent with the public task "
            "and proposed verifier. The optional downstream_basis accepts reference_support (default) "
            "or submitted_support, which recomputes the downstream point on the reported intermediate. "
            "The A-only and B-only errors must each lose just their own point. Explain the revision in the authoring_requirement. Do not insert "
            "private answers into public instructions. If the scope cannot support a repair, report insufficient."
            "\nPrevious design:\n"+json.dumps(read(parent),ensure_ascii=False)
            +"\nMeasured counterexamples and existing scores:\n"+json.dumps(report,ensure_ascii=False)
            +"\nAvailable observable fields for these fixed probes:\n"+json.dumps(contracts,ensure_ascii=False))


def design_group(args):
    output = Path(args.output).resolve()
    require(not output.exists(), "design output already exists")
    require(args.train > 0 and args.test > 0, "train and test counts must be positive")
    sources = [Path(p).resolve() for p in args.source]
    require(all(p.exists() for p in sources), "a material path does not exist")
    pilot_path = getattr(args, "pilot", None)
    if not pilot_path and not getattr(args, "unpiloted_design", False):
        raise ValueError("start with draft-c, pilot freeze/trial/record/status/target; provide --pilot to design A/B")
    pilot = development_pilot.binding(pilot_path) if pilot_path else None
    if pilot:
        require(args.test == 1, "one frozen development C per pilot")
    coordinator = (HERE.parent / "prompts/task-group-coordinator.md").read_text(encoding="utf-8")
    prompt = coordinator + """

Read the source materials at the paths below. Return one JSON object only.
Propose distinct tasks and package paths with real evidence. Schema:
{"group_id":"id","source":"source description","usage":"development",
 "reviewers":1,
 "tasks":[{"id":"train-a","role":"train","pack":"absolute target package path",
           "source":"source evidence","authoring_requirement":"specific task requirements",
           "skill_inputs":[{"kind":"public","path":"instruction.md"},
                           {"kind":"answer","path":"solution/answer.md"}]},
          {"id":"test-c","role":"test","pack":"absolute target package path",
           "source":"source evidence","authoring_requirement":"specific task requirements",
           "copy_submissions":{"train-a":{"solution/answer.md":"answer.md"}}}],
 "coverage":[{"test_task":"test-c","score_point":"actual verifier point id",
             "train_task":"train-a","train_evidence":"evidence from train",
             "method":"reusable method","reassess":"new facts for test"}]}
Create the requested number of train and test tasks. Use only identifiers made of
ASCII letters, digits, hyphens or underscores. If there is insufficient source
material or evidence to support independent test tasks, return instead
{"status":"insufficient","reason":"...","missing":["..."]}.
For each test member, map approved training answer artifacts from each train member
to the test's actual declared output filenames for a byte-identical copy probe.
If comparable copy tests require different output artifacts, record the gap explicitly.
State public data boundaries and any other construction parameters on each affected task.
Do not invent data, evidence, existing packages, answers or scoring points.
Target root for new packages: """ + str(Path(args.pack_root).resolve())
    prompt += "\nTraining task count: " + str(args.train)
    prompt += "\nTest task count: " + str(args.test)
    prompt += "\nSource paths:\n" + "\n".join(str(p) for p in sources)
    if pilot:
        prompt += "\nReuse this EXACT frozen C package and ID. Design only the training tasks. Cover only the selected target point IDs. Use independent training observations. Teach recognition of the trigger as well as what decision to make; give evidence that distinguishes it from a case where the rule does not apply. Never copy C observations, answers, grading evidence or private feedback into training inputs.\n" + json.dumps(pilot,ensure_ascii=False)
    if getattr(args, "after_revision", None):
        require(pilot, "training revision requires its original pilot")
        previous = development_pilot.assess(pilot_path, args.after_revision)
        require(previous["training_result"] != "no_retest", "no scored skill retest in this revision")
        prompt += "\nPrevious training on the same development C: " + json.dumps(previous,ensure_ascii=False)
        prompt += "\nInspect the still-missed target. Revise training and its ability to teach when to act; preserve C and its rubric."
    revising = getattr(args, "revise", None)
    protocol_path = getattr(args,"probe_protocol",None)
    require(bool(revising)==bool(getattr(args,"prior_audit",None)), "revision requires both parent design and prior audit")
    if revising:
        require(protocol_path, "revision requires the original probe protocol")
        parent_hash = digest(Path(revising))
    if protocol_path:
        audit_output = output.with_name(output.name + ".probes.json")
        require(not audit_output.exists(), "probe output already exists")
        protocol_hash = digest(Path(protocol_path))
        if revising:
            prompt += revision_feedback(args)
        if not revising:
            spec = read(Path(protocol_path))
            contracts = {k:{f:s[f] for f in ("scope","points","allowed_fields","core_fields")} for k,s in spec["tasks"].items()}
            prompt += "\nDeclare development_scoring.scope and development_scoring.required_fields per test for these private probe contracts: "+json.dumps(contracts,ensure_ascii=False)
    prompt += f"""
This is a version 1 decision check. Include top-level decision_check_version: 1.
For every test task add decision_check with these fields: decision (what choice remains
for the solver), preferred_method, alternative_method, why_plausible, public_evidence
(what in the solver-visible inputs favors one method for this research target),
calculation (how to reproduce it), consequence (which scientific conclusion changes),
score_point (one of its covered IDs), receipt_id (ASCII identifier) and witness
([case_id, preferred_decision, alternative_decision], all strings).
Run both methods on the same proposed test observations before submitting. For each
receipt save the calculation result to {output}.evidence/<receipt_id>.json next
to the design, with inputs, procedure and rows of [case_id,preferred,alternative].
Use stable distinct case IDs and comparable decision labels, not names of the methods,
raw numerical drift, rounding, or different wording for the same conclusion.
The witness must be an actual row with a different scored conclusion. If no such case
can be demonstrated, use the insufficient outcome and report what you tried.
The public research goal must leave the choice open; prescribing the preferred
algorithm defeats this check. Private calculations stay outside learner inputs.
"""
    output.parent.mkdir(parents=True, exist_ok=True)
    project = Path(args.project).resolve()
    receipt_dir = output.parent / (output.name + ".evidence")
    require(not receipt_dir.is_symlink() and (not receipt_dir.exists() or
            (receipt_dir.is_dir() and not any(receipt_dir.iterdir()))), "design receipt directory is not empty or safe")
    receipt_dir.mkdir(exist_ok=True)
    cmd = [args.codex, "exec", "--sandbox", "workspace-write", "--skip-git-repo-check", "-C", str(project),
           "--output-last-message", str(output)]
    if not receipt_dir.is_relative_to(project):
        cmd.extend(["--add-dir", str(receipt_dir)])
    if args.model:
        cmd.extend(["--model", args.model])
    cmd.append("-")
    result = subprocess.run(cmd, input=prompt, text=True, encoding="utf-8")
    require(result.returncode == 0 and output.is_file(), "design agent failed; inspect its output")
    generated = read(output)
    if generated.get("status") == "insufficient":
        require(generated.get("reason") and generated.get("missing"), "insufficient design needs reason and missing materials")
        print("insufficient materials; keep the original single task and inspect the output")
        return
    changed = False
    if pilot:
        generated["development_pilot"] = pilot
        changed = True
    if "decision_check_version" not in generated:
        # A rejected new draft must not become a legacy draft when reopened by prepare.
        generated["decision_check_version"] = 1
        changed = True
    if generated.get("usage", "development") == "development" and "selection_check_version" not in generated:
        generated["selection_check_version"] = 1
        changed = True
    if generated.get("usage", "development") == "development" and "method_screen_version" not in generated:
        generated["method_screen_version"] = 1
        changed = True
    if generated.get("usage", "development") == "development" and args.train >= 2 and "training_copy_version" not in generated:
        generated["training_copy_version"] = 1
        changed = True
    if generated.get("usage", "development") == "development" and args.train >= 2 and "decision_step_version" not in generated:
        generated["decision_step_version"] = 1
        changed = True
    if changed:
        write(output, generated)
    _, checked = load_design(output)
    require(sum(t["role"] == "train" for t in checked["tasks"]) == args.train, "train task count differs from request")
    require(sum(t["role"] == "test" for t in checked["tasks"]) == args.test, "test task count differs from request")
    if protocol_path:
        require(digest(Path(protocol_path))==protocol_hash, "development protocol changed during authoring")
        report = screened_audit(output, protocol_path, None)
        if revising:
            require(digest(Path(revising)) == parent_hash, "parent design changed during authoring")
            report["revised_from_sha256"] = parent_hash
        write(audit_output, report)
        print(f"development probes: {report['status']} ({audit_output})")
        if "summary" in report:
            print(report["summary"])
    elif "selection_check_version" in checked:
        print("pending: check unchanged training submissions, public inputs and single-step omissions, "
              "then replay point shortcuts and freeze conventional methods before prepare")
    print(f"draft design: {output}; independent review is still required")


def author(args):
    root, lock, _ = context(args.group)
    require(args.task in task_map(lock), "unknown task")
    if lock["design"].get("development_pilot", {}).get("id") == args.task:
        raise ValueError("C is frozen; author only the training tasks")
    brief = root / "private/briefs" / args.task / "task_group_brief.md"
    if "brief_hashes" in lock:
        require(digest(brief) == lock["brief_hashes"][args.task], "authoring brief changed; prepare the revised design")
    prompt = (HERE.parent / "prompts/coordinator.md").read_text(encoding="utf-8")
    prompt += "\n\n本次组级任务书如下，必须遵循：\n\n" + brief.read_text(encoding="utf-8")
    cmd = [args.codex, "exec", "--sandbox", "workspace-write", "--skip-git-repo-check", "-C", str(Path(args.project).resolve()), "-"]
    if args.model:
        cmd[2:2] = ["--model", args.model]
    return subprocess.run(cmd, input=prompt, text=True, encoding="utf-8", check=False).returncode


def stage(args):
    root, lock, base = context(args.group)
    dest = Path(args.output).resolve()
    require(not dest.exists(), f"stage exists: {dest}")
    # Put the sandbox outside the group and outside every task package.
    require(not dest.is_relative_to(root) and not root.is_relative_to(dest), "stage must be outside task group")
    tasks = lock["design"]["tasks"]
    packs = [resolve(base, t["pack"]) for t in tasks]
    for i, pack in enumerate(packs):
        for other in packs[i + 1:]:
            require(not pack.is_relative_to(other) and not other.is_relative_to(pack), "task packages overlap")
    require(all(not dest.is_relative_to(p) and not p.is_relative_to(dest) for p in packs), "stage overlaps a task package")
    dest.mkdir(parents=True)
    manifest = []
    for task in tasks:
        if task["role"] != "train":
            continue
        pack = resolve(base, task["pack"])
        require(pack.is_dir(), f"missing train pack: {pack}")
        entries = task.get("skill_inputs", [])
        require(entries, f"no allowed training inputs: {task['id']}")
        require(any(e["kind"] == "answer" for e in entries), f"no approved train answer: {task['id']}")
        for entry in entries:
            require(entry["kind"] in ("public", "answer"), "unknown input kind")
            rel = Path(entry["path"])
            require(not rel.is_absolute() and ".." not in rel.parts, "input path must stay within train pack")
            src = pack / rel
            require(src.is_file() and not src.is_symlink() and src.resolve().is_relative_to(pack), f"unsafe input: {src}")
            require(not any(p.is_symlink() for p in [src, *src.parents] if p != pack.parent), "symlink in training input")
            if entry["kind"] == "public":
                require(rel.parts[0] in ("instruction.md", "environment"), "public input outside public task surface")
            else:
                require(rel.parts[0] == "solution", "answer must be explicitly under solution/")
            out = dest / "train" / task["id"] / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, out)
            manifest.append({"task": task["id"], "kind": entry["kind"], "path": out.relative_to(dest).as_posix(), "sha256": digest(out)})
    (dest / "prompt.txt").write_text(
        "Read only the training tasks and reference answers under /input/train. Return a complete "
        "SKILL.md containing reusable scientific methods, assumptions and validation checks. "
        "Do not copy answers or invent facts.\n",
        encoding="utf-8")
    pack_hashes = {t["id"]: digest(resolve(base, t["pack"])) for t in tasks}
    write(dest / "manifest.json", {"group": lock["design"]["group_id"], "design_sha256": lock["design_sha256"], "prompt_sha256": digest(dest / "prompt.txt"), "inputs": manifest})
    write(root / "private/stage_bindings" / f"{digest(dest / 'manifest.json')}.json", {"pack_hashes": pack_hashes})
    print(f"staged {len(manifest)} explicitly approved training files at {dest}")


def check_stage(stage_dir, lock, base, root):
    manifest = read(stage_dir / "manifest.json")
    require(manifest["design_sha256"] == lock["design_sha256"], "stage belongs to a different design")
    binding = read(root / "private/stage_bindings" / f"{digest(stage_dir / 'manifest.json')}.json")
    for task in lock["design"]["tasks"]:
        require(digest(resolve(base, task["pack"])) == binding["pack_hashes"][task["id"]], "task pack changed since staging")
    expected = {"manifest.json", "prompt.txt"}
    require(digest(stage_dir / "prompt.txt") == manifest["prompt_sha256"], "generator prompt changed")
    for entry in manifest["inputs"]:
        rel = Path(entry["path"])
        require(not rel.is_absolute() and ".." not in rel.parts and rel.parts[0] == "train", "unsafe stage manifest path")
        require(entry["task"] in task_map(lock) and task_map(lock)[entry["task"]]["role"] == "train", "stage contains non-training task")
        require(digest(stage_dir / rel) == entry["sha256"], "staged training input changed")
        expected.add(rel.as_posix())
    actual = set()
    for path in stage_dir.rglob("*"):
        require(not path.is_symlink(), "symlink inside stage")
        if path.is_file():
            actual.add(path.relative_to(stage_dir).as_posix())
    require(actual == expected, f"unexpected or missing stage files: {sorted(actual ^ expected)}")
    return binding


def freeze(args):
    root, lock, base = context(args.group)
    stage_dir = Path(args.stage).resolve()
    binding = check_stage(stage_dir, lock, base, root)
    skill = Path(args.skill).resolve()
    require(args.isolation != "docker-read-only-input" or getattr(args, "_trusted_generator", False), "real isolation must be recorded by generate-skill")
    require(skill.is_file() and skill.name == "SKILL.md" and not Path(args.skill).is_symlink() and skill.stat().st_size,
            "provide a nonempty regular SKILL.md")
    target = root / "private/skill"
    require(not target.exists(), "skill already frozen")
    target.mkdir(parents=True)
    shutil.copyfile(skill, target / "SKILL.md")
    write(target / "provenance.json", {"design_sha256": lock["design_sha256"], "pack_hashes": binding["pack_hashes"], "stage_manifest_sha256": digest(stage_dir / "manifest.json"), "skill_sha256": digest(target / "SKILL.md"), "generator": args.generator, "isolation": args.isolation})
    print(f"frozen skill {digest(target / 'SKILL.md')}")


def generate_skill(args):
    root, lock, base = context(args.group)
    stage_dir = Path(args.stage).resolve()
    check_stage(stage_dir, lock, base, root)
    require(shutil.which("docker") is not None, "Docker is required for isolated skill generation")
    require(os.environ.get("OPENAI_API_KEY"), "OPENAI_API_KEY is required inside the isolated generator")
    output = Path(args.output).resolve()
    require(not output.exists(), "skill output already exists")
    require(not output.is_relative_to(root) and not root.is_relative_to(output), "generator output must be outside the private group")
    require(not output.is_relative_to(stage_dir) and not stage_dir.is_relative_to(output), "generator output must be separate from input")
    for task in lock["design"]["tasks"]:
        pack = resolve(base, task["pack"])
        require(not output.is_relative_to(pack) and not pack.is_relative_to(output), "generator output overlaps a task package")
    output.mkdir(parents=True)
    prompt = (stage_dir / "prompt.txt").read_text(encoding="utf-8")
    command = [
        "docker", "run", "--rm", "-i", "--read-only", "--tmpfs", "/tmp",
        "--mount", f"type=bind,src={stage_dir / 'train'},dst=/input/train,readonly",
        "--mount", f"type=bind,src={output},dst=/out",
        "-e", "OPENAI_API_KEY", "-e", "HOME=/tmp", "-e", "CODEX_HOME=/tmp/codex", "-w", "/input/train",
        "--entrypoint", "codex", args.image, "exec", "--sandbox", "read-only", "--skip-git-repo-check",
        "-c", 'model_provider="training"', "-c", 'model_providers.training.name="Training endpoint"',
        "-c", 'model_providers.training.wire_api="responses"', "-c", 'model_providers.training.env_key="OPENAI_API_KEY"',
        "-c", "model_providers.training.base_url=" + json.dumps(os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"),
        "--model", args.model,
        "--output-last-message", "/out/SKILL.md", "-",
    ]
    if getattr(args, "network", None):
        command[2:2] = ["--network", args.network]
    result = subprocess.run(command, input=prompt, text=True, capture_output=True)
    logs = (result.stdout + "\n" + result.stderr).replace(os.environ["OPENAI_API_KEY"], "[REDACTED]")
    (output / "generator.log").write_text(logs, encoding="utf-8")
    require(result.returncode == 0, f"isolated generator failed with code {result.returncode}; see generator.log")
    skill = output / "SKILL.md"
    require(skill.is_file() and skill.stat().st_size, "generator did not create SKILL.md")
    write(output / "generation_receipt.json", {"image": args.image, "model": args.model, "network": getattr(args, "network", None),
          "stage_manifest_sha256": digest(stage_dir / "manifest.json"), "skill_sha256": digest(skill), "isolation": "docker-read-only-input"})
    args.skill = str(skill)
    args.generator = args.model
    args.isolation = "docker-read-only-input"
    args._trusted_generator = True
    freeze(args)


def run_trials(args):
    root, lock, base = context(args.group)
    require(os.name != "nt" and shutil.which("bash"), "real Harbor trials require the Linux Harbor server")
    import fcntl
    with (root / "private/run.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("this group already has a calibration process") from exc
        return run_locked(args, root, lock, base)


def run_locked(args, root, lock, base):
    require(args.repeats > 0, "repeats must be positive")
    require(args.budget == "task-toml", "the runner supports the fixed task-toml budget")
    structure = read(root / "private/structure.json")
    require(structure["pass"] and structure.get("review_checks_run") and checks_current(structure, lock, base),
            "run validate --review-checks on the current packages and review materials first")
    skill = root / "private/skill/SKILL.md"
    provenance = read(root / "private/skill/provenance.json")
    require(provenance["isolation"] == "docker-read-only-input" and digest(skill) == provenance["skill_sha256"], "need an isolated, frozen skill")
    require(provenance["design_sha256"] == lock["design_sha256"] and provenance["pack_hashes"] == structure["pack_hashes"],
            "skill was generated for a different design or packages")
    require(args.stage.startswith(("qwen", "opus", "sol", "astra")), "stage must select a normal solver")
    repo = HERE.parents[1]
    run_eval = repo / "experiments/tools/run_eval.sh"
    plan = {"repeats": args.repeats, "stage": args.stage, "model": args.model, "budget": args.budget,
            "design_sha256": lock["design_sha256"], "skill_sha256": provenance["skill_sha256"],
            "pack_hashes": structure["pack_hashes"]}
    plan_file = root / "private/run-plan.json"
    if plan_file.exists():
        require(read(plan_file) == plan, "real run plan changed: create a separate experiment group")
    else:
        write(plan_file, plan)
    failures = 0
    for task in lock["design"]["tasks"]:
        if task["role"] != "test":
            continue
        pack = resolve(base, task["pack"])
        require(digest(pack) == structure["pack_hashes"][task["id"]], "test pack changed since validation")
        for condition in ("base", "skill"):
            for repeat in range(1, args.repeats + 1):
                record_path = root / "private/runs" / task["id"] / condition / f"{repeat:03}.json"
                if record_path.exists():
                    previous = read(record_path)
                    require(previous["model"] == args.model and previous["budget"] == args.budget
                            and previous["pack_sha256"] == digest(pack)
                            and previous["skill_sha256"] == (digest(skill) if condition == "skill" else None)
                            and previous["mode"] == "real",
                            f"existing record uses a different configuration: {record_path}")
                    failures += previous["status"] != "valid"
                    continue
                work = root / "private/run_control" / task["id"] / condition / f"{repeat:03}-{uuid.uuid4().hex[:10]}"
                work.mkdir(parents=True, exist_ok=False)
                pointer = work / "archive.txt"
                env = os.environ.copy()
                env.update(review_environment(task, base))
                env["SCI_GROUP_EXPECTED_MODEL"] = args.model
                env["SCI_GROUP_PROTOCOL_FILE"] = str(root / "private/run_control" / task["id"] / "protocol.json")
                env["SCI_GROUP_OUTPUT_POINTER"] = str(pointer)
                env["SCI_GROUP_RUN_ID"] = f"{name(lock['design']['group_id'])}-{task['id']}-{condition}-{repeat:03}"
                env["SCI_GROUP_LEDGER"] = str(root / "private/group-results.csv")
                env.pop("SCI_GROUP_SKILL", None)
                if condition == "skill":
                    env["SCI_GROUP_SKILL"] = str(skill)
                result = subprocess.run(["bash", str(run_eval), str(pack), args.stage], cwd=repo, env=env, capture_output=True, text=True)
                logs = result.stdout + "\n" + result.stderr
                for key in ("OPENAI_API_KEY", "SOL_API_KEY", "QWEN_CLOUD_API_KEY", "JUSTMYTOKEN_API_KEY"):
                    if env.get(key):
                        logs = logs.replace(env[key], "[REDACTED]")
                (work / "runner.log").write_text(logs, encoding="utf-8")
                try:
                    require(result.returncode == 0 and pointer.is_file(), f"Harbor runner exit {result.returncode}, archive pointer available: {pointer.is_file()}")
                    archive = Path(pointer.read_text(encoding="utf-8").strip())
                    manifest = read(archive / "manifest.json")
                    require(manifest["agent_model_name"] == args.model, "runner model differs from requested model")
                    require(manifest["sha256"] == structure["pack_hashes"][task["id"]], "runner pack hash mismatch")
                    require(manifest.get("transfer_skill_sha256") == (digest(skill) if condition == "skill" else None), "runner skill hash mismatch")
                    require(manifest.get("solver_protocol_sha256") and manifest.get("solver_instruction_sha256"), "missing checked protocol or solver instruction")
                    trials = summarize_run.find_trials(archive)
                    require(len(trials) == 1, "expected exactly one Harbor trial")
                    collect(argparse.Namespace(group=str(root), task=task["id"], condition=condition, repeat=repeat,
                            trial=str(trials[0]), stage=args.stage, model=args.model, budget=args.budget, mode="real",
                            effective_pack_sha256=manifest["effective_task_sha256"], verified_run=True, manifest=manifest))
                    failures += read(record_path)["status"] != "valid"
                except (OSError, ValueError, KeyError) as exc:
                    failures += 1
                    write(record_path, {"group": lock["design"]["group_id"], "task": task["id"], "condition": condition,
                          "repeat": repeat, "design_sha256": lock["design_sha256"], "pack_sha256": structure["pack_hashes"][task["id"]],
                          "skill_sha256": provenance["skill_sha256"] if condition == "skill" else None,
                          "model": args.model, "budget": args.budget, "stage": args.stage, "status": "invalid",
                          "failure_kind": "runner_or_archive",
                          "reason": f"{exc} (see {work / 'runner.log'})", "reward": None, "points": {}, "mode": "real"})
    return int(bool(failures))


def review_environment(task, base):
    result = {}
    for field, env in (("review_materials", "SCI_REVIEW_MATERIALS"), ("grading_review_dir", "SCI_REVIEW_DIR")):
        if task.get(field):
            result[env] = str(resolve(base, task[field]))
    return result


def checks_current(structure, lock, base):
    if structure.get("design_sha256") != lock["design_sha256"]:
        return False
    for task in lock["design"]["tasks"]:
        pack = resolve(base, task["pack"])
        if not pack.is_dir() or digest(pack) != structure["pack_hashes"].get(task["id"]):
            return False
    return all(Path(p).is_dir() and digest(p) == checksum for p, checksum in structure.get("review_hashes", {}).items())


def validate(args):
    root, lock, base = context(args.group)
    errors = []
    hashes = {}
    review_checks = getattr(args, "review_checks", False)
    single_checks = args.single_checks or review_checks
    review_hashes = {}
    checks = {}
    for task in lock["design"]["tasks"]:
        task_id = task["id"]
        pack = resolve(base, task["pack"])
        if not (pack / "task.toml").is_file():
            errors.append(f"{task['id']}: missing Harbor task.toml: {pack}")
            continue
        hashes[task["id"]] = digest(pack)
        if not (pack / "instruction.md").is_file() or not (pack / "solution").is_dir() or not (pack / "tests").is_dir():
            errors.append(f"{task['id']}: missing instruction, solution or tests")
        commands = []
        if single_checks:
            commands.append(("check_task", [str(pack), "--stage", "draft"]))
        env = dict(os.environ, **review_environment(task, base))
        if review_checks:
            commands.append(("pipeline_gate", [str(pack), "--stage", "review"]))
            try:
                materials = (Path(env["SCI_REVIEW_MATERIALS"]) if env.get("SCI_REVIEW_MATERIALS")
                             else pack_paths.evidence_dir(pack, HERE.parents[1]) / "review").resolve()
                commands.append(("review_ready", ["check", str(pack), "--materials", str(materials)]))
                directories = {materials}
                if env.get("SCI_REVIEW_DIR"):
                    directories.add(Path(env["SCI_REVIEW_DIR"]))
                for directory in directories:
                    if directory.is_dir():
                        review_hashes[str(directory.resolve())] = digest(directory)
            except ValueError as exc:
                errors.append(f"{task_id}: review material path: {exc}")
        checks[task_id] = {}
        for tool, arguments in commands:
            result = subprocess.run([sys.executable, "-B", str(HERE / (tool + ".py")), *arguments],
                                    env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
            log = root / "private/checks" / task_id / (tool + ".log")
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
            checks[task_id][tool] = {"passed": result.returncode == 0, "log": log.relative_to(root).as_posix()}
            if result.returncode:
                errors.append(f"{task_id}: {tool} failed (see {log.relative_to(root)})")
    if len(hashes) != len(set(hashes.values())):
        errors.append("identical packages among task group members")
    members = [{"task": t["id"], "role": t["role"], "pack": t["pack"], "sha256": hashes.get(t["id"]),
                "version": pack_paths.task_version(resolve(base, t["pack"])) if t["id"] in hashes else None}
               for t in lock["design"]["tasks"]]
    out = {"design_sha256": lock["design_sha256"], "pack_hashes": hashes, "members": members, "single_checks_run": single_checks,
           "review_checks_run": review_checks, "review_hashes": review_hashes, "checks": checks,
           "errors": errors, "pass": not errors}
    write(root / "private/structure.json", out)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return int(bool(errors))


def get_point(trial, point):
    try:
        details = read(trial / "verifier/details.json")
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if isinstance(details, list):
        matches = [item for item in details if isinstance(item, dict) and item.get("id") == point]
        if len(matches) != 1 or str(matches[0].get("reason", "")).startswith("ERROR:"):
            return None
        value = summarize_run.numeric(matches[0].get("score"))
        if value is None or not 0 <= value <= 1:
            return None
        return bool(value) if value in (0, 1) else value
    if not isinstance(details, dict):
        return None
    for section in ("gates", "items", "side_tasks", "checks", "core"):
        item = details.get(section, {}).get(point) if isinstance(details.get(section), dict) else None
        if isinstance(item, bool):
            return item
        if isinstance(item, dict):
            if item.get("error") or str(item.get("reason", "")).startswith("ERROR:"):
                return None
            if isinstance(item.get("passed"), bool):
                return item["passed"]
            if item.get("status") in ("pass", "passed", "fail", "failed"):
                return item["status"] in ("pass", "passed")
            value = summarize_run.numeric(item.get("score"))
            if value is not None and 0 <= value <= 1:
                return value
    return None


def collect(args):
    root, lock, base = context(args.group)
    task = task_map(lock).get(args.task)
    require(task and task["role"] == "test", "not a test task")
    require(args.repeat > 0, "repeat must be positive")
    trial = Path(args.trial).resolve()
    assessment = summarize_run.assess(trial, args.stage)
    reward_detail = summarize_run.load_json(trial / "verifier/reward.json") or {}
    failure_kind = None
    if assessment.status != "valid":
        failure_kind = "trial_unresolved"
        if (not (trial / "result.json").exists()) or "scorer crashed" in assessment.reason:
            failure_kind = "runner_or_verifier"
        elif "AgentTimeout" in assessment.reason:
            failure_kind = "solver_timeout"
    if reward_detail.get("judge_ok") == 0 or reward_detail.get("truth_error") or reward_detail.get("error"):
        assessment.status = "invalid"
        assessment.reason = "verifier reports failed judge, ground truth or scoring"
        failure_kind = "verifier"
    points = sorted({c["score_point"] for c in lock["design"]["coverage"] if c["test_task"] == args.task} | set(task.get("guard_points", [])))
    skill_hash = None
    if args.condition == "skill":
        skill_path = root / "private/skill/SKILL.md"
        provenance = read(root / "private/skill/provenance.json")
        skill_hash = digest(skill_path)
        require(skill_hash == provenance["skill_sha256"], "frozen skill changed")
    record = {
        "group": lock["design"]["group_id"], "task": args.task,
        "condition": args.condition, "repeat": args.repeat,
        "design_sha256": lock["design_sha256"], "pack_sha256": digest(resolve(base, task["pack"])),
        "effective_pack_sha256": getattr(args, "effective_pack_sha256", None),
        "skill_sha256": skill_hash, "model": args.model, "budget": args.budget,
        "stage": args.stage,
        "solver_protocol_sha256": getattr(args, "manifest", {}).get("solver_protocol_sha256"),
        "solver_instruction_sha256": getattr(args, "manifest", {}).get("solver_instruction_sha256"),
        "status": assessment.status, "reason": assessment.reason, "failure_kind": failure_kind,
        "reward": assessment.reward if assessment.status == "valid" else None,
        "points": {p: get_point(trial, p) if assessment.status == "valid" else None for p in points},
        "trial": str(trial), "mode": args.mode,
        "runner_verified": bool(getattr(args, "verified_run", False)),
    }
    dest = root / "private/runs" / args.task / args.condition / f"{args.repeat:03}.json"
    require(not dest.exists(), f"run record already exists: {dest}")
    write(dest, record)
    print(json.dumps(record, ensure_ascii=False, indent=2))


REVIEW_CHECKS = ("train_support", "independent_test", "copy_answer_probe", "single_task_scoring", "information_isolation")


def review(args):
    root, lock, base = context(args.group)
    record = read(args.record)
    reviewer = name(record["reviewer"])
    require(record.get("independent") is True, "reviewer must declare an independent review")
    require(record.get("decision") in ("pass", "fail"), "review decision must be pass or fail")
    for key in REVIEW_CHECKS:
        item = record.get("checks", {}).get(key, {})
        require(item.get("result") in ("pass", "fail", "pending"), f"invalid review check: {key}")
        require(bool(str(item.get("evidence", "")).strip()), f"missing review evidence: {key}")
    if record["decision"] == "pass":
        require(all(record["checks"][key]["result"] == "pass" for key in REVIEW_CHECKS), "cannot pass with failed or pending checks")
    bindings = {"design_sha256": lock["design_sha256"],
                "pack_hashes": {t["id"]: digest(resolve(base, t["pack"])) for t in lock["design"]["tasks"]}}
    for key, value in bindings.items():
        require(key not in record or record[key] == value, f"review concerns another version: {key}")
        record[key] = value
    dest = root / "private/reviews" / f"{reviewer}.json"
    require(not dest.exists(), "reviewer record already exists")
    write(dest, record)
    print(dest)


def report(args):
    from task_group_probe import evaluate_probes

    root, lock, base = context(args.group)
    files = sorted((root / "private/runs").glob("*/*/*.json"))
    records = [read(f) for f in files]
    lines = [f"# 题组审核与迁移报告：{lock['design']['group_id']}", "",
             f"用途：{lock['design'].get('usage', 'development')}。正式评测需使用独立留出的题组。", ""]
    if lock.get("calibrated_from"):
        lines.append(f"开发校准返工来源：{lock['calibrated_from']['group']}，原设计 {lock['calibrated_from']['design_sha256']}。")
    lines.extend(["## 预定迁移关系", ""])
    for c in lock["design"]["coverage"]:
        lines.append(f"- {c['train_task']} → {c['test_task']} / {c['score_point']}。可沿用：{c['method']} 测试须重新判断：{c['reassess']} 训练依据：{c['train_evidence']}")
    lines.extend(["", "## 题组质量", ""])
    structure = root / "private/structure.json"
    quality_checks = False
    current_hashes = {t["id"]: digest(resolve(base, t["pack"])) for t in lock["design"]["tasks"] if resolve(base, t["pack"]).is_dir()}
    if structure.exists():
        s = read(structure)
        fresh = checks_current(s, lock, base)
        quality_checks = s["pass"] and fresh and s.get("review_checks_run", False)
        if s.get("members"):
            lines.extend(["|题包|角色|版本|SHA-256 前 12 位|", "|---|---|---|---|"])
            for member in s["members"]:
                lines.append(f"|{member['task']}|{member['role']}|{member['version'] or '未知'}|{(member['sha256'] or '待打包')[:12]}|")
            lines.append("")
        lines.append(f"结构和已选检查：{'通过' if s['pass'] and fresh else '未通过或已过期'}。单题草稿预检：{'已运行' if s['single_checks_run'] else '未运行'}。定稿审核门禁：{'已运行' if s.get('review_checks_run') else '未运行'}。")
        for task_id, checks in s.get("checks", {}).items():
            if checks:
                lines.append(f"- {task_id}：" + "，".join(f"[{tool} {'通过' if entry['passed'] else '失败'}]({Path(entry['log']).as_posix()})" for tool, entry in checks.items()))
        lines.extend(f"- 需处理：{e}" for e in s["errors"])
    else:
        lines.append("结构检查：未运行。")
    reviews = []
    for path in sorted((root / "private/reviews").glob("*.json")):
        review = read(path)
        if review.get("design_sha256") == lock["design_sha256"] and review.get("pack_hashes") == current_hashes:
            reviews.append(review)
            lines.append(f"独立审核 {review.get('reviewer', path.stem)}：{review.get('decision', '待定')}")
            for key in REVIEW_CHECKS:
                item = review.get("checks", {}).get(key, {})
                lines.append(f"- {key}：{item.get('result', 'pending')}；依据：{item.get('evidence', '未提供')}")
        else:
            lines.append(f"独立审核 {path.stem}：已过期，须重新审核。")
    required = lock["design"].get("reviewers", 1)
    decisions = [r.get("decision") for r in reviews]
    probes = evaluate_probes(root, lock, base)
    for probe in probes:
        method = {"python-fixture": "本地 Python 评分器", "harbor": "Harbor 容器"}.get(probe.get("backend"), "无有效回执")
        scores = "、".join(f"{p}={float(v):g}" if v is not None else f"{p}=缺失" for p, v in probe["points"].items())
        evidence = Path(probe["evidence"]).as_posix() if probe.get("evidence") else None
        lines.append(f"- 原样复制 {probe['train_task']} → {probe['test_task']}（{method}）：{scores or probe['reason']}。"
                     + (f"[评分回执]({evidence})" if evidence else "待试做。"))
    missing = []
    if not quality_checks:
        missing.append("待补单题检查或结构检查" if not structure.exists() or not s.get("single_checks_run") else "待通过单题定稿门禁")
    if len(reviews) < required:
        missing.append(f"待交独立审核 {len(reviews)}/{required}")
    def copy_evidence_reviewed(probe):
        if probe.get("accepted_for_quality") and probe["status"] == "pass":
            return True
        if probe["status"] != "partial" or probe.get("backend") != "harbor":
            return False
        return bool(reviews) and all(
            r["checks"]["copy_answer_probe"]["result"] == "pass"
            and probe["evidence"] in r["checks"]["copy_answer_probe"]["evidence"]
            for r in reviews)

    if not probes or not all(copy_evidence_reviewed(p) for p in probes):
        missing.append("待补完整的 Harbor 照搬试验")
    if "fail" in decisions or any(p["status"] == "leak" for p in probes):
        quality = "需返工或解释照搬得分" if any(p["status"] == "leak" for p in probes) else "需返工"
        if missing:
            quality += "，" + "，".join(missing)
    else:
        quality = "，".join(missing) or "通过"
    lines.append(f"题组质量：{quality}。需 {required} 份独立审核；不能仅凭模型涨分判合格。")
    lines.extend(["", "## 迁移试做", ""])
    observed = []
    guard_drops = []
    incomplete = False
    plan_file = root / "private/run-plan.json"
    planned = read(plan_file)["repeats"] if plan_file.exists() else None
    for task in lock["design"]["tasks"]:
        if task["role"] != "test":
            continue
        subset = [r for r in records if r["task"] == task["id"]]
        models = {(r["model"], r["budget"], r["pack_sha256"], r["mode"], r.get("stage")) for r in subset}
        protocols = {r.get("solver_protocol_sha256") for r in subset if r.get("runner_verified") and r["status"] == "valid"}
        lines.append(f"### {task['id']}")
        lines.append("运行性质：" + (", ".join(sorted({r["mode"] for r in subset})) if subset else "尚无运行") + "。")
        if not subset:
            incomplete = True
            lines.append("两组均无有效求解记录，待运行后比较目标评分点和约束项。\n")
            continue
        both = {r["condition"] for r in subset} == {"base", "skill"}
        skill_hashes = {r["skill_sha256"] for r in subset if r["condition"] == "skill"}
        comparable = (both and len(models) == 1 and len(skill_hashes) == 1 and len(protocols) <= 1 and
                      all(r["design_sha256"] == lock["design_sha256"] and r["pack_sha256"] == current_hashes.get(task["id"])
                          for r in subset) and all(r["mode"] == "offline" or r.get("runner_verified")
                          for r in subset if r["status"] == "valid"))
        lines.append(f"可比配置：{'一致' if comparable else '缺失、不一致或未经运行器核验'}。无效运行保留但不计入统计。")
        for condition in ("base", "skill"):
            runs = [r for r in subset if r["condition"] == condition]
            valid = [r for r in runs if r["status"] == "valid"]
            if planned and len(valid) != planned:
                lines.append(f"- {condition} 计划 {planned} 次，有效 {len(valid)} 次。")
                incomplete = True
            for invalid in (r for r in runs if r["status"] != "valid"):
                lines.append(f"- {condition} 第 {invalid['repeat']} 次 {invalid['status']}（{invalid.get('failure_kind') or '原因待核查'}）：{invalid['reason']}")
            rewards = [r["reward"] for r in valid]
            lines.append(f"- {condition}：有效 {len(valid)}/{len(runs)}，平均整题得分 {sum(rewards)/len(rewards):.3f}" if rewards else f"- {condition}：有效 {len(valid)}/{len(runs)}，暂无可用整题得分。")
            all_points = {c["score_point"] for c in lock["design"]["coverage"] if c["test_task"] == task["id"]} | set(task.get("guard_points", []))
            for point in sorted(all_points):
                values = [r["points"].get(point) for r in valid]
                known = [x for x in values if isinstance(x, (bool, int, float)) and math.isfinite(x)]
                full = sum(x == 1 for x in known)
                mean = f"{sum(known)/len(known):.3f}" if known else "无"
                lines.append(f"  - {point}：通过 {full}/{len(known)}，平均分 {mean}，缺失逐项证据 {len(values)-len(known)}。")
        if comparable:
            for point in sorted(all_points):
                rates = {}
                for condition in ("base", "skill"):
                    valid = [r for r in subset if r["condition"] == condition and r["status"] == "valid"]
                    values = [r["points"].get(point) for r in valid]
                    if values and all(isinstance(value, (bool, int, float)) and math.isfinite(value) for value in values):
                        rates[condition] = sum(values) / len(values)
                if len(rates) == 2:
                    delta = rates["skill"] - rates["base"]
                    kind = "约束项" if point in task.get("guard_points", []) else "迁移评分点"
                    lines.append(f"- {kind} {point}：skill 减 base 的平均逐项得分为 {delta:+.3f}（小样本描述性比较）。")
                    if point in task.get("guard_points", []):
                        if delta < 0:
                            guard_drops.append(f"{task['id']}/{point}")
                    else:
                        observed.append(delta)
                else:
                    lines.append(f"- {point}：逐项证据不足，无法比较。")
                    incomplete = True
        else:
            incomplete = True
        lines.append("")
    if not observed or incomplete:
        result = "证据不足，尚不能判断全部指定评分点"
    else:
        signs = set("上升" if delta > 0 else "下降" if delta < 0 else "持平" for delta in observed)
        result = "逐项描述性结果包括" + "、".join(sorted(signs))
    if records and all(r["mode"] == "offline" for r in records):
        result = "离线模拟：" + result
    if any(r["mode"] == "real" and not r.get("runner_verified") for r in records):
        result += "；存在未经运行器核验的手工导入记录"
    lines.append("迁移结论：" + result + "。小样本结果需结合独立审核解释，模拟结果不代表真实模型表现。")
    if guard_drops:
        lines.append("观察到约束项平均分下降：" + "、".join(guard_drops) + "。")
    target = root / "report.md"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    development_pilot.register(sub)
    p = sub.add_parser("design")
    p.add_argument("--after-revision", help="use item-level feedback from an earlier training revision")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--pilot", help="development pilot with frozen targets")
    mode.add_argument("--unpiloted-design", action="store_true", help="traditional joint design, including formal holdouts")
    p.add_argument("--source", action="append", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--pack-root", required=True)
    p.add_argument("--train", type=int, default=2)
    p.add_argument("--test", type=int, default=1)
    p.add_argument("--codex", default="codex")
    p.add_argument("--project", default=str(HERE.parents[1]))
    p.add_argument("--model")
    p.add_argument("--probe-protocol", help="private frozen inputs and scoring probes for development only")
    p.add_argument("--revise", help="previous design to revise after a failed probe")
    p.add_argument("--prior-audit", help="previous report, replayed before the revision")
    p.set_defaults(func=design_group)
    p = sub.add_parser("freeze-methods", help="lock public inputs, complete method implementations and shared budget before scoring")
    p.add_argument("design")
    p.add_argument("--probe-protocol", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--output", required=True)
    p.set_defaults(func=freeze_methods)
    p = sub.add_parser("audit-design", help="check A-only and B-only mistakes and transfer of the training conclusion")
    p.add_argument("design")
    p.add_argument("--probe-protocol", required=True)
    p.add_argument("--output", required=True)
    p.set_defaults(func=audit_design)
    p.add_argument("--method-lock")
    p.add_argument("--blind-run", help="optional directory of a sealed local no-skill trial")
    p.add_argument("--method-review", help="post-score residual evidence bound to the frozen method lock")
    p = sub.add_parser("prepare")
    p.add_argument("design")
    p.add_argument("--output", required=True)
    p.add_argument("--calibrated-from")
    p.add_argument("--probe-protocol", help="replay the development controls before preparing a checked design")
    p.set_defaults(func=prepare)
    p.add_argument("--method-lock")
    p.add_argument("--blind-run")
    p.add_argument("--method-review")
    p = sub.add_parser("author")
    p.add_argument("group")
    p.add_argument("--task", required=True)
    p.add_argument("--codex", default="codex")
    p.add_argument("--project", default=str(HERE.parents[1]))
    p.add_argument("--model")
    p.set_defaults(func=author)
    p = sub.add_parser("stage-skill")
    p.add_argument("group")
    p.add_argument("--output", required=True)
    p.set_defaults(func=stage)
    p = sub.add_parser("freeze-skill")
    p.add_argument("group")
    p.add_argument("--stage", required=True)
    p.add_argument("--skill", required=True)
    p.add_argument("--generator", required=True)
    p.add_argument("--isolation", required=True)
    p.set_defaults(func=freeze)
    p = sub.add_parser("generate-skill")
    p.add_argument("group")
    p.add_argument("--stage", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--network", help="Docker network with access to the model endpoint")
    p.set_defaults(func=generate_skill)
    p = sub.add_parser("validate")
    p.add_argument("group")
    p.add_argument("--single-checks", action="store_true")
    p.add_argument("--review-checks", action="store_true")
    p.set_defaults(func=validate)
    p = sub.add_parser("collect")
    p.add_argument("group")
    p.add_argument("--task", required=True)
    p.add_argument("--condition", choices=("base", "skill"), required=True)
    p.add_argument("--repeat", type=int, required=True)
    p.add_argument("--trial", required=True)
    p.add_argument("--stage", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--budget", required=True)
    p.add_argument("--mode", choices=("real", "offline"), required=True)
    p.set_defaults(func=collect)
    p = sub.add_parser("report")
    p.add_argument("group")
    p.set_defaults(func=report)
    p = sub.add_parser("review")
    p.add_argument("group")
    p.add_argument("--record", required=True)
    p.set_defaults(func=review)
    p = sub.add_parser("run")
    p.add_argument("group")
    p.add_argument("--stage", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--budget", required=True)
    p.add_argument("--repeats", type=int, default=3)
    p.set_defaults(func=run_trials)
    args = parser.parse_args()
    try:
        result = args.func(args)
        return result or 0
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(f"task group error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
