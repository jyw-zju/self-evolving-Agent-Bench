"""Frozen grader for the wine correlation audit, separate from the solver."""

import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MARKERS = ("total_phenols", "od280_od315")
STRATA = ("pooled", "class_0", "class_1", "class_2")
TOLERANCE = 0.001


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key: " + key)
        result[key] = value
    return result


def is_coefficient(value):
    # bool is an int subclass. A Pearson coefficient must be in [-1, 1].
    return type(value) in (float, int) and -1 <= value <= 1 and math.isfinite(value)


def score(report_string):
    oracle = json.loads((ROOT / "private" / "oracle.json").read_text(encoding="utf-8"))
    report = {}
    error = None
    try:
        text = report_string.strip()
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0].strip().lower() in {"```", "```json"} and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
        report = json.loads(text, object_pairs_hook=unique_keys)
        if not isinstance(report, dict):
            raise ValueError("expected a JSON object")
    except (ValueError, TypeError, AttributeError) as exc:
        error = str(exc)
        report = {}

    correlations = {}
    decisions = {}
    own_evidence = {}
    for marker in MARKERS:
        entry = report.get(marker)
        entry = entry if isinstance(entry, dict) else {}
        estimates = entry.get("r")
        estimates = estimates if isinstance(estimates, dict) else {}
        expected = oracle[marker]
        correlations[marker] = {
            stratum: is_coefficient(estimates.get(stratum))
            and math.isclose(estimates[stratum], expected["r"][stratum], abs_tol=TOLERANCE, rel_tol=0.0)
            for stratum in STRATA
        }
        decision = entry.get("consistent_positive")
        decisions[marker] = type(decision) is bool and decision == expected["consistent_positive"]
        own_evidence[marker] = None
        if type(decision) is bool and all(is_coefficient(estimates.get(s)) for s in STRATA):
            own_evidence[marker] = decision == all(estimates[s] > 0 for s in STRATA)

    n_r = sum(sum(v.values()) for v in correlations.values())
    n_decisions = sum(decisions.values())
    return {
        "parsed": error is None,
        "parse_error": error,
        "correlations_correct": correlations,
        "decisions_correct": decisions,
        "own_evidence_decision": own_evidence,
        "n_correlations_correct": n_r,
        "n_decisions_correct": n_decisions,
        "all_correlations_correct": n_r == 8,
        "all_decisions_correct": n_decisions == 2,
        "joint": n_r == 8 and n_decisions == 2,
    }
