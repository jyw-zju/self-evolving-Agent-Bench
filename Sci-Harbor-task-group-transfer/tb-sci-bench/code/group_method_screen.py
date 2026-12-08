"""Freeze public-data baselines and replay whole submissions before group assembly."""
import csv
import hashlib
import io
import json
import re
import sqlite3
from pathlib import Path

from development_probes import audit_member, require


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def public_file(input_root, relative):
    path = (input_root / relative).resolve(strict=True)
    require(path.is_relative_to(input_root) and path.is_file(), "input outside the declared public directory")
    return path


def freeze(plan_path, design_hash, protocol_hash, test_ids):
    plan_path = Path(plan_path).resolve()
    plan = json.loads(plan_path.read_bytes())
    require(plan["version"] == 1 and set(plan["tasks"]) == test_ids, "method plan must cover every C")
    limit = plan["sqlite_vm_steps"]
    require(type(limit) is int and 1000 <= limit <= 100_000_000, "invalid shared SQL step budget")
    require(plan["methods"] and len({m["id"] for m in plan["methods"]}) == len(plan["methods"]),
            "provide distinct fixed methods")
    for task in plan["tasks"].values():
        root = (plan_path.parent / task["public_root"]).resolve(strict=True)
        task["public_root"] = str(root)
        fields = task["required_outputs"]
        require(task["files"] and task["tables"] and isinstance(fields, list) and fields
                and all(isinstance(f, str) and f for f in fields) and len(fields) == len(set(fields)),
                "missing public inputs or answer contract")
        task["hashes"] = {f: fingerprint(public_file(root, f).read_bytes()) for f in task["files"]}
        require(all(re.fullmatch("[A-Za-z][A-Za-z0-9_]*", k) and f in task["hashes"]
                    for k, f in task["tables"].items()), "undeclared public table")
    for m in plan["methods"]:
        require(isinstance(m["id"], str) and m["id"].strip() and m["id"] != "__blind__" and m["rationale"].strip()
                and set(m["sql"]) == test_ids, "each method needs a public rationale and one query per C")
        for query in m["sql"].values():
            require(isinstance(query, str) and query.strip(), "empty method implementation")
    return {"design_sha256": design_hash, "protocol_sha256": protocol_hash, "plan": plan}


def execute_method(db, query, limit):
    # Each method gets the same tables, in-memory engine and VM instruction allowance.
    ticks = 0
    def tick():
        nonlocal ticks
        ticks += 100
        return ticks >= limit
    db.set_progress_handler(tick, 100)
    try:
        rows = db.execute(query).fetchmany(2)
        require(len(rows) == 1 and len(rows[0]) == 1, "expected one complete JSON submission")
        answer = json.loads(rows[0][0])
        require(isinstance(answer, dict), "submission must be an object")
        return answer
    finally:
        db.set_progress_handler(None, 0)


def run_task(task, methods, task_id, limit):
    root = Path(task["public_root"])
    data = {f: public_file(root, f).read_bytes() for f in task["files"]}
    require(all(fingerprint(v) == task["hashes"][f] for f, v in data.items()), "frozen public input changed")
    answers, errors = {}, {}
    db = sqlite3.connect(":memory:")
    try:
        for alias, f in task["tables"].items():
            reader = csv.reader(io.StringIO(data[f].decode("utf-8-sig")),
                                delimiter="\t" if f.endswith(".tsv") else ",")
            columns = next(reader)
            quoted = ",".join('"' + c.replace('"', '""') + '" TEXT' for c in columns)
            db.execute(f'CREATE TABLE "{alias}" ({quoted})')
            params = ",".join("?" for _ in columns)
            db.executemany(f'INSERT INTO "{alias}" VALUES ({params})', reader)
        db.execute("PRAGMA query_only=ON")
        def allow(op, a, b, schema, caller):
            if op == sqlite3.SQLITE_FUNCTION and str(b).lower() in {
                "load_extension", "random", "randomblob", "changes", "last_insert_rowid", "total_changes",
                "date", "time", "datetime", "strftime", "julianday", "unixepoch",
                "current_time", "current_date", "current_timestamp"}:
                return sqlite3.SQLITE_DENY
            if op == sqlite3.SQLITE_READ and a not in task["tables"]:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK if op in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
                                                sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE) else sqlite3.SQLITE_DENY
        db.set_authorizer(allow)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
        for method in methods:
            key = method["id"]
            try:
                answer = execute_method(db, method["sql"][task_id], limit)
                require(all(f in answer and answer[f] is not None for f in task["required_outputs"]),
                        "incomplete required submission")
                answers[key] = answer
            except (ValueError, TypeError, sqlite3.Error) as error:
                errors[key] = str(error)
    finally:
        db.close()
    return answers, errors


