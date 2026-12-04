#!/usr/bin/env python3
"""List agents whose hand-back reached the main session although the main
session did not spawn them (dispatcher.md §4.5, D-318).

A role is spawned by its coordinator, so its report belongs to the
coordinator. When it shows up in the main session, the coordinator handed
back early and the report bypassed its verification.

usage: handback_scan.py <session.jsonl> [--json]
exit 1 when any stray hand-back is found.
"""
from __future__ import annotations

import json
import re
import sys

SPAWN = re.compile(r'agentId: ([a-f0-9]{12,})')
HANDBACK = re.compile(r'agent-message from=\\*"([a-f0-9]{12,})')


def scan(path: str) -> dict:
    spawned, seen = set(), {}
    with open(path, encoding='utf-8', errors='replace') as fh:
        for n, line in enumerate(fh, 1):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            msg = rec.get('message') or {}
            content = msg.get('content')
            if isinstance(content, list):
                for part in content:
                    if part.get('type') == 'tool_result':
                        spawned.update(SPAWN.findall(json.dumps(part.get('content'))))
            # Hand-backs arrive as user-side records (plain messages or
            # queued attachments); assistant text may quote IDs, so skip it.
            if msg.get('role') != 'assistant' and rec.get('type') != 'assistant':
                for agent in HANDBACK.findall(json.dumps(rec)):
                    seen.setdefault(agent, n)
    stray = {a: line for a, line in seen.items() if a not in spawned}
    return {'spawned_by_main': len(spawned), 'handbacks': len(seen), 'stray': stray}


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith('-'):
        print(__doc__)
        return 2
    out = scan(argv[0])
    if '--json' in argv:
        print(json.dumps(out, indent=2))
    else:
        print(f"spawned by main: {out['spawned_by_main']}, hand-backs: {out['handbacks']}")
        for agent, line in sorted(out['stray'].items(), key=lambda kv: kv[1]):
            print(f"  stray hand-back from {agent} (first at line {line})")
    return 1 if out['stray'] else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
