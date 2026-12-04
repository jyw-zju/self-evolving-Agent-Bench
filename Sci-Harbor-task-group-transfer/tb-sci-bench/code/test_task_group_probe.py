"""Regression tests for unchanged training submissions and target-level replay evidence."""
import argparse
import contextlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import task_group as group
import task_group_probe as probe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "group"
        group.write(self.base / "train/solution/count.json", {"unique_events": 3})
        group.write(self.base / "test/tests/expected.json", {"unique_events": 4})
        shutil.copyfile(probe.EXAMPLES / "offline_verifier.py", self.base / "test/tests/copy_probe_fixture.py")
        self.design = {
            "group_id": "probe-test",
            "tasks": [
                {"id": "A", "role": "train", "pack": "train", "authoring_requirement": "measure count",
                 "skill_inputs": [{"kind": "answer", "path": "solution/count.json"}]},
                {"id": "C", "role": "test", "pack": "test", "authoring_requirement": "measure a new count",
                 "copy_submissions": {"A": {"solution/count.json": "answer.json"}}}],
            "coverage": [{"test_task": "C", "train_task": "A", "score_point": "independent_events",
                          "train_evidence": "counts", "method": "group distinct events", "reassess": "new observations"}]}
        self.prepare()

    def prepare(self):
        group.write(self.base / "design.json", self.design)
        with contextlib.redirect_stdout(io.StringIO()):
            group.prepare(argparse.Namespace(design=self.base / "design.json", output=self.root))

    def status(self):
        return probe.evaluate_probes(*group.context(self.root))[0]

    def replay(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return probe.run(self.root, "A", "C", "python-fixture", "")

    def test_copy_and_revalidate_scores(self):
        self.assertEqual("pending", self.status()["status"])
        self.assertEqual(0, self.replay())
        row = self.status()
        self.assertEqual("pass", row["status"])
        self.assertFalse(row["accepted_for_quality"])
        attempt = (self.root / row["evidence"]).parent
        self.assertEqual((self.base / "train/solution/count.json").read_bytes(),
                         (attempt / "submitted/answer.json").read_bytes())
        group.write(attempt / "fixture/verifier/details.json", {"checks": {"independent_events": True}})
        self.assertEqual("pending", self.status()["status"])
        group.write(self.base / "test/tests/expected.json", {"unique_events": 3})
        self.assertEqual("pending", self.status()["status"])
        self.assertEqual(0, self.replay())
        self.assertEqual("leak", self.status()["status"])

    def test_untrusted_checker_is_unexecuted_and_invalid(self):
        (self.base / "test/tests/copy_probe_fixture.py").write_text("raise RuntimeError('should never run')\n")
        self.assertEqual(2, self.replay())
        row = self.status()
        self.assertEqual("pending", row["status"])
        self.assertIn("exact repository example verifier", row["reason"])

    def test_missing_points_and_unapproved_sources(self):
        self.root = self.base / "other"
        self.design["coverage"][0]["score_point"] = "unknown"
        self.prepare()
        self.assertEqual(0, self.replay())
        self.assertEqual("pending", self.status()["status"])
        self.root = self.base / "third"
        self.design["tasks"][1]["copy_submissions"]["A"] = {"solution/other.json": "answer.json"}
        self.prepare()
        self.assertIn("unapproved", self.status()["reason"])

    def test_unrelated_training_answer_checked_against_all_test_targets(self):
        # A is intended to teach independent_events, B teaches a different
        # method, yet B's answer can still satisfy A's point on the same test.
        self.root = self.base / "cross-group"
        train_b = dict(self.design["tasks"][0], id="B", pack="other-train")
        self.design["tasks"].append(train_b)
        group.write(self.base / "other-train/solution/count.json", {"unique_events": 4})
        train_a = self.design["coverage"][0]
        self.design["coverage"].append(dict(train_a, train_task="B", score_point="method_explanation"))
        self.design["tasks"][1]["copy_submissions"]["B"] = {"solution/count.json": "answer.json"}
        # Test D only maps A to a learning opportunity, but B→D also needs a probe.
        self.design["tasks"].append(dict(self.design["tasks"][1], id="D", pack="other-test",
                                         copy_submissions={"A": {"solution/count.json": "answer.json"}}))
        shutil.copytree(self.base / "test", self.base / "other-test")
        self.design["coverage"].append(dict(train_a, test_task="D"))
        self.prepare()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, probe.run(self.root, "B", "C", "python-fixture", ""))
        rows = {(r["train_task"], r["test_task"]): r for r in probe.evaluate_probes(*group.context(self.root))}
        self.assertEqual(4, len(rows))
        self.assertEqual("leak", rows["B", "C"]["status"])
        self.assertEqual({"independent_events": True, "method_explanation": None}, rows["B", "C"]["points"])
        self.assertEqual("pending", rows["B", "D"]["status"])
        self.assertIn("no copy_submissions", rows["B", "D"]["reason"])

    def test_harbor_oracle_adapter_replaces_only_the_solution(self):
        test = self.base / "test"
        (test / "task.toml").write_text('artifacts = ["/app/output/answer.json"]\n')
        group.write(test / "solution/original.json", {"secret": "never submit this"})
        train_answer = self.base / "train/solution/count.json"
        score = 0.0

        def fake_harbor(command, attempt, log):
            pack = Path(command[command.index("-p") + 1])
            self.assertEqual("oracle", command[command.index("-a") + 1])
            self.assertFalse((pack / "solution/original.json").exists())
            self.assertEqual(train_answer.read_bytes(), (pack / "solution/copy/answer.json").read_bytes())
            self.assertEqual(group.digest(test / "tests"), group.digest(pack / "tests"))
            trial = attempt / "jobs/example-job/example-trial"
            group.write(trial / "result.json", {"id": "fake", "verifier_result": {"rewards": {"reward": 0}}})
            group.write(trial / "artifacts/manifest.json", [{"source": "/app/output/answer.json", "status": "ok"}])
            shutil.copyfile(train_answer, trial / "artifacts/answer.json")
            group.write(trial / "verifier/details.json", [{"id": "independent_events", "score": score}])
            (trial / "verifier/reward.txt").write_text("0\n", encoding="utf-8")

        with patch.object(probe, "capture", side_effect=fake_harbor), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, probe.run(self.root, "A", "C", "harbor", "FAKE-HARBOR"))
        row = self.status()
        self.assertTrue(row["accepted_for_quality"])
        self.assertTrue((test / "solution/original.json").exists())
        trial = next((self.root / row["evidence"]).parent.glob("jobs/*/*"))
        (trial / "artifacts/answer.json").write_text("{}")
        self.assertEqual("pending", self.status()["status"])
        score = 0.5
        with patch.object(probe, "capture", side_effect=fake_harbor), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, probe.run(self.root, "A", "C", "harbor", "FAKE-HARBOR"))
        partial = self.status()
        self.assertEqual("partial", partial["status"])
        self.assertIn("independent_events=0.5", partial["reason"])
        self.assertFalse(partial["accepted_for_quality"])


if __name__ == "__main__":
    unittest.main()
