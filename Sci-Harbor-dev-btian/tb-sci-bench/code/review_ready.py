#!/usr/bin/env python3
"""Freeze a task before model trials and verify its separate review materials.

`check` on a git clone, where the git-ignored private parts (generator/, fixtures/,
members/, authoring/hint.md) are absent, verifies what can be verified against
freeze.json instead (task checksum, pack files, present review files, SHA256SUMS, and
that every absent file is a private part the receipt lists) and prints
REVIEW_GATE=frozen-hash-verified; with the parts present it runs the full gate."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delivery_hygiene
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pack_paths  # noqa: E402
from delivery import review_acceptance

EXTERNAL_REVIEW = "official-review.json"  # Historical, unstructured archive.
PRE_MODEL_REVIEW = "pre-model-review.md"
OFFICIAL_RUBRIC = (Path(__file__).resolve().parents[1] /
                   "vendor/terminal-bench-science/rubrics/task-implementation.toml")
INDEX = "authoring/evidence-index.json"
RESERVED_LOG = {
    "source": "/logs/artifacts",
    "destination": "artifacts/logs/artifacts",
    "status": "ok",
    "type": "directory",
}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def files(root: Path, *, exclude: tuple[str, ...] = ()) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if relative in exclude:
            continue
        if path.is_symlink():
            raise ValueError(f"symlink in review material: {relative}")
        if path.is_file():
            result[relative] = digest(path)
    return result


def evidence_paths(pack: Path) -> set[str]:
    """Pack-relative names of authoring/evidence and authoring/provenance files, read from
    the pack and, since revision 28, from the evidence directory's authoring/ copy."""
    bases = [pack]
    outside = pack_paths.internal_dir(pack)
    if outside is not None:
        bases.append(outside)
    return {
        p.relative_to(base).as_posix()
        for base in bases
        for prefix in ("evidence", "provenance")
        for p in (base / "authoring" / prefix).rglob("*")
        if p.is_file()
    }


def inspect(pack: Path, material: Path) -> list[str]:
    # Packs on the exemption list were finalised before the hygiene rule (user 2026-11-15:
    # old packs exempt); the same list check_task.py reads (D-379).
    problems = [] if delivery_hygiene.exempt(pack) else (
        delivery_hygiene.inspect(pack) + delivery_hygiene.inspect(material))
    if material.is_relative_to(pack):
        return ["review materials must be outside the task directory"]
    unwanted = {".DS_Store", ".idea", "__pycache__", ".git", ".pytest_cache"}
    for path in sorted(pack.rglob("*")):
        if path.name in unwanted or path.name.endswith((".bak", ".swp", ".pyc", "~")):
            problems.append(f"remove scratch file or directory: {path.relative_to(pack)}")
    if (pack / "authoring/hint.md").exists():
        problems.append("keep authoring/hint.md in the separate review materials")
    try:
        entries = read_json(pack_paths.authoring_file(pack, INDEX))["entries"]
        indexed = {}
        for item in entries:
            name = item["path"]
            if name in indexed or item["status"] not in ("current", "historical") or not item["purpose"].strip():
                raise ValueError(f"invalid or duplicate evidence entry: {name}")
            indexed[name] = item
        for name in sorted(evidence_paths(pack) ^ set(indexed)):
            problems.append(f"evidence index disagrees with task files: {name}")
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
        problems.append(f"{INDEX}: {exc}")

    # `authoring/hint.md` is optional (user 2026-11-24). acceptance §1.2 promises
    # that a pack without a hint passes, because the official rubric records
    # hint_discoverability = not_applicable when there is no hint file; requiring
    # the file here would contradict that and block such a pack from ever being
    # reviewed. A hint that does exist still has to live outside the pack — the
    # check above rejects one inside it.
    for name in ("README.md", "fixtures/manifest.json",
                 "defensive-checks.json"):
        path = material / name
        if not path.is_file() or not path.stat().st_size:
            problems.append(f"missing review material: {name}")
    generator = material / "generator"
    if not (generator / "README.md").is_file():
        problems.append("generator/README.md must provide the rebuild command or explain why generation is inapplicable")
    try:
        config = tomllib.loads((pack / "task.toml").read_text())
        provenance = pack_paths.authoring_file(pack, "authoring/provenance/data_rights.json")
        description = read_json(provenance).get("data_nature", "") if provenance.exists() else ""
        text = f"{config['task'].get('description', '')} {description}".lower()
        if any(word in text for word in ("synthetic", "simulated", "inject")):
            if not generator.is_dir() or not any(p.is_file() for p in generator.rglob("*") if p.name != "README.md"):
                problems.append("generated or injected task needs generator files in generator/")
        manifest = material / "fixtures/manifest.json"
        if manifest.is_file():
            cases = read_json(manifest).get("cases", [])
            verification = pack_paths.verification_path(pack)
            actual = [c["id"] for c in cases]
            if verification is not None:
                declared = [c["id"] for c in read_json(verification)["cases"]]
            elif pack_paths.has_grading_contract(pack):
                rubric = read_json(pack_paths.rubric_path(pack))
                declared = [c["id"] for c in rubric["negative_matrix"]["cases"]]
            else:
                declared = actual
            if not declared or len(actual) != len(set(actual)) or set(actual) != set(declared):
                problems.append("fixture manifest must cover the entire declared negative matrix")
            for case in cases:
                submission = case.get("submission")
                if submission is not None:
                    fixture = (manifest.parent / submission).resolve()
                    if not fixture.is_relative_to(manifest.parent.resolve()) or not fixture.is_dir():
                        problems.append(f"fixture outside fixtures/ or missing: {case.get('id')}")
                    elif not any(q.is_file() for q in fixture.rglob("*")):
                        problems.append(f"fixture submission has no files (keep the original outputs): {case.get('id')}")
        # Programs, parameters and raw outputs of the correct-group members and
        # baselines are review material too (acceptance §1.2, user 2026-11-15):
        # a method panel without them sends reviewers back to the scratch tree.
        if pack_paths.authoring_file(pack, "authoring/evidence/performance_panel.json").is_file():
            members = material / "members"
            if not members.is_dir() or not any(q.is_file() for q in members.rglob("*")):
                problems.append("members/ must hold the panel members' programs, parameters and raw outputs")
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
        problems.append(f"task or fixture metadata: {exc}")
    return problems


