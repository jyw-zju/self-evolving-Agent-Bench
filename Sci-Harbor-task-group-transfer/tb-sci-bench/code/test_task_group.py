"""Regression tests for task-group design, isolation and aggregation."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import argparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import task_group


class TaskGroupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.work = Path(cls.temp.name) / "demo"
        demo = HERE.parent / "examples/task-group/offline_demo.py"
        subprocess.run([sys.executable, str(demo), "--work", str(cls.work)], check=True, capture_output=True)
        cls.group = cls.work / "group"
        cls.stage = cls.work / "skill-stage"

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_design_is_passed_to_each_author(self):
        source = self.work / "design.json"
        design = json.loads(source.read_text(encoding="utf-8"))
        original_method = design["coverage"][0]["method"]
        brief = self.group / "private/briefs/test-c/task_group_brief.md"
        self.assertIn(design["coverage"][0]["method"], brief.read_text(encoding="utf-8"))
        other = self.work / "changed.json"
        design["coverage"][0]["method"] = "Changed scientific method"
        other.write_text(json.dumps(design, ensure_ascii=False), encoding="utf-8")
        result = subprocess.run([sys.executable, str(HERE / "task_group.py"), "prepare", str(other), "--output", str(self.work / "changed-group")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        new_brief = self.work / "changed-group/private/briefs/test-c/task_group_brief.md"
        self.assertIn("Changed scientific method", new_brief.read_text(encoding="utf-8"))
        with mock.patch.object(task_group.subprocess, "run") as run:
            run.return_value.returncode = 0
            task_group.author(argparse.Namespace(group=str(self.group), task="test-c",
                                                 codex="codex", model=None, project=str(HERE.parents[1])))
            actual_prompt = run.call_args.kwargs["input"]
            self.assertIn("组级任务书", actual_prompt)
            self.assertIn(original_method, actual_prompt)
            self.assertIn("你负责把一道题从开工推进到验收", actual_prompt)

    def test_decision_evidence_requires_an_observed_scored_disagreement(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "new.json"
            design = task_group.read(self.work / "design.json")
            design["decision_check_version"] = 1
            task = next(t for t in design["tasks"] if t["role"] == "test")
            check = dict(decision="include or exclude", preferred_method="paired", alternative_method="pooled",
                         why_plausible="both use the same units", public_evidence="units form pairs",
                         calculation="compare both rules on each unit", consequence="one unit changes group",
                         score_point="independent_events", receipt_id="comparison", witness=["u1","keep","drop"])
            task_group.write(source, design)
            with self.assertRaisesRegex(ValueError, "missing decision_check"):
                task_group.load_design(source)
            task["decision_check"] = check
            task_group.write(source, design)
            with self.assertRaisesRegex(ValueError, "missing or unsafe"):
                task_group.load_design(source)
            evidence = source.parent / "new.json.evidence/comparison.json"
            evidence.parent.mkdir()
            record = {"inputs":["paired data"], "procedure":"evaluate the two rules", "rows":[["u1","keep","keep"]]}
            task_group.write(evidence, record)
            with self.assertRaisesRegex(ValueError, "absent"):
                task_group.load_design(source)
            record["rows"] = [["u1","keep","drop"]]
            task_group.write(evidence, record)
            task_group.load_design(source)
            group = Path(temp) / "group"
            task_group.prepare(argparse.Namespace(design=source, output=group))
            archived = group / "private/design.source.json.evidence/comparison.json"
            self.assertEqual(task_group.read(archived), record)
            archived.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "receipt has changed"):
                task_group.context(group)
            check["witness"] = ["u1","0.501","0.502"]
            record["rows"] = [check["witness"]]
            task_group.write(evidence, record)
            task_group.write(source, design)
            with self.assertRaisesRegex(ValueError, "two different numbers"):
                task_group.load_design(source)

    def test_new_model_draft_cannot_skip_check_by_omitting_version(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "draft.json"
            args = argparse.Namespace(output=output, unpiloted_design=True, source=[self.work], train=2, test=1,
                                      pack_root=self.work / "packs", codex="codex", project=self.work, model=None)
            def emit_legacy(cmd, **kwargs):
                self.assertIn("--add-dir", cmd)
                self.assertEqual(Path(cmd[cmd.index("--add-dir")+1]), output.parent / "draft.json.evidence")
                task_group.write(output, task_group.read(self.work / "design.json"))
                return subprocess.CompletedProcess(cmd, 0)
            with mock.patch.object(task_group.subprocess, "run", side_effect=emit_legacy):
                with self.assertRaisesRegex(ValueError, "missing decision_check"):
                    task_group.design_group(args)
            with self.assertRaisesRegex(ValueError, "missing decision_check"):
                task_group.load_design(output)

    def test_test_material_is_absent_and_injection_is_rejected(self):
        _, lock, base = task_group.context(self.group)
        task_group.check_stage(self.stage, lock, base, self.group)
        self.assertFalse((self.stage / "train/test-c").exists())
        self.assertNotIn("test-c", (self.stage / "manifest.json").read_text(encoding="utf-8"))
        foreign = self.stage / "test-secret.txt"
        shutil.copyfile(self.work / "packs/test-c/tests/expected.json", foreign)
        try:
            with self.assertRaisesRegex(ValueError, "unexpected"):
                task_group.check_stage(self.stage, lock, base, self.group)
        finally:
            foreign.unlink()

    def test_same_point_is_aggregated_for_both_conditions(self):
        subprocess.run([sys.executable, str(HERE / "task_group.py"), "report", str(self.group)], check=True, capture_output=True)
        report = (self.group / "report.md").read_text(encoding="utf-8")
        self.assertIn("independent_events：通过 0/3", report)
        self.assertIn("independent_events：通过 3/3", report)
        self.assertIn("待补单题检查", report)

    def test_missing_point_is_not_inferred_from_total(self):
        trial = self.work / "offline_trials/base/1"
        self.assertIsNone(task_group.get_point(trial, "not_reported"))

    def test_existing_science_judge_list_format_and_errors(self):
        trial = self.work / "list-format"
        verifier = trial / "verifier"
        verifier.mkdir(parents=True)
        (verifier / "details.json").write_text(json.dumps([
            {"id": "R03", "score": 1.0, "reason": "matches"},
            {"id": "R04", "score": 0.5, "reason": "partial"},
            {"id": "R11", "score": 0.0, "reason": "ERROR: verifier failed"},
        ]), encoding="utf-8")
        self.assertIs(task_group.get_point(trial, "R03"), True)
        self.assertEqual(task_group.get_point(trial, "R04"), 0.5)
        self.assertIsNone(task_group.get_point(trial, "R11"))

    def test_manual_skill_cannot_claim_isolation(self):
        result = subprocess.run([
            sys.executable, str(HERE / "task_group.py"), "freeze-skill",
            str(self.group), "--stage", str(self.stage),
            "--skill", str(self.work / "offline-generated/SKILL.md"),
            "--generator", "manual", "--isolation", "docker-read-only-input"
        ], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("real isolation must be recorded", result.stderr)

    def test_generator_mounts_only_staged_train_and_output(self):
        group = self.work / "container-group"
        stage = self.work / "container-stage"
        output = self.work / "container-output"
        task_group.prepare(argparse.Namespace(design=str(self.work / "design.json"), output=str(group)))
        task_group.stage(argparse.Namespace(group=str(group), output=str(stage)))
        captured = []

        def fake_docker(command, **kwargs):
            captured.extend(command)
            output.joinpath("SKILL.md").write_text("Only training experience.", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")

        with mock.patch.object(task_group.shutil, "which", return_value="docker"), \
             mock.patch.dict(task_group.os.environ, {"OPENAI_API_KEY": "test-key"}), \
             mock.patch.object(task_group.subprocess, "run", side_effect=fake_docker):
            task_group.generate_skill(argparse.Namespace(group=str(group), stage=str(stage),
                                                         output=str(output), image="test-image", model="test-model"))
        mounts = [captured[index + 1] for index, token in enumerate(captured) if token == "--mount"]
        self.assertEqual(len(mounts), 2)
        self.assertIn(f"type=bind,src={stage / 'train'},dst=/input/train,readonly", mounts)
        self.assertTrue(any("dst=/out" in mount and str(output) in mount for mount in mounts))
        self.assertFalse(any(str(self.work / "packs/test-c") in mount or str(group) in mount for mount in mounts))

    def test_formal_quality_requires_real_single_checks_even_with_reviewer(self):
        group = self.work / "review-group"
        task_group.prepare(argparse.Namespace(design=str(self.work / "design.json"), output=str(group)))
        with mock.patch.object(task_group.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "gate failed", "")) as run:
            result = task_group.validate(argparse.Namespace(group=str(group), single_checks=False, review_checks=True))
        self.assertNotEqual(result, 0)
        used = {Path(call.args[0][2]).stem for call in run.call_args_list}
        self.assertEqual(used, {"check_task", "pipeline_gate", "review_ready"})
        record = {"reviewer": "reviewer-a", "independent": True, "decision": "pass",
                  "checks": {name: {"result": "pass", "evidence": "test manual record"} for name in task_group.REVIEW_CHECKS}}
        task_group.write(group / "incoming.json", record)
        task_group.review(argparse.Namespace(group=str(group), record=group / "incoming.json"))
        task_group.report(argparse.Namespace(group=group))
        self.assertIn("待通过单题定稿门禁", (group / "report.md").read_text(encoding="utf-8"))

    def test_calibration_revision_cannot_enter_holdout(self):
        design = task_group.read(self.work / "design.json")
        design["usage"] = "holdout"
        source = self.work / "holdout.json"
        task_group.write(source, design)
        with self.assertRaisesRegex(ValueError, "must use development"):
            task_group.prepare(argparse.Namespace(design=source, output=self.work / "wrong-holdout", calibrated_from=self.group))

    def test_lock_survives_editing_original_design(self):
        source = self.work / "mutable-source.json"
        group = self.work / "snapshot-group"
        design = task_group.read(self.work / "design.json")
        task_group.write(source, design)
        task_group.prepare(argparse.Namespace(design=source, output=group))
        design["group_id"] = "subsequent-design"
        task_group.write(source, design)
        _, lock, _ = task_group.context(group)
        self.assertNotEqual(lock["design"]["group_id"], design["group_id"])


if __name__ == "__main__":
    unittest.main()
