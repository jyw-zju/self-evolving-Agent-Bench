"""Development-only feedback gate for selecting training targets from blind C trials."""
import argparse
from collections import Counter
from functools import wraps
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid
import tempfile


def check(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def install_new(tmp, dest):
    if os.name == "nt":
        os.rename(tmp, dest)  # Windows refuses replacement and supports filesystems without hard links.
    else:
        os.link(tmp, dest)


def publish(path, data):
    """Atomic create-only: a retry cannot silently replace a freeze, run or decision."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        install_new(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def sha(path):
    with Path(path).open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def manifest(path):
    path = Path(path)
    check(path.is_dir(), "missing directory")
    out = {}
    for f in sorted(path.rglob("*")):
        check(not f.is_symlink() and not getattr(f, "is_junction", lambda: False)(), "linked input")
        if f.is_file():
            out[f.relative_to(path).as_posix()] = sha(f)
    check(out, "empty input directory")
    return out


def ident(value):
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value), "invalid stable id")
    return value


def serialized(fn):
    """Use an OS-managed per-pilot lock so a target cannot race an imported baseline."""
    @wraps(fn)
    def run(a):
        with (Path(a.pilot)/".writer.lock").open("a+b") as file:
            file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX)
            return fn(a)
    return run


def freeze(a):
    root, pack, public, rubric = [Path(p).resolve() for p in (a.pilot, a.pack, a.public, a.rubric)]
    check(not root.exists(), "use a new pilot directory")
    check(public.is_relative_to(pack) and public != pack and rubric.is_relative_to(pack)
          and not rubric.is_relative_to(public), "public directory and private rubric must be separate inside C")
    check(not root.is_relative_to(pack) and not pack.is_relative_to(root), "pilot overlaps C")
    points = read(a.points)
    check(not Path(a.points).resolve().is_relative_to(public), "private point index in public inputs")
    check(isinstance(points, dict) and points, "missing rubric point index")
    for key, maximum in points.items():
        ident(key)
        check(type(maximum) in (int, float) and math.isfinite(maximum) and maximum > 0, "bad point maximum")
    frozen = {"usage": "development", "id": ident(a.id), "model": a.model, "conditions": a.conditions,
              "pack": str(pack), "public": str(public), "rubric": str(rubric), "points": points,
              "files": manifest(pack), "rubric_sha256": sha(rubric)}
    check(manifest(public) and a.model.strip() and a.conditions.strip(), "missing public files or solver settings")
    publish(root / "freeze.json", frozen)


def locked(root):
    root = Path(root)
    f = read(root / "freeze.json")
    check(f["usage"] == "development" and manifest(f["pack"]) == f["files"], "frozen C has changed")
    return f


def stage(a):
    root = Path(a.pilot).resolve()
    f = locked(root)
    dest = Path(a.output).resolve()
    for path in (root, Path(f["pack"])):
        check(not dest.is_relative_to(path) and not path.is_relative_to(dest), "stage overlaps private files")
    check(not dest.exists(), "use an empty, new solver stage")
    shutil.copytree(f["public"], dest)
    check(manifest(dest) == manifest(f["public"]), "public copy mismatch")


def draft_c(a):
    pack = Path(a.output).resolve()
    sources = [Path(v).resolve(strict=True) for v in a.source]
    check(not pack.exists() and all(not pack.is_relative_to(s) and not s.is_relative_to(pack)
          for s in sources), "use a new C package outside the source materials")
    seed = Path(__file__).resolve().parent.parent/"examples/task-group/author-lessons/0279.json"
    rules = author_rules([seed, *(a.author_lesson or [])], a.lesson_bank)
    pack.mkdir(parents=True)
    prompt = """Author only a development C from the listed scientific source files. Preserve sufficient
public evidence for independent solution. In public/task.md give the research commission without
prescribing the method. Include the public data, or report that it could not be obtained.
In private/ create rubric.md with separate substantive decisions, point IDs, weights, acceptable
alternatives and tolerances; points.json must map each ID to its numeric maximum. Provide a
runnable reference and test it. Never put hidden evidence, author notes, training tasks or proposed
skills in public/. Do not fabricate observations. If blocked, explain the missing evidence.
The training targets will be chosen only after an actual blind trial.
Source paths:\n""" + "\n".join(map(str,sources)) + "\nReviewed author lessons:\n" + "\n".join(rules)
    subprocess.run([a.codex,"exec","--sandbox","workspace-write","--skip-git-repo-check",
                    "-C",str(pack),"--model",a.model,"-"],input=prompt,text=True,encoding="utf-8",check=True)
    for f in ("public/task.md","private/rubric.md","private/points.json"):
        check((pack/f).is_file(), "incomplete draft: " + f)
    print("C draft awaits oracle and rubric verification:", pack)


def trial(a):
    """The supplied solver adapter owns tool isolation and enforcement of its budget."""
    root = Path(a.pilot).resolve()
    f = locked(root)
    session = uuid.uuid4().hex
    arm = "skill" if a.skill else "base"
    revision = ident(a.revision)
    check(a.skill or revision == "v1", "baseline is shared across training revisions")
    if a.skill:
        binding(root)
        publish_or_match(root/"skills"/(revision+".json"), {"sha256":sha(a.skill)})
    else:
        check(not (root/"targets.json").exists(), "baseline phase already closed")
    with tempfile.TemporaryDirectory(prefix="c-pilot-") as temp:
        work = Path(temp)
        public = work/"public"
        shutil.copytree(f["public"], public)
        check(manifest(public) == manifest(f["public"]), "solver inputs changed")
        params = ["--public",str(public),"--model",f["model"],"--conditions",f["conditions"],
                  "--session",session,"--answer",str(work/"answer")]
        if a.skill:
            shutil.copyfile(a.skill, work/"SKILL.md")
            check(sha(work/"SKILL.md") == read(root/"skills"/(revision+".json"))["sha256"], "skill changed")
            params.extend(["--skill",str(work/"SKILL.md")])
        subprocess.run([*a.runner,*params],cwd=work,check=True)
        answer = work/"answer"
        check(answer.is_file() and not answer.is_symlink() and answer.stat().st_size, "runner produced no sealed answer")
        locked(root)
        dest = root/"trials"/session
        dest.mkdir(parents=True)
        shutil.copyfile(answer, dest/"answer")
        trace = answer.with_suffix(".trace")
        if trace.exists():
            manifest(trace)
            shutil.copytree(trace, dest/"trace")
        receipt = {"arm":arm,"revision":revision,"session":session,"model":f["model"],"conditions":f["conditions"],
                   "freeze_sha256":sha(root/"freeze.json"),"answer_sha256":sha(dest/"answer"),
                   "skill_sha256":sha(work/"SKILL.md") if a.skill else None}
        publish(dest/"trial.json", receipt)
        print("Grade this answer with the locked rubric:", dest)


@serialized
def record(a):
    root = Path(a.pilot)
    f = locked(root)
    r = read(a.receipt)
    check(r["freeze_sha256"] == sha(root / "freeze.json") and r["model"] == f["model"]
          and r["conditions"] == f["conditions"], "trial configuration differs")
    check(r["answer_sha256"] == sha(a.answer) and r["grader"].strip(), "missing grader or mismatched sealed answer")
    ident(r["session"])
    check(r["arm"] in ("base", "skill") and set(r["scores"]) == set(f["points"]), "wrong arm or incomplete scores")
    ticket = root / "trials" / r["session"] / "trial.json"
    if ticket.exists():
        check(all(r.get(k) == v for k,v in read(ticket).items()), "receipt differs from trial")
    revision = ident(r.get("revision","v1"))
    check(r["arm"] == "skill" or revision == "v1", "baseline is shared across training revisions")
    if r["arm"] == "skill":
        t = read(root / "targets.json")
        check(t["freeze_sha256"] == r["freeze_sha256"] and a.skill and r.get("skill_sha256") == sha(a.skill),
              "skill retest requires selected targets and matching frozen skill")
        binding(root)
    else:
        check(not a.skill and not r.get("skill_sha256"), "baseline received skill")
        check(not (root / "targets.json").exists(), "baseline phase already closed")
    for p, entry in r["scores"].items():
        v = entry["earned"]
        check(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= f["points"][p], "invalid item score")
        if v < f["points"][p]:
            check(entry.get("cause") in ("scientific", "execution", "uncertain") and entry.get("reason","").strip(),
                  "each loss needs a cause and supporting reason")
            if entry["cause"] == "scientific":
                ident(entry["error_id"])
                check(entry.get("public_evidence") in manifest_keys(f) and entry.get("decision","").strip(),
                      "scientific loss needs a public evidence file and missed decision")
    if r["arm"] == "skill":
        publish_or_match(root/"skills"/(revision+".json"), {"sha256": sha(a.skill)})
    archived = root/"answers"/r["answer_sha256"]
    archived.parent.mkdir(exist_ok=True)
    if not archived.exists():
        with tempfile.NamedTemporaryFile(dir=archived.parent, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            shutil.copyfile(a.answer,tmp)
            check(sha(tmp) == r["answer_sha256"], "answer changed during import")
            try:
                install_new(tmp, archived)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)
    check(sha(archived) == r["answer_sha256"], "sealed answer differs")
    publish(root / "runs" / (r["session"] + ".json"), r)


def manifest_keys(f):
    prefix = Path(f["public"]).relative_to(f["pack"]).as_posix() + "/"
    return {k[len(prefix):] for k in f["files"] if k.startswith(prefix)}


def publish_or_match(path, data):
    try:
        publish(path, data)
    except FileExistsError:
        check(read(path) == data, "frozen artifact differs")


def assess(root, revision="v1"):
    ident(revision)
    root = Path(root)
    f = locked(root)
    runs = [read(p) for p in sorted((root / "runs").glob("*.json"))]
    counts = Counter()
    base = [r for r in runs if r["arm"] == "base"]
    for r in base:
        for p, e in r["scores"].items():
            if e["earned"] < f["points"][p] and e.get("cause") == "scientific":
                counts[(p, e["error_id"])] += 1
    supported = {p: sorted(k for (i,k),n in counts.items() if i == p and n >= 2)
                 for p in sorted({i for (i,k),n in counts.items() if n >= 2})}
    status = ("need_baseline" if not base else "design_training" if supported else
              "repeat_blind" if counts else "ceiling" if all(
                  all(e["earned"] == f["points"][p] for p,e in r["scores"].items()) for r in base
              ) else "review_non_scientific_loss")
    tfile = root / "targets.json"
    targets = read(tfile)["targets"] if tfile.exists() else {}
    runs = [r for r in runs if r["arm"] == "base" or r.get("revision","v1") == revision]
    arms = {}
    for arm in ("base","skill"):
        group = [r for r in runs if r["arm"] == arm]
        if group:
            avg = {p: sum(r["scores"][p]["earned"] for r in group)/len(group) for p in f["points"]}
            arms[arm] = {"n":len(group),"mean_total":sum(avg.values()), "mean_by_item":avg}
    delta = {}
    if len(arms) == 2:
        delta = {p: arms["skill"]["mean_by_item"][p] - arms["base"]["mean_by_item"][p] for p in targets}
    misses = [{"point":p,"session":r["session"],"feedback":r["scores"][p]}
              for r in runs if r["arm"] == "skill" for p in targets
              if r["scores"][p]["earned"] < f["points"][p]]
    return {"status":status, "revision":revision, "remaining_target_misses":misses, "training_result":(
                "no_retest" if not delta else "targets_improved" if all(v > 0 for v in delta.values())
                else "inspect_target_misses"), "supported":supported, "baseline_runs":len(base), "arms":arms,
            "target_delta":delta, "total_delta":arms["skill"]["mean_total"] - arms["base"]["mean_total"]
            if len(arms) == 2 else None}


@serialized
def target(a):
    root = Path(a.pilot)
    result = assess(root)
    choices = read(a.targets)
    check(isinstance(choices, dict) and choices and all(
          k in result["supported"] and v in result["supported"][k] for k,v in choices.items()),
          "target needs the same scientific miss in two independent baseline sessions")
    publish(root / "targets.json", {"targets":choices, "freeze_sha256":sha(root / "freeze.json"),
            "baseline_files":manifest(root / "runs")})


def binding(root):
    root = Path(root).resolve()
    f = locked(root)
    t = read(root / "targets.json")
    check(t["freeze_sha256"] == sha(root / "freeze.json"), "target freeze differs")
    actual = {p.name:sha(p) for p in (root / "runs").glob("*.json") if read(p)["arm"] == "base"}
    check(actual == t["baseline_files"], "baseline evidence changed")
    result = assess(root)
    check(all(v in result["supported"].get(k, []) for k,v in t["targets"].items()), "targets unsupported")
    evidence = []
    for path in sorted(actual):
        r = read(root / "runs" / path)
        for k, error in t["targets"].items():
            entry = r["scores"][k]
            if entry.get("error_id") == error:
                evidence.append({key:entry[key] for key in ("public_evidence","decision","reason")})
    return {"root":str(root),"id":f["id"],"pack":f["pack"],"targets":t["targets"],
            "freeze_sha256":sha(root / "freeze.json"), "target_sha256":sha(root / "targets.json"),
            "training_evidence":evidence}


def validate_design(design, base):
    b = design["development_pilot"]
    check(b == binding(b["root"]), "pilot evidence changed")
    tests = [t for t in design["tasks"] if t["role"] == "test"]
    check(design.get("usage","development") == "development" and len(tests) == 1
          and tests[0]["id"] == b["id"] and (Path(base)/tests[0]["pack"]).resolve() == Path(b["pack"]),
          "reuse the frozen development C")
    coverage = design.get("coverage", [])
    trains = {t["id"] for t in design["tasks"] if t["role"] == "train"}
    check({c["score_point"] for c in coverage} == set(b["targets"]) and
          {c["train_task"] for c in coverage} == trains, "each training task must teach selected targets")
    for t in design["tasks"]:
        if t["role"] == "train":
            pack = (Path(base)/t["pack"]).resolve()
            for protected in (Path(b["pack"]),Path(b["root"])):
                check(not pack.is_relative_to(protected) and not protected.is_relative_to(pack), "training overlaps C or pilot")


def suggested_rule(result):
    if result["training_result"] == "inspect_target_misses":
        return "训练要同时检验能否自行识别方法的适用条件，以及识别后能否执行。复测分别核对原失分项和总分。"
    if result["status"] == "ceiling":
        return "给目标模型完整公开材料做无提示盲试；基线满分时保留回归题，在同材料中重选有公开证据的科学决定。"
    if result["status"] == "review_non_scientific_loss":
        return "程序交付或依赖未复现时，先定位交付故障，逐项核实科学判断是否也有失分。"
    if result["status"] == "repeat_blind":
        return "一次失分只用来提出候选；在相同材料和预算下核对独立新会话是否漏掉同一证据。"
    return "为训练选定一个有独立原答支持的失分机制，并提前冻结对应评分项。"


def lesson(a):
    root = Path(a.pilot)
    result = assess(root, a.revision)
    check(result["baseline_runs"] and a.reviewer.strip(), "review an observed pilot first")
    directory = Path(a.bank).resolve() if a.bank else root/"author-lessons"
    pack = Path(locked(root)["pack"])
    check(not directory.resolve().is_relative_to(pack), "author memory belongs outside C")
    publish(directory / (ident(a.id) + ".json"), {"author_rule":(a.rule or suggested_rule(result)).strip(), "reviewer":a.reviewer,
            "case":locked(root)["id"], "freeze_sha256":sha(root/"freeze.json"), "observed":{k:v for k,v in result.items() if k != "remaining_target_misses"}})


def author_rules(paths, bank=None):
    paths = list(paths or [])
    if bank:
        directory = Path(bank)
        check(directory.is_dir(), "missing private author lesson bank")
        paths.extend(sorted(directory.glob("*.json")))
    rules = []
    for p in paths:
        note = read(p)
        check(note.get("reviewer") and note.get("observed",{}).get("baseline_runs")
              and note.get("author_rule","").strip(), "expected a reviewed author lesson")
        rules.append(note["author_rule"])
    return rules


def register(sub):
    p = sub.add_parser("draft-c",help="author only the development C before any A/B")
    p.add_argument("--model",required=True)
    p.add_argument("--output",required=True)
    p.add_argument("--source",required=True,action="append")
    p.add_argument("--author-lesson",action="append")
    p.add_argument("--lesson-bank",default=os.environ.get("TBS_AUTHOR_LESSONS"))
    p.add_argument("--codex",default="codex")
    p.set_defaults(func=draft_c)
    pilot = sub.add_parser("pilot", help="C-first development and targeted training")
    actions = pilot.add_subparsers(dest="action", required=True)
    for action, handler, fields in (
        ("freeze",freeze,"pack public rubric points id model conditions"),
        ("stage",stage,"output"), ("record",record,"receipt answer"), ("target",target,"targets"),
        ("status",lambda a: print(json.dumps(assess(a.pilot, a.revision),ensure_ascii=False,indent=2)),""),
        ("lesson",lesson,"id reviewer")):
        p = actions.add_parser(action)
        p.add_argument("pilot")
        for field in fields.split():
            p.add_argument("--"+field,required=True)
        if action in ("status","lesson"):
            p.add_argument("--revision",default="v1")
        if action == "lesson":
            p.add_argument("--rule",help="reviewed reusable author rule; default from observed outcome")
            p.add_argument("--bank",default=os.environ.get("TBS_AUTHOR_LESSONS"))
        if action == "record":
            p.add_argument("--skill")
        p.set_defaults(func=handler)

    p = actions.add_parser("trial", help="run a fresh isolated solver through the team's adapter")
    p.add_argument("pilot")
    p.add_argument("--revision",default="v1")
    p.add_argument("--runner",required=True,nargs="+")
    p.add_argument("--skill")
    p.set_defaults(func=trial)
