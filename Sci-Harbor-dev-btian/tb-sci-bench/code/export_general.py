#!/usr/bin/env python3
"""Prepare a distribution of reviewed tasks, their metadata and supporting evidence.

Read candidate packs and run records from the explicitly selected shelf.
Require a review for each accepted task, sanitize host paths in the delivery
copy, and attach the evaluation tools. Keep the original evidence unchanged.
See --help for single-task and batch usage.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delivery_hygiene  # noqa: E402
import pack_paths  # noqa: E402
import pass_rate  # noqa: E402
from delivery import review_acceptance  # noqa: E402
from delivery.evaluate import assess  # noqa: E402

PACK_FILES = ("task.toml", "instruction.md")
# A host path token: the prefixes delivery_hygiene.HOST_PATH flags, through the end of the path.
HOST_TOKEN = re.compile(r"(?:/(?:Users|home|root|mnt|scratch|srv|private/(?:tmp|var))/|/tmp/sci[-/])"
                        r"[^\s\"'`,;:)\]}<>|]*")
# A credential-shaped string, same shape delivery_hygiene.SECRET flags.
CREDENTIAL = re.compile(r"sk-[A-Za-z0-9_-]{16,}")
CREDENTIAL_PLACEHOLDER = "__REDACTED_CREDENTIAL__"


def redact_text(text: str, mapping: dict[str, str]) -> str:
    """Replace every host path in `text`, extending `mapping` (original -> placeholder)."""
    def sub(m: re.Match) -> str:
        original = m.group(0)
        if original not in mapping:
            mapping[original] = f"__HOST_PATH_{len(mapping) + 1}__"
        return mapping[original]
    return HOST_TOKEN.sub(lambda match: match[0] if match[0] == "/root/" and
                           text[match.start() - 1:match.end() + 1] == "`/root/`" else sub(match), text)


def redact_obj(value, mapping: dict[str, str]):
    """Redact every string (keys and values) inside a JSON-like object."""
    if isinstance(value, str):
        return redact_text(value, mapping)
    if isinstance(value, dict):
        return {redact_text(k, mapping) if isinstance(k, str) else k: redact_obj(v, mapping)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_obj(v, mapping) for v in value]
    return value


def redact_credentials(tree: Path) -> int:
    """Replace credential-shaped strings in the exported copies (never in evidence/).

    A run transcript can quote a key the solver found or typed; the delivery copy must
    not carry it (redact, do not delete the run). The original bytes
    stay in evidence/ with the rest of the raw record. Returns files changed."""
    changed = 0
    for path in sorted(tree.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new = CREDENTIAL.sub(CREDENTIAL_PLACEHOLDER, text)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed += 1
    return changed


def redact_tree(tree: Path, mapping: dict[str, str]) -> int:
    """Replace host paths in the exported copies (never in evidence/), reversibly.

    Raw run records keep their bytes in evidence/ (D-417: receipts stay as written);
    only the delivery copy is rewritten. Each distinct path becomes `__HOST_PATH_<n>__`
    and the original is kept in a map written outside the delivery tree, so the copy
    can be restored byte for byte. Returns the number of files changed."""
    changed = 0
    for path in sorted(tree.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        new = redact_text(text, mapping)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed += 1
    return changed
RUN_STAGE = pass_rate.STAGE_RE


def copytree_clean(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))


def ledger_rows(ledger: Path, checksum: str) -> list[dict]:
    if not ledger.is_file():
        return []
    with ledger.open(newline="", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if (r.get("task_checksum") or "").strip() == checksum]


def run_archives(evidence: Path) -> dict[str, list[Path]]:
    """stage -> run directories that carry a manifest."""
    out: dict[str, list[Path]] = {}
    runs = evidence / "runs"
    if not runs.is_dir():
        return out
    for d in sorted(runs.iterdir()):
        m = re.match(r"^(\d{8}T\d{6}Z)-([a-z]+\d*)$", d.name)
        if not m or not d.is_dir():
            continue
        out.setdefault(m.group(2), []).append(d)
    return out


def run_validity(rows: list[dict]) -> dict[str, dict]:
    """run directory name -> the ledger's verdict on that run (D-545).

    The ledger's `evidence` column points into `runs/<UTC>-<stage>/jobs/...`; the run
    directory is the path segment after `runs/`."""
    out: dict[str, dict] = {}
    for r in rows:
        m = re.search(r"/runs/([^/]+)", (r.get("evidence") or "") + "/")
        if not m:
            continue
        out[m.group(1)] = {"valid": (r.get("valid") or "").strip() == "1",
                           "trial_id": (r.get("trial_id") or "").strip(),
                           "status": (r.get("status") or "").strip(),
                           "invalid_reason": (r.get("invalid_reason") or "").strip(),
                           "retry_of": (r.get("retry_of") or "").strip()}
    return out


def rollout_entries(evidence: Path, rows: list[dict] | None = None) -> list[dict]:
    """One entry per run: the trial record and the artifacts the harness collected.

    Each entry says whether the ledger counts the run (`valid`). A model run with no
    ledger row for this pack hash is marked invalid with that reason: it was run on an
    earlier build of the pack, or never summarised, and pass@k does not include it."""
    validity = run_validity(rows or [])
    entries = []
    for stage, dirs in run_archives(evidence).items():
        for d in dirs:
            entry = {"stage": stage, "run_dir": d.name}
            v = validity.get(d.name)
            if v is not None:
                entry.update(v)
            elif RUN_STAGE.match(stage):
                entry.update({"valid": False, "invalid_reason": "no ledger row for this pack hash"})
            manifest = d / "manifest.json"
            if manifest.is_file():
                try:
                    entry["manifest"] = json.loads(manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    entry["manifest"] = "unreadable"
            exit_code = d / "exit-code.txt"
            if exit_code.is_file():
                entry["exit_code"] = exit_code.read_text(encoding="utf-8").strip()
            jobs = list((d / "jobs").glob("*")) if (d / "jobs").is_dir() else []
            artefacts = []
            for job in jobs:
                for sub in ("artifacts", "verifier"):
                    base = job / sub
                    if base.is_dir():
                        artefacts += [p.relative_to(d).as_posix() for p in base.rglob("*") if p.is_file()]
            entry["files"] = sorted(artefacts)[:400]
            entry["n_files"] = len(artefacts)
            entries.append(entry)
    return entries


def metadata_for(task: Path, evidence: Path, rows: list[dict], verdicts: dict, tooling: dict) -> dict:
    cfg = task_toml(task)
    meta = cfg.get("metadata", {})
    # A delivery describes the pack version it ships; runs of earlier versions stay in
    # the project ledger and must not be counted here (evaluate.py only sees this
    # version's rollouts, so a stray row would show up as an invalid-run mismatch).
    ver = (cfg.get("task", {}).get("version") or "").strip()
    if ver:
        rows = [r for r in rows if (r.get("version") or "").strip() == ver]
    q = [r for r in rows if pass_rate.family(r) == "qwen"]
    strong = [r for r in rows if pass_rate.family(r) in pass_rate.STRONG]
    return {
        "task_id": task.name,
        "task_name": cfg.get("task", {}).get("name"),
        "version": cfg.get("task", {}).get("version"),
        "standard": verdicts["standard"],
        "standards": {k: {"verdict": v[0], "strong_models": v[1]}
                      for k, v in verdicts["detail"].items()},
        "is_agentic": True,
        "domain": meta.get("domain"),
        "field": meta.get("field"),
        "subfield": meta.get("subfield"),
        "required_software": meta.get("required_software", []),
        "source_type": meta.get("source_type"),
        "ai_assist_ratio": meta.get("ai_assist_ratio"),
        "exam_point": meta.get("exam_point"),
        "difficulty_tier": meta.get("difficulty_tier"),
        "est_minutes": meta.get("est_minutes"),
        "modality": meta.get("modality"),
        "needs_web": cfg.get("environment", {}).get("network_mode") == "public",
        "counts": {
            "prompt_words": len((task / "instruction.md").read_text(encoding="utf-8").split())
            if (task / "instruction.md").is_file() else None,
            "input_files": sum(1 for p in pack_paths.input_dir(task).rglob("*") if p.is_file())
            if pack_paths.input_dir(task).is_dir() else 0,
            "assertions": count_assertions(pack_paths.scorer_path(task)),
        },
        "p_corr_pass_any": verdicts["p_corr_pass_any"],
        "p_corr_human": verdicts.get("p_corr_human"),
        "human_records": human_records(task),
        "runs": {
            "qwen": [run_row(r) for r in q],
            "strong": [run_row(r) for r in strong],
        },
        "metrics": verdicts["metrics"],
        "judge": {"kind": "code", "p_llm_judge_diff": None},
        "test_config": {
            "qwen_model": sorted({r.get("agent_model_name") or "" for r in q}),
            "strong_models": sorted({r.get("agent_model_name") or "" for r in strong}),
            "reasoning_effort": sorted({r.get("reasoning_effort") or "" for r in rows}),
            "rollouts": {f: len([r for r in rows if pass_rate.family(r) == f])
                         for f in ("qwen", "opus", "sol")},
            "pass_threshold": 1.0,
        },
        "rollouts": rollout_entries(evidence, rows),
        "tooling": tooling,
    }


def stage_review(opinion: Path, stage_root: Path, task_name: str,
                 mapping: dict[str, str]) -> Path:
    """Write the case's review opinion as `reviews/<task_id>.md`, one flat file.

    The opinion no longer sits in a per-task subfolder. Host paths in
    the text get the same reversible placeholders as the run copies (the raw bytes stay
    with the project's evidence)."""
    dst = stage_root / "reviews" / f"{task_name}.md"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(redact_text(opinion.read_text(encoding="utf-8"), mapping), encoding="utf-8")
    return dst


def review_opinion(evidence: Path) -> Path | None:
    """The case's review opinion, kept beside the version folders (rev 26).

    `before-delivery/evidence/<case>-<slug>/评审意见.md` covers every version of the
    case; an opinion left inside the version folder is read too. `check_task.py` binds
    it to the shelf version; the export only ships it."""
    for cand in (evidence.parent / "评审意见.md", evidence / "评审意见.md"):
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def run_row(r: dict) -> dict:
    keep = ("stage", "agent", "agent_model_name", "reward", "complete_success", "failed_gates",
            "status", "trial_id", "task_checksum", "started_at", "finished_at", "reasoning_effort")
    return {k: r.get(k, "") for k in keep if r.get(k, "") != ""}


def human_records(task: Path) -> dict:
    auth = task / "authoring"
    out = {}
    for name in ("provenance.json", "human_authoring.md", "human_gt.md", "human_review.md",
                 "authoring_note.md"):
        p = auth / name
        out[name] = bool(p.is_file() and p.stat().st_size > 0)
    return out


def count_assertions(scorer: Path) -> int | None:
    if not scorer.is_file():
        return None
    text = scorer.read_text(encoding="utf-8", errors="replace")
    return len(re.findall(r"\bassert\b|\.append\(\(", text))


def task_toml(task: Path):
    import tomllib  # noqa: PLC0415
    path = task / "task.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def verdicts_for(case: str, ledger: Path, root: Path, records: dict | None = None) -> dict:
    groups = pass_rate.collect(pass_rate.load(str(ledger)), pass_rate.slug_case_map(root))
    cases = pass_rate.by_case(groups)
    picked = {k: v for k, v in cases.items() if k[0] == case}
    if not picked:
        return {"standard": None, "detail": {}, "metrics": {}, "p_corr_pass_any": None}
    # one pack per case on the shelf; if several versions exist the newest wins
    key = sorted(picked, key=lambda k: k[1])[-1]
    fams = picked[key]
    verdict = pass_rate.judge(fams, records)
    met = {"gold": verdict["gold"][0], "silver": verdict["silver"][0],
           "bronze": verdict["bronze"][0]}
    hits = [name for name, v in met.items() if v == "满足"]
    standard = "+".join(hits) if hits else ("待补" if "待补" in met.values() else "none")
    detail = {k: verdict[k] for k in ("gold", "silver", "bronze")}
    return {"standard": standard, "detail": detail, "metrics": fams,
            "p_corr_pass_any": verdict["p_corr_pass_any"],
            "p_corr_human": verdict["p_corr_human"], "correctness": verdict["correctness"]}


# §1.6 acceptance kit, kept in tb-sci-bench/code/delivery/ and copied as it is.
TOOLING_FILES = ("rollout.sh", "rollout_manifest.py", "evaluate.py", "review_acceptance.py", "README.md")
TOOLING_SRC = Path(__file__).resolve().parent / "delivery"


def write_tooling(dst: Path, src: Path = TOOLING_SRC) -> dict:
    """§1.6: copy the rollout and evaluation programs with their README.

    The tools only need Docker, Harbor 0.25 and the delivery folder, and carry no
    host path, so they are copied byte for byte; delivery_hygiene on the staged copy
    still checks that."""
    dst.mkdir(parents=True, exist_ok=True)
    missing = [name for name in TOOLING_FILES if not (src / name).is_file()]
    if missing:
        raise ExportError(f"tooling source {src} lacks {missing}")
    for name in TOOLING_FILES:
        shutil.copy2(src / name, dst / name)
    return {"files": list(TOOLING_FILES), "rollout": "rollout.sh", "evaluate": "evaluate.py"}


def evaluate_staged(stage_root: Path) -> None:
    """Run the shipped evaluate.py on the staged task; any disagreement stops the swap."""
    out = subprocess.run([sys.executable, "-I", "-B", str(stage_root / "tooling" / "evaluate.py"),
                          "--root", str(stage_root)], capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        raise ExportError(f"tooling/evaluate.py on the staged copy exited {out.returncode}: "
                          + " | ".join(evaluate_mismatches(out.stdout + "\n" + out.stderr)))


def evaluate_mismatches(text: str) -> list[str]:
    """Every line evaluate.py lists under 「与 metadata 对不上（N 处）」, for every task.

    A block runs to the next blank line or the 「整批」 summary. Without such a block
    (a usage or input error) the last eight lines are returned instead."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        if "与 metadata 对不上" in lines[i]:
            out.append(lines[i].strip())
            i += 1
            while i < len(lines) and lines[i].strip() and not lines[i].lstrip().startswith("整批"):
                out.append(lines[i].strip())
                i += 1
            continue
        i += 1
    return out or [x for x in (ln.strip() for ln in lines) if x][-8:]


def pick_evidence(root: Path, name: str, version: str, rows: list[dict]) -> Path:
    """The evidence copy that holds every run directory the ledger counts (revision 29).

    During the move one case may have two copies that are not in step: a snapshot under
    before-delivery/evidence/ with the first runs, and the root evidence/ that later runs
    kept writing to. The ledger's `evidence` column says where each run was written;
    that copy is tried first, then the others (new layout first). A copy is used only if
    every valid run the ledger cites for this pack hash is there; if none is, the export
    stops and names what is missing where, instead of shipping partial rollouts."""
    copies = [base / name / version for base in pack_paths.shelf_dirs(root, "evidence")
              if (base / name / version).is_dir()]
    if not copies:
        return pack_paths.shelf_root(root) / "evidence" / name / version
    wanted = sorted({d for d, v in run_validity(rows).items() if v["valid"]})
    if not wanted:
        return copies[0]
    cited = [(r.get("evidence") or "").strip() for r in rows
             if (r.get("valid") or "").strip() == "1"]
    def written_here(copy: Path) -> int:
        rel = copy.relative_to(root).as_posix() + "/"
        return sum(1 for e in cited if e.startswith(rel))
    ordered = sorted(copies, key=lambda c: -written_here(c))
    missing: dict[Path, list[str]] = {}
    for copy in ordered:
        gone = [d for d in wanted if not (copy / "runs" / d).is_dir()]
        if not gone:
            return copy
        missing[copy] = gone
    raise ExportError("no evidence copy holds every valid run the ledger counts: " + "; ".join(
        f"{c.relative_to(root).as_posix()}/runs lacks {', '.join(g)}" for c, g in missing.items()))


class ExportError(Exception):
    """A task that cannot be exported as it stands; nothing was written for it."""


def plan_runs(entries: list[dict]) -> tuple[dict[str, dict], list[dict]]:
    """Valid model runs by stage, and the runs that do not count (D-545).

    One stage directory per counted run: two valid runs under one stage name means the
    ledger double-counts, which the export reports instead of guessing which to keep."""
    valid: dict[str, dict] = {}
    invalid: list[dict] = []
    for run in entries:
        if not RUN_STAGE.match(run["stage"]):
            continue
        if run.get("valid"):
            if run["stage"] in valid:
                raise ExportError(
                    f"stage {run['stage']} has two valid runs ({valid[run['stage']]['run_dir']}, "
                    f"{run['run_dir']}); mark one invalid in experiments/results.csv first")
            valid[run["stage"]] = run
        else:
            invalid.append(run)
    return valid, invalid


def reference_archives(evidence: Path, checksum: str) -> dict[str, Path]:
    archives = run_archives(evidence)
    selected = {}
    for stage, reward in review_acceptance.REFERENCE_REWARDS.items():
        matches = []
        for archive in archives.get(stage, []):
            results = list(archive.glob("jobs/*/*/result.json"))
            if len(results) != 1:
                continue
            run = assess(results[0].parent, stage, 1.0)
            if run["status"] == "valid" and run["task_checksum"] == checksum:
                matches.append((archive, run["reward"]))
        if len(matches) != 1 or matches[0][1] != reward:
            raise ExportError(f"{stage}: expected one valid archive on this task_checksum with reward {reward:g}")
        selected[stage] = matches[0][0]
    return selected


def export_one(task: Path, evidence: Path, rows: list[dict], verdicts: dict,
               delivery: Path, root: Path, *, checksum: str) -> str:
    """Build the task's delivery parts in a staging folder, then swap them in.

    A failure part-way leaves delivery-general/ as it was (D-545): the pack, the
    metadata and the rollouts appear together or not at all."""
    import tempfile  # noqa: PLC0415
    delivery.mkdir(parents=True, exist_ok=True)
    stage_root = Path(tempfile.mkdtemp(prefix=f".export-{task.name}-", dir=delivery.parent))
    try:
        opinion = review_opinion(evidence)
        if opinion is None:
            raise ExportError("no review opinion beside the version folders "
                              "(<evidence>/../评审意见.md)")
        pack_rel = Path("tasks") / cfg_path(task)
        tooling = write_tooling(stage_root / "tooling")
        meta = metadata_for(task, evidence, rows, verdicts, tooling)
        meta["task_checksum"] = checksum
        issues = review_acceptance.review_issues(opinion.read_text(encoding="utf-8"), checksum)
        if issues:
            raise ExportError("supplemental review checks: " + " | ".join(issues))
        references = reference_archives(evidence, checksum)
        copytree_clean(task, stage_root / pack_rel)
        if harbor_checksum(stage_root / pack_rel) != checksum:
            raise ExportError("staged task checksum differs from the reviewed and measured pack")
        valid, invalid = plan_runs(meta["rollouts"])
        roll = stage_root / "rollouts" / task.name
        (roll / "reference").mkdir(parents=True)
        implementation = evidence / "review" / review_acceptance.IMPLEMENTATION_DIR
        issues = review_acceptance.implementation_issues(implementation, checksum)
        if issues:
            raise ExportError("official implementation checks: " + " | ".join(issues))
        staged_proof = roll / "verification" / review_acceptance.IMPLEMENTATION_DIR
        staged_proof.mkdir(parents=True)
        for name in ("receipt.json", *review_acceptance.IMPLEMENTATION_FILES):
            shutil.copy2(implementation / name, staged_proof / name)
        sol = task / "solution"
        if sol.is_dir():
            copytree_clean(sol, roll / "reference" / "solution")
        for stage, archive in references.items():
            copytree_clean(archive, roll / stage)
        for entry in meta["rollouts"]:
            if entry["stage"] in references and entry["run_dir"] == references[entry["stage"]].name:
                entry["exported_as"] = f"rollouts/{task.name}/{entry['stage']}"
        for stage, run in sorted(valid.items()):
            src = evidence / "runs" / run["run_dir"]
            if src.is_dir():
                copytree_clean(src, roll / stage)
            run["exported_as"] = f"rollouts/{task.name}/{stage}"
        for run in invalid:
            # An invalid run never ships. It was run on bytes the
            # pack no longer has, or it failed before the agent started, so a copy in
            # `rollouts/<task>/invalid/` carries a checksum that disagrees with the
            # delivered pack and fails acceptance for a reason that has nothing to do
            # with the task. The record of the exclusion stays in metadata
            # (`invalid_runs`) and the raw run stays in the evidence archive; nothing
            # is lost by leaving it out of the delivery.
            run["exported_as"] = None
        # Delivery copies carry no host paths (CLAUDE.md: the complete package must pass
        # delivery_hygiene --links). The map back to the originals stays in evidence/.
        # tooling/ is copied from tb-sci-bench/code/delivery/ and has none to redact.
        mapping: dict[str, str] = {}
        n_changed = redact_tree(roll, mapping)
        # A transcript can quote a key; the delivery copy carries a placeholder only.
        n_cred = redact_credentials(roll)
        issues = review_acceptance.implementation_issues(staged_proof, checksum)
        if issues:
            raise ExportError("official implementation evidence changed in delivery: " + " | ".join(issues))
        # The review opinion is reviews/<task_id>.md, not a subfolder.
        review_file = stage_review(opinion, stage_root, task.name, mapping)
        # metadata embeds each run's manifest (task path, job dir); same placeholders.
        before = len(mapping)
        meta = redact_obj(meta, mapping)
        n_changed += 1 if len(mapping) > before or json.dumps(meta).count("__HOST_PATH_") else 0
        meta["redactions"] = {"files_changed": n_changed, "credentials_redacted": n_cred,
                              "placeholders": sorted(mapping.values()),
                              "map": "kept with the project's run evidence, outside this delivery"}
        # `count` must equal what evaluate.py recomputes, and that is the number of
        # ledger rows it sees marked invalid for this version. Only when the ledger
        # carries no such row (a fixture with no stage) does the count fall back to
        # the folders actually copied. `folders` always reports the copied ones.
        ledger_invalid = {(row.get("trial_id") or "") for rows in meta["runs"].values()
                          for row in rows if (row.get("status") or "") == "invalid"}
        ledger_invalid.discard("")
        count = len(ledger_invalid) if ledger_invalid else len(invalid)
        meta["invalid_runs"] = {
            "count": count,
            "folders": 0,
            "note": ("invalid runs are not shipped : a folder under "
                     "rollouts/%s/ whose bytes disagree with the delivered pack fails "
                     "acceptance. The raw runs stay in the project's evidence archive; "
                     "pass@k counts only the stage folders" % task.name)}
        (stage_root / "metadata").mkdir()
        (stage_root / "metadata" / f"{task.name}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        issues = delivery_hygiene.inspect(stage_root, links=True)
        if issues:
            raise ExportError(f"delivery_hygiene on the staged copy: {len(issues)} issue(s); "
                              f"first: {issues[:3]}")
        issues = review_acceptance.rollout_issues(stage_root, task.name, checksum)
        if issues:
            raise ExportError("staged rollout checks: " + " | ".join(issues))
        evaluate_staged(stage_root)
        issues = review_acceptance.model_issues(stage_root, task.name, checksum)
        if issues:
            raise ExportError("model evidence: " + " | ".join(issues))
        # Swap in: each part replaces the old one only after the whole task staged cleanly.
        for rel in (pack_rel, Path("metadata") / f"{task.name}.json",
                    Path("rollouts") / task.name, Path("tooling"),
                    review_file.relative_to(stage_root)):
            dst = delivery / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_dir():
                shutil.rmtree(dst)
            elif dst.exists():
                dst.unlink()
            shutil.move(str(stage_root / rel), str(dst))
        redaction_map = evidence / "export-general-REDACTIONS.json"
        redaction_map.write_text(json.dumps(
            {"delivery": str(delivery), "task": task.name,
             "placeholders": {v: k for k, v in mapping.items()}}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        return (f"exported {task.name} as {verdicts['standard']} -> {delivery / pack_rel} "
                f"({len(valid)} counted run(s), {len(invalid)} invalid kept apart; "
                f"{n_changed} file(s) redacted, {len(mapping)} host path(s))")
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task", nargs="?", type=Path)
    ap.add_argument("--case")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--delivery", required=True, type=Path)
    ap.add_argument("--root", type=Path, help="repository root; default: the checkout holding this file")
    args = ap.parse_args(argv)
    root = (args.root or Path(__file__).resolve().parents[2]).resolve()
    delivery = args.delivery.resolve()

    # Revision 29: before-delivery/tasks/ first, then a root tasks/ left from the old layout.
    tasks = [args.task.resolve()] if args.task else [
        d for shelf in pack_paths.shelf_dirs(root, "tasks") for d in sorted(shelf.glob("*/*/*")) if d.is_dir()]
    if not tasks:
        print("no tasks to export")
        return 1

    failures = 0
    blocked: list[str] = []
    for task in tasks:
        case = args.case or case_of(task, root)
        version = pack_paths.task_version(task) or ""
        name = f"{case}-{task.name}"
        checksum = harbor_checksum(task)
        rows = ledger_rows(root / "experiments/results.csv", checksum) if checksum else []
        try:
            evidence = pick_evidence(root, name, version, rows)
        except ExportError as exc:
            print(f"skip {task.name}: {exc}")
            failures += 1
            continue
        verdicts = verdicts_for(case, root / "experiments/results.csv", root, human_records(task)) if case else {
            "standard": None, "detail": {}, "metrics": {}, "p_corr_pass_any": None}

        problems = []
        if not checksum:
            problems.append("no task_checksum; is this a harbor pack?")
        if not evidence.is_dir():
            problems.append(f"evidence folder missing: {evidence}")
        if not rows:
            problems.append("no ledger rows for this pack hash; run the models first")
        if verdicts["standard"] in (None, "none", "待补"):
            problems.append(f"standard verdict is {verdicts['standard']!r}; "
                            "gold/silver/bronze needs the runs to be complete")
        if not (task / "authoring" / "provenance.json").is_file():
            problems.append("authoring/provenance.json missing (rev 28 §1.2)")
        if problems:
            print(f"skip {task.name}: " + "; ".join(problems))
            failures += 1
            continue

        # No review opinion is a block, not the skip above.
        # The task stays out of the delivery and the run ends non-zero with the task named,
        # so a case cannot reach delivery-general/ without its opinion.
        if review_opinion(evidence) is None:
            blocked.append(name)
            print(f"block {task.name}: no review opinion beside the version folders; write "
                  f"{evidence.parent}/评审意见.md with prompts/official-reviewer.md first "
                  "(rev 33: every task needs one)")
            continue

        try:
            done = export_one(task, evidence, rows, verdicts, delivery, root, checksum=checksum)
        except ExportError as exc:
            print(f"skip {task.name}: {exc}")
            failures += 1
            continue
        print(done)

    if blocked:
        failures += len(blocked)
        print(f"blocked: {len(blocked)} task(s) without a review opinion were not exported: "
              + ", ".join(blocked)
              + "; write 评审意见.md beside the version folders first")
    if delivery.is_dir():
        issues = delivery_hygiene.inspect(delivery, links=True)
        if issues:
            print(f"delivery_hygiene --links: {len(issues)} issue(s); first: {issues[:5]}")
            return 1
        print("delivery_hygiene --links: clean")
    if failures:
        print(f"{failures} task(s) not exported; delivery-general holds only judged tasks")
        return 1
    return 0


def case_of(task: Path, root: Path | None = None) -> str | None:
    root = root or Path(__file__).resolve().parents[2]
    for base in pack_paths.shelf_dirs(root, "evidence") + [root / "archive" / "experiments"]:
        if not base.is_dir():
            continue
        for d in base.iterdir():
            m = pass_rate.CASE_START.match(d.name)
            if m and d.is_dir() and d.name[m.end():] == task.name:
                return m.group(1)
    m = pass_rate.CASE_START.match(task.name)
    return m.group(1) if m else None


def cfg_path(task: Path) -> Path:
    """<domain>/<field>/<slug>, as taken from the shelf path."""
    hit = pack_paths.shelf_of(task)
    if hit is not None and hit[1] == "tasks":
        return Path(*task.parts[len(hit[0].parts) + 1:])
    cfg = task_toml(task).get("metadata", {})
    return Path(cfg.get("domain") or "unknown", cfg.get("field") or "unknown", task.name)


def harbor_checksum(task: Path) -> str | None:
    import os  # noqa: PLC0415
    candidates = [os.environ.get("HARBOR_PYTHON"), sys.executable]
    for python in (Path(c) for c in candidates if c):
        if not python.is_file():
            continue
        out = subprocess.run(
            [str(python), "-I", "-c",
             "import sys,warnings;warnings.simplefilter('ignore');"
             "from harbor.models.task.task import Task;print(Task(sys.argv[1]).checksum)", str(task)],
            capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return None


if __name__ == "__main__":
    raise SystemExit(main())
