#!/usr/bin/env python3
"""Report protocol regressions; synthetic values are not scientific evidence."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_contract import component_contract, ctrf_items, validate


def fixture(failed=False):
    contract = {"reporting": {"ctrf_components_schema_version": 1}, "items": [
        {"id": "joint", "decision_components": [
            {"id": "quality", "threshold": 0.5, "comparison": ">=", "draws": ["A", "B"]}]}]}
    components = {name: {"status": "fail" if failed and name == "B.quality" else "pass",
        "measured": 0.2 if failed and name == "B.quality" else 0.8,
        "threshold": 0.5, "comparison": ">="} for name in ("A.quality", "B.quality")}
    details = {"items": {"joint": {"status": "fail" if failed else "pass",
        "measured": {"requirements_met": int(not failed), "decision_components": copy.deepcopy(components)},
        "threshold": 1}}, "failed_gates": ["joint"] if failed else [],
        "complete_success": int(not failed), "decision_components": components,
        "ctrf_components": {"schema_version": 1, "owners": {k: "joint" for k in components}}}
    expected = component_contract(contract)
    return contract, details, report(ctrf_items(details, expected))


def report(rows):
    failed = sum(row["status"] == "fail" for row in rows.values())
    return {"results": {"tool": {"name": "synthetic verifier"}, "tests": [
        {"name": name, "status": "passed" if row["status"] == "pass" else "failed", "duration": 0,
         "message": json.dumps({k: row[k] for k in ("measured", "threshold")})} for name, row in rows.items()],
        "summary": {"tests": len(rows), "passed": len(rows)-failed, "failed": failed,
                    "pending": 0, "skipped": 0, "other": 0, "start": 1000, "stop": 1001}}}


class ComponentReports(unittest.TestCase):
    def errors(self, contract, details, ctrf):
        return validate(details["complete_success"], details, ctrf, ["joint"], component_contract(contract))

    def test_legacy_remains_one_to_one(self):
        _, details, _ = fixture()
        details.pop("ctrf_components")
        self.assertEqual(validate(1, details, report(details["items"]), ["joint"]), [])
        self.assertTrue(validate(1, details, report({**details["items"], **details["decision_components"]}), ["joint"]))

    def test_all_components_and_owner_pass(self):
        contract, details, ctrf = fixture()
        self.assertEqual(self.errors(contract, details, ctrf), [])
        self.assertEqual(set(details["items"]), {"joint"})

    def test_component_failure_preserves_single_failed_owner(self):
        contract, details, ctrf = fixture(True)
        self.assertEqual(self.errors(contract, details, ctrf), [])
        self.assertEqual(details["failed_gates"], ["joint"])
        self.assertEqual(ctrf["results"]["summary"]["failed"], 2)

    def test_file_failure_may_fail_owner_with_all_components_passing(self):
        contract, details, _ = fixture()
        details["items"]["joint"]["status"] = "fail"
        details["items"]["joint"]["measured"]["requirements_met"] = 0
        details["failed_gates"], details["complete_success"] = ["joint"], 0
        self.assertEqual(self.errors(contract, details, report(ctrf_items(details, component_contract(contract)))), [])

    def test_failed_component_cannot_have_passing_owner(self):
        contract, details, ctrf = fixture(True)
        details["items"]["joint"]["status"] = "pass"
        self.assertTrue(self.errors(contract, details, ctrf))

    def test_missing_component_cannot_be_hidden_in_all_report_locations(self):
        contract, details, ctrf = fixture()
        details["decision_components"].pop("B.quality")
        details["ctrf_components"]["owners"].pop("B.quality")
        details["items"]["joint"]["measured"]["decision_components"].pop("B.quality")
        ctrf["results"]["tests"].pop()
        ctrf["results"]["summary"].update(tests=2, passed=2)
        self.assertTrue(self.errors(contract, details, ctrf))

    def test_report_cannot_downgrade_a_versioned_contract(self):
        contract, details, _ = fixture()
        details.pop("ctrf_components")
        self.assertTrue(self.errors(contract, details, report(details["items"])))

    def test_extension_requires_trusted_declaration(self):
        _, details, ctrf = fixture()
        self.assertTrue(validate(1, details, ctrf, ["joint"]))

    def test_unknown_duplicate_and_missing_ctrf_rows_fail(self):
        for mutation in ("unknown", "duplicate", "missing"):
            contract, details, ctrf = fixture()
            tests = ctrf["results"]["tests"]
            if mutation == "unknown":
                tests[-1]["name"] = "unknown"
            elif mutation == "duplicate":
                tests[-1]["name"] = tests[0]["name"]
            else:
                tests.pop()
            self.assertTrue(self.errors(contract, details, ctrf), mutation)

    def test_threshold_comparison_owner_and_parent_tampering_fail(self):
        for field, value in (("threshold", 0.1), ("comparison", "<="), ("measured", 0.9)):
            contract, details, ctrf = fixture()
            details["decision_components"]["A.quality"][field] = value
            if field != "measured":
                details["items"]["joint"]["measured"]["decision_components"]["A.quality"][field] = value
            self.assertTrue(self.errors(contract, details, ctrf), field)
        contract, details, ctrf = fixture()
        details["ctrf_components"]["owners"]["A.quality"] = "missing-owner"
        self.assertTrue(self.errors(contract, details, ctrf))

    def test_nonfinite_component_and_bad_status_summary_fail(self):
        contract, details, ctrf = fixture()
        for rows in (details["decision_components"], details["items"]["joint"]["measured"]["decision_components"]):
            rows["A.quality"]["measured"] = float("inf")
        self.assertTrue(self.errors(contract, details, ctrf))
        contract, details, ctrf = fixture()
        ctrf["results"]["tests"][-1]["status"] = "failed"
        self.assertTrue(self.errors(contract, details, ctrf))
        contract, details, ctrf = fixture()
        ctrf["results"]["summary"]["tests"] = 1
        self.assertTrue(self.errors(contract, details, ctrf))

    def test_duplicate_declarations_rejected(self):
        contract, _, _ = fixture()
        contract["items"][0]["decision_components"][0]["draws"] = ["A", "A"]
        with self.assertRaises(ValueError):
            component_contract(contract)

    def test_undefined_string_bool_and_below_threshold_cannot_pass(self):
        for value in ({"undefined": 1}, "not computed", True, 0.2):
            contract, details, ctrf = fixture()
            for rows in (details["decision_components"], details["items"]["joint"]["measured"]["decision_components"]):
                rows["A.quality"]["measured"] = value
            self.assertTrue(self.errors(contract, details, ctrf), repr(value))

    def test_undefined_measurement_is_an_explicit_failure(self):
        contract, details, _ = fixture(True)
        for rows in (details["decision_components"], details["items"]["joint"]["measured"]["decision_components"]):
            rows["B.quality"]["measured"] = {"undefined": 1}
        self.assertEqual(self.errors(contract, details, report(ctrf_items(details, component_contract(contract)))), [])

    def test_both_payload_representations_and_all_claimed_fields_are_checked(self):
        for field, value in (("measured", 99), ("threshold", 0.1), ("comparison", "<="),
                             ("owner", "other"), ("status", "fail"), ("dependencies", ["invented"])):
            for target in ("extra", "message"):
                contract, details, ctrf = fixture()
                row = ctrf["results"]["tests"][-1]
                payload = {**details["decision_components"]["B.quality"], "owner": "joint"}
                row["extra"] = dict(payload)
                row["message"] = json.dumps(payload)
                payload[field] = value
                row[target] = json.dumps(payload) if target == "message" else payload
                self.assertTrue(self.errors(contract, details, ctrf), (field, target))

    def test_boolean_thresholds_and_payload_numbers_are_rejected(self):
        for target in ("source", "threshold", "measured", "nested_measurement"):
            contract, details, _ = fixture()
            contract["items"][0]["decision_components"][0]["threshold"] = 0
            for rows in (details["decision_components"], details["items"]["joint"]["measured"]["decision_components"]):
                for component in rows.values():
                    component.update(threshold=0, measured=0)
            ctrf = report(ctrf_items(details, component_contract(contract)))
            if target == "source":
                for rows in (details["decision_components"], details["items"]["joint"]["measured"]["decision_components"]):
                    rows["A.quality"]["threshold"] = False
            else:
                row = ctrf["results"]["tests"][0 if target == "nested_measurement" else -1]
                payload = json.loads(row["message"])
                if target == "nested_measurement":
                    payload["measured"]["requirements_met"] = True
                else:
                    payload[target] = False
                row["message"] = json.dumps(payload)
            self.assertTrue(self.errors(contract, details, ctrf), target)


class PipelineComponentReports(unittest.TestCase):
    def test_pipeline_keeps_owner_failures_and_checks_component_values(self):
        import pipeline_gate as pg
        from test_pipeline_gate import fixture as pipeline_fixture, write
        with tempfile.TemporaryDirectory() as folder:
            pack = Path(folder)
            contract, _, record, review = pipeline_fixture(pack)
            contract["reporting"] = {"ctrf_components_schema_version": 1}
            contract["items"][0]["decision_components"] = [
                {"id": "CJ.check", "threshold": 0, "comparison": "<="}]
            write(pack / pg.CONTRACT, contract)
            expected = component_contract(contract)
            for case in record["cases"]:
                path = Path(case["verifier_dir"])
                details = pg.obj(path / "details.json")
                component = {"status": details["items"]["CJ"]["status"],
                    "measured": int("CJ" in case["failed"]), "threshold": 0, "comparison": "<="}
                details["items"]["CJ"]["measured"]["decision_components"] = {"CJ.check": component}
                details["decision_components"] = {"CJ.check": component}
                details["ctrf_components"] = {"schema_version": 1, "owners": {"CJ.check": "CJ"}}
                write(path / "details.json", details)
                write(path / "ctrf.json", report(ctrf_items(details, expected)))
                case["measured"] = {k: {f: v[f] for f in ("measured", "threshold")}
                                    for k, v in details["items"].items()}
            record["design_sha256"] = pg.design_hash(pack)
            write(pack / "authoring/matrix.json", record)
            review.update(design_sha256=pg.design_hash(pack), matrix_sha256=pg.sha(pack / "authoring/matrix.json"))
            write(pack / pg.REVIEW, review)
            failures = [r for r in pg.audit(pack, "review") if not r["ok"]]
            self.assertEqual(failures, [])
            path = Path(record["cases"][0]["verifier_dir"]) / "ctrf.json"
            ctrf = pg.obj(path)
            ctrf["results"]["tests"][-1]["message"] = json.dumps({"measured": 99, "threshold": 0})
            write(path, ctrf)
            self.assertTrue(any(".ctrf_values" in r["id"] and not r["ok"] for r in pg.audit(pack, "review")))

    def test_agent_collection_validates_component_rows(self):
        from trial_evidence import collect_trial
        contract, details, ctrf = fixture(True)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            trial = root / "jobs/stage/trial"
            verifier = trial / "verifier"
            verifier.mkdir(parents=True)
            (trial / "result.json").write_text(json.dumps({"verifier_result": {"rewards": {"reward": 0}}}))
            (verifier / "details.json").write_text(json.dumps(details))
            (verifier / "ctrf.json").write_text(json.dumps(ctrf))
            (verifier / "reward.txt").write_text("0\n")
            result = collect_trial(root, ["joint"], component_contract(contract))
            self.assertEqual(result["status"], "scored", result)
            ctrf["results"]["tests"][-1]["message"] = json.dumps({"measured": 99, "threshold": 0.5})
            (verifier / "ctrf.json").write_text(json.dumps(ctrf))
            self.assertNotEqual(collect_trial(root, ["joint"], component_contract(contract))["status"], "scored")


if __name__ == "__main__":
    unittest.main()
