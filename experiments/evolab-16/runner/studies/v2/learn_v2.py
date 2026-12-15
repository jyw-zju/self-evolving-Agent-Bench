"""Host-side training and freezing of the 05/15 revised-packs study.

Usage: python -B code/learn_v2.py {check,train,freeze} --root .
Optional --group 05|15, --role A|B (train), --arm NAME (freeze).
The original app-server adapter checks the account owner on every new session.
"""
import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path
import re
import sys
import threading

CODE = Path(__file__).resolve().parent
sys.path.insert(0, str(CODE / "legacy"))
import methods_v1 as methods
import native
import trial

FIVE = ("demo-summary", "gdpevo-creator", "trace-summary", "reasoningbank")
HISTORICAL_STATE_LOCK = "591f0dd6207aac6f6a1c7bc42d1a62bbb00ae32badc4241f6bb62e356314b951"
ROLE_NAMES = ("A", "B")


def require(test, message):
    if not test:
        raise ValueError(message)


def save(path, data):
    methods.pin(path, methods.json_data(data))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def lock_files(folder, files):
    wanted = {name: methods.digest(val) for name, val in files.items()}
    for name, data in files.items():
        methods.pin(folder / name, data)
    save(folder / "state-lock.json", wanted)
    methods.verify_state(folder)


def subset(root, group):
    pack = root / "pack"
    task_index = methods.read(pack / "index.json")["tasks"]
    tasks = {}
    for role in ROLE_NAMES:
        task_id = f"{group}-{role}-v2"
        item, = (t for t in task_index if t["id"] == task_id)
        case = pack / item["path"]
        require(case == pack / "groups" / group / role, "Unexpected training directory")
        require(trial.tree(case / "public") == item["public_sha256"], task_id + " training data changed")
        require(item["public_entry"] == "task.md", "Unexpected public entry")
        tasks[role] = (item, case)
    return tasks


def verify_legacy_state(root, group, arm):
    key = group + "-" + arm
    organizer = root / "pack/organizer"
    archival = methods.read(organizer / "state-provenance.json")
    state = archival["states"][key]
    src = organizer / "frozen" / (key + ".md")
    data = src.read_bytes()
    digest = methods.digest(data)
    require(digest == state["injected_sha256"] and len(data) == state["bytes"], key + " source mismatch")
    uses = [x for x in archival["historical_runs"] if x["arm"] == ("skill" if arm == "old-skill" else arm)
            and x["task"].startswith(group + "-")]
    require(uses and all(x["injected_sha256"] == digest for x in uses), key + " historical view mismatch")
    return {"note.md": data, "provenance.json": methods.json_data({
        "origin": state, "source_view_hashes": [x["view_sha256"] for x in uses]})}


def reuse(root, group, arm):
    if arm not in FIVE:
        files = verify_legacy_state(root, group, arm)
        lock_files(root / "states" / group / arm, files)
        return
    origin = root / "src_five"
    lock = methods.read(origin / "state-lock.json")
    require(sha(origin / "state-lock.json") == HISTORICAL_STATE_LOCK, "Old ESOL state-lock drift")
    if arm == "reasoningbank":
        names = ["reasoningbank/training-index.json"]
    else:
        names = [k for k in lock if k.startswith(arm + "/")]
    require(names, "No ESOL frozen material for " + arm)
    files = {}
    for name in names:
        data = (origin / "frozen" / name).read_bytes()
        require(methods.digest(data) == lock[name], name + " differs from original state lock")
        files[name.split("/", 1)[1]] = data
    files["provenance.json"] = methods.json_data({"source": "Original ESOL five-condition frozen state",
        "source_state_lock_sha256": HISTORICAL_STATE_LOCK, "members": {n: lock[n] for n in names}})
    if arm == "reasoningbank":
        lock_files(root / "learning-index/05", files)
        return
    if arm == "gdpevo-creator":
        check_creator(files)
    lock_files(root / "states/05" / arm, files)


def check_creator(files):
    members = {n.removeprefix("skill/"): val for n, val in files.items() if n.startswith("skill/")}
    require(set(members) == set(json.loads(files["manifest.json"])), "Creator manifest incomplete")
    for n, meta in json.loads(files["manifest.json"]).items():
        require(meta["sha256"] == methods.digest(members[n]) and meta["size"] == len(members[n]),
                "Creator attachment differs: " + n)
    require(files["note.md"] == members["SKILL.md"] + b"".join(
        ("\n\nFrozen attachment " + n + "\n").encode() + members[n]
        for n in sorted(members) if n != "SKILL.md"), "Creator attachment missing from injected note")


class LearningRuns:
    once = trial.Runner.once

    def __init__(self, root):
        self.root = root / "learning"
        self.stop = threading.Event()


def grade(task, case, report):
    submission, _, _ = native.submission(report, task)
    return native._run(case, submission)


