#!/usr/bin/env python3
"""Print targets that `chezmoi apply` would stop to ask about, read from `chezmoi status` on stdin.

The first status column compares the last state chezmoi wrote with the actual
state; the second compares the actual state with the target. When both are set,
something else changed the target since chezmoi wrote it and chezmoi still wants
to change it, so `chezmoi apply` prompts (and fails with EOF under --no-tty).

Targets built by a modify_ script are the exception: chezmoi reruns the script
on the file as it is now, without asking, so they are left out.
"""
import os
from pathlib import Path
import subprocess
import sys


def conflicts(status_text):
    """Return target paths whose `chezmoi status` line shows a change on both sides."""
    paths = []
    for line in status_text.splitlines():
        if len(line) < 4 or line[2] != ' ':
            continue
        if line[0] != ' ' and line[1] != ' ':
            paths.append(line[3:])
    return paths


def source_name(path):
    """The source file name chezmoi builds ~/`path` from, or '' if it can't tell."""
    result = subprocess.run(['chezmoi', 'source-path', str(Path(os.environ['HOME']) / path)],
                            text=True, capture_output=True, check=False)
    return Path(result.stdout.strip()).name if result.returncode == 0 else ''


def prompting(paths, lookup=None):
    """Drop targets that a modify_ script builds; chezmoi never prompts for those."""
    lookup = lookup or source_name
    return [path for path in paths if not lookup(path).startswith('modify_')]


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args:
        raise SystemExit('Usage: chezmoi status | chezmoi_conflicts.py')
    for path in prompting(conflicts(sys.stdin.read())):
        print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
