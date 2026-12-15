"""Run only the nine pre-registered public trials; never import the grader."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading


ROOT = Path(__file__).resolve().parent
ORIGINAL = "five12-20261210-7921fe13"
PINS = {
    "trial.py": "0e5a9a963b8ea8bf104651563f3f312beac95dea542790e0333396817508c936",
    "account_probe.py": "a7105f2bb1e933329e8d531e891c0ffb51bddeba25ec1d2dba982cc5ae68a7f6",
    "runner_legacy/study.py": "54f1e88f948020f4c4a8dc4abb0e88340f5498674c7e04c7e6c63ae02cb30f4f",
    "runner_legacy/public_lab.py": "930901715f5c08f816cb5d6649562d631471991b58c153ddc6c4cdf44dbcdcc1",
    "runner_legacy/local_model.py": "b9b049a1d62d8780623a136f3c5c4f62392c4a63e6324226b43cd9958a3ca350",
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def legacy_path():
    remote = ROOT.parent / ORIGINAL / "engine/legacy"
    local = Path.home() / "Desktop/EvoLab-十二组五条件扩展实验" / ORIGINAL / "engine/legacy"
    engine = remote if remote.is_dir() else local
    for filename, reference in PINS.items():
        if sha(engine / filename) != reference:
            raise ValueError("Historical engine changed: " + filename)
    return engine


def main(execute):
    sys.path.insert(0, str(legacy_path()))
    import trial
    frozen = trial.read_json(ROOT / "lock.json")["files"]
    inputs = ["run_blind.py", "protocol.json", "frozen/hint.md", "frozen/rb.md"]
    public = trial.tree(ROOT / "public")
    expected = {name[7:]: value for name, value in frozen.items() if name.startswith("public/")}
    if not public or expected != public:
        raise ValueError("Public inventory differs from lock")
    for name in inputs:
        if frozen[name] != sha(ROOT / name):
            raise ValueError("Locked file differs: " + name)
    spec = trial.read_json(ROOT / "protocol.json")
    slots = spec["slots"]
    expected_slots = {(a, r) for a in ("base", "hint", "rb") for r in range(1, 4)}
    if len(slots) != 9 or {(s["condition"], s["rep"]) for s in slots} != expected_slots:
        raise ValueError("Expected three sessions in each pre-registered condition")
    ids = [s["id"] for s in slots]
    if len(set(ids)) != 9 or not all(re.fullmatch(r"[A-Za-z0-9_-]+", s) for s in ids):
        raise ValueError("Invalid or repeated run ID")
    notes = {"base": None}
    for arm in ("hint", "rb"):
        notes[arm] = (ROOT / "frozen" / (arm + ".md")).read_bytes().decode("utf-8")
    lab = trial.Lab(ROOT / "public")
    try:
        common = trial.public_prompt(lab, "task.md")
    finally:
        lab.close()
    if not execute:
        print("Historical engine, public inventory, frozen inputs and nine slots verified.")
        return
    if os.name != "posix" or not re.fullmatch("[a-f0-9]{64}", os.environ.get("EVOLAB_ACCOUNT_SHA256","")):
        raise ValueError("Expected enrolled POSIX host with authenticated account comparison")

    runner = trial.Runner.__new__(trial.Runner)
    runner.root = ROOT
    runner.stop = threading.Event()
    for s in slots:
        arm = s["condition"]
        note = notes[arm]
        expected_prompt = common if note is None else common + "\nFrozen training note:\n" + note
        treatment = {"arm": arm, "common_sha256": trial.text_hash(common),
                     "note_sha256": None if note is None else trial.text_hash(note),
                     "public": public, "lock_sha256": sha(ROOT / "lock.json")}
        def verify(p):
            view = trial.read_json(p / "view.json")
            if ((p / "input-1.txt").read_bytes().decode("utf-8") != expected_prompt
                    or view["steps"] != 6 or view["seconds"] != 900
                    or view["skill_sha256"] != treatment["note_sha256"]
                    or view["public_files"] != public
                    or trial.read_json(p / "treatment.json") != treatment):
                raise ValueError("Prompt, isolation view or treatment differs from lock")
        def attempt(session, p):
            trial.save(p / "treatment.json", treatment)
            trial.solve("01-C-recheck", note, public_dir=ROOT/"public", instruction="task.md")(session, p)
            verify(p)
        att = runner.once(s["id"], attempt)
        verify(att)
        print("sealed", s["id"], flush=True)
    print("Complete: nine sealed sessions.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "run"))
    main(parser.parse_args().mode == "run")
