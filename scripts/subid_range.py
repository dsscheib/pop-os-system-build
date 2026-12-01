#!/usr/bin/env python3
"""Check a user's subordinate ID ranges for rootless Podman, and suggest a free range.

  subid_range.py USER [SUBUID_FILE SUBGID_FILE]

Prints JSON: {"ok": bool, "problems": [...], "command": "sudo usermod ..."}.
A range is fine when the user has at least 65536 IDs in each file and none of
them overlap another user's range (overlapping ranges let one user's containers
reach the other's files). The suggested range starts after every range already
assigned in either file, so it is free on this machine.
"""
import json
import sys

NEEDED = 65536
FIRST = 100000


def read_ranges(path):
    ranges = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                parts = line.strip().split(':')
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    ranges.append((parts[0], int(parts[1]), int(parts[2])))
    except FileNotFoundError:
        pass
    return ranges


def check(user, files):
    problems = []
    highest = FIRST
    for path in files:
        ranges = read_ranges(path)
        highest = max([highest] + [start + count for _, start, count in ranges])
        mine = [(start, count) for owner, start, count in ranges if owner == user]
        if not mine:
            problems.append(f'{user} has no range in {path}')
            continue
        if sum(count for _, count in mine) < NEEDED:
            problems.append(f'{user} has fewer than {NEEDED} IDs in {path}')
        for start, count in mine:
            for owner, other_start, other_count in ranges:
                if owner != user and start < other_start + other_count and other_start < start + count:
                    problems.append(f'{user}\'s range {start}-{start + count - 1} in {path} overlaps {owner}\'s')
    first = highest
    last = first + NEEDED - 1
    command = f'sudo usermod --add-subuids {first}-{last} --add-subgids {first}-{last} {user}'
    return {'ok': not problems, 'problems': problems, 'command': command}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (1, 3):
        raise SystemExit(__doc__.splitlines()[2].strip())
    files = args[1:] if len(args) == 3 else ['/etc/subuid', '/etc/subgid']
    print(json.dumps(check(args[0], files)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
