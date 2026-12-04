#!/usr/bin/env python3
"""Runtime report contract shared by replay and evidence checks; no scientific claims."""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path

def pack_hashes(pack):
    paths = [pack / n for n in ("task.toml", "instruction.md")]
    for folder in ("tests", "environment", "solution"):
        paths += list((pack / folder).rglob("*"))
    return {str(p.relative_to(pack)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(paths) if p.is_file() and "__pycache__" not in p.parts
            and p.suffix != ".pyc" and p.name != "rubric.json"}

def finite(value):
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(finite(v) for v in value.values())
    if isinstance(value, list):
        return all(finite(v) for v in value)
    return True

def same_value(left, right):
    """Compare JSON values without treating booleans as numeric zero or one."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is bool and type(right) is bool and left == right
    if isinstance(left, dict) or isinstance(right, dict):
        return (isinstance(left, dict) and isinstance(right, dict) and left.keys() == right.keys()
                and all(same_value(left[key], right[key]) for key in left))
    if isinstance(left, list) or isinstance(right, list):
        return (isinstance(left, list) and isinstance(right, list) and len(left) == len(right)
                and all(same_value(a, b) for a, b in zip(left, right)))
    return left == right

def component_contract(contract):
    """Expand trusted, versioned component declarations; None means legacy rows."""
    reporting = contract.get("reporting", {})
    if "ctrf_components_schema_version" not in reporting:
        return None
    version = reporting["ctrf_components_schema_version"]
    if type(version) is not int or version != 1:
        raise ValueError("Unsupported CTRF component contract version")
    expected = {}
    for item in contract["items"]:
        for rule in item.get("decision_components", []):
            key, threshold = rule["id"], rule["threshold"]
            comparison = rule.get("comparison", ">=")
            draws = rule.get("draws")
            if (not isinstance(key, str) or not key or type(threshold) not in (int, float)
                    or not finite(threshold) or comparison not in (">", ">=", "<", "<=", "==")
                    or (draws is not None and (not isinstance(draws, list) or not draws
                        or any(not isinstance(d, str) or not d for d in draws)))):
                raise ValueError("Invalid trusted CTRF component declaration")
            names = [draw + "." + key for draw in draws] if draws is not None else [key]
            for name in names:
                if name in expected:
                    raise ValueError("Duplicate trusted CTRF component ID")
                expected[name] = {"owner": item["id"], "threshold": threshold,
                                  "comparison": comparison}
    if not expected:
        raise ValueError("CTRF component contract must declare components")
    return expected

def ctrf_items(details, expected_components=None):
    """Return reporting rows without adding scoring owners or changing reward.

    Legacy reports remain one row per item. The explicit versioned extension
    exposes every decision component already recorded by its scoring owner.
    A component is a diagnostic row, not another independent submitted field.
    """
    items = details["items"]
    spec = details.get("ctrf_components")
    if expected_components is None:
        if spec is not None:
            raise ValueError("CTRF components require a trusted component contract")
        return items
    if (not isinstance(spec, dict) or set(spec) != {"schema_version", "owners"}
            or type(spec.get("schema_version")) is not int
            or spec["schema_version"] != 1):
        raise ValueError("CTRF components require schema_version 1 and owners")
    components, owners = details.get("decision_components"), spec["owners"]
    if (not isinstance(components, dict) or not components
            or not isinstance(owners, dict) or set(owners) != set(components)
            or set(components) & set(items) or set(components) != set(expected_components)
            or owners != {name: row["owner"] for name, row in expected_components.items()}):
        raise ValueError("CTRF component owners must cover all distinct component IDs")
    grouped = {}
    for name, owner in owners.items():
        if (not isinstance(name, str) or not name or not isinstance(owner, str)
                or owner not in items):
            raise ValueError("CTRF component owner must name an existing item")
        grouped.setdefault(owner, set()).add(name)
    for owner, names in grouped.items():
        measured = items[owner].get("measured")
        nested = measured.get("decision_components") if isinstance(measured, dict) else None
        if not isinstance(nested, dict) or set(nested) != names:
            raise ValueError("CTRF components must cover their owner's complete component set")
        for name in names:
            row = components[name]
            if not isinstance(row, dict) or not same_value(row, nested[name]):
                raise ValueError("CTRF component differs from its owner's measurement")
            expected = expected_components[name]
            if (type(row.get("threshold")) not in (int, float)
                    or row["threshold"] != expected["threshold"]
                    or row.get("comparison") != expected["comparison"]):
                raise ValueError("CTRF component threshold or comparison differs from its contract")
            if row.get("status") not in ("pass", "fail"):
                raise ValueError("CTRF component status must be pass/fail")
            for field in ("measured", "threshold"):
                value = row.get(field)
                if value is None or value == "" or value == {} or not finite(value):
                    raise ValueError("CTRF component has missing or non-finite " + field)
            value, threshold = row["measured"], expected["threshold"]
            if type(value) in (int, float):
                passed = {">": value > threshold, ">=": value >= threshold,
                          "<": value < threshold, "<=": value <= threshold,
                          "==": value == threshold}[expected["comparison"]]
            elif (isinstance(value, dict) and any(
                    str(key).startswith(("missing", "invalid", "nonfinite", "undefined"))
                    and type(count) in (int, float) and count > 0
                    for key, count in value.items())):
                passed = False
            else:
                raise ValueError("CTRF component needs a number or explicit unavailable measurement")
            if row["status"] != ("pass" if passed else "fail"):
                raise ValueError("CTRF component status disagrees with its numeric condition")
            if row["status"] == "fail" and items[owner].get("status") != "fail":
                raise ValueError("A failed CTRF component requires its owner to fail")
    # An owner cannot be silently left out of the mapping.
    for owner, item in items.items():
        measured = item.get("measured")
        if (isinstance(measured, dict) and measured.get("decision_components")
                and owner not in grouped):
            raise ValueError("CTRF component mapping omits an owner")
    return {**items, **components}

def validate(reward, details, ctrf, expected_ids=None, expected_components=None):
    errors = []
    items = details.get("items", {})
    if not isinstance(items, dict) or not items:
        return ["details.items must be a nonempty object"]
    if expected_ids is not None and set(items) != set(expected_ids):
        errors.append("reported item IDs differ from the rubric")
    bad = sorted(k for k, v in items.items() if v.get("status") == "fail")
    for k, v in items.items():
        if v.get("status") not in ("pass", "fail"):
            errors.append(f"{k}: status must be pass/fail")
        for field in ("measured", "threshold"):
            value = v.get(field)
            if value is None or value == "" or value == {} or not finite(value):
                errors.append(f"{k}: missing or non-finite {field}")
    if sorted(details.get("failed_gates", [])) != bad:
        errors.append("failed_gates disagrees with item statuses")
    want = int(not bad)
    if type(reward) not in (int, float) or reward not in (0, 1) or reward != want:
        errors.append("reward disagrees with item statuses or is not binary")
    if details.get("complete_success") != want:
        errors.append("complete_success disagrees with item statuses")
    try:
        reporting = ctrf_items(details, expected_components)
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(str(exc))
        return errors
    try:
        r = ctrf["results"]
        tests, summary = r["tests"], r["summary"]
        names = [t["name"] for t in tests]
        if len(names) != len(set(names)) or set(names) != set(reporting):
            errors.append("CTRF test names must match all reporting IDs exactly once")
        for t in tests:
            item = reporting.get(t["name"], {})
            if t.get("status") != {"pass": "passed", "fail": "failed"}.get(item.get("status")):
                errors.append(f"CTRF status disagrees for {t['name']}")
            if type(t.get("duration")) not in (float, int) or not math.isfinite(t["duration"]) or t["duration"] < 0:
                errors.append("CTRF duration must be nonnegative and finite")
            if not t.get("message") or "measured" not in t["message"] or "threshold" not in t["message"]:
                errors.append(f"CTRF lacks measurements for {t['name']}")
            if expected_components is not None:
                owner = expected_components.get(t["name"], {}).get("owner", t["name"])
                source = {**item, "owner": owner}
                # Both representations are externally visible. A correct extra
                # object must not hide a contradictory JSON message (or vice versa).
                for field in ("message", "extra"):
                    if field == "extra" and field not in t:
                        continue
                    try:
                        payload = json.loads(t[field]) if field == "message" else t[field]
                    except (KeyError, TypeError, ValueError):
                        payload = None
                    if (not isinstance(payload, dict) or not {"measured", "threshold"} <= payload.keys()
                            or any(key not in source or not same_value(value, source[key]) for key, value in payload.items())):
                        errors.append(f"CTRF {field} disagrees with source for {t['name']}")
        reporting_bad = sum(v.get("status") == "fail" for v in reporting.values())
        counts = {"tests": len(reporting), "passed": len(reporting)-reporting_bad, "failed": reporting_bad,
                  "pending": 0, "skipped": 0, "other": 0}
        if any(type(summary.get(k)) is not int or summary[k] != v for k,v in counts.items()):
            errors.append("CTRF summary disagrees with tests")
        if not r["tool"]["name"]:
            errors.append("CTRF tool.name is empty")
        if not all(type(summary.get(k)) is int and summary[k] > 0 for k in ("start", "stop")) or summary["stop"] < summary["start"]:
            errors.append("CTRF timestamps must be ordered epoch milliseconds")
    except (KeyError, TypeError, ValueError):
        errors.append("CTRF structure is invalid")
    return errors