def defensive_checks(material: Path, checksum: str) -> list[str]:
    try:
        report = read_json(material / "defensive-checks.json")
        checks = report["checks"]
        required = {"source", "scoring", "isolation", "constraints"}
        if report.get("task_checksum") == checksum and set(checks) == required and all(
            item.get("outcome") == "pass" and item.get("evidence")
            or key == "constraints" and item.get("outcome") == "not_applicable" and item.get("evidence")
            for key, item in checks.items()
        ):
            return []
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        return [f"defensive-checks.json: {exc}"]
    return ["defensive-checks.json must document source, scoring, isolation and constraints on the frozen checksum"]


def pre_model_checks(material: Path, current: dict) -> list[str]:
    from export_general import ExportError, reference_archives

    checksum = current["task_checksum"]
    slug = current["task"].rsplit("/", 1)[-1]
    problems = defensive_checks(material, checksum)
    try:
        opinion = (material / PRE_MODEL_REVIEW).read_text(encoding="utf-8")
        problems.extend(review_acceptance.review_issues(opinion, checksum, pre_model=True))
    except OSError:
        problems.append(f"missing {PRE_MODEL_REVIEW}: complete the three review chapters before model runs")
    problems.extend(review_acceptance.implementation_issues(
        material / review_acceptance.IMPLEMENTATION_DIR, checksum, official_rubric=OFFICIAL_RUBRIC, slug=slug))
    try:
        reference_archives(material.parent, checksum)
    except ExportError as exc:
        problems.append(str(exc))
    return problems


# Review parts that .gitignore keeps out of git (generator/, fixtures/, members/,
# authoring/hint.md). A git clone of the repository never has them.
PRIVATE_PARTS = ("generator/", "fixtures/", "members/")
PRIVATE_FILES = ("authoring/hint.md",)
GATE_FULL = "full"
GATE_FROZEN = "frozen-hash-verified"


def is_private(relative: str) -> bool:
    return relative.startswith(PRIVATE_PARTS) or relative in PRIVATE_FILES


def private_absent(material: Path) -> list[str]:
    """Private review files the freeze receipt lists that are not on this disk."""
    frozen = material / "freeze.json"
    if not frozen.is_file():
        return []
    try:
        listed = read_json(frozen).get("review_files", {})
    except (OSError, ValueError, AttributeError):
        return []
    return sorted(name for name in listed if is_private(name) and not (material / name).is_file())


def sha256sums(material: Path) -> dict[str, str]:
    """`SHA256SUMS` in the review folder as {relative path: digest}; empty when absent."""
    path = material / "SHA256SUMS"
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            out[parts[1].lstrip("*").removeprefix("./")] = parts[0]
    return out


