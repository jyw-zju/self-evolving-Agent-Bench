"""Exercise the real shell adapter without invoking Docker or a model."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from task_group_runtime import check_instruction, lock_protocol


REPO = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")
if not BASH and os.name == "nt":
    git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
    if git_bash.is_file():
        BASH = str(git_bash)


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


class RuntimeTests(unittest.TestCase):
    def test_control_changes_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "protocol.json"
            self.assertEqual(lock_protocol(path, {"timeout": 10}), lock_protocol(path, {"timeout": 10}))
            with self.assertRaisesRegex(ValueError, "differ"):
                lock_protocol(path, {"timeout": 42})

    def test_rendered_context_is_checked(self):
        class IgnoresContext:
            def __init__(self, *_args, **_kwargs):
                self.instruction = "public problem"

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            put(directory / "SKILL.md", "trained method")
            with self.assertRaisesRegex(ValueError, "did not render"):
                check_instruction(IgnoresContext, directory, directory, directory, "extra-instruction-path")

    @unittest.skipUnless(BASH, "requires bash")
    def test_shell_adapter_baseline_native_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = root / "experiments/tools"
            code = root / "tb-sci-bench/code"
            tools.mkdir(parents=True)
            code.mkdir(parents=True)
            shutil.copy(REPO / "experiments/tools/run_eval.sh", tools)
            shutil.copy(REPO / "tb-sci-bench/code/task_group_runtime.py", code)
            put(code / "pipeline_gate.py", "print('mock grading gate')\n")
            put(code / "review_ready.py", "print('REVIEW_GATE=full')\n")
            put(code / "summarize_run.py", "print('mock summarization')\n")
            put(code / "pack_paths.py", "raise AssertionError('group archive leaked into single-task evidence')\n")
            for script in ("disk_usage.sh", "docker_probe.sh"):
                put(tools / script, "#!/usr/bin/env bash\nexit 0\n")
            binaries = root / "bin"
            put(binaries / "flock", '#!/usr/bin/env bash\nshift\nexec "$@"\n')
            # Keep the installed interpreter bin local to this fixture. The
            # shell still executes the real task_group_runtime.py subprocess.
            put(binaries / "python3", '''#!/usr/bin/env bash
if [[ "$*" == *task_group_runtime.py* ]]; then
    shift 2
    exec "$TEST_PYTHON" -I -c 'import runpy,sys,os; sys.path.insert(0, os.environ["FAKE_MODULES"]); sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name="__main__")' "$@"
fi
exec "$TEST_PYTHON" "$@"
''')
            put(root / "modules/harbor/models/task/task.py", '''
from pathlib import Path
class Task:
    def __init__(self, path, extra_instruction_paths=()):
        self.instruction = Path(path, 'instruction.md').read_text(encoding='utf8')
        for extra in extra_instruction_paths:
            self.instruction += '\\n\\n' + Path(extra).read_text(encoding='utf8')
''')
            put(binaries / "harbor", '''#!/usr/bin/env bash
if [[ "$1" == "--version" ]]; then echo 'fixture-1'; exit 0; fi
if [[ "$2" == "--help" ]]; then
    [[ "$FIXTURE_NATIVE" == 1 ]] && echo '  --extra-instruction-path TEXT'
    exit 0
fi
while [[ $# -gt 0 ]]; do
    case "$1" in
        -p) shift; TASK="$1";;
        --extra-instruction-path) shift; EXTRA="$1";;
    esac
    shift
done
cat "$TASK/instruction.md" > "$FIXTURE_TEXT"
if [[ -n "${EXTRA:-}" ]]; then cat "$EXTRA" >> "$FIXTURE_TEXT"; fi
''')
            pack = root / "tasks/science/field/case x"
            put(pack / "task.toml", """[task]
version = "1.0.0"
[agent]
timeout_sec = 10
[verifier]
environment_mode = "separate"
""")
            put(pack / "instruction.md", "public question\n")
            put(pack / "environment/Dockerfile", "FROM scratch\n")
            put(pack / "solution/expected.txt", "private test answer\n")
            put(pack / "tests/test.sh", "private grader marker\n")
            put(root / "skill.md", "use the training method\n")
            put(root / ".env", """JUSTMYTOKEN_BASE_URL=http://stub.invalid
JUSTMYTOKEN_API_KEY=fake
JUSTMYTOKEN_SONNET_MODEL=claude-sonnet-5-5
SOL_BASE_URL=http://stub.invalid
SOL_API_KEY=fake
SOL_MODEL=fixture
""")
            env = {
                **os.environ, "TEST_PYTHON": Path(sys.executable).as_posix(),
                "FAKE_MODULES": str(root / "modules"),
                "HARBOR_BIN": "./bin/harbor", "SCI_REVIEW_MATERIALS": "./review",
                "SCI_GROUP_EXPECTED_MODEL": "fixture", "SCI_GROUP_PROTOCOL_FILE": "protocol.json",
                "SCI_GROUP_LEDGER": "./group.csv",
            }
            for condition, native in (("base", "1"), ("skill", "1"), ("oldskill", "0")):
                work = root / condition
                work.mkdir()
                runtime_env = dict(env, SCI_GROUP_OUTPUT_POINTER=f"./{condition}/archive.txt",
                                   SCI_GROUP_RUN_ID=condition, FIXTURE_NATIVE=native,
                                   FIXTURE_TEXT=f"./{condition}/rendered.txt")
                if condition != "base":
                    runtime_env["SCI_GROUP_SKILL"] = "./skill.md"
                run = subprocess.run([BASH, "-c", 'PATH="$PWD/bin:$PATH" bash experiments/tools/run_eval.sh "tasks/science/field/case x" sol1'],
                                     cwd=root, env=runtime_env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                rendered = (work / "rendered.txt").read_text()
                self.assertIn("public question", rendered)
                self.assertEqual("training method" in rendered, condition != "base")
                self.assertNotIn("private", rendered)
                receipt = json.loads((work / "archive/manifest.json").read_text())
                self.assertEqual(receipt["context_delivery"], {
                    "base": "none", "skill": "extra-instruction-path", "oldskill": "instruction-copy",
                }[condition])
                self.assertEqual(receipt["solver_protocol_sha256"], hashlib.sha256((root / "protocol.json").read_bytes()).hexdigest())
                self.assertEqual(receipt["sha256"] == receipt["effective_task_sha256"], condition != "oldskill")
            self.assertEqual((pack / "instruction.md").read_text(), "public question\n")
            self.assertFalse((root / "experiments/results.csv").exists())
            # The original entry point still uses the single-task evidence
            # shelf and ledger when no transfer condition has been requested.
            put(code / "pack_paths.py", "print('evidence/standalone')\n")
            put(code / "summarize_run.py", """
import json, sys
from pathlib import Path
Path('summary-args.json').write_text(json.dumps(sys.argv[1:]))
""")
            standalone_env = {k: v for k, v in env.items() if not k.startswith("SCI_GROUP_")}
            standalone_env["FIXTURE_TEXT"] = "./standalone-instruction.txt"
            run = subprocess.run([BASH, "-c", 'PATH="$PWD/bin:$PATH" bash experiments/tools/run_eval.sh "tasks/science/field/case x" sol1'],
                                 cwd=root, env=standalone_env, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            args = json.loads((root / "summary-args.json").read_text())
            self.assertEqual(args[args.index("--ledger") + 1], "experiments/results.csv")
            self.assertEqual(args[args.index("--task") + 1], "tasks/science/field/case x")
            self.assertEqual(len(list((root / "evidence/standalone/runs").glob("*/manifest.json"))), 1)


if __name__ == "__main__":
    unittest.main()
