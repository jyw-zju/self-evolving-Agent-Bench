"""Replay three private design probes before spending a model-solving budget."""
import math


def require(test, message):
    if not test:
        raise ValueError(message)


def matches(value, expected, tolerance):
    if type(expected) in (int, float):
        return type(value) in (int, float) and math.isclose(value, expected, rel_tol=0, abs_tol=tolerance)
    return type(value) is type(expected) and value == expected


def compare_fields(response, reference, fields, tolerances):
    differences = []
    for field in fields:
        tolerance = tolerances.get(field, 0)
        require(type(tolerance) in (int, float) and math.isfinite(tolerance) and tolerance >= 0,
                "invalid numeric tolerance")
        if field not in response or not matches(response[field], reference[field], tolerance):
            differences.append({"field": field, "expected": reference[field],
                                "present": field in response, "submitted": response.get(field)})
    return differences


def point_scorer(task, spec, baseline, coverage):
    points = spec["points"]
    require(set(points) == {"a", "b"} and points["a"] != points["b"], "expected distinct A/B points")
    for role in ("a", "b"):
        require((spec["training"][role], points[role]) in coverage, f"missing {role} transfer link")
    require(spec["training"]["a"] != spec["training"]["b"], "expected distinct training tasks")
    contract = task.get("development_scoring")
    if contract is None and baseline:
        contract = spec["baseline_scoring"]
    require(isinstance(contract, dict) and contract.get("scope") == spec["scope"],
            "scoring contract missing or outside the frozen probe scope")
    rules = contract["required_fields"]
    gold = spec["expected"]
    reassessment = spec.get("reassessment_point", points["b"])
    require(any(point == reassessment for _, point in coverage), "uncovered reassessment point")
    scored_points = list(dict.fromkeys([*points.values(), reassessment]))
    for point in scored_points:
        fields = rules[point]
        allowed = spec["allowed_fields"][point]
        require(isinstance(fields, list) and fields and all(isinstance(f, str) for f in fields)
                and len(fields) == len(set(fields)) and set(fields) <= set(allowed)
                and set(fields) <= set(gold), f"unsupported fields: {point}")
        require(set(spec["core_fields"][point]) <= set(fields), f"original scientific target removed: {point}")
    references = [gold, *spec.get("other_valid_results", [])]
    basis = contract.get("downstream_basis", "reference_support")
    require(basis in ("reference_support", "submitted_support"), "unsupported downstream scoring basis")
    conditional = spec["submissions"]["a_wrong"]
    support_fields = spec["core_fields"][points["a"]]
    conditional_refs = list(references)
    if any(conditional[f] != gold[f] for f in support_fields):
        conditional_refs.append(conditional)
    def score_response(response):
        result = {}
        for point in scored_points:
            candidates = references
            if point == points["b"] and basis == "submitted_support":
                # The frozen A-only error was computed with the correct B method
                # on that specific intermediate. Do not grant an unconditional B pass.
                candidates = [ref for ref in conditional_refs
                              if all(f in response and response[f] == ref[f] for f in support_fields)]
                if not candidates:
                    result[point] = {"passed": False, "differences": [
                        {"field": f, "reason": "no conditional reference for submitted support"}
                        for f in support_fields]}
                    continue
            failures = [compare_fields(response, ref, rules[point], spec.get("absolute_tolerance", {}))
                        for ref in candidates]
            failed = min(failures, key=len)
            result[point] = {"passed": not failed, "differences": failed}
        return result

    return rules, score_response