def frozen_check(pack: Path, material: Path, current: dict) -> list[str]:
    """Verify a frozen review whose private parts are absent (a git clone), as far as it can be.

    The freeze receipt still binds everything: the task checksum and every pack file must
    equal what was frozen; every review file present must match its frozen digest and
    SHA256SUMS; every absent file must be a private part (ignored by git) that the receipt
    lists, so its absence is declared rather than silent; nothing may be added after the
    freeze. The full gate (inspect + exact receipt) still runs whenever the private parts
    are present on this disk."""
    problems: list[str] = []
    try:
        previous = read_json(material / "freeze.json")
    except (OSError, ValueError) as exc:
        return [f"freeze.json: {exc}"]
    for key in ("task", "version", "task_checksum"):
        if previous.get(key) != current.get(key):
            problems.append(f"freeze.json {key} {previous.get(key)!r} differs from the current pack ({current.get(key)!r})")
    if previous.get("pack_files") != current.get("pack_files"):
        problems.append("task files changed after freeze")
    frozen_files = dict(previous.get("review_files", {}))
    frozen_files.pop(EXTERNAL_REVIEW, None)
    present = current["review_files"]
    for name, value in present.items():
        if frozen_files.get(name) != value:
            problems.append(f"review file changed or added after freeze: {name}")
    absent = sorted(set(frozen_files) - set(present))
    public_absent = [name for name in absent if not is_private(name)]
    if public_absent:
        problems.append(f"review files missing that git carries: {public_absent[:5]}")
    sums = sha256sums(material)
    if not sums:
        problems.append("SHA256SUMS missing from the review folder")
    for name, value in sums.items():
        path = material / name
        if path.is_file():
            if digest(path) != value:
                problems.append(f"SHA256SUMS disagrees with {name}")
        elif not (is_private(name) and name in frozen_files):
            problems.append(f"SHA256SUMS lists {name}, which is absent and not a private part declared in freeze.json")
    if not any(is_private(name) for name in absent):
        problems.append("no private review part is absent; use the full gate")
    return problems


def receipt(pack: Path, material: Path) -> dict:
    from harbor.models.task.task import Task

    config = tomllib.loads((pack / "task.toml").read_text())
    return {
        "task": config["task"]["name"],
        "version": config["task"]["version"],
        "task_checksum": Task(pack).checksum,
        "pack_files": files(pack),
        "review_files": files(material, exclude=("freeze.json", EXTERNAL_REVIEW)),
    }


def restore_log_dirs(archive: Path) -> int:
    """Recreate only Harbor's known empty log placeholder, never a task artifact."""
    count = 0
    for path in archive.rglob("artifacts/manifest.json"):
        entries = read_json(path)
        if not isinstance(entries, list) or not any(
            isinstance(entry, dict) and all(entry.get(k) == v for k, v in RESERVED_LOG.items())
            for entry in entries
        ):
            continue
        parent = path.parent / "logs"
        target = parent / "artifacts"
        if path.parent.is_symlink() or parent.is_symlink() or target.is_symlink():
            raise ValueError(f"unsafe artifact directory: {target}")
        if target.is_dir():
            continue
        target.mkdir(parents=True)
        count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "freeze", "check", "restore-log-dirs"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--materials", type=Path)
    args = parser.parse_args()
    try:
        pack = args.path.resolve()
        if args.action == "restore-log-dirs":
            print(f"Restored {restore_log_dirs(pack)} Harbor log placeholders")
            return 0
        if args.materials is None:
            parser.error("--materials is required")
        material = args.materials.resolve()
        absent = private_absent(material) if args.action == "check" else []
        if absent:
            # A clone without the git-ignored private parts: verify the frozen receipt
            # instead of the parts themselves (no switch turns the review gate off).
            problems = [] if delivery_hygiene.exempt(pack) else delivery_hygiene.inspect(pack)
            if material.is_relative_to(pack):
                problems.append("review materials must be outside the task directory")
            if not problems:
                current = receipt(pack, material)
                problems = frozen_check(pack, material, current) + pre_model_checks(material, current)
            if problems:
                for problem in problems:
                    print(f"REVIEW_NOT_READY: {problem}", file=sys.stderr)
                return 1
            print(f"Review materials verified against freeze.json ({len(absent)} private file(s) "
                  "absent on this disk, all listed in the frozen receipt)")
            print(f"REVIEW_GATE={GATE_FROZEN}")
            return 0
        problems = inspect(pack, material)
        if not problems:
            current = receipt(pack, material)
            problems = pre_model_checks(material, current)
            frozen = material / "freeze.json"
            if not problems and args.action != "inspect":
                if args.action == "freeze":
                    sys.path.insert(0, str(Path(__file__).resolve().parent))
                    import official_checks

                    rows, _, _ = official_checks.run(pack, keep=False)
                    failed = [r["check"] for r in rows if r["status"] != "PASS"]
                    if failed:
                        raise ValueError("official static checks failed: " + ", ".join(failed))
                    frozen.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n")
                else:
                    previous = read_json(frozen)
                    # Existing receipts may still include the optional external report.
                    previous.get("review_files", {}).pop(EXTERNAL_REVIEW, None)
                    if previous != current:
                        problems.append("task or review materials changed after freeze")
        if problems:
            for problem in problems:
                print(f"REVIEW_NOT_READY: {problem}", file=sys.stderr)
            return 1
        print("Review materials verified")
        if args.action == "check":
            print(f"REVIEW_GATE={GATE_FULL}")
        return 0
    except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        print(f"REVIEW_NOT_READY: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
