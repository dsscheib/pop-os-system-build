#!/usr/bin/env python3
"""Check whether this repo and the dotfiles are in step with GitHub, and say how to fix them.

  sync_status.py repo [--ask]   before `mise run apply`: warn when this repo is behind
                                GitHub, has uncommitted changes, or isn't on its main
                                branch; with --ask (and a terminal), ask whether to go on
  sync_status.py dotfiles-before-capture [--ask]
                                check for newer dotfiles before copying local changes in
  sync_status.py dotfiles-before-bump
                                bring dotfiles up to date before changing Mise pins
  sync_status.py dotfiles [--ask]   after capture: offer to commit and push captured files
"""
import argparse
from dataclasses import dataclass, field
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chezmoi_capture  # noqa: E402
import chezmoi_conflicts  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
FETCH_TIMEOUT = 30
COMMIT_MESSAGE = 'Capture Mise updates'
PULL = ('pull', '--ff-only', '--no-autostash', '--recurse-submodules')
SAFE_PULL = 'chezmoi git -- ' + ' '.join(PULL) + ' && chezmoi apply --error-on-conflict'
PULL_DEFERRED = 4


@dataclass
class GitState:
    path: Path
    branch: str | None
    upstream: str | None
    default_branch: str | None = None
    ahead: int = 0
    behind: int = 0
    changed: list = field(default_factory=list)  # paths with uncommitted changes
    fetch_error: str | None = None
    unmerged: bool = False


@dataclass
class Problem:
    summary: str
    fix: str
    blocking: bool = True  # worth stopping an apply for; a failed fetch isn't


def git(path, *args, timeout=None):
    # Never let git wait for a password: these checks must not hang.
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    return subprocess.run(['git', '-C', str(path), *args], text=True, capture_output=True,
                          env=env, timeout=timeout, check=False)


def changed_paths(path):
    """Paths with uncommitted changes, one per file (untracked folders listed file by file)."""
    return chezmoi_capture.status_paths(git(path, 'status', '--porcelain', '-z', '--untracked-files=all').stdout)


def clean_checkout(path):
    result = git(path, 'status', '--porcelain', '-z', '--untracked-files=all')
    return result.returncode == 0 and not result.stdout


