"""Where author-side records live inside a task pack.

The official review rubric (`task_authoring_dir`) asks that anything which never
runs during a trial sit under `authoring/`: the scoring rubric's diagnosis file
and the instruction copy are read by authors and reviewers, not by the verifier
image. `tests/` is built into the verifier container, so a rubric there is
either shipped to the grader for nothing or, worse, invites the verifier to
depend on author text.

Packs written before 2026-11-13 kept both files in `tests/`. The readers here
accept either location and prefer `authoring/`, so a pack can be migrated one
file at a time; `check_task.py` flags the old placement on delivered packs.

Review records (contract.md, blind.md, grading_review.json) are not part of the
pack at all since revision 18 supplement 2: official no_extraneous_files fails
review transcripts, and outside the pack they no longer change its hash. They
live in the current task's evidence/review directory. The historical archive
and delivery paths remain readable.

Revision 28 (user 2026-11-19): the delivered pack keeps only the files the data
requirement lists — `authoring/provenance.json`, the paired `human_*.md`, and
`authoring_note.md`. Everything else this project writes for itself (rubric,
grading contract, calibration evidence, provenance scripts, evidence index) moves
to the case's evidence directory: `<evidence>/authoring/<same relative path>`.
`authoring_file()` reads the pack first, then that outside copy, so a pack is
migrated one file at a time and every reader keeps working through both.

Revision 29 (user 2026-11-20): the shelf — `tasks/`, `tasks-internal/` and
`evidence/` — moves under `before-delivery/`. `shelf_roots()` is the one place
that knows both layouts: it lists `before-delivery/` first and the repository
root second, and every reader looks through both while runs started before the
move, and branches merged from the old layout, still write to the root.
`shelf_root()` names where new shelf writes go.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

RUBRIC_NAMES = ("authoring/rubric.json", "tests/rubric.json")
# Files the data requirement allows inside the pack's authoring/ (§1.2).
DELIVERED_AUTHORING = ("provenance.json", "human_authoring.md", "human_gt.md",
                       "human_review.md", "authoring_note.md")
COPY_NAMES = ("authoring/instruction_copy.md", "tests/instruction_copy.md")
REVIEW_NAMES = ("authoring/review/grading_review.json", "review/grading_review.json")

# Case numbers are the source library's four digits. Libraries outside life
# science number from 0001 again, so their cases carry the library prefix
# (earth-0057, physical-0097, engineering-0089, math-0058).
CASE_PREFIXES = ("earth", "physical", "engineering", "math")
CASE_RE = r"(?:(?:" + "|".join(CASE_PREFIXES) + r")-)?[0-9]{4}"


# Revision 29: the folder that holds the shelves, and the shelves it holds.
SHELF_HOME = "before-delivery"
SHELF_NAMES = ("tasks", "tasks-internal")
# The published shelf is an export inside the repository, not a repository of its
# own: a pack there is still validated against the repo's evidence and ledger.
EXPORT_SHELF = "delivery-general"


def shelf_roots(repo: Path) -> list[Path]:
    """Folders that hold `tasks/`, `tasks-internal/` and `evidence/`, new layout first.

    `<repo>/before-delivery/` (revision 29) comes before `<repo>/` itself; only
    folders that exist are returned. Readers look through every entry, so a pack
    or a run folder is found whichever layout it was written in."""
    repo = Path(repo)
    return [p for p in (repo / SHELF_HOME, repo) if p.is_dir()]


def shelf_root(repo: Path) -> Path:
    """Where new shelf writes go: `before-delivery/` once it holds a shelf, else the repository root.

    `before-delivery/` alone is not enough: its README.md / CLAUDE.md / AGENTS.md were
    written before the move, while runs still wrote to the root shelf. The new layout
    counts once `before-delivery/tasks/` or `before-delivery/evidence/` exists. A pack's
    own evidence always follows the shelf the pack sits on (evidence_dir)."""
    repo = Path(repo)
    home = repo / SHELF_HOME
    return home if any((home / name).is_dir() for name in (*SHELF_NAMES, "evidence")) else repo


def shelf_dirs(repo: Path, name: str) -> list[Path]:
    """Existing `<shelf root>/<name>` folders (`tasks`, `tasks-internal`, `evidence`), new layout first."""
    return [base / name for base in shelf_roots(repo) if (base / name).is_dir()]


def shelf_of(task: Path) -> tuple[Path, str] | None:
    """`(base, shelf)` for a pack under `tasks/` or `tasks-internal/`, else None.

    `base` is the folder that holds the shelf: the repository root in the old
    layout, `<repo>/before-delivery` in the new one, or a standalone export. The
    innermost shelf segment counts, so a checkout whose own path happens to
    contain a `tasks` folder is not mistaken for the shelf."""
    parts = Path(task).parts
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] in SHELF_NAMES:
            return (Path(*parts[:i]) if i else Path(".")), parts[i]
    return None


def shelf_repo(base: Path) -> Path:
    """The repository a shelf base belongs to.

    `before-delivery/` and the export shelf `delivery-general/` both live inside
    the repository, so their parent is the repository root; a pack sitting at the
    repository root (the pre-revision-29 layout) is its own base."""
    base = Path(base)
    return base.parent if base.name in (SHELF_HOME, EXPORT_SHELF) else base


def find_evidence(repo: Path, name: str, version: str | None = None) -> Path | None:
    """The existing `<shelf root>/evidence/<name>[/<version>]` folder, new layout first."""
    for base in shelf_dirs(repo, "evidence"):
        path = base / name / version if version else base / name
        if path.is_dir():
            return path
    return None


def case_globs(slug: str) -> list[str]:
    """Glob patterns for `<case>-<slug>` folder names, one per case form."""
    digits = "[0-9][0-9][0-9][0-9]"
    return [f"{digits}-{slug}"] + [f"{p}-{digits}-{slug}" for p in CASE_PREFIXES]


def _first(task: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        candidate = task / name
        if candidate.is_file():
            return candidate
    return task / names[0]


def internal_dir(task: Path) -> Path | None:
    """The evidence directory that holds this version's author-side records.

    Revision 28 keeps rubric, contract and calibration records outside the pack.
    They live under `<evidence>/authoring/`; a draft whose evidence folder does
    not exist yet returns None and callers fall back to the in-pack path.
    """
    root = repo_root(task)
    if root is None:
        return None
    try:
        path = evidence_dir(task, root)
    except ValueError:
        return None
    return path if path.is_dir() else None


def authoring_file(task: Path, rel: str) -> Path:
    """Resolve an author-side record: inside the pack first, then `<evidence>/authoring/`.

    `rel` is pack-relative (`authoring/rubric.json`). Returns the path that should
    be read; the returned path may not exist, and callers report that.
    """
    inside = task / rel
    if inside.is_file():
        return inside
    if rel.startswith("authoring/"):
        base = internal_dir(task)
        if base is not None:
            outside = base / rel
            if outside.is_file():
                return outside
    return inside


def rubric_path(task: Path) -> Path:
    """`authoring/rubric.json` (pack or evidence copy), else the legacy `tests/rubric.json`."""
    return _first_any(task, RUBRIC_NAMES)


def _first_any(task: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        candidate = authoring_file(task, name)
        if candidate.is_file():
            return candidate
    return task / names[0]


def input_dir(task: Path) -> Path:
    """Agent input tree: `environment/data/` (revision 28) or the older `environment/input/`."""
    new = task / "environment" / "data"
    return new if new.is_dir() or not (task / "environment" / "input").is_dir() else task / "environment" / "input"


def scorer_path(task: Path) -> Path:
    """Verifier body: `tests/test_outputs.py` (revision 28) or the older `tests/checks.py`."""
    new = task / "tests" / "test_outputs.py"
    return new if new.is_file() or not (task / "tests" / "checks.py").is_file() else task / "tests" / "checks.py"


def repo_root(task: Path) -> Path | None:
    """The directory holding archive/ and experiments/, if the task sits under it."""
    for parent in (task, *task.parents):
        if (parent / "archive").is_dir() and (parent / "experiments").is_dir():
            return parent
    return None


def task_version(task: Path) -> str | None:
    """`[task].version` from task.toml, read without a TOML dependency."""
    toml = task / "task.toml"
    if not toml.is_file():
        return None
    section = None
    for line in toml.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.strip("[]").strip()
            continue
        m = re.match(r'version\s*=\s*"([^"]+)"', stripped)
        if m and section == "task":
            return m.group(1)
    return None


def evidence_dir(task: Path, root: Path, case: str | None = None) -> Path:
    """Resolve the workspace evidence directory or its standalone export."""
    task, root = task.resolve(), root.resolve()
    hit = shelf_of(task)
    if hit is not None:
        export = hit[0]
        if any((export / "evidence" / part).is_dir() for part in ("review", "checks", "runs")):
            return export / "evidence"
    version = task_version(task)
    if not version or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", version):
        raise ValueError(f"task.toml needs a valid task.version: {task}")
    slug = re.sub(rf"^{CASE_RE}-", "", task.name)
    if case:
        if not re.fullmatch(CASE_RE, case):
            raise ValueError("case must be four digits, optionally with a library prefix (earth-0057)")
        name = f"{case}-{slug}"
    elif slug != task.name:
        name = task.name
    else:
        bases = shelf_dirs(root, "evidence") + [root / "delivery", root / "archive" / "experiments"]
        matches = {
            p.name for base in bases
            for pat in case_globs(slug) for p in base.glob(pat) if p.is_dir()
        }
        if len(matches) > 1:
            raise ValueError(f"ambiguous case for {slug}; supply a case number")
        name = next(iter(matches), slug)
    # Revision 24 (user 2026-11-17): evidence/ mirrors the delivery shelves. A draft that has not
    # been promoted (no evidence/<name>/<version>/ yet) keeps its evidence locally under
    # archive/experiments/<name>/evidence/<version>/; promotion moves that folder to evidence/,
    # withdrawal moves it back out together with the pack. Only a pack actually on this
    # workspace's shelf may name evidence/ before that folder exists; a shelf-path copy made
    # elsewhere for the D-361 pre-check falls back to the archive too (D-419).
    # Revision 29: the shelf may sit under before-delivery/ or at the root. An existing folder
    # wins in either layout; a shelved pack without one gets it beside its own shelf.
    existing = find_evidence(root, name, version)
    if hit is not None and hit[0] in (root, root / SHELF_HOME):
        own = hit[0] / "evidence" / name / version
        return own if own.is_dir() or existing is None else existing
    if existing is not None:
        return existing
    return root / "archive" / "experiments" / name / "evidence" / version


def review_dirs(task: Path) -> list[Path]:
    """Where this version's review records may live outside the pack, in order.

    A draft is `testcopies/<case>-<slug>/`, so its archive folder has the same
    name; a promoted pack is `tasks/<domain>/<field>/<slug>/`, so the folder is
    found by the case prefix (four digits, or library-four digits) in archive/ or in its delivery/ copy.
    """
    root, version = repo_root(task), task_version(task)
    if not version:
        return []
    if root is None:
        return [parent.parent / "evidence" / "review" for parent in task.parents
                if parent.name in SHELF_NAMES and (parent.parent / "evidence" / "review").is_dir()]
    out = [evidence_dir(task, root) / "review"]
    for shelf in ("archive/experiments", "delivery"):
        base = root / shelf
        if not base.is_dir():
            continue
        names = [base / task.name] + sorted(n for pat in case_globs(task.name) for n in base.glob(pat))
        out += [n / "review" / version for n in names]
    return out


def verification_path(task: Path, explicit: Path | None = None) -> Path | None:
    """Find the selected executable-verifier evidence outside the task pack."""
    value = explicit or os.environ.get("SCI_VERIFICATION_RECORD")
    if value:
        return Path(value).resolve()
    folders = review_dirs(task)
    hit = shelf_of(task)
    if hit is not None and hit[0].name == EXPORT_SHELF:
        folders.append(hit[0] / "rollouts" / task.name)
    for folder in folders:
        record = folder / "programmatic_verification.json"
        if record.is_file():
            return record.resolve()
    return None


def has_grading_contract(task: Path) -> bool:
    """Keep partial structured reviews on their original validation path."""
    return rubric_path(task).is_file() or authoring_file(task, "authoring/grading_contract.json").is_file()


def review_path(task: Path, review_dir: Path | None = None) -> Path:
    """The grading review record for this pack version.

    An explicit `review_dir` wins. Otherwise the record outside the pack
    is preferred, then historical archives and legacy in-pack records.
    The returned path may not exist; callers report that.
    """
    if review_dir is not None:
        return Path(review_dir) / "grading_review.json"
    for folder in review_dirs(task):
        if (folder / "grading_review.json").is_file():
            return folder / "grading_review.json"
    legacy = _first(task, REVIEW_NAMES)
    if legacy.is_file():
        return legacy
    dirs = review_dirs(task)
    return dirs[0] / "grading_review.json" if dirs else legacy


def copy_path(task: Path) -> Path:
    """`authoring/instruction_copy.md` if it exists, else the legacy tests/ copy."""
    return _first(task, COPY_NAMES)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Locate the current evidence directory, or "
                                     "with --shelf-root the folder new shelf writes go to")
    parser.add_argument("task", type=Path, nargs="?")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--case")
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--shelf-root", action="store_true",
                        help="print <root>/before-delivery if it exists, else <root> (revision 29)")
    args = parser.parse_args()
    if args.shelf_root:
        print(shelf_root(args.root.resolve()))
        raise SystemExit(0)
    if args.task is None:
        parser.error("a task directory is required unless --shelf-root is given")
    try:
        path = evidence_dir(args.task, args.root, args.case)
        if args.init:
            for folder in ("review", "checks", "runs"):
                (path / folder).mkdir(parents=True, exist_ok=True)
        print(path)
    except ValueError as exc:
        parser.error(str(exc))
