import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import review_ready
from delivery import review_acceptance
from test_acceptance_receipts import make_implementation_fixture


class ReviewReady(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.pack = self.root / "task"
        self.material = self.root / "review-materials"
        self.write(self.pack / "task.toml", '[task]\nname="example/audit"\nversion="1"\ndescription="synthetic audit"\n')
        self.write(self.pack / "authoring/evidence/panel.json", "{}")
        self.json(self.pack / review_ready.INDEX, {
            "entries": [{"path": "authoring/evidence/panel.json", "status": "current", "purpose": "panel"}],
        })
        self.json(self.pack / "authoring/rubric.json", {"negative_matrix": {"cases": [{"id": "nop"}]}})
        self.json(self.material / "fixtures/manifest.json", {"cases": [{"id": "nop", "submission": None}]})
        self.write(self.material / "README.md", "Review materials")
        self.write(self.material / "authoring/hint.md", "## Hint 1\n\nCheck assumptions.")
        self.write(self.material / "generator/README.md", "Rebuild with the generator.")
        self.write(self.material / "generator/build.py", "print('fixture')")
        self.json(self.material / "defensive-checks.json", {})

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def json(self, path, value):
        self.write(path, json.dumps(value))

    def test_generated_data_and_scratch_file_checks(self):
        self.assertEqual(review_ready.inspect(self.pack, self.material), [])
        (self.material / "generator/build.py").unlink()
        self.write(self.pack / "authoring/evidence/unindexed.json", "{}")
        self.write(self.pack / ".DS_Store", "metadata")
        issues = review_ready.inspect(self.pack, self.material)
        self.assertTrue(any("generator files" in item for item in issues))
        self.assertTrue(any("unindexed.json" in item for item in issues))
        self.assertTrue(any(".DS_Store" in item for item in issues))

    def test_fixture_outputs_and_panel_members_are_required(self):
        self.json(self.pack / "authoring/rubric.json", {"negative_matrix": {"cases": [{"id": "nop"}, {"id": "eq"}]}})
        self.json(self.material / "fixtures/manifest.json",
                  {"cases": [{"id": "nop", "submission": None}, {"id": "eq", "submission": "eq"}]})
        (self.material / "fixtures/eq").mkdir(parents=True)
        self.assertTrue(any("no files" in item for item in review_ready.inspect(self.pack, self.material)))
        self.write(self.material / "fixtures/eq/flagged_rows.csv", "table,_row_id\n")
        self.assertEqual(review_ready.inspect(self.pack, self.material), [])
        self.write(self.pack / "authoring/evidence/performance_panel.json", "{}")
        self.json(self.pack / review_ready.INDEX, {"entries": [
            {"path": "authoring/evidence/panel.json", "status": "current", "purpose": "panel"},
            {"path": "authoring/evidence/performance_panel.json", "status": "current", "purpose": "method panel"}]})
        self.assertTrue(any("members/" in item for item in review_ready.inspect(self.pack, self.material)))
        self.write(self.material / "members/c2/audit.py", "print('member')")
        self.assertEqual(review_ready.inspect(self.pack, self.material), [])

    def add_pre_model_receipts(self, checksum):
        opinion = f"- 题包指纹：`{checksum}`\n"
        for heading, items in review_acceptance.CHAPTERS:
            opinion += f"\n{heading}\n\n" + "".join(f"| {item} | 通过 | 证据 |\n" for item in items)
        self.write(self.material / review_ready.PRE_MODEL_REVIEW, opinion)
        make_implementation_fixture(self.material / review_acceptance.IMPLEMENTATION_DIR, checksum, slug="audit")
        for stage, reward in review_acceptance.REFERENCE_REWARDS.items():
            trial = self.material.parent / "runs" / f"20261125T000000Z-{stage}" / "jobs/j/t"
            self.json(trial / "result.json", {
                "task_checksum": checksum, "verifier_result": {"rewards": {"reward": reward}},
            })
            self.json(trial / "artifacts/manifest.json", [{"status": "ok"}])

    def test_local_freeze_requires_harbor_receipt_and_three_chapters(self):
        checksum = "1" * 64
        self.json(self.material / "defensive-checks.json", {
            "task_checksum": checksum,
            "checks": {name: {"outcome": "pass", "evidence": "local audit"}
                       for name in ("source", "scoring", "isolation", "constraints")},
        })
        args = [str(self.pack), "--materials", str(self.material)]
        with patch("harbor.models.task.task.Task") as task, \
             patch("official_checks.run", return_value=([], None, None)):
            task.return_value.checksum = checksum
            with patch("sys.argv", ["review_ready.py", "freeze", *args]):
                self.assertEqual(review_ready.main(), 1)
                self.assertFalse((self.material / "freeze.json").exists())
                self.add_pre_model_receipts(checksum)
                self.assertEqual(review_ready.main(), 0)
            with patch("sys.argv", ["review_ready.py", "check", *args]):
                self.assertEqual(review_ready.main(), 0)
                (self.material / review_acceptance.IMPLEMENTATION_DIR / "check-result.json").write_text("{}")
                self.assertEqual(review_ready.main(), 1)

    def test_check_rejects_any_change_after_freeze(self):
        freeze = self.material / "freeze.json"
        self.json(freeze, {"task_checksum": "frozen", "pack_files": {"task.toml": "abc"}})
        with patch.object(review_ready, "receipt", return_value={"task_checksum": "frozen", "pack_files": {"task.toml": "def"}, "task": "example/audit"}), \
             patch.object(review_ready, "defensive_checks", return_value=[]), \
             patch("sys.argv", ["review_ready.py", "check", str(self.pack), "--materials", str(self.material)]):
            self.assertEqual(review_ready.main(), 1)

    def _frozen_clone(self, checksum="2" * 64):
        """Freeze with every part present, then drop the git-ignored parts as a clone would."""
        import hashlib
        import shutil
        self.json(self.material / "defensive-checks.json", {
            "task_checksum": checksum,
            "checks": {name: {"outcome": "pass", "evidence": "local audit"}
                       for name in ("source", "scoring", "isolation", "constraints")}})
        self.add_pre_model_receipts(checksum)
        self.write(self.material / "members/c2/audit.py", "print('member')")
        self.write(self.material / "fixtures/eq/out.csv", "a\n")
        frozen = {"task": "example/audit", "version": "1", "task_checksum": checksum,
                  "pack_files": review_ready.files(self.pack),
                  "review_files": review_ready.files(self.material, exclude=("freeze.json",))}
        self.json(self.material / "freeze.json", frozen)
        sums = "".join(f"{hashlib.sha256((self.material / n).read_bytes()).hexdigest()}  ./{n}\n"
                       for n in sorted(frozen["review_files"]))
        self.write(self.material / "SHA256SUMS", sums)
        frozen["review_files"] = review_ready.files(self.material, exclude=("freeze.json",))
        self.json(self.material / "freeze.json", frozen)
        for part in ("generator", "fixtures", "members"):
            shutil.rmtree(self.material / part)
        (self.material / "authoring/hint.md").unlink()

    def _check(self, checksum):
        current = lambda pack, material: {  # noqa: E731
            "task": "example/audit", "version": "1", "task_checksum": checksum,
            "pack_files": review_ready.files(pack),
            "review_files": review_ready.files(material, exclude=("freeze.json", review_ready.EXTERNAL_REVIEW))}
        with patch.object(review_ready, "receipt", side_effect=current), \
             patch("sys.argv", ["review_ready.py", "check", str(self.pack), "--materials", str(self.material)]), \
             patch("sys.stdout") as out:
            code = review_ready.main()
        printed = "".join(str(c.args[0]) for c in out.write.call_args_list if c.args)
        return code, printed

    def test_clone_without_private_parts_passes_on_frozen_hash(self):
        self._frozen_clone()
        code, printed = self._check("2" * 64)
        self.assertEqual(code, 0)
        self.assertIn("REVIEW_GATE=frozen-hash-verified", printed)

    def test_clone_with_other_hash_fails(self):
        self._frozen_clone()
        self.assertEqual(self._check("other-sum")[0], 1)

    def test_clone_with_changed_public_file_fails(self):
        self._frozen_clone()
        self.write(self.material / "README.md", "edited after freeze")
        self.assertEqual(self._check("2" * 64)[0], 1)

    def test_clone_without_freeze_fails(self):
        self._frozen_clone()
        (self.material / "freeze.json").unlink()
        self.assertEqual(self._check("2" * 64)[0], 1)

    def test_private_parts_present_use_the_full_gate(self):
        self.assertEqual(review_ready.private_absent(self.material), [])

    def test_recreates_only_harbor_log_placeholder(self):
        archive = self.root / "trial"
        path = archive / "artifacts/manifest.json"
        self.json(path, [review_ready.RESERVED_LOG,
                         {"type": "directory", "source": "/model/output",
                          "destination": "artifacts/model/output", "status": "ok"}])
        self.assertEqual(review_ready.restore_log_dirs(archive), 1)
        self.assertEqual(review_ready.restore_log_dirs(archive), 0)
        self.assertFalse((archive / "artifacts/model/output").exists())


if __name__ == "__main__":
    unittest.main()