def check(root):
    sources = methods.verify_sources(root)
    for group in ("05", "15"):
        training = subset(root, group)
        for role, (item, case) in training.items():
            ref = (case / item["reference"]).read_text("utf-8")
            require(grade(item["id"], case, ref)["total"] == item["maximum"], item["id"] + " reference")
            require(grade(item["id"], case, "{}")["total"] == 0, item["id"] + " blank")
            if group == "05":
                hist = methods.read(root / "pack/organizer/state-provenance.json")["historical_AB"]
                require(trial.tree(case / "public") == hist[group+"-"+role]["public"] and
                        trial.tree(case / "private") == hist[group+"-"+role]["private"], "05 A/B changed")
    for group, arm in [("05","skill"),("05","rule"),("15","old-skill")]:
        verify_legacy_state(root, group, arm)
    return {"upstream_blobs_verified":len(sources), "training_reference_blank_pairs":4}


def validated_attempt(root, role, item, case):
    folder = root / "learning/runs" / (item["id"] + "-train")
    attempt = trial.sealed(folder)
    view = methods.read(attempt / "view.json")
    session = methods.read(attempt / "session.json")
    seal = methods.read(folder / "seal.json")
    require(session["model"] == "gpt-5.6-luna" and session["effort"] == "medium"
            and session["auth_type"] == "chatgpt" and session["history_turns"] == 0
            and session["ephemeral"] and session["read_only"] and not session["network_access"]
            and not session["instruction_sources"] and not session["dynamic_tools"]
            and not session["mcp_servers"] and session.get("account_owner_matched")
            and not session.get("provider_fallback_allowed") and seal["thread"] == session["thread_id"],
            role + ": training session preflight differs")
    lab = trial.Lab(case / "public")
    try:
        common = trial.public_prompt(lab, item["public_entry"])
    finally:
        lab.close()
    require(view["public_files"] == item["public_sha256"] and view["task"] == item["id"]
            and view["skill_sha256"] is None and view["steps"] == 6 and view["seconds"] == 900
            and view["common_sha256"] == trial.text_hash(common)
            and (attempt / "input-1.txt").read_bytes() == common.encode(), "Training visible input changed")
    return attempt


def train(root, roles, jobs):
    cases = subset(root, "15")
    def run(role):
        item, case = cases[role]
        jobs.once(item["id"] + "-train", trial.solve(item["id"], public_dir=case / "public",
                                                      instruction=item["public_entry"]))
        attempt = validated_attempt(root, role, item, case)
        result = grade(item["id"], case, (attempt / "report.md").read_text("utf8"))
        save(root / "learning/training-scores" / (item["id"] + ".json"), result)
        return {"task":item["id"], "raw": result["total"], "maximum":item["maximum"]}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(roles)) as pool:
        return list(pool.map(run, roles))


def prepare_views(root):
    cases = subset(root, "15")
    views = {key:{} for key in ("demo","trace","skill","rule","audit")}
    entries = []
    for role, (item, case) in cases.items():
        attempt = validated_attempt(root, role, item, case)
        public = trial.stage_input(case)
        raw = (attempt / "report.md").read_text("utf8")
        result = grade(item["id"], case, raw)
        require(result == methods.read(root / "learning/training-scores" / (item["id"] + ".json")),
                "Training grade does not replay")
        actions = methods.read(attempt / "actions.json")
        reference = methods.read(case / item["reference"])
        success = result["total"] == item["maximum"]
        views["rule"][role] = public
        views["skill"][role] = dict(public, own_answer=raw, actions=actions, training_feedback=result,
                                    training_reference=reference)
        views["demo"][role] = {"public":public, "standard_answer":reference}
        views["trace"][role] = {"public":public, "observable_actions_and_returns":actions,
            "own_submission":raw, "status":"success" if success else "failure"}
        seal_file = attempt.parent / "seal.json"
        views["audit"][role] = {"run_id":attempt.parent.name, "thread":methods.read(seal_file)["thread"],
            "seal_sha256":sha(seal_file), "maximum":item["maximum"], "total":result["total"], "success":success,
            "public_hashes":item["public_sha256"], "reference_sha256":sha(case / item["reference"])}
        entries.append({"id":"15-"+role, "public_entry":item["public_entry"]})
    require(views["audit"]["A"]["thread"] != views["audit"]["B"]["thread"], "Non-independent A/B")
    save(root / "learning/ab-index.json", {"tasks":entries})
    for name, value in views.items():
        save(root / "learning/training-views/15" / (name + ".json"), value)
    return views


class TrainingInputs:
    """Resolve only the three inputs of the frozen legacy prompt builder."""
    def __init__(self, root):
        self.paths = {"pack/index.json":root / "learning/ab-index.json",
                      "training-views":root / "learning/training-views",
                      "reference_f/upstream":root / "reference_f/upstream"}

    def __truediv__(self, key):
        return self.paths[key]


