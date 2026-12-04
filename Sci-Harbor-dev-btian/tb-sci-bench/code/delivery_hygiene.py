#!/usr/bin/env python3
"""Read-only release checks. Diagnostics never include matched sensitive values."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

# A Windows UNC share needs both the server and the share segment. One backslash-led word
# is not enough: agent code such as print("\ncentre", c) renders as "\\ncentre" in a JSON
# trajectory, which the old single-segment branch flagged (D-539).
HOST_PATH = re.compile(r"/(?:Users|home|root|mnt|scratch|srv|private/(?:tmp|var))/|/tmp/sci[-/]|"
                       r"[A-Za-z]:[\\/](?:Users|home)[\\/]|"
                       r"(?:\\){4}[A-Za-z0-9_.$-]{2,}(?:\\){2}[A-Za-z0-9_.$-]+|"
                       r"(?<![\\\w.$-])\\\\[A-Za-z0-9_.$-]{2,}\\[A-Za-z0-9_.$-]{2,}")
SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|(?:Bearer\s+)[A-Za-z0-9_.-]{16,}|"
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    r"https?://[^\s/:@]+:[^\s/@]+@|"
    r'''(?i:["']?(?:api[_-]?key|access[_-]?token|password|client[_-]?secret)["']?\s*[:=]\s*["'][A-Za-z0-9_+/=.-]{16,}["'])'''
)
HISTORY = re.compile(
    r"补件|修订记录|迭代(?:记录|过程)|修复[前后]|上一版|历史评审|与历史(?:结果|记录)?一致|(?:之前|上一轮|上轮|多次)评审|"
    r"(?i:revision history|changelog|previous review|earlier review|supplement request)|"
    # Reviews and versions named by number or status (D-402: "the 0.1.1 review", "withdrawn version").
    r"撤回(?:的)?版本?|(?:旧|前一|上一)版评审|v?\d+\.\d+\.\d+\s*(?:版)?评审|"
    r"(?i:\b(?:withdrawn|retracted|superseded|rejected)\s+(?:version|pack|release|draft)\b|"
    r"\bv?\d+\.\d+\.\d+\s+(?:review|reviewer|re-?review)\b|\breview\s+of\s+v?\d+\.\d+\.\d+\b)"
)
TASK_VERSION = re.compile(
    # A version number carries a dot or a `v`; a bare digit after 「任务」 is a count
    # ("任务 3 次"), and a line break is never a version separator — a solver's own
    # notes ("task 19:25", "task\n0 …") read otherwise as a version mention.
    r"(?:题包|任务|交付|生成器|框架)[ \t]*(?:版本[ \t]*)?`?(?:[vV]\d+(?:\.\d+)*|\d+(?:\.\d+)+)`?(?!\d)|"
    # D-579: a bare integer after "pack"/"task" is ordinary English ("pack 3 polarization maps");
    # only a dotted version is version prose.
    r"(?i:\b(?:pack|task|generator|framework)\s+(?:version\s+)?v?\d+(?:\.\d+){1,3}\b)|"
    r"(?im:^#{1,6}\s+.*\bv?\d+\.\d+\.\d+\b)"
)
DOC_SUFFIXES = {'.md', '.rst', '.txt'}
LINK = re.compile(r'\]\(([^\s)]+)(?:\s+"[^"\n]*")?\)')



def decoded_strings(value):
    """Inspect JSON string values and keys without treating escape syntax as paths."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from decoded_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from decoded_strings(item)


def text_records(text):
    try:
        value = json.loads(text)
    except ValueError:
        for number, line in enumerate(text.splitlines(), 1):
            try:
                value = json.loads(line)
            except ValueError:
                yield str(number), line
            else:
                for index, item in enumerate(decoded_strings(value), 1):
                    yield f'{number} JSON string {index}', item
    else:
        for index, item in enumerate(decoded_strings(value), 1):
            yield f'JSON string {index}', item


