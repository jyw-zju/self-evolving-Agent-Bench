#!/usr/bin/env python3
"""Fail-closed grading design, execution evidence and independent-review gates.

This checks evidence and contract consistency, not the scientific truth of prose.
A passing review gate is a grading-quality prerequisite, not task/difficulty acceptance.
"""
from __future__ import annotations
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import os
import json
import math
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_contract import pack_hashes, validate, ctrf_items, component_contract
import empirical_calibration
import programmatic_verification
import gate_matrix
import pack_paths

CONTRACT = "authoring/grading_contract.json"
REVIEW = "review/grading_review.json"  # legacy in-pack root; records now live outside the pack (pack_paths.review_path)
CRITERIA = ("scientific_basis", "missing_policy", "dependency_independence", "reporting")
SCENARIOS = ("missing_file", "missing_row", "nonfinite", "undefined")
KINDS = {"oracle", "equivalent", "nop", "single_fault", "combined_fault", "missing", "invalid", "boundary"}
# Revision 19 (knowledge/difficulty-and-turns.md §2.11): form-five tasks.
ANALYSIS_MIN_STEPS = 3
ANALYSIS_MIN_UNITS = 5  # revision 20 (user 2026-11-15): was 10
ANALYSIS_ERROR_KINDS = ("domain_default", "missed_correction", "wrong_convention", "other")

def analysis_gap(m):
    """Framework §6.4 gap in units of W for m gating items (alpha 0.05 split over m)."""
    return 2.1 if m <= 5 else 2.2 if m <= 10 else 2.3

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def obj(path):
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected JSON object")
    return value

def present(value):
    return value is not None and value != "" and value != [] and value != {}

def numbers(value):
    if type(value) in (int,float):
        return math.isfinite(value)
    if isinstance(value,dict):
        return bool(value) and all(numbers(v) for v in value.values())
    return False

def rubric_rel(pack):
    """Pack-relative name of the rubric, wherever it is stored (pack or evidence copy)."""
    for name in pack_paths.RUBRIC_NAMES:
        if pack_paths.authoring_file(pack, name).is_file():
            return name
    return pack_paths.RUBRIC_NAMES[0]

def design_hash(pack):
    """Bind reviews to executable inputs, rubric claims and the design contract."""
    values = pack_hashes(pack)
    for name in (rubric_rel(pack), CONTRACT):
        path = pack_paths.authoring_file(pack, name)
        if path.is_file():
            value = obj(path)
            if name.endswith("rubric.json"):
                value.get("negative_matrix", {}).pop("status", None)
            values[name] = hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
    return hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()

def add_review_checks(review, author_run_id, add):
    add("review.independent", bool(review.get("reviewer_run_id")) and review["reviewer_run_id"] != author_run_id,
        "independent reviewer run is recorded")
    add("review.blockers", review.get("blocking_issues") == [], "no unresolved scientific or contract blockers")
    for criterion in CRITERIA:
        entry = review.get("criteria", {}).get(criterion, {})
        add("review." + criterion, entry.get("verdict") == "pass" and present(entry.get("reason")),
            f"review explicitly accepts {criterion} with a reason")
    add("review.time", programmatic_verification.utc_timestamp(review.get("reviewed_utc")),
        "review time is explicit UTC")


