import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import tomllib

from delivery import review_acceptance as acceptance


def make_implementation_fixture(folder, checksum, *, slug="x"):
    folder.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent.parent / "vendor/terminal-bench-science"
    rubric = (source / "rubrics/task-implementation.toml").read_text().replace("{{TASK_SLUG}}", slug)
    (folder / "rubric.toml").write_text(rubric)
    names = [row["name"] for row in tomllib.loads(rubric)["criteria"]]
    report = {name: {"outcome": "pass", "explanation": "checked"} for name in names}
    (folder / "check-result.json").write_text(json.dumps(report))
    (folder / "harbor.log").write_text("harbor_exit=0\n")
    (folder / "schema-validation.log").write_text("validator exit=0\n")
    receipt = {
        "task_checksum": checksum,
        "rubric_commit": json.loads((source / "SOURCE.json").read_text())["commit"],
        "command": "harbor check task -r rubric.toml -a agent -m model",
        "harbor_version": "0.25.0", "agent": "agent", "model": "model",
        "harbor_exit": 0, "trial_errors": [],
        "schema_validation": {"exit_code": 0, "mode": "harbor-verifier"},
        "sha256": {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in folder.iterdir()},
    }
    (folder / "receipt.json").write_text(json.dumps(receipt))


class AcceptanceReceipts(unittest.TestCase):
    checksum = "1" * 64

    def review(self, pre_model=False):
        lines = [f"- 题包指纹：`{self.checksum}`", ""]
        for heading, items in acceptance.CHAPTERS:
            lines.extend([heading, ""])
            for item in items:
                status = "待正式运行" if pre_model and item in acceptance.AFTER_MODEL else "通过"
                lines.append(f"| {item} | {status} | 核验记录及其来源 |")
            lines.append("")
        return "\n".join(lines)

    def test_pre_model_defers_only_model_dependent_checks(self):
        review = self.review(pre_model=True)
        self.assertEqual(acceptance.review_issues(review, self.checksum, pre_model=True), [])
        self.assertTrue(acceptance.review_issues(review, self.checksum))
        incomplete = review.replace("| 任务实现 Harbor check | 通过 |", "| 任务实现 Harbor check | 待正式运行 |")
        self.assertTrue(acceptance.review_issues(incomplete, self.checksum, pre_model=True))

    def test_full_review_requires_all_three_sections_in_order(self):
        review = self.review()
        self.assertEqual(acceptance.review_issues(review, self.checksum), [])
        altered = review.replace(acceptance.CHAPTERS[0][0], "## 附录")
        self.assertTrue(acceptance.review_issues(altered, self.checksum))
        self.assertTrue(acceptance.review_issues(review, "2" * 64))

    def test_final_model_coverage_requires_each_model_and_same_fingerprint(self):
        from unittest.mock import patch

        def row(stage, n, checksum):
            return {"stage": f"{stage}{n}", "status": "valid", "model": stage, "reasoning_effort": "max",
                    "task_checksum": checksum, "trial_id": f"{stage}{n}"}

        trials = [row(stage, n, self.checksum) for stage in ("qwen", "opus") for n in range(1, 4)]
        trials += [row("sol", n, "2" * 64) for n in range(1, 4)]
        with patch.object(acceptance, "scan_rollouts", return_value=(trials, [])):
            self.assertEqual(len(acceptance.model_issues(Path("."), "x", self.checksum)), 1)
            trials += [row("sol", n, self.checksum) for n in range(1, 4)]
            self.assertEqual(acceptance.model_issues(Path("."), "x", self.checksum), [])

    def test_recovered_report_must_still_pass_every_applicable_check(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            rubric = Path(__file__).parent / "../vendor/terminal-bench-science/rubrics/task-implementation.toml"
            (root / "rubric.toml").write_bytes(rubric.read_bytes())
            names = [item["name"] for item in tomllib.loads(rubric.read_text())["criteria"]]
            report = {name: {"outcome": "pass", "explanation": "checked"} for name in names}

            def write_report():
                (root / "check-result.json").write_text(json.dumps(report))
                receipt["sha256"]["check-result.json"] = hashlib.sha256(
                    (root / "check-result.json").read_bytes()).hexdigest()
                (root / "receipt.json").write_text(json.dumps(receipt))

            (root / "schema-validation.log").write_text("official verifier exit 0\n")
            (root / "harbor.log").write_text("DownloadVerifierDirError\n")
            receipt = {
                "task_checksum": self.checksum,
                "rubric_commit": "a" * 40,
                "command": "harbor check task -r rubric.toml -a agent -m model",
                "harbor_version": "0.25.0", "agent": "agent", "model": "model",
                "harbor_exit": 1, "trial_errors": ["DownloadVerifierDirError"],
                "schema_validation": {"exit_code": 0, "mode": "isolated-verifier"},
                "sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()},
            }
            write_report()
            self.assertEqual(acceptance.implementation_issues(root, self.checksum), [])
            report[names[0]]["outcome"] = "fail"
            write_report()
            self.assertIn(f"Harbor rubric FAIL: {names[0]}", acceptance.implementation_issues(root, self.checksum))
            report[names[0]]["outcome"] = "pass"
            receipt["trial_errors"] = ["AgentTimeoutError"]
            write_report()
            self.assertTrue(acceptance.implementation_issues(root, self.checksum))
            receipt["trial_errors"] = ["DownloadVerifierDirError"]
            del report[names[0]]
            write_report()
            self.assertTrue(acceptance.implementation_issues(root, self.checksum))


if __name__ == "__main__":
    unittest.main()