def creator_files(output):
    # Keep the transport receipt for the exact original output. Some creators
    # place every file beneath literal skill/ despite the relative-map contract.
    plain = output.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", plain, re.S | re.I)
    if fenced:
        plain = fenced[1]
    def unique(pairs):
        require(len(pairs) == len(dict(pairs)), "duplicate member")
        return dict(pairs)
    obj = json.loads(plain, object_pairs_hook=unique)
    require(isinstance(obj,dict) and obj and all(isinstance(v,str) for v in obj.values()),
            "Expected a nonempty map of paths to UTF-8 text")
    edits = []
    if all(n.startswith("skill/") for n in obj):
        obj = {n.removeprefix("skill/"):v for n,v in obj.items()}
        edits.append("stripped uniform leading skill/ directory")
    metadata = "agents/openai.yaml"
    if metadata not in obj:
        return methods.package(json.dumps(obj)), edits
    # This official UI metadata is represented as inert UTF-8, just like the
    # frozen earlier protocol. No YAML loader, evaluator or launcher is used.
    # Check path, link and collision rules with a text alias in memory while
    # retaining all original names and member bytes in the actual package.
    alias = "openai-yaml-validation.txt"
    require(all(alias not in n and alias not in v for n,v in obj.items()), "validation alias collision")
    validation = {("agents/" + alias if n == metadata else n):
                  text.replace("openai.yaml", alias) for n, text in obj.items()}
    methods.package(json.dumps(validation))
    files = {"skill/"+n:raw.encode() for n,raw in obj.items()}
    files["manifest.json"] = methods.json_data({n:{"sha256":methods.digest(raw.encode()),
        "size":len(raw.encode())} for n,raw in obj.items()})
    files["note.md"] = (obj["SKILL.md"] + "".join("\n\nFrozen attachment "+n+"\n"+obj[n]
                        for n in sorted(obj) if n != "SKILL.md")).encode()
    edits.append("retained exact upstream agent metadata as inert UTF-8")
    return files, edits


def learn(root, arm, views, jobs):
    inputs = TrainingInputs(root)
    if arm in ("skill", "rule"):
        prior = trial.LEARN_INSTRUCTION if arm == "skill" else trial.RULE
        prompts = {"note":prior + "\n" + json.dumps(views[arm],ensure_ascii=False)}
        adaptation = {"human_expert_review":False}
        kind = arm
    else:
        prompts, adaptation = methods.training_prompts(inputs, "15", arm)
        kind = "demo" if arm in ("demo-summary", "gdpevo-creator") else "trace"
    outputs, seals = {}, {}
    for part, prompt in prompts.items():
        def generate(session, attempt):
            text = trial.text_turn(session, attempt, prompt)
            (attempt / "note.md").write_bytes((text.strip() + "\n").encode())
        attempt = jobs.once(f"15-v2-{arm}-{part}", generate)
        require((attempt / "input.txt").read_bytes() == prompt.encode(), arm + " prior input mismatch")
        note = (attempt / "note.md").read_bytes()
        require(note.strip(), arm + " returned an empty state")
        outputs[part] = note
        seals[part] = sha(attempt.parent / "seal.json")
    folder = root / "states/15" / arm
    if arm == "reasoningbank":
        folder = root / "learning-index/15"
        files = {"training-index.json": methods.json_data({
            r:{"task":views["trace"][r]["public"]["task.md"], "memory":outputs[r].decode()}
            for r in ROLE_NAMES})}
        files.update({"memories/"+r+".md":outputs[r] for r in ROLE_NAMES})
    elif arm == "gdpevo-creator":
        files, normalization = creator_files(outputs["creator"].decode())
        check_creator(files)
        adaptation["path_normalization"] = normalization
    else:
        files = {"note.md": next(iter(outputs.values()))}
    files["provenance.json"] = methods.json_data({"training_version":"15-v2", "condition":arm,
        "training_view":kind, "source_sha256":sha(root / "learning/training-views/15" / (kind + ".json")),
        "session_seals":seals, "prompt_sha256":{k:trial.text_hash(v) for k,v in prompts.items()}, **adaptation})
    lock_files(folder, files)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("check","train","freeze"))
    p.add_argument("--root", type=Path, default=CODE.parent)
    p.add_argument("--group", choices=("05","15"))
    p.add_argument("--role", choices=ROLE_NAMES)
    p.add_argument("--arm", choices=("skill","rule","old-skill",*FIVE))
    p.add_argument("--workers", type=int, default=3)
    ns = p.parse_args()
    root = ns.root.resolve(strict=True)
    jobs = LearningRuns(root)
    if ns.phase == "check":
        print(json.dumps(check(root)))
    elif ns.phase == "train":
        require(ns.group != "05", "05 must retain original frozen states")
        print(json.dumps(train(root, [ns.role] if ns.role else ROLE_NAMES, jobs)))
    else:
        groups = [ns.group] if ns.group else ["05","15"]
        for group in groups:
            possible = ("skill","rule",*FIVE) + (("old-skill",) if group == "15" else ())
            arms = [ns.arm] if ns.arm else possible
            require(set(arms) <= set(possible), "Unknown arm for " + group)
            fresh = []
            for arm in arms:
                if group == "05" or arm == "old-skill":
                    reuse(root, group, arm)
                else:
                    fresh.append(arm)
            if fresh:
                views = prepare_views(root)
                with concurrent.futures.ThreadPoolExecutor(max_workers=max(1,ns.workers)) as pool:
                    list(pool.map(lambda arm: learn(root, arm, views, jobs), fresh))
        print("States frozen")


if __name__ == "__main__":
    main()