def audit(pack, stage="review", review_dir=None, calibration=None, verification=None):
    rows = []
    def add(code, ok, message):
        rows.append({"id":code,"ok":bool(ok),"message":message})
    def read(name, code):
        try:
            return obj(pack_paths.authoring_file(pack, name))
        except (OSError,ValueError,TypeError) as exc:
            add(code,False,str(exc))
            return {}
    def evidence(ref, code, base=None):
        if not isinstance(ref,dict) or not ref.get("path") or not ref.get("sha256"):
            add(code,False,"evidence needs path and sha256")
            return None
        # A review record outside the pack names its report relative to its own
        # folder; everything else is relative to the pack.
        if base is None and not (pack/ref["path"]).is_file() and str(ref["path"]).startswith("authoring/"):
            # Revision 28: author-side evidence lives in <evidence>/authoring/, same relative path.
            outside = pack_paths.internal_dir(pack)
            if outside is not None and (outside/ref["path"]).is_file():
                base = outside
        base = (base or pack).resolve()
        path = (base/ref["path"]).resolve()
        # Evidence cannot silently resolve to arbitrary host state.
        if not path.is_relative_to(base):
            add(code,False,"evidence must be a file within the task pack or the review folder")
            return None
        ok = path.is_file() and sha(path) == ref["sha256"]
        add(code,ok,f"evidence matches: {ref['path']}")
        return path if ok else None

    if calibration is None:
        outside = pack_paths.internal_dir(pack)
        if outside is not None:
            candidate = outside / "authoring/evidence/empirical_calibration.json"
            if candidate.is_file():
                calibration = candidate

    if isinstance(calibration, str):
        calibration = Path(calibration)

    def check_calibration(code):
        if calibration is None:
            add(code, False, "provide an external empirical calibration record")
            return
        try:
            message = empirical_calibration.verify(pack, calibration)
        except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            add(code, False, f"empirical calibration: {exc}")
        else:
            add(code, True, message)

    if stage == "calibration":
        check_calibration("calibration.empirical")
        return rows

    # An explicitly selected record wins. A partial legacy contract still
    # fails its normal checks instead of silently switching review paths.
    verification = pack_paths.verification_path(pack, verification)
    if verification is not None or not pack_paths.has_grading_contract(pack):
        for name in ("task.toml", "instruction.md", "tests/test.sh"):
            path = pack / name
            add("programmatic." + name, path.is_file() and path.stat().st_size > 0, f"required verifier input: {name}")
        if stage == "design":
            return rows
        if calibration is None and verification is not None:
            candidate = verification.parent / "empirical-calibration.json"
            if candidate.is_file():
                calibration = candidate
        if calibration is not None:
            check_calibration("calibration.empirical")
        try:
            if verification is None:
                raise ValueError("provide programmatic_verification.json or --verification")
            matrix = programmatic_verification.validate_matrix(pack, verification)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            add("programmatic.matrix", False, str(exc))
            return rows
        add("programmatic.matrix", True, f"verified {len(matrix['cases'])} executed cases")
        if stage == "review":
            review_file = (review_dir or verification.parent) / "grading_review.json"
            try:
                if review_file.resolve().is_relative_to(pack.resolve()):
                    raise ValueError("keep the independent review outside the task pack")
                review = obj(review_file)
            except (OSError, ValueError, TypeError) as exc:
                add("review.record", False, str(exc))
                return rows
            add("review.current", review.get("task_checksum") == matrix["task_checksum"],
                "review is bound to the current Harbor task")
            add("review.matrix", review.get("matrix_sha256") == sha(verification),
                "review binds the executed case manifest and reports")
            if calibration is not None:
                add("review.calibration", calibration.is_file() and review.get("calibration_sha256") == sha(calibration),
                    "review binds the empirical calibration")
            add_review_checks(review, matrix["author_run_id"], add)
        return rows

    rubric = read(rubric_rel(pack),"rubric")
    contract = read(CONTRACT,"design.contract")
    if not rubric:
        add("rubric.nonempty",False,"rubric must be a nonempty object")
        return rows
    declared = [rubric.get("core_judgement",{}).get("id")] + [
        x.get("id") for x in rubric.get("gates",[])+rubric.get("side_tasks",[])]
    add("design.ids",all(isinstance(k,str) and k for k in declared) and len(set(declared))==len(declared),
        "every scored item has a unique ID")
    if not contract:
        if not any(r["id"]=="design.contract" for r in rows):
            add("design.contract.nonempty",False,"grading contract must be a nonempty object")
        # Still expose actual matrix failures on legacy packs, not only a missing-file message.
        if stage != "design":
            matrix = rubric.get("negative_matrix",{})
            if matrix.get("file"):
                record = read(matrix["file"],"matrix.record")
                if record:
                    for i,(ok,msg) in enumerate(gate_matrix.check_evidence(rubric,record)):
                        if not ok:
                            add(f"matrix.legacy.{i}",ok,msg)
        return rows
    add("design.version",contract.get("schema_version")==1,"grading contract schema_version is 1")
    add("design.author",present(contract.get("author_run_id")),"authoring run is recorded")
    item_rows = contract.get("items",[])
    ids = [i.get("id") for i in item_rows]
    if not all(isinstance(i,str) for i in ids):
        add("design.items",False,"item IDs must be strings")
        return rows
    items = {i["id"]:i for i in item_rows}
    add("design.items",len(ids)==len(set(ids)) and set(ids)==set(declared),
        "contract items match rubric items exactly")
    instruction = (pack/"instruction.md").read_text() if (pack/"instruction.md").exists() else ""
    try:
        defs = {n.name for n in ast.walk(ast.parse(pack_paths.scorer_path(pack).read_text()))
                if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
    except (OSError,SyntaxError):
        defs = set()
    owners = {}
    # Side items are paper conclusions. With the agent online, a qualitative
    # conclusion (direction, significance, ranking) survives any resampling and
    # can be copied from the abstract. Every side item must say what the
    # paper's own value or conclusion is and show that submitting it fails
    # (revision 7, construction/pipeline.md §1.1).
    side_ids = {x.get("id") for x in rubric.get("side_tasks",[]) if x.get("id")}
    for key in sorted(side_ids & set(items)):
        copy = items[key].get("paper_copy")
        ok = isinstance(copy,dict) and present(copy.get("value")) and copy.get("fails") is True
        add("design."+key+".paper_copy",ok,
            f"{key}: paper_copy names the paper's own value and records that submitting it fails")
        thr = items[key].get("threshold")
        add("design."+key+".numeric",numbers(thr),
            f"{key}: side item is scored on a recomputed number with a finite threshold, not a copied conclusion")
    for key,item in items.items():
        tag = "design."+key
        for field in ("estimand","measured","units","scientific_rationale","instruction_excerpt","check_function"):
            add(tag+"."+field,present(item.get(field)),f"{key}: {field} is explicit")
        excerpt=item.get("instruction_excerpt")
        add(tag+".public",bool(excerpt) and excerpt in instruction,f"{key}: rule is in the current instruction")
        add(tag+".function",item.get("check_function") in defs,f"{key}: named check function exists")
        fields=item.get("owns",[])
        add(tag+".owns",isinstance(fields,list) and bool(fields),f"{key}: owns observable fields")
        for f in fields:
            add(tag+".owner."+str(f),f not in owners,f"{f}: one scoring owner")
            owners[f]=key
        deps=item.get("depends_on",[])
        add(tag+".dependencies",isinstance(deps,list) and set(deps)<=set(items) and key not in deps,
            f"{key}: dependencies name other scored items")
        mode=item.get("comparison")
        add(tag+".comparison",mode in ("truth","conditional"),f"{key}: comparison is truth or conditional")
        if deps:
            add(tag+".no_duplicate_truth",mode=="conditional",
                f"{key}: downstream scoring recomputes from submitted inputs; global reference differences are diagnostic")
        elif mode=="conditional":
            add(tag+".anchor",False,f"{key}: a conditional item requires a truth-anchored dependency")
        add(tag+".threshold",numbers(item.get("threshold")),f"{key}: finite numeric threshold, including zero")
        basis=item.get("basis",{})
        add(tag+".basis",isinstance(basis,dict) and present(basis.get("source")) and present(basis.get("reason")),
            f"{key}: scientific source and threshold justification")
        if isinstance(basis,dict):
            evidence(basis.get("evidence"),tag+".basis_evidence")
        tol=item.get("tolerance",{})
        value=tol.get("value") if isinstance(tol,dict) else None
        valid_tol=isinstance(tol,dict) and tol.get("kind") in ("exact","absolute","relative","scaled_absolute") and type(value) in (int,float) and math.isfinite(value) and value>=0
        add(tag+".tolerance",valid_tol,f"{key}: explicit tolerance kind and finite magnitude")
        if valid_tol and tol["kind"]=="exact":
            add(tag+".exact",value==0,f"{key}: exact comparison has zero numerical tolerance")
        if stage!="design" and valid_tol and tol["kind"]!="exact":
            path=evidence(tol.get("calibration"),tag+".calibration")
            if path:
                cal=obj(path)
                error=cal.get("max_error")
                # Check the reported error against the declared tolerance and
                # the units and conditions of its calibration.
                if tol.get("basis")=="empirical":
                    add(tag+".empirical_basis",cal.get("basis")=="empirical"
                        and empirical_calibration.text(cal.get("source"))
                        and empirical_calibration.text(cal.get("rationale")),
                        f"{key}: empirical accuracy basis records its source and applicable conditions")
                    add(tag+".calibration_value",empirical_calibration.finite(error) and 0<=error<=value,
                        f"{key}: observed max_error <= stated tolerance")
                    add(tag+".calibration_metric",cal.get("units")==item.get("units")
                        and cal.get("kind")==tol["kind"], f"{key}: calibration units and comparison kind match")
                elif tol.get("basis")=="representation" or cal.get("basis")=="representation":
                    decimals=cal.get("decimals")
                    add(tag+".representation",type(decimals) is int and decimals>=0
                        and present(cal.get("statement_rule")),
                        f"{key}: representation tolerance names the decimals the statement allows")
                    bound=0.5*10**(-decimals) if type(decimals) is int and decimals>=0 else -1.0
                    # A stored float64 can sit a few ulp past the decimal bound
                    # the text form allows; that is representation noise, not a
                    # looser tolerance. One part in 1e6 plus 1e-12 covers it at
                    # any plausible magnitude without admitting a real excess.
                    limit=bound*(1+1e-6)+1e-12 if bound>=0 else -1.0
                    add(tag+".representation_bound",type(error) in (int,float) and math.isfinite(error)
                        and 0<=error<=value and value>=bound and (limit<0 or error<=limit),
                        f"{key}: the tolerance covers the rounding at those decimals and the measured value")
                    add(tag+".calibration_metric",cal.get("units")==item.get("units")
                        and cal.get("kind")==tol["kind"],
                        f"{key}: calibration units and comparison kind match")
                else:
                    impls=cal.get("implementations",[])
                    add(tag+".independent",len(impls)>=2 and cal.get("independent") is True,
                        f"{key}: independent implementations are declared for reviewer verification")
                    hashes=[]
                    for ix,ref in enumerate(impls):
                        q=evidence(ref,tag+f".implementation.{ix}")
                        if q: hashes.append(sha(q))
                    add(tag+".distinct_implementations",len(set(hashes))>=2,
                        f"{key}: implementation files are distinct")
                    add(tag+".calibration_value",type(error) in (int,float) and math.isfinite(error) and 0<=error<=value,
                        f"{key}: observed max_error <= stated tolerance in matching units")
                    add(tag+".calibration_metric",cal.get("units")==item.get("units") and cal.get("kind")==tol["kind"],
                        f"{key}: calibration units and comparison kind match")
    # Every conditional chain must end at truth; cycles are invalid.
    def anchored(key, seen):
        if key in seen or key not in items: return False
        item=items[key]; deps=item.get("depends_on",[])
        if not deps: return item.get("comparison")=="truth"
        return all(anchored(d,seen|{key}) for d in deps)
    for key in items:
        add("design."+key+".anchored",anchored(key,set()),f"{key}: acyclic chain ends at independent truth")

    policies=contract.get("missing_policies",[])
    seen=set()
    for policy in policies:
        pid=policy.get("id","?")
        add("missing."+pid+".unique",pid not in seen,"unique missing-policy ID")
        seen.add(pid)
        for field in ("scenario","rule","denominator","instruction_excerpt","case_id"):
            add("missing."+pid+"."+field,present(policy.get(field)),f"{pid}: {field} is explicit")
        add("missing."+pid+".threshold",numbers(policy.get("threshold")),f"{pid}: explicit finite missing threshold")
        excerpt=policy.get("instruction_excerpt")
        add("missing."+pid+".public",bool(excerpt) and excerpt in instruction,f"{pid}: policy is public")
        affected=policy.get("affected_items",[])
        add("missing."+pid+".items",bool(affected) and set(affected)<=set(items),f"{pid}: affected items are declared")
    scenarios={p.get("scenario") for p in policies}
    for key in SCENARIOS:
        add("missing.coverage."+key,key in scenarios,f"policy covers {key}")
    # This declares allowed actions explicitly; whether prose omitted one is a reviewer obligation.
    # An empty list is a claim in its own right: no discard or set-aside is permitted, and the
    # statement and the scorer must both say so. A non-empty list must give each action a rule.
    actions=contract.get("allowed_actions")
    add("missing.actions",isinstance(actions,list),"allowed discard/set-aside actions are explicitly enumerated (or empty)")
    for action in actions or []:
        add("missing.action."+action,any(p.get("action")==action and p.get("scenario")=="allowed_action" for p in policies),
            f"allowed action {action} has rule, denominator and test case")
    # Revision 14: method tasks carry a method block (knowledge/grading-contract.md).
    method=contract.get("method") if contract.get("task_kind")=="method" else None
    if method is not None:
        method=method if isinstance(method,dict) else {}
        deliverable=method.get("deliverable")
        add("method.deliverable",isinstance(deliverable,dict) and deliverable.get("kind") in ("program","per_instance_table"),
            "method: deliverable.kind is program or per_instance_table")
        draws=method.get("hidden_draws")
        add("method.draws",isinstance(draws,list) and 1<=len(draws)<=6 and
            all(isinstance(d,dict) and present(d.get("path")) and present(d.get("sha256")) and present(d.get("placement")) and present(d.get("seed_sha256")) for d in draws),
            "method: 1-6 withheld draws, each with path, sha256, placement and seed_sha256")
        add("method.family",present(method.get("family_statement")),"method: family_statement quoted from the instruction")
        inst=method.get("instances")
        add("method.instances",isinstance(inst,dict) and bool(inst) and all(isinstance(v,dict) and present(v.get("unit")) and numbers(v.get("denominator")) for v in inst.values()),
            "method: every gating item names its instance unit and denominator")
        add("method.tradeoffs",isinstance(method.get("tradeoff_pairs"),list),"method: tradeoff_pairs listed (may be empty)")
        add("method.panel",present(method.get("panel")),"method: performance panel path declared")
        tb=contract.get("tolerance_basis") or {}
        if calibration is None:
            add("method.sigma",all(k in tb for k in ("sigma_c","sigma_b","draws","alpha_per_draw")),
                "method: tolerance_basis carries sigma_c, sigma_b, draws, alpha_per_draw")
    # Revision 19: a complex domain analysis task (form five) needs no planted
    # trap. Its wrong paths are the natural mistakes of each analysis step, and
    # every gating item still needs one that clears the framework §6.4 gap.
    analysis=None
    if contract.get("task_kind")=="analysis" or "analysis" in contract:
        analysis=contract.get("analysis")
        analysis=analysis if isinstance(analysis,dict) else {}
        steps=analysis.get("steps")
        step_ids={s.get("id") for s in steps if isinstance(s,dict)} if isinstance(steps,list) else set()
        add("analysis.expertise",present(analysis.get("expertise")),
            "analysis: states the domain expertise the task needs (official difficult)")
        add("analysis.steps",isinstance(steps,list) and len(steps)>=ANALYSIS_MIN_STEPS and
            all(isinstance(s,dict) and present(s.get("id")) and present(s.get("name")) and present(s.get("expertise")) for s in steps)
            and len(step_ids)==len(steps),
            f"analysis: >={ANALYSIS_MIN_STEPS} distinct steps, each with id, name and expertise")
        q=analysis.get("q_score") or {}
        score=q.get("score") if isinstance(q,dict) else None
        tier=q.get("tier") if isinstance(q,dict) else None
        expected=("A" if score>=5 else "B" if score>=3 else None) if numbers(score) else None
        add("analysis.q_score",tier in ("A","B") and tier==expected,
            "analysis: Q score in tier A (>=5) or B (3-4), tier matches score")
        units=analysis.get("units")
        add("analysis.units",numbers(units) and units>=ANALYSIS_MIN_UNITS,
            f"analysis: >={ANALYSIS_MIN_UNITS} independent grading units")
        add("analysis.uniqueness",present(analysis.get("uniqueness")),"analysis: why the answer is unique and reproducible")
        gating=[x for x in [rubric.get("core_judgement",{}).get("id")]+[g.get("id") for g in rubric.get("gates",[])] if x]
        tb=contract.get("tolerance_basis") or {}
        m=tb.get("m") if type(tb.get("m")) is int and tb.get("m")>0 else len(gating)
        need=analysis_gap(m)
        paths=analysis.get("error_paths")
        paths=paths if isinstance(paths,list) else []
        add("analysis.error_paths",bool(paths),"analysis: wrong paths listed")
        for i,p in enumerate(paths):
            p=p if isinstance(p,dict) else {}
            ok=(p.get("item") in gating and p.get("step") in step_ids and p.get("kind") in ANALYSIS_ERROR_KINDS
                and present(p.get("mistake")) and present(p.get("source")) and numbers(p.get("delta_over_W")))
            add(f"analysis.error_path.{i}",ok,
                f"analysis: wrong path {i} names a gating item, a listed step, a kind, the mistake, its source and delta_over_W")
        # Revision 20: the task needs one gating item a natural wrong path clears by
        # the gap; the other gating items no longer need their own wrong path.
        bests={key:max([p.get("delta_over_W") for p in paths if isinstance(p,dict) and p.get("item")==key and numbers(p.get("delta_over_W"))] or [0])
               for key in gating}
        top=max(bests.values() or [0])
        if calibration is None:
            add("analysis.gap",top>=need,
                f"at least one gating item has a natural wrong path past {need}W (m={m}); best {top}")
        elif stage != "design" and method is None:
            check_calibration("analysis.gap")
    if stage=="design":
        return rows

    matrix=rubric.get("negative_matrix",{})
    # SCI_MATRIX_RECORD: a replay record kept outside a frozen pack whose in-pack copy is stale
    # (the pack cannot change without changing its checksum). It must still match the current
    # design hash below, so a record for another design cannot pass.
    if os.environ.get("SCI_MATRIX_RECORD"):
        try:
            record=obj(Path(os.environ["SCI_MATRIX_RECORD"]))
        except (OSError,ValueError,TypeError) as exc:
            add("matrix.record",False,str(exc)); record={}
    else:
        record=read(matrix.get("file","__missing__"),"matrix.record")
    for i,(ok,msg) in enumerate(gate_matrix.check_evidence(rubric,record)):
        add(f"matrix.{i}",ok,msg)
    expected_hash=design_hash(pack)
    add("matrix.current",record.get("design_sha256")==expected_hash,"executed matrix matches current design, rubric and code")
    add("matrix.completed",bool(record.get("completed_utc")) and record.get("pack_unchanged") is True,
        "matrix completed against an unchanged pack")
    cases={c.get("id"):c for c in matrix.get("cases",[])}
    ran={c.get("id"):c for c in record.get("cases",[])}
    deps_map=gate_matrix.dependencies(rubric)
    kinds={c.get("kind") for c in cases.values()}
    for kind in ("oracle","equivalent","nop"):
        add("matrix.kind."+kind,kind in kinds,f"executed matrix includes {kind}")
    for cid,case in cases.items():
        add("matrix."+cid+".kind",case.get("kind") in KINDS,f"{cid}: scenario type declared before execution")
        run=ran.get(cid,{})
        for field in ("kind","mutates","components","policy_ids"):
            # An undeclared list and an empty one are the same statement: the case
            # does not carry that metadata. Comparing None with [] would fail a
            # case whose design never mentioned the field.
            left, right = run.get(field), case.get(field)
            add("matrix."+cid+"."+field,(left or None)==(right or None),f"{cid}: executed {field} matches predeclared design")
        if case.get("kind")=="single_fault":
            # One changed factor, not necessarily one failed item: a fault upstream
            # of other items legitimately lights them too, as long as every extra
            # failure is downstream of the root it was injected into. The declared
            # expectation is the root plus its closure; the exact observed set is
            # data, not a claim the case has to reproduce.
            target=case.get("expect_failed") or []
            mutations=case.get("mutates",[])
            root=case.get("root") or (target[0] if len(target)==1 else None)
            deps={k:v.get("depends_on",[]) for k,v in items.items()}
            if root not in items:
                add("matrix."+cid+".single",False,f"{cid}: a single fault must name a declared root")
            else:
                reach=gate_matrix.dependency_closure(root,deps)
                failures=set(run.get("failed") or [])
                ok=(bool(mutations) and set(mutations)<=set(items[root].get("owns",[])))
                add("matrix."+cid+".single",
                    ok and root in failures and failures<=reach,
                    f"{cid}: changes only one declared owner's fields; every failure is downstream of it")
        if case.get("kind")=="combined_fault":
            # A component names a case that injects one fault, or an item
            # directly when no single-fault case exists for that pair. Both
            # forms mean "this root is broken too"; each root must fail and the
            # union of the closures bounds what may appear.
            parts=case.get("components",[]) or []
            roots=[]
            for part in parts:
                sub=cases.get(part)
                if sub is not None:
                    roots.append(sub.get("root") or (sub.get("expect_failed") or [None])[0]
                                 if sub.get("root") or len(sub.get("expect_failed") or [])==1 else None)
                elif part in items:
                    roots.append(part)
            roots=[r for r in roots if r]
            ok=len(parts)>=2 and bool(roots) and all(r in items for r in roots)
            reach=set().union(*[gate_matrix.dependency_closure(r,deps_map) for r in roots]) if ok else set()
            failed=set(run.get("failed") or [])
            add("matrix."+cid+".combined",
                ok and all(r in failed for r in roots) and failed<=reach,
                f"{cid}: independent simultaneous faults remain visible")
        # replay_pack.py keeps each case's live reports inside the record, so a
        # record carries no host path (official no_extraneous_files). Records
        # written before that point at the verifier folder instead.
        inline=run.get("reports") if isinstance(run.get("reports"),dict) else None
        report=inline or run.get("verifier_dir")
        if report:
            try:
                if inline:
                    details=inline["details"]; ctrf=inline["ctrf"]
                    if not isinstance(details,dict) or not isinstance(ctrf,dict):
                        raise ValueError("inline reports must be JSON objects")
                else:
                    folder=Path(report)
                    details=obj(folder/"details.json"); ctrf=obj(folder/"ctrf.json")
                expected_components=component_contract(contract)
                errors=validate(run.get("reward"),details,ctrf,list(items),expected_components)
                add("matrix."+cid+".reports",not errors,f"{cid}: live per-item reports consistent: {errors}")
                recorded={k:{f:v.get(f) for f in ("measured","threshold")} for k,v in details["items"].items()}
                reporting={k:{f:v.get(f) for f in ("measured","threshold")} for k,v in ctrf_items(details,expected_components).items()}
                for test in ctrf.get("results",{}).get("tests",[]):
                    metric=test.get("extra")
                    if not isinstance(metric,dict) or "measured" not in metric or "threshold" not in metric:
                        try:
                            metric=json.loads(test.get("message",""))
                        except (TypeError,ValueError):
                            metric=None
                    add("matrix."+cid+"."+str(test.get("name"))+".ctrf_values",
                        isinstance(metric,dict) and {k:metric.get(k) for k in ("measured","threshold")}==reporting.get(test.get("name")),
                        f"{cid}: CTRF measurements match details.json")
                add("matrix."+cid+".measurements",recorded==run.get("measured"),f"{cid}: record matches actual measurements")
                for key, item in items.items():
                    value=details["items"].get(key,{})
                    actual=value.get("measured",{})
                    # An item that could not compute because its input was missing
                    # or non-finite reports that explicitly instead of the contract
                    # metric. What the policy demands is the explicit measurement,
                    # not that the item pretend it had data.
                    explicit_missing=isinstance(actual,dict) and any(
                        str(k).startswith(("missing","invalid","nonfinite","undefined"))
                        and type(v) in (int,float) and math.isfinite(v) and v>0
                        for k,v in actual.items())
                    missing=explicit_missing or (case.get("kind") in ("missing","invalid","boundary","nop") and any(
                        p.get("case_id")==cid and key in p.get("affected_items",[])
                        and p.get("scenario") in ("missing_file","missing_row","nonfinite","undefined")
                        for p in policies))
                    add("matrix."+cid+"."+key+".metric",
                        missing or isinstance(actual,dict) and item.get("measured") in actual,
                        f"{cid}/{key}: reports the contract metric")
                    if not missing:
                        add("matrix."+cid+"."+key+".threshold",
                            value.get("threshold")==item.get("threshold"),
                            f"{cid}/{key}: emitted threshold equals the public contract")

            except (OSError,ValueError,KeyError,TypeError) as exc:
                add("matrix."+cid+".reports",False,f"{cid}: unreadable reports: {exc}")
        else:
            add("matrix."+cid+".reports",False,f"{cid}: no actual verifier reports")
    for key,item in items.items():
        # An item has to be exercised by some executed case, not necessarily by a
        # case that lights it alone: a downstream item is normally reached through
        # its upstream. What counts is what the run reported, not a copied list.
        lit_by={cid for cid,r in ran.items() if key in (r.get("failed") or [])}
        add("matrix.coverage."+key,bool(lit_by),f"{key}: exercised by at least one executed case")
    # One executed case must show a broken upstream item and a broken item
    # downstream of it at the same time. That is the only configuration in which
    # "the downstream item still scored on its own" can be demonstrated: with an
    # upstream-only failure, a check that silently skipped downstream items would
    # look identical. Read from the run's own failure lists, and require the pair
    # to be a declared dependency edge, not any two failures.
    deps_map=gate_matrix.dependencies(rubric)
    def genuine_pair(failed):
        failed=set(failed or [])
        return any(up in failed and any(up in deps_map.get(down,[]) for down in failed if down!=up)
                   for up in failed)
    # With no declared dependency edge there is no upstream/downstream pair to
    # demonstrate (every must-pass item scores on its own); the check then
    # passes vacuously and the per-case ".combined" checks still apply.
    has_edge=any(deps_map.get(k) for k in deps_map)
    add("matrix.combined.any",
        (not has_edge) or any(case.get("kind")=="combined_fault" and genuine_pair(ran.get(cid,{}).get("failed"))
            for cid,case in cases.items()),
        "an executed combined case shows an upstream error and a downstream error together"
        + ("" if has_edge else " (no dependency edge declared: not applicable)"))
    for policy in policies:
        cid=policy.get("case_id"); case=cases.get(cid,{}); run=ran.get(cid,{})
        # An empty submission is the nop case and a legitimate executor of the
        # missing-file policy: it exercises "readers fail explicitly" without
        # claiming a scientific mutation.
        add("missing."+policy.get("id","?")+".executed",case.get("kind") in ("missing","invalid","boundary","equivalent","nop")
            and run.get("as_expected") is True and policy.get("id") in (case.get("policy_ids") or []),
            f"missing/action policy {policy.get('id')} exercised by {cid}")
        if policy.get("scenario") in ("missing_file","missing_row","nonfinite"):
            affected=policy.get("affected_items",[])
            add("missing."+policy.get("id","?")+".failed_items",
                set(affected)<=set(run.get("failed",[]) or []),f"{cid}: missing/invalid input fails every declared reader")
            for key in affected:
                entry=run.get("measured",{}).get(key,{})
                measured=entry.get("measured",{})
                explicit=isinstance(measured,dict) and any(
                    k.startswith(("missing","invalid","nonfinite","undefined")) and type(v) in (int,float)
                    and math.isfinite(v) and v>0 for k,v in measured.items())
                # A reader reports the count its own input check produces: a
                # missing file, an invalid file, a non-finite cell. The policy
                # therefore lists the accepted threshold forms rather than one
                # fixed dict, and the emitted one has to be among them.
                forms=policy.get("threshold_forms") or [policy.get("threshold")]
                accepted=any(entry.get("threshold")==f for f in forms if f)
                add("missing."+policy.get("id","?")+"."+key+".values",
                    explicit and accepted,
                    f"{cid}/{key}: explicit missing/invalid measurement and declared threshold")
    if method is not None:
        panel=read(str(method.get("panel","__missing__")),"method.panel.record")
        correct=panel.get("correct") or []
        base=panel.get("baselines") or []
        runs={c.get("author_run_id") for c in correct if isinstance(c,dict)}
        add("method.panel.correct",len(correct)>=2 and len(runs)>=2 and None not in runs,
            "method panel: >=2 correct implementations with distinct author_run_id")
        # Revision 17: the clever obvious method is a prediction, not a member of
        # the wrong group. It may still be recorded (kind "obvious", or under
        # panel["predictions"]); it is neither required nor required to fail.
        # Revision 21 (user 2026-11-15): a working-point task (method.working_point
        # true, official nis3d / zebrafish style) is hard because the working point
        # has to be chosen without truth feedback. A baseline tuned on the truth
        # passes by construction there, so it is recorded but not in the wrong group,
        # and the gap inequality is replaced by the reference pass interval.
        wp=method.get("working_point") is True
        kinds={b.get("kind") for b in base if isinstance(b,dict)}
        skip={"obvious","oracle_tuned"} if wp else {"obvious"}
        wrong=[b for b in base if isinstance(b,dict) and b.get("kind") not in skip]
        need_kinds={"null"} if wp else {"null","oracle_tuned"}
        add("method.panel.baselines",len(wrong)>=(2 if wp else 3) and need_kinds<=kinds,
            "method panel: wrong-group baselines incl. trivial null"
            +(" (working point: >=2, oracle-tuned recorded only)" if wp else " and oracle-tuned baseline (>=3)"))
        def rate(m,key):
            n=m.get("seeds_total") or 0
            return (m.get(key) or 0)/n if n else 0.0
        add("method.panel.correct_pass",all(rate(c,"seeds_passed")>=0.8 for c in correct),
            "method panel: every correct implementation passes on >=8/10 seeds")
        if calibration is None:
            add("method.panel.baseline_fail",all(rate(b,"seeds_failed")>=0.8 for b in wrong),
                "method panel: every wrong-group baseline fails on >=8/10 seeds")
        nulls=[b for b in base if isinstance(b,dict) and b.get("kind")=="null"]
        add("method.panel.nulls",bool(nulls) and all(isinstance(b.get("per_draw_failed"),list) and b["per_draw_failed"] and all(b["per_draw_failed"]) for b in nulls),
            "method panel: trivial nulls fail on every withheld draw")
        sep=panel.get("separation") or {}
        if calibration is not None:
            check_calibration("method.panel.separation")
        elif wp:
            iv=sep.get("reference_pass_interval") or {}
            ok=(sep.get("threshold_ok") is True and present(iv.get("parameter"))
                and numbers(iv.get("low")) and numbers(iv.get("high")) and iv.get("high")>iv.get("low")
                and numbers(sep.get("reference_margin_sigma")))
            add("method.panel.separation",ok,
                "method panel (working point): thresholds hold for the correct group, the reference's free-parameter "
                "pass interval is reported (parameter, low < high) and the reference margin is reported")
        else:
            add("method.panel.separation",sep.get("threshold_ok") is True and sep.get("gap_ok") is True and numbers(sep.get("reference_margin_sigma")),
                "method panel: threshold placement and gap inequalities hold, reference margin reported")
        for pair in method.get("tradeoff_pairs") or []:
            a_,b_=(pair+[None,None])[:2] if isinstance(pair,list) else (None,None)
            # On a working-point task a baseline fixed at one end of the tradeoff
            # (including one tuned on the truth for that side) shows the pull.
            pool=[b for b in base if isinstance(b,dict) and b.get("kind")!="obvious"] if wp else wrong
            only_a=any(x.get("fails_only")==a_ for x in pool)
            only_b=any(x.get("fails_only")==b_ for x in pool)
            add(f"method.panel.tradeoff.{a_}.{b_}",only_a and only_b,
                f"method panel: tradeoff {a_}/{b_} has a baseline failing only each side")
    if analysis is not None:
        # Revision 19: each natural wrong path was actually run, not just named.
        for i,p in enumerate(analysis.get("error_paths") or []):
            if isinstance(p,dict):
                evidence(p.get("evidence"),f"analysis.error_path.{i}.evidence")
    if calibration is not None and method is None and analysis is None:
        check_calibration("calibration.empirical")
    if stage=="evidence":
        return rows
    review_file=pack_paths.review_path(pack, review_dir)
    try:
        review=obj(review_file)
    except (OSError,ValueError,TypeError) as exc:
        add("review.record",False,f"{exc} (review records live in evidence/<case>-<slug>/<version>/review/)")
        review={}
    inside=review_file.resolve().is_relative_to(pack.resolve())
    add("review.current",review.get("design_sha256")==expected_hash,"review is bound to current design and code")
    matrix_path=Path(os.environ["SCI_MATRIX_RECORD"]) if os.environ.get("SCI_MATRIX_RECORD") else pack_paths.authoring_file(pack,matrix.get("file","__missing__"))
    add("review.matrix",matrix_path.is_file() and review.get("matrix_sha256")==sha(matrix_path),
        "review is bound to the executed matrix")
    if calibration is not None:
        add("review.calibration",calibration.is_file() and review.get("calibration_sha256")==sha(calibration),
            "independent review binds the empirical calibration record")
    add_review_checks(review, contract.get("author_run_id"), add)
    report=evidence(review.get("report"),"review.document",None if inside else review_file.parent)
    return rows

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task")
    ap.add_argument("--stage",choices=("design","evidence","review","calibration"),default="review")
    ap.add_argument("--review-dir",help="folder holding grading_review.json; default: "
                    "evidence/<case>-<slug>/<version>/review/, then the legacy in-pack review/")
    ap.add_argument("--verification", type=Path, help="external programmatic verification record")
    ap.add_argument("--calibration", type=Path, help="external empirical calibration record")
    ap.add_argument("--json-out")
    ap.add_argument("--markdown-out")
    args=ap.parse_args()
    pack=Path(args.task).resolve()
    try:
        # SCI_REVIEW_DIR lets run_eval.sh point at a review kept outside the frozen review/
        # folder (a delivered pack whose review/ is already frozen) without editing the script.
        review_dir=args.review_dir or os.environ.get("SCI_REVIEW_DIR")
        rows=audit(pack,args.stage,Path(review_dir).resolve() if review_dir else None,args.calibration,args.verification)
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
        rows=[{"id":"invalid_contract","ok":False,"message":str(exc)}]
    failed=[r for r in rows if not r["ok"]]
    # Record the pack as it was named on the command line (a relative path stays relative),
    # so the gate record carries no host path into review materials (D-405).
    result={"task":args.task,"stage":args.stage,"checked_utc":datetime.now(timezone.utc).isoformat().replace("+00:00","Z"),
            "passed":not failed,"checks":len(rows),"failed":len(failed),"results":rows}
    if args.json_out:
        p=Path(args.json_out);p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n")
    lines=[f"# Grading pipeline: {args.stage}", "", result["checked_utc"], "",
           f"Verdict: {'PASS' if not failed else 'FAIL'} ({len(failed)} / {len(rows)} checks failed)", "",
           "| Check | Status | Evidence / reason |","| --- | --- | --- |"]
    lines += [f"| {r['id']} | {'PASS' if r['ok'] else 'FAIL'} | {r['message'].replace('|','/').replace(chr(10),' ')} |" for r in rows]
    if args.markdown_out:
        p=Path(args.markdown_out);p.parent.mkdir(parents=True,exist_ok=True);p.write_text("\n".join(lines)+"\n")
    for r in failed:
        print(f"FAIL {r['id']}: {r['message']}")
    print(json.dumps({k:v for k,v in result.items() if k!="results"},ensure_ascii=False))
    return int(bool(failed))
if __name__=="__main__":
    raise SystemExit(main())
