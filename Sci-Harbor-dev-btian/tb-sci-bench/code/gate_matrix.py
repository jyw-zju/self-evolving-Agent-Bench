#!/usr/bin/env python3
"""Verify that a rubric.json describes the shape this branch requires.

A task must declare exactly one core judgement and at least one group gate,
each gate must carry a threshold, a group key, the name of the quantity it
reports, and a negative example, and no two gates may share a failure path
(the same upstream error counted twice).

The rubric also has to say, at the top level, how missing values are scored
(`missing_policy`), where its floating-point tolerance comes from
(`tolerance_basis`), and which executed record its negative matrix rests on
(`negative_matrix`).

The rubric is a diagnostic document: it is not summed into a score. This
script checks the shape, and with `--evidence` it also checks the rubric's
claims against the record an actual run of the negative matrix produced:

  gate_matrix.py <rubric.json> [previous-rubric.json] [--evidence <record.json>]

Exit code 0 when the shape is valid, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REQUIRED_ITEM_FIELDS = ("id", "description", "gold", "equivalence")
GATE_FIELDS = ("threshold", "group_by", "negative_example", "measured")
TOP_FIELDS = ("missing_policy", "tolerance_basis", "negative_matrix")
# No upper limit on the gate count: a gate is worth adding whenever it rests on
# its own group structure or its own estimand. What keeps attribution intact is
# the rule that two gates may not be lit by the same upstream error, not the count.


def load(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def check(rubric: dict, previous: dict | None = None) -> list[tuple[bool, str]]:
    out: list[tuple[bool, str]] = []
    core = rubric.get("core_judgement")
    gates = rubric.get("gates", [])
    checks = rubric.get("checks", [])

    out.append((isinstance(core, dict), "core_judgement is a single object"))
    if isinstance(core, dict):
        missing = [f for f in REQUIRED_ITEM_FIELDS if not core.get(f)]
        out.append((not missing, f"core_judgement carries id/description/gold/equivalence {missing or ''}".strip()))

    out.append((len(gates) >= 1, f"at least one gate ({len(gates)})"))
    for g in gates:
        gid = g.get("id", "?")
        missing = [f for f in GATE_FIELDS if g.get(f) in (None, "", [])]
        out.append((not missing, f"gate {gid} carries threshold/group_by/negative_example/measured {missing or ''}".strip()))

    paths = [g.get("failure_path") for g in gates if g.get("failure_path")]
    out.append((len(paths) == len(set(paths)),
                f"each gate has its own failure path, none repeated ({paths})"))
    for g in gates:
        out.append((bool(g.get("failure_path")),
                    f"gate {g.get('id', '?')} names the failure path it shares or owns"))

    for c in checks:
        # "no" is an answer (§3 of grading.md): a check that cannot locate a
        # failure says so, and `false` is the same answer in another spelling.
        # Only a missing key means the question was never answered.
        out.append(("locates_failure" in c,
                    f"check {c.get('id', '?')} states whether it can locate a failure"))

    # Side tasks are the paper's other conclusions. They are scored: a wrong side
    # task makes the run 0, but each one names its own field, so the failure is
    # still reported item by item.
    sides = rubric.get("side_tasks", [])
    for s in sides:
        sid = s.get("id", "?")
        missing = [f for f in ("field", "gold", "rule") if not s.get(f)]
        out.append((not missing, f"side task {sid} carries field/gold/rule {missing or ''}".strip()))
    out.append((all(s.get("id") for s in sides), "every side task has an id"))

    # A diagnostic check must never be the reason a run passes.
    veto = [c.get("id", "?") for c in checks if c.get("can_veto")]
    out.append((not veto, f"only core_judgement, gates and side tasks can fail a run ({veto or 'none'})"))

    # A version bump must not silently drop a gate. Raising a rubric's version
    # with `git checkout --` once discarded the working copy that held G7, and
    # nothing objected: 29 gates still passed every shape rule the matrix
    # applied. Comparing against the previous rubric catches the drop
    # even when the rebuilt rubric is internally consistent.
    if previous is not None:
        was = [g.get("id") for g in previous.get("gates", []) if isinstance(g, dict) and g.get("id")]
        now = {g.get("id") for g in gates if isinstance(g, dict)}
        lost = [gid for gid in was if gid not in now]
        out.append((not lost,
                    f"no gate from the previous rubric is missing ({lost})" if lost
                    else f"every gate of the previous rubric is still here ({len(was)})"))

    out.extend(check_policies(rubric))
    return out


def check_policies(rubric: dict) -> list[tuple[bool, str]]:
    """The three top-level statements grading.md §3–§5 requires."""
    out: list[tuple[bool, str]] = []

    missing = [f for f in TOP_FIELDS if not rubric.get(f)]
    out.append((not missing,
                f"rubric states missing_policy/tolerance_basis/negative_matrix {missing or ''}".strip()))

    policy = rubric.get("missing_policy")
    out.append((isinstance(policy, (str, dict)) and bool(policy),
                "missing_policy is a rule, not a placeholder"))

    basis = rubric.get("tolerance_basis")
    if isinstance(basis, dict):
        miss = [f for f in ("source", "evidence") if not basis.get(f)]
        out.append((not miss, f"tolerance_basis carries source/evidence {miss or ''}".strip()))
    else:
        out.append((False, "tolerance_basis is an object with source/evidence"))

    matrix = rubric.get("negative_matrix")
    if isinstance(matrix, dict):
        cases = matrix.get("cases") or []
        out.append((bool(matrix.get("file")), "negative_matrix names the record it was read from"))
        out.append((bool(cases), f"negative_matrix lists its cases ({len(cases)})"))
        unknown = [c.get("id", "?") for c in cases
                   if not set(c.get("expect_failed") or []) <= {g.get("id") for g in rubric.get("gates", [])}
                   | {s.get("id") for s in rubric.get("side_tasks", [])}
                   | {rubric.get("core_judgement", {}).get("id", "?")}]
        out.append((not unknown, f"negative_matrix names only declared items {unknown or ''}".strip()))
    else:
        out.append((False, "negative_matrix is an object with file and cases"))
    return out


CASE_CLASSES = ("isolated", "propagated", "multi", "missing_format")


def dependencies(rubric: dict) -> dict[str, list[str]]:
    """The upstream map a task declares, keyed by item.

    A task states its dependencies in one of two places: an `evaluation.upstream`
    map, where a key such as "every G and S item" applies to a whole item family,
    or a `depends_on` list on the item itself. Both are read here, because the
    propagated-expectation check is only meaningful against the task's own
    declared graph.
    """
    items = [rubric.get("core_judgement", {})] + rubric.get("gates", []) + rubric.get("side_tasks", [])
    ids = [i.get("id") for i in items if i.get("id")]
    deps: dict[str, list[str]] = {i: list(x.get("depends_on") or []) for i, x in
                                  ((it.get("id"), it) for it in items) if i}
    upstream = (rubric.get("evaluation") or {}).get("upstream") or {}
    for key, value in upstream.items():
        if not isinstance(value, list):
            continue
        families = [k.strip() for k in key.split(" and ")]
        targets = []
        if key.startswith("every "):
            for fam in families:
                prefix = fam.removeprefix("every ").strip()
                targets += [i for i in ids if i.startswith(prefix)]
        elif key in deps:
            targets = [key]
        for target in targets:
            deps.setdefault(target, [])
            for up in value:
                if up not in deps[target]:
                    deps[target].append(up)
    return deps


def dependency_closure(root: str, deps: dict[str, list[str]]) -> set[str]:
    """The root plus every item downstream of it.

    `deps` is the declared upstream map (item -> what it depends on). A failure
    at the root propagates to whatever lists it, transitively, so the closure
    walks the inverted edges. A propagated expectation is computed from this
    graph before the case runs; copying the observed failures afterwards would
    make every run "as expected" and check nothing.
    """
    downstream: dict[str, list[str]] = {key: [] for key in deps}
    for item, ups in deps.items():
        for up in ups:
            downstream.setdefault(up, []).append(item)
    seen: set[str] = set()
    stack = [root]
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        stack.extend(downstream.get(key, []))
    return seen | {root}


def check_evidence(rubric: dict, record: dict) -> list[tuple[bool, str]]:
    """Compare the rubric's claims with the record a real run of the matrix produced.

    What is checked is agreement, not a fixed failure count. A single changed
    factor may legitimately light several items when it is upstream of them; the
    requirement is that the expected set was derived from the generator and the
    dependency graph, and that no independent downstream error is hidden by an
    upstream one.
    """
    out: list[tuple[bool, str]] = []
    claimed_rows = (rubric.get("negative_matrix") or {}).get("cases", [])
    ran_rows = record.get("cases", [])
    for label, rows in (("rubric", claimed_rows), ("record", ran_rows)):
        ids = [c.get("id") for c in rows]
        valid = bool(ids) and all(isinstance(i, str) and i for i in ids) and len(ids) == len(set(ids))
        out.append((valid, f"{label} has nonempty unique case IDs"))
        if not valid:
            return out
    claimed = {c["id"]: c for c in claimed_rows}
    ran = {c["id"]: c for c in ran_rows}
    out.append((record.get("all_as_expected") is True,
                "the executed matrix reports every case as expected"))
    out.append((set(claimed) == set(ran), "rubric and executed case IDs match exactly"))
    items = [rubric.get("core_judgement", {})] + rubric.get("gates", []) + rubric.get("side_tasks", [])
    declared = {g.get("id") for g in items}
    deps = dependencies(rubric)
    lit = set()
    multi_seen = False
    for cid in sorted(set(claimed) & set(ran)):
        c, r = claimed[cid], ran[cid]
        want, got = set(c.get("expect_failed") or []), set(r.get("failed") or [])
        out.append((not r.get("scorer_fault") and not r.get("report_errors"),
                    f"case {cid}: completed without scorer/report errors"))
        out.append((r.get("as_expected") is True,
                    f"case {cid}: result matches the preregistered expectation"))
        # An explicit expectation is compared exactly. When a case declares only
        # its cause, the observed set is data, not a claim to match — the bounds
        # below are what get checked. Copying the observed list into the
        # expectation would make every run trivially "as expected".
        explicit = c.get("expect_failed")
        if explicit is not None:
            out.append((want == got and got <= declared,
                        f"case {cid}: rubric expects {sorted(want)}, run failed {sorted(got)}"))
        out.append((got <= declared, f"case {cid}: every failing item is a declared scored item"))
        out.append((r.get("reward") == int(not got), f"case {cid}: reward agrees with failed items"))

        # Classification decides what the expected set has to look like. It is
        # not a licence to relax: a propagated case still has to have a root,
        # and both of its layers (submitted-upstream recompute, independent
        # truth) are recorded for every item. A case that expects no failure
        # (oracle, legal equivalent) needs no class.
        kind = c.get("class") or r.get("class")
        if want or got:
            out.append((kind in CASE_CLASSES, f"case {cid}: class is one of {CASE_CLASSES} ({kind})"))
        if kind == "isolated":
            out.append((len(got) == 1,
                        f"case {cid} is isolated and lit {len(got)} item(s): {sorted(got)}"))
        elif kind == "propagated":
            root = c.get("root")
            out.append((bool(root) and root in declared,
                        f"case {cid} is propagated and names its root ({root})"))
            if root:
                reachable = dependency_closure(root, deps)
                # A preregistered bound is checked against the graph that should
                # have produced it, so a stale copy cannot quietly widen or
                # narrow the expectation.
                if c.get("expect_within") is not None:
                    out.append((set(c["expect_within"]) == reachable,
                                f"case {cid}: preregistered bound equals the closure of {root}"))
                if c.get("expect_required") is not None:
                    out.append((set(c["expect_required"]) <= got,
                                f"case {cid}: preregistered required {sorted(c['expect_required'])} all fail"))
                    out.append((set(c["expect_required"]) <= reachable,
                                f"case {cid}: preregistered required set is inside the closure"))
                out.append((got and got <= reachable,
                            f"case {cid}: every failure is downstream of {root} "
                            f"(unreachable: {sorted(got - reachable) or 'none'})"))
                out.append((root in got, f"case {cid}: the injected root {root} itself fails"))
        elif kind == "multi":
            parts = c.get("components") or []
            out.append((len(parts) >= 2, f"case {cid} is multi and names >=2 components ({parts})"))
            # A component names either another case (whose injected root is the
            # root here) or an item directly — a row deletion has no single-fault
            # case of its own. Every component's root must fail, and the failures
            # must stay inside the union of the components' closures. The union is
            # an upper bound, not a copy of the observed set: which items actually
            # fail depends on which of them read the damaged quantity.
            roots: list[str] = []
            for part in parts:
                if part in claimed:
                    comp = claimed[part]
                    found = ([comp["root"]] if comp.get("root") in declared
                             else [x for x in comp.get("expect_failed", []) if x in declared])
                elif part in declared:
                    found = [part]
                else:
                    found = []
                roots += [x for x in found if x not in roots]
            out.append((bool(roots), f"case {cid}: components resolve to declared roots ({roots})"))
            reach = set().union(*[dependency_closure(r, deps) for r in roots]) if roots else set()
            if c.get("expect_within") is not None:
                out.append((set(c["expect_within"]) == reach,
                            f"case {cid}: preregistered bound equals the union of the components' closures"))
            if c.get("expect_required") is not None:
                out.append((set(c["expect_required"]) == set(roots),
                            f"case {cid}: preregistered required set is exactly the component roots"))
            out.append((all(r in got for r in roots),
                        f"case {cid}: every component root fails "
                        f"(missing: {sorted(set(roots) - got) or 'none'})"))
            out.append((got <= reach,
                        f"case {cid}: failures stay inside the components' closures "
                        f"(outside: {sorted(got - reach) or 'none'})"))
            # A multi case proves that two independently-broken objects each score
            # on their own. The existence of a valid multi case (both roots fail,
            # failures stay inside the union of their closures) is what matters;
            # the components do not have to form a dependency chain.
            multi_seen = True
        lit |= got

        # Every item reports its own measured value and threshold, whichever class
        # the case belongs to: that is the boundary-fairness requirement itself.
        values = r.get("measured") or {}
        for item in items:
            key = item.get("id")
            entry = values.get(key, {})
            measured = entry.get("measured")
            threshold = entry.get("threshold")
            valid = measured is not None and measured != "" and threshold is not None and threshold != ""
            out.append((valid, f"case {cid}: item {key} has its own measured value and threshold"))
            name = item.get("measured")
            if name and isinstance(measured, dict):
                out.append((name in measured or "missing" in measured or "invalid_submission" in measured,
                            f"case {cid}: item {key} reports {name}"))
    if not multi_seen:
        out.append((False, "at least one case injects an upstream error together with an "
                           "independent downstream error, so the latter cannot be hidden"))
    for item in items:
        key = item.get("id")
        out.append((key in lit, f"item {key} is lit by at least one executed case"))

    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rubric", type=Path)
    parser.add_argument("previous", type=Path, nargs="?")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    rubric = load(args.rubric)
    previous = load(args.previous) if args.previous else None
    results = check(rubric, previous)
    if args.evidence:
        results.extend(check_evidence(rubric, load(args.evidence)))
    width = max(len(msg) for _, msg in results)
    failed = 0
    for ok, msg in results:
        print(f"{'PASS' if ok else 'FAIL'}  {msg:<{width}}")
        failed += 0 if ok else 1
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
