"""Public regression checks. No API calls, account access or restricted data."""
import json
from pathlib import Path
import tempfile
import unittest

from check import check_runs, digest, scores, table
from prepare import ROOT, checked_path, prepare, restore, sha256, sources


class ReleaseTests(unittest.TestCase):
    def test_exact_score_table(self):
        plans = json.loads((ROOT / "plans.json").read_bytes())
        batches = scores(plans)
        published = (ROOT.parent / "README.md").read_text(encoding="utf8")
        self.assertIn("\n".join(table(batches)), published)
        self.assertEqual(sum(len(r) for g in batches.values() for r in g.values()), 453)

    def test_incomplete_and_duplicate_runs(self):
        spec = {"slots": 1, "positions_sha256": digest([["case", "base", 1, ""]])}
        good = dict(task="case", condition="base", rep="1", primary="True", raw="1",
                    maximum="2", status="sealed")
        self.assertTrue(check_runs([good], spec)[("case", "base")][1][0])
        for bad in ([], [good, good], [dict(good, condition="rule")], [dict(good, raw="NaN")],
                    [dict(good, status="missing")], [dict(good, primary="")], [dict(good, raw="3")]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_runs(bad, spec)

    def test_source_tampering(self):
        info = dict(sha256=sha256(b"abc\r\n\r\n"), crlf=True, newline_adjust=1)
        self.assertEqual(restore(b"abc\n", info), b"abc\r\n\r\n")
        with self.assertRaises(ValueError):
            restore(b"xyz\n", info)

    def test_safe_prepare(self):
        files, layout = sources()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "code"
            for key in ("../x", "/x", "C:/user", "a\\b", "a/../../outside"):
                with self.assertRaises(ValueError):
                    checked_path(target, key)
            versions, count = prepare(target)
            self.assertEqual(versions, len(layout))
            self.assertEqual(count, sum(map(len, layout.values())))
            for version, mapping in layout.items():
                for name, src in mapping.items():
                    self.assertEqual((target / version / name).read_bytes(), files[src])
            with self.assertRaises(FileExistsError):
                prepare(target)


if __name__ == "__main__":
    unittest.main()