def audit_member(task, spec, baseline, coverage, method_answers=None):
    rules, score_response = point_scorer(task, spec, baseline, coverage)
    points = spec["points"]
    reassessment = spec.get("reassessment_point", points["b"])
    scored_points = list(dict.fromkeys([*points.values(), reassessment]))
    references = [spec["expected"], *spec.get("other_valid_results", [])]
    require(any(spec["submissions"]["a_wrong"][f] != spec["expected"][f]
                for f in spec["core_fields"][points["a"]]),
            "A-wrong control must use a different intermediate result")
    rows = {}

    def score(label, response):
        rows[label] = score_response(response)

    for label in ("reference", "a_wrong", "b_wrong", "copy_conclusion"):
        score(label, spec["submissions"][label])
    for i, ref in enumerate(references[1:], 1):
        score(f"valid_alternative_{i}", ref)
    for method, response in (method_answers or {}).items():
        score("method/" + method, response)
    a, b = points["a"], points["b"]
    require(all(item["passed"] for item in rows["reference"].values()), "reference does not pass the frozen probes")
    checks = {
        "a_wrong_b_right":not rows["a_wrong"][a]["passed"] and rows["a_wrong"][b]["passed"],
        "a_right_b_wrong":rows["b_wrong"][a]["passed"] and not rows["b_wrong"][b]["passed"],
        "copy_conclusion":not rows["copy_conclusion"][reassessment]["passed"],
    }
    labels = {"a_wrong_b_right": "a_wrong", "a_right_b_wrong": "b_wrong", "copy_conclusion": "copy_conclusion"}
    counterexamples = {check: spec["submissions"][label] for check, label in labels.items() if not checks[check]}
    result = {"scope": spec["scope"], "rules": rules, "checks": checks, "scores": rows,
              "counterexamples": counterexamples}
    if "selection_probes" in spec or "public_candidate_sets" in spec:
        probes = spec.get("selection_probes", {})
        require(isinstance(probes, dict) and set(probes) <= set(scored_points),
                "selection probe targets an unknown point")
        domains = spec.get("public_candidate_sets", {})
        require(isinstance(domains, dict) and set(domains) <= set(scored_points),
                "candidate domain targets an unknown point")
        selection = {}
        for point in scored_points:
            findings = []
            cases = probes.get(point, [])
            require(isinstance(cases, list), "selection probes must be a list")
            if point in domains:
                domain = domains[point]
                require(isinstance(domain, dict) and domain.get("field") in rules[point]
                        and isinstance(domain.get("values"), list) and domain["values"]
                        and isinstance(domain.get("source"), str) and domain["source"].strip(),
                        "public candidate set needs a scored field, its values and their public source")
                cases = [*cases, {"rule": "select_all_public_candidates", "source": domain["source"],
                                  "skipped_judgment": "Candidate eligibility is never checked against observations.",
                                  "submission": {domain["field"]: domain["values"]}}]
            for index, case in enumerate(cases):
                require(isinstance(case, dict) and isinstance(case.get("submission"), dict)
                        and all(isinstance(case.get(k), str) and case[k].strip()
                                for k in ("skipped_judgment", "rule", "source")),
                        "selection probe needs a documented shortcut and submission")
                label = f"selection/{point}/{index}"
                score(label, case["submission"])
                findings.append({**case, "earned_point": rows[label][point]["passed"],
                                 "differences": rows[label][point]["differences"]})
            if any(f["earned_point"] for f in findings):
                decision = "reselect"
            elif findings:
                decision = "tested_shortcuts_rejected"
            else:
                decision = "pending_evidence"
            selection[point] = {"decision": decision, "probes": findings}
        result["selection"] = selection
    return result


def evaluate(design, design_hash, protocol):
    require(protocol.get("version") == 1, "unsupported development protocol version")
    tests = {t["id"]: t for t in design["tasks"] if t["role"] == "test"}
    require(tests and set(tests) == set(protocol["tasks"]), "test membership differs from frozen protocol")
    results = {}
    for key, task in tests.items():
        coverage = {(c["train_task"], c["score_point"]) for c in design["coverage"] if c["test_task"] == key}
        results[key] = audit_member(task, protocol["tasks"][key], design_hash == protocol["baseline_sha256"], coverage)
    ready = all(all(r["checks"].values()) for r in results.values())
    status = "ready_for_blind_pilot" if ready else "rework"
    selection_requested = ("selection_check_version" in design
                           or any("selection_probes" in s or "public_candidate_sets" in s
                                  for s in protocol["tasks"].values()))
    if selection_requested:
        decisions = [entry["decision"] for r in results.values() for entry in r.get("selection", {}).values()]
        if "reselect" in decisions:
            status = "reselect"
        elif any("selection" not in r for r in results.values()) or "pending_evidence" in decisions:
            status = "pending_selection_evidence"
    return {"checker_version": 3 if selection_requested else 2, "status": status, "tasks": results}
