"""Exercise the complete experiment lifecycle offline on the invented ledgers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4


REPO = Path(__file__).resolve().parents[1]


class OfflineSession:
    """Fixed responses test orchestration only. No CLI, login or network access."""

    model = "offline-fixture"

    def __enter__(self):
        self.preflight = {
            "thread_id": str(uuid4()), "history_turns": 0,
            "network_access": False, "mcp_servers": [],
        }
        return self

    def __exit__(self, *args):
        pass

    def turn(self, prompt, timeout):
        if prompt.startswith("Independently answer"):
            text = json.dumps({"action": "query", "sql": "SELECT 1 AS smoke_check"})
        elif prompt.startswith('{"public_tool_response"'):
            text = json.dumps({"action": "submit", "report": "Offline fixture submission."})
        elif prompt.startswith("You independently review"):
            text = json.dumps({"verdict": "pass", "blockers": [], "reasoning": "Offline fixture."})
        elif prompt.startswith("You completed the two training tasks"):
            payload = json.loads(prompt.split("\n", 1)[1])
            if set(payload) != {"A", "B"}:
                raise AssertionError("The learner received a case other than A and B")
            text = "Inspect the records before applying a rule."
        elif prompt.startswith("Blindly grade"):
            evidence = json.loads(prompt.split("\n", 1)[1])
            root = Path(os.environ["ABC_STUDY_DIR"])
            ratings = {}
            fixtures = {}
            for case in ("A", "B", "C"):
                if (root / case / "public/instruction.md").read_text(encoding="utf-8") == evidence["research_goal"]:
                    for name, points in (("reference", [1, 1]), ("only-a", [1, 0]), ("only-b", [0, 1])):
                        path = root / case / "private" / (name + ".md")
                        if path.is_file():
                            fixtures[path.read_text(encoding="utf-8")] = points
                    break
            for handle, report in evidence["responses"].items():
                ratings[handle] = {"points": fixtures.get(report, [0, 0]), "reasons": ["fixture", "fixture"]}
            text = json.dumps({"ratings": ratings})
        elif prompt.startswith("Act as an independent"):
            text = "Offline fixture group review."
        else:
            raise AssertionError("Unrecognized test prompt")
        return {"text": text}


class WorkflowTest(unittest.TestCase):
    def test_demo_through_group_review(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "demo"
            subprocess.run([sys.executable, str(REPO / "examples/make_demo.py"), "--out", str(root)], check=True)
            sys.path.insert(0, str(REPO / "engine"))
            self.addCleanup(sys.path.remove, str(REPO / "engine"))
            with patch.dict(os.environ, ABC_STUDY_DIR=str(root)):
                import study
                import audit
                with patch.object(study, "Session", OfflineSession):
                    study.stage("preblind")
                    study.stage("reviews")
                    study.stage("train")
                    with self.assertRaises((ValueError, RuntimeError, FileNotFoundError)):
                        audit.main("grade")
                    study.stage("test")
                    audit.main("grade")
                    audit.main("group")
                    self.assertTrue((study.completed("independent-group") / "review.md").is_file())
                    scores = study.load(root / "audit/scores.json")
                    for case in "ABC":
                        self.assertTrue(all(scores["scores"][case]["control_checks"].values()))
                    self.assertEqual(len(study.load(root / "locks/six.json")["trial_seals"]), 6)
                    self.assertTrue(all(study.load(root / "audit/isolation.json")["controls"].values()))
                    (root / "C/private/scoring-guide.md").write_text("tampered", encoding="utf-8")
                    with self.assertRaises((ValueError, RuntimeError)):
                        study.stage("preblind")


if __name__ == "__main__":
    unittest.main()
