"""Check private design feedback and the two separately attributable mistakes."""
import argparse
from pathlib import Path
import json
import tempfile
import unittest

import task_group as tg


class DevelopmentAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parent = self.root / "original.json"
        self.protocol = self.root / "protocol.json"
        self.draft = self.root / "candidate.json"
        self.design = {
            "group_id": "example", "usage": "development",
            "tasks": [{"id": k, "role": role, "pack": k, "authoring_requirement": "Count observed units."}
                      for k, role in (("A", "train"), ("B", "train"), ("C", "test"))],
            "coverage": [{"test_task": "C", "train_task": k, "score_point": point,
                          "train_evidence": "records", "method": "compare", "reassess": "new observations"}
                         for k, point in (("A", "units"), ("B", "contrast"))]}
        tg.write(self.parent, self.design)
        gold = {"units": [1, 2], "sign": "up", "mean": 5.5}
        self.spec = {
            "scope": "new-observations", "training": {"a": "A", "b": "B"},
            "points": {"a": "units", "b": "contrast"}, "expected": gold,
            "core_fields": {"units": ["units"], "contrast": ["sign"]},
            "allowed_fields": {"units": ["units"], "contrast": ["sign", "mean"]},
            "other_valid_results": [dict(gold, mean=6.2)], "absolute_tolerance": {"mean": 0.0001},
            "submissions": {"reference": gold, "a_wrong": dict(gold, units=[1], mean=4.2),
                            "b_wrong": dict(gold, sign="down"), "copy_conclusion": dict(gold, mean=50)}}
        self.spec["baseline_scoring"] = {"scope": self.spec["scope"], "required_fields": self.spec["core_fields"]}
        self.freeze()

    def freeze(self):
        tg.write(self.protocol, {"version": 1, "baseline_sha256": tg.digest(self.parent), "tasks": {"C": self.spec}})

    def candidate(self, basis):
        self.design["tasks"][-1]["development_scoring"] = {
            "scope": self.spec["scope"], "downstream_basis": basis, "required_fields": self.spec["allowed_fields"]}
        tg.write(self.draft, self.design)
        return tg.development_audit(self.draft, self.protocol)

    def test_each_wrong_submission_loses_only_its_own_point(self):
        before = tg.development_audit(self.parent, self.protocol)["tasks"]["C"]
        self.assertEqual(set(before["counterexamples"]), {"copy_conclusion"})
        fixed_gold = self.candidate("reference_support")["tasks"]["C"]
        self.assertEqual(set(fixed_gold["counterexamples"]), {"a_wrong_b_right"})
        after = self.candidate("submitted_support")
        self.assertEqual(after["status"], "ready_for_blind_pilot")
        rows = after["tasks"]["C"]["scores"]
        for case, a, b in (("reference", True, True), ("valid_alternative_1", True, True),
                           ("copy_conclusion", True, False), ("a_wrong", False, True), ("b_wrong", True, False)):
            self.assertEqual((rows[case]["units"]["passed"], rows[case]["contrast"]["passed"]), (a, b))

    def test_missing_fields_and_mixing_supports_do_not_earn_credit(self):
        copy = self.spec["submissions"]["copy_conclusion"]
        del copy["mean"]
        self.freeze()
        rows = self.candidate("submitted_support")["tasks"]["C"]["scores"]
        self.assertFalse(rows["copy_conclusion"]["contrast"]["differences"][0]["present"])
        copy["mean"] = self.spec["submissions"]["a_wrong"]["mean"]
        self.freeze()
        self.assertFalse(self.candidate("submitted_support")["tasks"]["C"]["scores"]["copy_conclusion"]["contrast"]["passed"])

    def test_selection_scores_only_target_and_blocks_even_if_old_probes_pass(self):
        domain = {"field": "units", "source": "public candidate list", "values": [1, 2]}
        self.spec["public_candidate_sets"] = {"units": domain}
        self.spec["selection_probes"] = {
            "contrast": [{"rule": "direct pooling", "skipped_judgment": "check composition",
                          "source": "observations", "submission": self.spec["submissions"]["b_wrong"]}]}
        self.freeze()
        audit = self.candidate("submitted_support")
        result = audit["tasks"]["C"]
        self.assertTrue(all(result["checks"].values()))
        self.assertEqual(audit["status"], "reselect")
        self.assertEqual(result["selection"]["units"]["decision"], "reselect")
        self.assertFalse(result["selection"]["contrast"]["probes"][0]["earned_point"])
        args = argparse.Namespace(design=self.draft, output=self.root / "group", probe_protocol=self.protocol)
        with self.assertRaisesRegex(ValueError, "reselect"):
            tg.prepare(args)
        self.assertFalse(args.output.exists())
        domain["values"] = [1, 2, 3]
        self.freeze()
        self.assertEqual(self.candidate("submitted_support")["status"], "ready_for_blind_pilot")

    def test_new_selection_requires_evidence_for_each_target(self):
        self.design["selection_check_version"] = 1
        self.assertEqual(self.candidate("submitted_support")["status"], "pending_selection_evidence")
        self.spec["selection_probes"] = {"units": [{"rule": "keep all", "skipped_judgment": "eligibility",
                                                   "source": "list", "submission": {"units": [1, 2, 3]}}]}
        self.freeze()
        result = self.candidate("submitted_support")
        self.assertEqual(result["status"], "pending_selection_evidence")
        self.assertEqual(result["tasks"]["C"]["selection"]["contrast"]["decision"], "pending_evidence")

    def register_copies(self, a, b, shared_target=False):
        self.design["training_copy_version"] = 1
        self.design["method_screen_version"] = 1
        entries = {}
        for key, answer in (("A", a), ("B", b)):
            path = self.root / (key + ".json")
            tg.write(path, answer)
            entries[key] = [{"path":path.name, "target":"answer.json" if shared_target else path.name,
                             "sha256":tg.digest(path)}]
        self.spec["training_answer_files"] = entries
        self.freeze()
        return self.candidate("reference_support")

    def test_copy_alone_and_combined_stop_before_method_lock_and_assembly(self):
        # A plausible skip really gives the correct intermediate; the earlier copy gate
        # must be able to reject even before legacy wrong-intermediate controls are valid.
        self.spec["submissions"]["a_wrong"] = self.spec["expected"]
        self.register_copies({"units":[1,2]}, {"sign":"up","mean":5.5})
        result = tg.screened_audit(self.draft, self.protocol, None)
        self.assertEqual(result["status"], "reselect_training_copy")
        detail = result["training_copy_screen"]["tasks"]["C"]
        self.assertEqual([r["earned"] for r in detail["runs"].values()], [1,1,2])
        self.assertEqual(detail["not_hit_by_tested_copies"], [])
        self.assertIn("0 项", result["summary"])
        args = argparse.Namespace(design=self.draft, probe_protocol=self.protocol, output=self.root/"no-group")
        with self.assertRaisesRegex(ValueError,"照搬提交得满分"):
            tg.prepare(args)
        self.assertFalse(args.output.exists())

    def test_partial_copy_reports_remaining_points_and_preserves_downstream_gate(self):
        result = self.register_copies({"units":[1,2]}, {"sign":"down","mean":5.5})
        detail = result["training_copy_screen"]["tasks"]["C"]
        self.assertEqual(detail["not_hit_by_tested_copies"], ["contrast"])
        self.assertIn("仍待验证", result["summary"])
        self.assertEqual(tg.screened_audit(self.draft, self.protocol, None)["status"], "pending_method_lock")
        tg.write(self.root/"B.json", {"sign":"up"})
        with self.assertRaisesRegex(ValueError,"training answer changed"):
            tg.screened_audit(self.draft, self.protocol, None)

    def test_copy_collisions_and_missing_inputs_cannot_pass(self):
        result = self.register_copies({"units":[1,2]}, {"sign":"up","mean":5.5}, shared_target=True)
        self.assertEqual(result["status"], "pending_training_copies")
        self.assertEqual(result["training_copy_screen"]["tasks"]["C"]["runs"]["A+B"]["status"],"incompatible_outputs")
        del self.spec["training_answer_files"]
        self.freeze()
        self.assertEqual(tg.screened_audit(self.draft, self.protocol, None)["status"], "pending_training_copies")

    def method_lock(self, *answers):
        # Each method receives precisely the same file and returns one whole answer.
        data = self.root / "input.csv"
        data.write_text("measurement\n5.5\n", encoding="utf8")
        plan = self.root / "plan.json"
        tg.write(plan, {"version": 1, "sqlite_vm_steps": 1000, "tasks": {"C": {
            "public_root": ".", "files": ["input.csv"], "tables": {"observations": "input.csv"},
            "required_outputs": ["units", "sign", "mean"]}}, "methods": [
            {"id": str(i), "rationale": "fixed test control", "sql": {"C": "SELECT '" + json.dumps(ans) + "'"}}
            for i, ans in enumerate(answers)]})
        lock = self.root / "methods.json"
        tg.freeze_methods(argparse.Namespace(design=self.draft, probe_protocol=self.protocol, plan=plan, output=lock))
        return lock

    def review_file(self, lock, points):
        path = self.root / "method-review.json"
        tg.write(path, {"lock_digest": tg.read(lock)["lock_digest"], "tasks": {"C": points}})
        return path

    def test_best_single_method_stops_before_prepare(self):
        self.design["method_screen_version"] = 1
        self.candidate("submitted_support")
        self.assertEqual(tg.screened_audit(self.draft, self.protocol, None)["status"], "pending_method_lock")
        lock = self.method_lock(self.spec["submissions"]["b_wrong"], self.spec["expected"])
        report = tg.screened_audit(self.draft, self.protocol, lock)["method_screen"]
        self.assertEqual((report["best_method"], report["residual"]), ("1", []))
        args = argparse.Namespace(design=self.draft, output=self.root / "group", probe_protocol=self.protocol, method_lock=lock)
        with self.assertRaisesRegex(ValueError, "covered_by_regular_method"):
            tg.prepare(args)
        self.assertFalse(args.output.exists())

    def test_tied_methods_cannot_splice_their_correct_points(self):
        review = {"contrast": {"cause": "scientific", "public_file": "input.csv",
            "method_id": "0", "field": "sign", "submitted_value": "down",
            "public_quote": "measurement", "training_task": "B", "training_support": "missing",
            "training_reason": "training feedback supplies an answer without the method"}}
        self.freeze()
        self.candidate("submitted_support")
        lock = self.method_lock(self.spec["submissions"]["b_wrong"], self.spec["submissions"]["a_wrong"])
        unreviewed = tg.screened_audit(self.draft, self.protocol, lock)["method_screen"]
        self.assertEqual(unreviewed["diagnoses"][1]["action"], "review_scientific_cause")
        group = tg.screened_audit(self.draft, self.protocol, lock, review_path=self.review_file(lock, review))["method_screen"]
        self.assertEqual(group["tied_best"], ["0", "1"])
        self.assertEqual(group["residual"], [["C", "contrast"]])
        self.assertEqual(group["status"], "review_residuals")
        self.assertEqual(group["diagnoses"][1]["action"], "review_training")

    def test_unfinished_method_is_not_scientific_difficulty_and_inputs_are_bound(self):
        self.candidate("submitted_support")
        lock = self.method_lock({"units": [1, 2]})
        report = tg.screened_audit(self.draft, self.protocol, lock)
        self.assertEqual(report["status"], "pending_complete_runs")
        self.assertIn("C", report["method_screen"]["methods"]["0"]["errors"])
        (self.root / "input.csv").write_text("measurement\n9\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "input changed"):
            tg.screened_audit(self.draft, self.protocol, lock)
        saved = tg.read(lock)
        saved["plan"]["sqlite_vm_steps"] *= 2
        tg.write(lock, saved)
        with self.assertRaisesRegex(ValueError, "plan changed"):
            tg.screened_audit(self.draft, self.protocol, lock)

    def test_public_and_training_evidence_allow_a_real_residual_to_proceed(self):
        self.spec["selection_probes"] = {p: [{"skipped_judgment": p, "rule": "fixed shortcut",
            "source": "input.csv", "submission": self.spec["submissions"][k]}]
            for p,k in (("units", "a_wrong"), ("contrast", "b_wrong"))}
        review = {"contrast": {"cause": "scientific", "public_file": "input.csv",
            "method_id": "0", "field": "sign", "submitted_value": "down",
            "public_quote": "measurement", "training_task": "B", "training_support": "present",
            "training_reason": "reassess the comparison on the new measurements"}}
        self.freeze()
        self.design.update(method_screen_version=1, selection_check_version=1)
        self.candidate("submitted_support")
        lock = self.method_lock(self.spec["submissions"]["b_wrong"])
        args = argparse.Namespace(design=self.draft, output=self.root / "group", probe_protocol=self.protocol, method_lock=lock)
        args.method_review = self.review_file(lock, review)
        tg.prepare(args)
        report = tg.read(args.output / "private/development-audit.json")
        self.assertEqual(report["method_screen"]["status"], "residual_supported")

    def test_protocol_and_parent_must_replay_and_holdout_is_excluded(self):
        receipt = self.root / "before.json"
        report = tg.development_audit(self.parent, self.protocol)
        tg.write(receipt, report)
        args = argparse.Namespace(revise=self.parent, prior_audit=receipt, probe_protocol=self.protocol)
        self.assertIn("copy_conclusion", tg.revision_feedback(args))
        report["status"] = "ready_for_blind_pilot"
        tg.write(receipt, report)
        with self.assertRaisesRegex(ValueError, "differs from replay"):
            tg.revision_feedback(args)
        self.design["usage"] = "holdout"
        tg.write(self.draft, self.design)
        with self.assertRaisesRegex(ValueError, "formal holdout"):
            tg.development_audit(self.draft, self.protocol)

    def test_prepare_replays_checked_design_and_rejects_stale_evidence(self):
        args = argparse.Namespace(design=self.draft, output=self.root / "group", probe_protocol=None)
        self.candidate("reference_support")
        with self.assertRaisesRegex(ValueError, "supply the frozen"):
            tg.prepare(args)
        args.probe_protocol = self.protocol
        with self.assertRaisesRegex(ValueError, "probes failed"):
            tg.prepare(args)
        report = self.candidate("submitted_support")
        receipt = self.draft.with_name(self.draft.name + ".probes.json")
        tg.write(receipt, report)
        self.spec["absolute_tolerance"]["mean"] = 0.001
        self.freeze()
        with self.assertRaisesRegex(ValueError, "differs from its development audit"):
            tg.prepare(args)
        self.spec["absolute_tolerance"]["mean"] = 0.0001
        self.freeze()
        tg.prepare(args)
        self.assertEqual(tg.read(args.output / "private/development-audit.json"), report)
