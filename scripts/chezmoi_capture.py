#!/usr/bin/env python3
"""Copy files that programs on this machine rewrite back into the Chezmoi dotfiles source.

AI agents rewrite their memory files and `mise upgrade` replaces its per-package
lockfiles, so these targets drift from the dotfiles all the time. For them this
machine wins: files changed or created here are added to the source, and files
deleted here are forgotten. Files changed only in the source (pulled from another
machine) are left alone, so `chezmoi apply` still brings those in.

Only areas the dotfiles already manage are touched: a Claude project's memory
is captured once its memory folder is in the dotfiles, and new projects with
memories are only listed, since most projects are throwaway test runs. Committing
is left to you.
"""
import argparse
import fnmatch
import os
import shlex
from pathlib import Path
import subprocess
import sys

# (managed anchor, captured roots under it), relative to $HOME.
AREAS = (
    ('.claude/projects', '.claude/projects/*/memory'),
    ('.codex/memories', '.codex/memories'),
    ('.codex/memories_v2', '.codex/memories_v2'),
    ('.config/mise/locks', '.config/mise/locks'),
)


def chezmoi(*args, check=True):
    return subprocess.run(('chezmoi', '--no-tty', *args), check=check, text=True, capture_output=True)


def in_root(path, pattern):
    """Whether relative `path` is a root matching `pattern` or lies under one."""
    parts = Path(path).parts
    depth = len(Path(pattern).parts)
    return len(parts) >= depth and fnmatch.fnmatchcase('/'.join(parts[:depth]), pattern)


def outermost(paths):
    """Drop paths that lie under another path in the list."""
    kept = []
    for path in sorted(set(paths), key=lambda p: (len(Path(p).parts), p)):
        if not any(Path(path).is_relative_to(parent) for parent in kept):
            kept.append(path)
    return kept


def has_files(path):
    path = Path(path)
    return path.is_file() or (path.is_dir() and any(p.is_file() for p in path.rglob('*')))


def plan(home):
    """Return (paths to add, paths to forget, untracked roots with files, managed anchors)."""
    home = Path(home)
    add, forget, untracked, anchors = [], [], [], []
    for anchor, pattern in AREAS:
        if chezmoi('source-path', str(home / anchor), check=False).returncode != 0:
            continue  # The dotfiles don't manage this area.
        anchors.append(str(home / anchor))
        status = chezmoi('status', str(home / anchor)).stdout
        for line in status.splitlines():
            if len(line) < 4 or line[2] != ' ' or not in_root(line[3:], pattern):
                continue
            target = home / line[3:]
            # First column: change since Chezmoi last wrote the target.
            if line[0] == 'D' and not target.exists():
                forget.append(str(target))
            elif line[0] == 'M' and target.is_file():
                add.append(str(target))
        managed = set(chezmoi('managed', '--path-style', 'absolute', '--include', 'dirs',
                              str(home / anchor)).stdout.splitlines())
        roots = []
        for path in sorted(home.glob(pattern)):
            if path.is_dir() and str(path) in managed:
                roots.append(str(path))
            elif has_files(path):
                untracked.append(str(path))
        if roots:
            unmanaged = chezmoi('unmanaged', '--path-style', 'absolute', *roots).stdout
            add.extend(line for line in unmanaged.splitlines() if line and has_files(line))
    return outermost(add), outermost(forget), untracked, anchors


def source_areas(home, anchors=None):
    """Captured areas the dotfiles manage, as paths relative to the Chezmoi source."""
    if anchors is None:
        anchors = [str(Path(home) / anchor) for anchor, _ in AREAS
                   if chezmoi('source-path', str(Path(home) / anchor), check=False).returncode == 0]
    if not anchors:
        return []
    root = Path(chezmoi('source-path').stdout.strip())
    return [str(Path(chezmoi('source-path', anchor).stdout.strip()).relative_to(root))
            for anchor in anchors]


def commit_hint_for(areas):
    """A command that commits only these source paths, never stray files elsewhere in the source."""
    paths = ' '.join(shlex.quote(a) for a in areas)
    # `commit -- <paths>` commits only those paths, even if something else is staged.
    return (f"Commit when ready: chezmoi git -- add --all -- {paths} && "
            f"chezmoi git -- commit -m 'Capture agent memories and Mise lockfiles' -- {paths} && "
            "chezmoi git -- push (it sends every unpushed commit; check them with: chezmoi git -- log @{u}..)")


def commit_hint(anchors):
    return commit_hint_for(source_areas(None, anchors))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--dry-run', action='store_true', help='Only list what would be captured')
    parser.add_argument('--no-hint', action='store_true', help="Don't print the commit command")
    args = parser.parse_args(argv)
    home = Path(os.environ['HOME'])
    try:
        add, forget, untracked, anchors = plan(home)
        hint = ''
        if not args.dry_run and (add or forget):
            if add:
                chezmoi('add', *add)
            if forget:
                chezmoi('forget', '--force', *forget)
            if not args.no_hint:
                hint = commit_hint(anchors)
    except subprocess.CalledProcessError as error:
        print(f'chezmoi {" ".join(error.cmd[2:3])} failed: {error.stderr.strip()}', file=sys.stderr)
        return 1
    verb = 'Would capture' if args.dry_run else 'Captured'
    for path in add:
        print(f'{verb}: ~/{Path(path).relative_to(home)}')
    for path in forget:
        print(f'{verb} deletion: ~/{Path(path).relative_to(home)}')
    for path in untracked:
        print(f'Not in your dotfiles, so not synced: ~/{Path(path).relative_to(home)} '
              f'(to sync it: chezmoi add ~/{Path(path).relative_to(home)})')
    if hint:
        print(hint)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