def git_state(path, fetch=True):
    """Return the GitState of the checkout at `path`, or None if it isn't one."""
    try:
        if git(path, 'rev-parse', '--is-inside-work-tree').stdout.strip() != 'true':
            return None
    except FileNotFoundError:  # git isn't installed
        return None
    branch = git(path, 'symbolic-ref', '--quiet', '--short', 'HEAD').stdout.strip() or None
    upstream = git(path, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}')
    state = GitState(Path(path), branch, upstream.stdout.strip() if upstream.returncode == 0 else None)
    default = git(path, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD').stdout.strip()
    state.default_branch = default.removeprefix('origin/') or None
    state.changed = changed_paths(path)
    if state.changed:
        state.unmerged = bool(git(path, 'ls-files', '--unmerged').stdout)
    if state.upstream:
        if fetch:
            try:
                result = git(path, 'fetch', '--quiet', timeout=FETCH_TIMEOUT)
                if result.returncode != 0:
                    lines = result.stderr.strip().splitlines()
                    state.fetch_error = lines[-1] if lines else 'git fetch failed'
            except subprocess.TimeoutExpired:
                state.fetch_error = f'no answer within {FETCH_TIMEOUT} seconds'
        counts = git(path, 'rev-list', '--left-right', '--count', 'HEAD...@{upstream}')
        if counts.returncode == 0:
            state.ahead, state.behind = (int(n) for n in counts.stdout.split())
    return state


def tilde(path):
    home = Path(os.environ.get('HOME', '/'))
    path = Path(path)
    return f'~/{path.relative_to(home)}' if path.is_relative_to(home) else str(path)


def bullets(paths, indent=6, limit=10):
    """File paths one per line, for lists too long to read on one line. limit=None shows all
    of them: use that for anything someone is asked to approve."""
    pad = ' ' * indent
    lines = [f'\n{pad}- {path}' for path in (paths if limit is None else paths[:limit])]
    if limit is not None and len(paths) > limit:
        lines.append(f'\n{pad}  ...and {len(paths) - limit} more')
    return ''.join(lines)


def listing(paths, limit=5):
    shown = ', '.join(paths[:limit])
    return shown + (f' and {len(paths) - limit} more' if len(paths) > limit else '')


def plural(count, word):
    return f'{count} {word}{"" if count == 1 else "s"}'


def repo_problems(state):
    """What's out of step in a checkout of this repo, with the command that fixes each."""
    where = f'git -C {tilde(state.path)}'
    problems = []
    if state.branch is None:
        problems.append(Problem('not on a branch', f'{where} switch {state.default_branch or "main"}'))
    elif state.default_branch and state.branch != state.default_branch:
        problems.append(Problem(f'on branch {state.branch}, not {state.default_branch}',
                                f'{where} switch {state.default_branch} (if you are done testing that branch)'))
    problems.extend(_sync_problems(state, pull=f'{where} pull --rebase --autostash',
                                   push=f'{where} push', status=f'{where} status'))
    return problems


def dotfiles_problems(state):
    """What's out of step in the Chezmoi source, with the command that fixes each."""
    return _sync_problems(state, pull=f'clean up local Git changes first, then run: {SAFE_PULL}',
                          push='chezmoi git -- push',
                          status='chezmoi git -- status',
                          commit_fix='update --only dotfiles offers to commit and push Mise pin and lockfile '
                                     'changes; review anything else with chezmoi git -- status')


def _sync_problems(state, pull, push, status, commit_fix=None):
    problems = []
    if state.fetch_error:
        problems.append(Problem(f"couldn't check GitHub ({state.fetch_error})",
                                'check your network; the counts below use the last copy fetched',
                                blocking=False))
    if state.behind:
        problems.append(Problem(f'{plural(state.behind, "commit")} behind GitHub', pull))
    if state.ahead:
        problems.append(Problem(f'{plural(state.ahead, "commit")} not pushed to GitHub yet', push,
                                blocking=False))
    if state.changed:
        problems.append(Problem(f'{plural(len(state.changed), "uncommitted change")}:{bullets(state.changed)}',
                                commit_fix or f'review with {status}, then commit or discard them'))
    return problems


def print_problems(title, problems, out):
    print(title, file=out)
    for problem in problems:
        print(f'  - {problem.summary}', file=out)
        print(f'    Fix: {problem.fix}', file=out)


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def confirm(question):
    try:
        return input(f'{question} [y/N] ').strip().lower() in ('y', 'yes')
    except EOFError:
        return False


def check_repo(path, ask):
    """Warn before an apply when this repo is out of step; return 1 to stop."""
    state = git_state(path)
    if state is None:
        return 0
    problems = repo_problems(state)
    if not problems:
        return 0
    print_problems(f'[WARN] This repo ({tilde(path)}) is out of step:', problems, sys.stderr)
    if not any(problem.blocking for problem in problems):
        return 0
    print('  Applying now uses the files as they are in this folder.', file=sys.stderr)
    if ask and interactive():
        if confirm('Go on anyway?'):
            return 0
        print('Stopped. Run the fixes above, then run this again.', file=sys.stderr)
        return 1
    return 0


def dotfiles_source(strict=False):
    try:
        result = subprocess.run(['chezmoi', 'source-path'], text=True, capture_output=True, check=strict)
    except FileNotFoundError:
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    source = Path(result.stdout.strip())
    return source if (source / '.git').exists() else None


def report_apply_conflicts():
    """Explain any Chezmoi conflicts to stderr so the user sees what stopped apply."""
    status = subprocess.run(['chezmoi', 'status'], text=True, capture_output=True, check=False)
    if status.returncode != 0 or not status.stdout.strip():
        return
    paths = chezmoi_conflicts.prompting(chezmoi_conflicts.conflicts(status.stdout))
    if paths:
        print(chezmoi_conflicts.explain(paths), file=sys.stderr)


def apply_dotfiles():
    if subprocess.run(['chezmoi', 'apply', '--no-tty', '--error-on-conflict'], check=False).returncode == 0:
        return True
    report_apply_conflicts()
    return False


def run_step(path, *args):
    result = git(path, *args)
    if result.returncode != 0:
        print(f'[ERROR] git {" ".join(args)} failed: {result.stderr.strip()}', file=sys.stderr)
    return result.returncode == 0


def dotfiles_error(message):
    print(f'[ERROR] {message}', file=sys.stderr)
    return 1


def prepare_dotfiles(bump, ask=False):
    """Fast-forward from a clean checkout, then apply, before capturing or bumping."""
    try:
        source = dotfiles_source(strict=True)
    except subprocess.CalledProcessError:
        return dotfiles_error("Couldn't read the Chezmoi source directory. Finish any running Chezmoi command and retry.")
    if source is None:
        return 0
    state = git_state(source)
    if state is None:
        return dotfiles_error("Couldn't inspect your dotfiles checkout.")
    if state.unmerged:
        return dotfiles_error('Your dotfiles have unresolved Git conflicts. Review with: chezmoi git -- status')
    if bump and not state.upstream:
        print('[WARN] Your dotfiles branch has no remote to pull from; bumping without checking for newer dotfiles.')
    if state.fetch_error:
        if bump or state.behind:
            return dotfiles_error(f"Couldn't fetch your dotfiles ({state.fetch_error}). No local files were copied or bumped.")
        # As before, allow a local capture when not known behind, but never offer an offline push.
        print(f"[WARN] Couldn't check GitHub ({state.fetch_error}).")

    # A successful pull and a failed apply are separate events. Remember the latter even
    # across runs, so a retry cannot use old home files to replace newly fetched pins.
    marker_path = git(source, 'rev-parse', '--path-format=absolute', '--git-path',
                      'pop-workstation-dotfiles-apply-pending')
    if marker_path.returncode != 0 or not marker_path.stdout.strip():
        return dotfiles_error("Couldn't locate the dotfiles Git state.")
    pending = Path(marker_path.stdout.strip())
    if not (state.behind or pending.exists()):
        return 0
    if state.behind and state.ahead:
        return dotfiles_error('Your dotfiles have diverged from GitHub. Reconcile the commits before running update again.')
    if state.changed:
        return dotfiles_error('Your dotfiles checkout has local changes. Review with: chezmoi git -- status. '
                              'Commit or set them aside before pulling or retrying the apply.')
    if state.behind:
        print(f'Your dotfiles are {plural(state.behind, "commit")} behind GitHub '
              '(another machine pushed changes).')
        if not bump and not (ask and interactive() and confirm('Fast-forward and apply them before capturing local changes?')):
            print(f'No local files were copied. Bring your dotfiles up to date with: {SAFE_PULL}')
            return PULL_DEFERRED
        # The checkout may have changed while the question was open.
        if not clean_checkout(source):
            return dotfiles_error('Your dotfiles checkout is no longer verifiably clean. Review with: chezmoi git -- status')
        try:
            pending.touch()
        except OSError:
            return dotfiles_error("Couldn't record that the dotfiles need to be applied. Nothing was pulled.")
        if not run_step(source, *PULL):
            return dotfiles_error('The dotfiles pull did not complete. No local files were copied or bumped.')

    if not clean_checkout(source):
        return dotfiles_error('Your dotfiles checkout is no longer verifiably clean. Review with: chezmoi git -- status')
    if not apply_dotfiles():
        return dotfiles_error('The dotfiles apply did not complete. Resolve the reported changes and retry. '
                              'No local files were copied or bumped.')
    pending.unlink(missing_ok=True)
    return 0


def sync_dotfiles(ask):
    """After a capture: offer to commit and push, never pull into these edits."""
    source = dotfiles_source()
    if source is None:
        return 0
    state = git_state(source)
    if state is None:
        return dotfiles_error("Couldn't inspect your dotfiles checkout.")
    if state.unmerged:
        return dotfiles_error('Your dotfiles have unresolved Git conflicts. Review with: chezmoi git -- status')
    if state.behind:
        return dotfiles_error('GitHub has newer dotfiles. Local changes were left in the checkout. '
                              'Review them before syncing: chezmoi git -- status')
    ask = ask and interactive()
    # Exactly the files capture handles (by their target, not by folder) and the Mise config.
    captured = [p for p in state.changed if chezmoi_capture.is_committable(p)]
    other = [p for p in state.changed if p not in captured]
    if captured:
        print(f'Files update saved to your dotfiles, not committed yet:{bullets(captured, indent=2, limit=None)}')
        if ask and confirm('Commit them?'):
            # Commit exactly the listed paths: anything else already staged stays staged, uncommitted.
            # `git add` refuses a deletion that is already staged (as after a failed commit),
            # so stage files on disk with add and missing ones with rm --cached.
            present = [p for p in captured if (source / p).exists() or (source / p).is_symlink()]
            missing = [p for p in captured if p not in present]
            literal = chezmoi_capture.literal_pathspecs
            if not ((not present or run_step(source, 'add', '--all', '--', *literal(present)))
                    and (not missing or run_step(source, 'rm', '--cached', '--quiet', '--ignore-unmatch',
                                                 '--', *literal(missing)))
                    and run_step(source, 'commit', '--quiet', '-m', COMMIT_MESSAGE, '--', *literal(captured))):
                return 1
            print('Committed.')
            state.ahead += 1
        else:
            print(chezmoi_capture.commit_hint_for(captured))
    if state.ahead and state.fetch_error:
        # Without a fresh view of GitHub the list below could be wrong, so don't offer it.
        print("Couldn't check GitHub, so nothing was pushed. Push later with: chezmoi git -- push")
    elif state.ahead and not state.upstream:
        print("Your dotfiles branch doesn't track a GitHub branch, so nothing was pushed. "
              "Push it yourself with: chezmoi git -- push -u origin HEAD")
    elif state.ahead:
        # Push exactly what was shown: the same commits, to the same remote branch.
        remote, branch = state.upstream.split('/', 1)
        # Pin the commit now: what gets pushed is exactly what is listed, even if
        # another terminal commits while the question is open.
        head = git(source, 'rev-parse', '--verify', 'HEAD^{commit}')
        expected = git(source, 'rev-parse', '--verify', f'{state.upstream}^{{commit}}')
        listing_ = git(source, 'log', '--format=%h %s', f'{state.upstream}..{head.stdout.strip()}')
        if head.returncode != 0 or listing_.returncode != 0 or expected.returncode != 0:
            print("[ERROR] Couldn't list the dotfiles commits to push, so nothing was pushed.", file=sys.stderr)
            return 1
        commit = head.stdout.strip()
        outgoing = listing_.stdout.splitlines()
        print(f'Dotfiles commits not on GitHub ({state.upstream}) yet:{bullets(outgoing, indent=2, limit=None)}')
        if ask and confirm('Push these commits?'):
            # Never a forced push: the commit must build on the listed GitHub tip, and that
            # tip must still be GitHub's (so nothing someone removed meanwhile comes back).
            # A plain push is fast-forward only, so a newer commit there is never overwritten.
            tip = expected.stdout.strip()
            if git(source, 'merge-base', '--is-ancestor', tip, commit).returncode != 0:
                print("[ERROR] Your dotfiles have diverged from GitHub, so nothing was pushed. "
                      "Reconcile the commits before pushing.", file=sys.stderr)
                return 1
            remote_tip = git(source, 'ls-remote', remote, f'refs/heads/{branch}', timeout=FETCH_TIMEOUT)
            if remote_tip.returncode != 0 or remote_tip.stdout.split()[:1] != [tip]:
                print('[ERROR] GitHub changed while you were answering, so nothing was pushed. Run this again.',
                      file=sys.stderr)
                return 1
            if not run_step(source, 'push', '--quiet', '--no-follow-tags', remote, f'{commit}:refs/heads/{branch}'):
                return 1
            print('Pushed.')
        else:
            print(f'Push them with: chezmoi git -- push {remote} HEAD:{branch}')
    if other:
        print(f'[WARN] Other uncommitted changes in your dotfiles, left for you:{bullets(other, indent=2)}\n'
              'Review them with: chezmoi git -- status')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('what', choices=('repo', 'dotfiles', 'dotfiles-before-capture', 'dotfiles-before-bump'))
    parser.add_argument('--ask', action='store_true', help='ask before going on (only with a terminal)')
    args = parser.parse_args(argv)
    if args.what == 'repo':
        return check_repo(REPO, args.ask)
    if args.what.startswith('dotfiles-before-'):
        return prepare_dotfiles(bump=args.what == 'dotfiles-before-bump', ask=args.ask)
    return sync_dotfiles(args.ask)


if __name__ == '__main__':
    raise SystemExit(main())