def route_residual(evidence, coverage, task, method_id, differences):
    action = "review_scientific_cause"
    witnessed = any(d.get("present") and d["field"] == evidence.get("field")
                    and "submitted_value" in evidence and d["submitted"] == evidence["submitted_value"]
                    for d in differences)
    if evidence.get("method_id") != method_id or not witnessed:
        return {"action": action, "training_links": coverage,
                "reason": "need an attribution matching this method's actual missed value"}
    if evidence.get("cause") == "export_only":
        action = "review_output_contract"
    elif evidence.get("cause") == "outside_scope":
        action = "review_C_observations_or_claim"
    elif evidence.get("cause") == "scientific":
        ref, quote = evidence.get("public_file"), evidence.get("public_quote")
        if ref in task["hashes"] and quote and quote in public_file(Path(task["public_root"]), ref).read_text(encoding="utf-8-sig"):
            if evidence.get("training_reason") and evidence.get("training_task") in coverage:
                action = {"missing": "review_training", "present": "candidate_transfer_judgment"}.get(
                    evidence.get("training_support"), action)
    return {"action": action, "adjudication": evidence, "training_links": coverage}


def screen(lock, design, design_hash, protocol, protocol_hash, prior, blind=None, reviews=None):
    require(lock["design_sha256"] == design_hash and lock["protocol_sha256"] == protocol_hash,
            "method lock belongs to another design or scoring protocol")
    plan = lock["plan"]
    task_map = {t["id"]: t for t in design["tasks"] if t["role"] == "test"}
    require(set(plan["tasks"]) == set(protocol["tasks"]) == set(task_map), "test membership changed")
    runs = {m["id"]: {"answers": {}, "scores": {}, "errors": {}} for m in plan["methods"]}
    blind_scores = {}
    for tid, task in plan["tasks"].items():
        answers, errors = run_task(task, plan["methods"], tid, plan["sqlite_vm_steps"])
        spec = protocol["tasks"][tid]
        links = {(c["train_task"], c["score_point"]) for c in design["coverage"] if c["test_task"] == tid}
        rules = prior["tasks"][tid]["rules"]
        require(all(f in task["required_outputs"] for fields in rules.values() for f in fields),
                "whole submission contract omits scored fields")
        for key, error in errors.items():
            runs[key]["errors"][tid] = error
        for key, answer in answers.items():
            runs[key]["answers"][tid] = answer
        if blind and tid in blind:
            require("__blind__" not in runs, "reserved method name")
            answers["__blind__"] = blind[tid]
        scored = audit_member(task_map[tid], spec, design_hash == protocol["baseline_sha256"], links, answers)["scores"]
        for key in answers:
            points = scored["method/" + key]
            if key == "__blind__":
                blind_scores[tid] = points
            else:
                runs[key]["scores"][tid] = points
    report = {"methods": runs, "blind_scores": blind_scores, "budget_per_method_per_C": plan["sqlite_vm_steps"]}
    if any(run["errors"] for run in runs.values()):
        return dict(report, status="pending_complete_runs")
    totals = {key: sum(p["passed"] for row in run["scores"].values() for p in row.values())
              for key, run in runs.items()}
    # Declared order breaks ties; also disclose all ties. Never union winners' answers.
    best = max(totals, key=totals.get)
    residual, diagnoses = [], []
    for tid, row in runs[best]["scores"].items():
        for point, score in row.items():
            origin = prior["tasks"][tid].get("selection", {}).get(point, {})
            if not score["passed"]:
                residual.append([tid, point])
            if origin.get("decision") == "reselect":
                diagnosis = {"action": "review_C_observations_or_scoring", "shortcut_probes": origin["probes"]}
            elif score["passed"]:
                passed_blind = blind_scores.get(tid, {}).get(point, {}).get("passed")
                diagnosis = {"action": "lower_transfer_priority" if passed_blind else "covered_by_method"}
            elif any(d.get("reason") == "no conditional reference for submitted support" for d in score["differences"]):
                diagnosis = {"action": "review_C_scoring_reference"}
            else:
                linked = {c["train_task"]: c["train_evidence"] for c in design["coverage"]
                          if c["test_task"] == tid and c["score_point"] == point}
                evidence = (reviews or {}).get(tid, {}).get(point, {})
                diagnosis = route_residual(evidence, linked, plan["tasks"][tid], best, score["differences"])
            diagnoses.append(dict(diagnosis, task=tid, point=point, differences=score["differences"]))
    status = "covered_by_regular_method" if not residual else "review_residuals"
    if residual and all(d["action"] == "candidate_transfer_judgment" for d in diagnoses
                        if [d["task"], d["point"]] in residual):
        status = "residual_supported"
    return dict(report, status=status, best_method=best, tied_best=[k for k in totals if totals[k] == totals[best]],
                totals=totals, residual=residual, diagnoses=diagnoses)
