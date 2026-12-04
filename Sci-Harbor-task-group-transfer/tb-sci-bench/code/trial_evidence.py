"""Read and verify the archived score of one completed Harbor trial.

The collect_trial function is exported from the upstream agent_trials module.
"""
import json

import programmatic_verification
from report_contract import ctrf_items, validate


def collect_trial(folder, ids, expected_components=None):
    paths = sorted((folder / "jobs").glob("*/*/result.json"))
    if len(paths) != 1:
        return {"status": "unscored", "error": f"expected one trial result, found {len(paths)}"}
    path = paths[0]
    result = json.loads(path.read_text())
    row = {"trial_dir": str(path.parent), "trial_result": str(path),
           "exception": result.get("exception_info"), "reward": None}
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    reward = rewards.get("reward")
    if row["exception"]:
        row["status"] = "errored"
    elif type(reward) not in (int, float) or reward not in (0, 1):
        row["status"] = "unscored"
    else:
        row.update(status="scored", reward=reward)
        verifier = path.parent / "verifier"
        try:
            detail_file = verifier / "details.json"
            details = json.loads(detail_file.read_text()) if detail_file.is_file() or ids is not None else None
            ctrf = json.loads((verifier / "ctrf.json").read_text())
            if ids is None:
                row["failed_items"] = programmatic_verification.report_failures(reward, ctrf, details, expected_components)
                if float((verifier / "reward.txt").read_text()) != reward:
                    raise ValueError("reward.txt disagrees with trial reward")
                row["report_errors"] = []
                return row
            errors = validate(reward, details, ctrf, ids, expected_components)
            reporting = ctrf_items(details, expected_components)
            # Validate the actual values in CTRF, not only message keywords.
            for test in ctrf["results"]["tests"]:
                payload = test.get("extra")
                if not isinstance(payload, dict) or not {"measured","threshold"} <= payload.keys():
                    payload = json.loads(test["message"])
                item = reporting[test["name"]]
                for field in ("measured", "threshold"):
                    if payload.get(field) != item.get(field):
                        errors.append(test["name"] + ": CTRF " + field + " differs")
            if float((verifier / "reward.txt").read_text()) != reward:
                errors.append("reward.txt disagrees with trial reward")
            row.update(failed_items=details["failed_gates"], report_errors=errors)
            if errors:
                row["status"] = "invalid_report"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row.update(status="invalid_report", error=str(exc))
    return row