def exempt(task: Path) -> bool:
    """True for packs listed in experiments/tools/hygiene_exempt.txt (finalised before
    the delivery-hygiene rule; user decision 2026-11-15). Matches the last path part.
    check_task.py and review_ready.py both use this, so the list means the same in both."""
    for root in [task.resolve(), *task.resolve().parents]:
        listing = root / "experiments" / "tools" / "hygiene_exempt.txt"
        if listing.is_file():
            names = {line.split()[0] for line in listing.read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.startswith("#")}
            return task.resolve().name in names
    return False


def inspect(root: Path, *, links: bool = False) -> list[str]:
    """Scan UTF-8 text throughout a tree; binary contents need a separate review.

    Machine-readable versions and raw trial IDs are preserved. Only prose gets
    the editorial checks. Container paths such as /workspace and /logs are valid.
    `reviews/` holds one flat `<task_id>.md` per task (user 2026-11-23); a review
    opinion has to name the pack version it covers, so that one file keeps the
    version words and skips only the "task version in prose" check there.
    """
    root = root.resolve()
    issues = []
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        name = relative.as_posix()
        in_reviews = len(relative.parts) > 1 and relative.parts[0] == 'reviews'
        if path.is_symlink():
            issues.append(f'{name}: symlinks are not allowed in delivery')
            continue
        if in_reviews and path.is_dir():
            issues.append(f'{name}: reviews holds flat <task_id>.md files, not subfolders')
            continue
        # User 2026-11-25: an invalid run never ships. Those folders hold runs that
        # failed before the agent started or ran on bytes the pack no longer has, so
        # their checksum disagrees with the delivered pack and acceptance fails for a
        # reason unrelated to the task. The exclusion stays in metadata.invalid_runs;
        # the raw run stays in the project's evidence archive.
        if (len(relative.parts) >= 3 and relative.parts[0] == 'rollouts'
                and relative.parts[2] == 'invalid'):
            issues.append(f'{name}: invalid runs stay out of delivery (metadata.invalid_runs records them)')
            continue
        if not path.is_file():
            continue
        if path.name == '.env' or path.name.startswith('.env.') or path.name in {'id_rsa', 'id_ed25519'}:
            issues.append(f'{name}: credential file is not allowed')
        if any(re.search(r'(?i)^(?:changelog(?:\..*)?|incoming-original)$|补件.*清单', part)
               for part in relative.parts):
            issues.append(f'{name}: working history must stay outside delivery')
        try:
            text = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        prose = path.suffix.lower() in DOC_SUFFIXES
        if prose and re.search(r"(?i)(?:^|[-_.])v\d+(?:[._]\d+)*|\d+\.\d+\.\d+", path.stem):
            issues.append(f'{name}: versioned document filename')
        for number, line in text_records(text):
            checks = [('host path', HOST_PATH), ('credential value', SECRET)]
            if prose:
                checks += [('iteration narrative', HISTORY)]
                if not in_reviews:
                    checks += [('task version in prose', TASK_VERSION)]
            for label, pattern in checks:
                checked = line.replace("`/root/`", "") if label == "host path" else line
                if pattern.search(checked):
                    issues.append(f'{name}:{number}: {label}')
        if links and path.suffix.lower() == '.md':
            for match in LINK.finditer(text):
                target = urlsplit(match[1].strip('<>'))
                if target.scheme or target.netloc or not target.path:
                    continue
                resolved = (path.parent / unquote(target.path)).resolve()
                if not resolved.is_relative_to(root) or not resolved.exists():
                    # Do not echo the link; it may contain a sensitive path.
                    number = text[:match.start()].count('\n') + 1
                    issues.append(f'{name}:{number}: local link is missing or outside delivery')
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--links', action='store_true', help='Check links in a complete delivery tree')
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error('directory must exist')
    issues = inspect(args.directory, links=args.links)
    for issue in issues:
        print(issue)
    if not issues:
        print('Delivery hygiene verified')
    return bool(issues)


if __name__ == '__main__':
    raise SystemExit(main())
