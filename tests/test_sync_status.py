"""Unit tests for scripts/sync_status.py, using real git repositories with a local bare remote."""
import importlib
import io
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
sync_status = importlib.import_module('sync_status')

IDENTITY = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
            'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
LOCKS = 'dot_config/mise/locks'


class SyncStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pop-sync-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = mock.patch.dict(os.environ, dict(IDENTITY, HOME=str(self.root / 'home')))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Inherited GIT_DIR, GIT_INDEX_FILE and the like would point git elsewhere.
        for key in [k for k in os.environ if k.startswith('GIT_') and k not in IDENTITY]:
            del os.environ[key]

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def write(self, cwd, name, text='x'):
        path = Path(cwd) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, cwd, name, text='x'):
        self.write(cwd, name, text)
        self.git(cwd, 'add', name)
        self.git(cwd, 'commit', '-q', '-m', name)

    def clones(self):
        """Return (this machine's clone, another machine's clone) of one remote."""
        remote = self.root / 'remote.git'
        self.git(self.root, 'init', '-q', '--bare', '-b', 'main', str(remote))
        other = self.root / 'other'
        self.git(self.root, 'clone', '-q', str(remote), str(other))
        self.commit(other, 'README')
        self.git(other, 'push', '-q', 'origin', 'HEAD:main')
        mine = self.root / 'mine'
        self.git(self.root, 'clone', '-q', str(remote), str(mine))
        return mine, other

    def test_state_counts_commits_both_ways_and_uncommitted_files(self):
        mine, other = self.clones()
        self.commit(other, 'theirs')
        self.git(other, 'push', '-q')
        self.commit(mine, 'ours')
        (mine / 'new dir').mkdir()
        (mine / 'new dir/file').write_text('x')
        state = sync_status.git_state(mine)
        self.assertEqual((state.branch, state.default_branch), ('main', 'main'))
        self.assertEqual((state.ahead, state.behind), (1, 1))
        self.assertEqual(state.changed, ['new dir/file'])
        self.assertIsNone(state.fetch_error)

    def test_state_reports_unreachable_remote_and_non_repos(self):
        mine, _ = self.clones()
        shutil.rmtree(self.root / 'remote.git')
        self.assertTrue(sync_status.git_state(mine).fetch_error)
        self.assertIsNone(sync_status.git_state(self.root))

    def test_repo_problems_name_the_fix(self):
        mine, other = self.clones()
        self.assertEqual(sync_status.repo_problems(sync_status.git_state(mine)), [])
        self.commit(other, 'theirs')
        self.git(other, 'push', '-q')
        self.git(mine, 'switch', '-q', '-c', 'test-branch', '--track', 'origin/main')
        problems = sync_status.repo_problems(sync_status.git_state(mine))
        self.assertEqual([p.summary for p in problems], ['on branch test-branch, not main',
                                                         '1 commit behind GitHub'])
        self.assertIn('switch main', problems[0].fix)
        self.assertIn('pull --rebase --autostash', problems[1].fix)

    def run_check(self, problems, tty=True, answer='n'):
        state = sync_status.GitState(Path('/x'), 'main', 'origin/main')
        err = io.StringIO()
        with mock.patch.object(sync_status, 'git_state', return_value=state), \
                mock.patch.object(sync_status, 'repo_problems', return_value=problems), \
                mock.patch.object(sync_status, 'interactive', return_value=tty), \
                mock.patch('builtins.input', return_value=answer) as asked, redirect_stderr(err):
            code = sync_status.check_repo(Path('/x'), ask=True)
        return code, asked.called, err.getvalue()

    def test_check_repo_asks_only_about_problems_worth_stopping_for(self):
        behind = [sync_status.Problem('1 commit behind GitHub', 'git pull')]
        self.assertEqual(self.run_check(behind, answer='n')[:2], (1, True))
        self.assertEqual(self.run_check(behind, answer='y')[:2], (0, True))
        code, asked, err = self.run_check(behind, tty=False)
        self.assertEqual((code, asked), (0, False))  # Without a terminal it only warns.
        self.assertIn('Fix: git pull', err)
        offline = [sync_status.Problem("couldn't check GitHub", 'check your network', blocking=False)]
        self.assertEqual(self.run_check(offline)[:2], (0, False))
        self.assertEqual(self.run_check([])[:2], (0, False))

    def run_sync(self, source, answers):
        out = io.StringIO()
        with mock.patch.object(sync_status, 'dotfiles_source', return_value=source), \
                mock.patch.object(sync_status, 'interactive', return_value=True), \
                mock.patch.object(sync_status, 'apply_dotfiles') as update, \
                mock.patch('builtins.input', side_effect=answers), redirect_stdout(out), \
                redirect_stderr(io.StringIO()):
            code = sync_status.sync_dotfiles(ask=True)
        return code, update.called, out.getvalue()

    def test_sync_commits_and_pushes_only_captured_files(self):
        mine, _ = self.clones()
        lock = f'{LOCKS}/npm-tool/1.0.0/private_package.json'
        codex = 'dot_codex/memories/rollout_summaries/new.md'
        claude = 'dot_claude/private_projects/-home-me-repo/memory/note.md'
        v2 = 'dot_codex/memories_v2/old.md'
        self.commit(mine, claude, 'previous Claude memory')
        self.commit(mine, v2, 'previous Codex v2 memory')
        self.git(mine, 'push', '-q')
        self.write(mine, claude, 'updated Claude memory')
        self.git(mine, 'add', claude)
        self.git(mine, 'rm', '-q', v2)
        self.write(mine, codex, 'new Codex memory')
        self.write(mine, lock, '{}\n')
        self.write(mine, 'dot_config/mise/config.toml', '[tools]')
        self.write(mine, 'dot_config/mise/private_secrets.toml', 'TOKEN=1')
        self.write(mine, 'stray-secret.env', 'TOKEN=1')
        self.git(mine, 'add', 'stray-secret.env')  # Staged earlier for something else.
        code, _, out = self.run_sync(mine, ['y', 'y'])
        self.assertEqual(code, 0)
        self.assertIn('Committed.', out)
        self.assertIn('Pushed.', out)
        pushed = self.git(self.root / 'remote.git', 'log', '-1', '--name-only', '--format=')
        self.assertEqual(sorted(pushed.split()), ['dot_config/mise/config.toml', lock])
        for path in (claude, codex, v2, 'stray-secret.env'):
            self.assertIn(path, out.split('left for you')[-1])  # Reported, never committed.
        self.assertEqual(set(self.git(mine, 'status', '--porcelain', '--untracked-files=all').splitlines()),
                         {f'M  {claude}', f'D  {v2}', f'?? {codex}', 'A  stray-secret.env',
                          '?? dot_config/mise/private_secrets.toml'})

    def test_commit_hooks_run_without_literal_pathspecs(self):
        # git --literal-pathspecs is exported to hooks as GIT_LITERAL_PATHSPECS=1, which makes
        # the dotfiles pre-commit tests' `git check-ignore` fail; per-path :(literal) does not.
        mine, _ = self.clones()
        hook = mine / '.git/hooks/pre-commit'
        hook.write_text('#!/bin/sh\n[ -z "$GIT_LITERAL_PATHSPECS" ] || { echo leaked >&2; exit 1; }\n')
        hook.chmod(0o755)
        path = f'{LOCKS}/npm-tool/1.0.0/package[1].json'  # Pattern characters in a name.
        self.write(mine, path)
        code, _, out = self.run_sync(mine, ['y', 'n'])
        self.assertEqual(code, 0, out)
        self.assertIn('Committed.', out)
        self.assertEqual(self.git(mine, 'show', '--name-only', '--format=', 'HEAD').split(), [path])

    def test_a_retry_commits_deletions_a_failed_commit_left_staged(self):
        # A failed commit (say, a pre-commit hook) leaves `git add` already run: deletions
        # are staged, and a second `git add -- <deleted path>` matches nothing and fails.
        mine, _ = self.clones()
        locks = f'{LOCKS}/npm-tool'
        removed = f'{LOCKS}/npm-old/1.0.0/private_package.json'
        added = f'{LOCKS}/npm-new/2.0.0/private_package.json'
        self.commit(mine, f'{locks}/1.0.0/private_package.json', '{"name": "tool"}\n')
        self.commit(mine, removed, '{"name": "old"}\n')
        # What the failed run staged: a deletion, and a moved lockfile git shows as a rename.
        self.git(mine, 'rm', '-q', removed)
        self.git(mine, 'mv', f'{locks}/1.0.0', f'{locks}/1.0.1')
        self.assertIn(f'R  {locks}/1.0.0/private_package.json -> {locks}/1.0.1/private_package.json',
                      self.git(mine, 'status', '--porcelain'))
        self.write(mine, added, '{"name": "new"}\n')
        code, _, out = self.run_sync(mine, ['y', 'n'])
        self.assertEqual(code, 0, out)
        self.assertIn('Committed.', out)
        self.assertEqual(sorted(self.git(mine, 'show', '--name-status', '--no-renames', '--format=', 'HEAD').splitlines()),
                         [f'A\t{added}', f'A\t{locks}/1.0.1/private_package.json',
                          f'D\t{removed}', f'D\t{locks}/1.0.0/private_package.json'])
        self.assertEqual(self.git(mine, 'status', '--porcelain'), '')

    def test_file_lists_are_one_per_line(self):
        paths = [f'dir/file{n}' for n in range(12)]
        self.assertEqual(sync_status.bullets(paths[:2], indent=2), '\n  - dir/file0\n  - dir/file1')
        lines = sync_status.bullets(paths).splitlines()[1:]
        self.assertEqual(len(lines), 11)
        self.assertEqual(lines[-1], '        ...and 2 more')

    def test_only_files_capture_handles_are_committed_not_everything_in_the_folder(self):
        mine, _ = self.clones()
        lock = f'{LOCKS}/npm-tool/1.0.0/private_package.json'
        self.write(mine, lock, '{}\n')
        self.write(mine, 'dot_config/mise/private_extra.toml', '[tools]\n')
        code, _, out = self.run_sync(mine, ['y', 'n'])
        self.assertEqual(code, 0)
        committed = self.git(mine, 'show', '--name-only', '--format=', 'HEAD').split()
        self.assertEqual(committed, [lock])
        self.assertIn('private_extra.toml', out.split('left for you')[-1])

    def test_scripts_templates_and_encrypted_files_are_never_treated_as_captures(self):
        locks = f'{LOCKS}/npm-tool/1.0.0'
        is_committable = sync_status.chezmoi_capture.is_committable
        self.assertTrue(is_committable(f'{locks}/private_package.json'))
        self.assertTrue(is_committable(f'{locks}/literal_run_tests.md'))  # A literal name, not a script.
        self.assertTrue(is_committable('dot_config/mise/private_mise.lock'))
        for path in ('dot_config/mise/config.toml.age', 'dot_config/mise/encrypted_config.toml',
                     'dot_config/mise/config.toml.tmpl', f'{locks}/run_onchange_test.sh', f'{locks}/modify_package.json'):
            with self.subTest(path=path):
                self.assertFalse(is_committable(path))

    def test_source_names_map_to_their_targets(self):
        cases = {'dot_claude/private_projects/-home-me-repo/memory/MEMORY.md': '.claude/projects/-home-me-repo/memory/MEMORY.md',
                 'dot_config/mise/private_mise.lock': '.config/mise/mise.lock',
                 'dot_config/rclone/encrypted_private_gdrive-oauth.env.age': '.config/rclone/gdrive-oauth.env',
                 'exact_dot_codex/memories/a.md': '.codex/memories/a.md'}
        for source, target in cases.items():
            self.assertEqual(sync_status.chezmoi_capture.source_to_target(source), target)

    def test_sync_declined_prints_the_commands(self):
        mine, _ = self.clones()
        lock = f'{LOCKS}/npm-tool/1.0.0/private_package.json'
        self.write(mine, lock, '{}\n')
        code, _, out = self.run_sync(mine, ['n'])
        self.assertEqual(code, 0)
        # The hint names the exact files, not the whole folder.
        self.assertIn(f"commit -m 'Capture Mise lockfiles' -- ':(literal){lock}'", out)
        self.assertEqual(self.git(mine, 'rev-list', '--count', 'HEAD'), '1\n')

    def test_sync_never_pulls_after_capturing(self):
        mine, other = self.clones()
        self.commit(other, 'theirs')
        self.git(other, 'push', '-q')
        captured = mine / 'dot_config/mise/private_mise.lock'
        captured.parent.mkdir(parents=True)
        captured.write_text('local capture')
        code, updated, _ = self.run_sync(mine, [])
        self.assertEqual((code, updated), (1, False))
        self.assertEqual(captured.read_text(), 'local capture')
        self.assertFalse((mine / 'theirs').exists())

    def run_prepare(self, source, answers, *, bump=False):
        with mock.patch.object(sync_status, 'dotfiles_source', return_value=source), \
                mock.patch.object(sync_status, 'interactive', return_value=True), \
                mock.patch.object(sync_status, 'apply_dotfiles', return_value=True) as apply, \
                mock.patch('builtins.input', side_effect=answers), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = sync_status.prepare_dotfiles(bump=bump, ask=True)
        return code, apply.called

    def test_prepare_fast_forwards_only_after_approval(self):
        mine, other = self.clones()
        self.commit(other, 'theirs')
        self.git(other, 'push', '-q')
        self.assertEqual(self.run_prepare(mine, ['n']), (sync_status.PULL_DEFERRED, False))
        self.assertFalse((mine / 'theirs').exists())
        self.assertEqual(self.run_prepare(mine, ['y']), (0, True))
        self.assertEqual((mine / 'theirs').read_text(), 'x')
        self.assertEqual(self.git(mine, 'stash', 'list'), '')

    def test_prepare_leaves_conflicting_local_and_upstream_pins_untouched(self):
        mine, other = self.clones()
        pin = 'dot_config/mise/config.toml'
        self.commit(other, pin, 'base')
        self.git(other, 'push', '-q')
        self.git(mine, 'pull', '--ff-only', '-q')
        self.commit(other, pin, 'upstream bump')
        self.git(other, 'push', '-q')
        self.git(mine, 'config', 'rebase.autoStash', 'true')
        (mine / pin).write_text('local bump')

        self.assertEqual(self.run_prepare(mine, [], bump=True), (1, False))
        self.assertEqual(self.run_prepare(mine, []), (1, False))
        self.assertEqual((mine / pin).read_text(), 'local bump')
        self.assertEqual(self.git(mine, 'show', f'HEAD:{pin}'), 'base')
        self.assertEqual(self.git(mine, 'stash', 'list'), '')
        self.assertEqual(self.git(mine, 'ls-files', '-u'), '')

        # Reproduce a prior failed autostash from plain `chezmoi update`: HEAD is current,
        # but there are unmerged files. Neither phase may treat current HEAD as safe to use.
        self.git(mine, 'pull', '--rebase', '--autostash', '-q')
        self.assertEqual(self.git(mine, 'rev-parse', 'HEAD'), self.git(mine, 'rev-parse', '@{upstream}'))
        stash = self.git(mine, 'stash', 'list')
        self.assertIn('autostash', stash)
        self.assertIn(pin, self.git(mine, 'ls-files', '-u'))
        self.assertEqual(self.run_prepare(mine, [], bump=True), (1, False))
        self.assertEqual(self.run_prepare(mine, []), (1, False))
        self.assertEqual(self.run_sync(mine, [])[:2], (1, False))
        self.assertEqual(self.git(mine, 'stash', 'list'), stash)

    def test_sync_lists_every_outgoing_commit_before_pushing(self):
        mine, _ = self.clones()
        self.commit(mine, 'older unpushed work')
        self.write(mine, f'{LOCKS}/npm-tool/1.0.0/private_package.json', '{}\n')
        code, _, out = self.run_sync(mine, ['y', 'n'])
        self.assertEqual(code, 0)
        self.assertIn('older unpushed work', out)
        self.assertIn('Capture Mise updates', out)
        self.assertIn('Push them with: chezmoi git -- push', out)
        self.assertEqual(self.git(mine, 'rev-list', '--count', '@{upstream}..HEAD'), '2\n')

    def test_approval_lists_are_never_cut_short(self):
        mine, _ = self.clones()
        locks = [f'{LOCKS}/npm-tool-{n:02}/1.0.0/private_package.json' for n in range(15)]
        for lock in locks:
            self.write(mine, lock, '{}\n')
        code, _, out = self.run_sync(mine, ['n'])
        self.assertEqual(code, 0)
        self.assertEqual(sum(lock in out.split('Commit when ready')[0] for lock in locks), 15)
        self.assertNotIn('more', out.split('Commit when ready')[0])

    def test_no_upstream_means_no_push_offer(self):
        mine, _ = self.clones()
        self.git(mine, 'switch', '-q', '-c', 'local-only')
        self.write(mine, f'{LOCKS}/npm-tool/1.0.0/private_package.json', '{}\n')
        code, _, out = self.run_sync(mine, ['y'])  # Only "Commit them?" is asked.
        self.assertEqual(code, 0)
        self.assertIn("doesn't track a GitHub branch", out)
        self.assertNotIn('Push these commits?', out)

    def test_a_commit_made_while_the_push_question_is_open_is_not_pushed(self):
        mine, _ = self.clones()
        self.commit(mine, 'listed')

        def answer(question):
            self.commit(mine, 'made in another terminal')
            return 'y'

        out = io.StringIO()
        with mock.patch.object(sync_status, 'dotfiles_source', return_value=mine), \
                mock.patch.object(sync_status, 'interactive', return_value=True), \
                mock.patch('builtins.input', side_effect=answer), redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(sync_status.sync_dotfiles(ask=True), 0)
        pushed = self.git(self.root / 'remote.git', 'log', '--format=%s', 'main')
        self.assertIn('listed', pushed)
        self.assertNotIn('made in another terminal', pushed)

    def test_no_push_offer_without_a_fresh_view_of_github(self):
        mine, _ = self.clones()
        self.commit(mine, 'ours')
        shutil.rmtree(self.root / 'remote.git')
        code, _, out = self.run_sync(mine, [])  # No question is asked.
        self.assertEqual(code, 0)
        self.assertIn("Couldn't check GitHub, so nothing was pushed", out)

    def test_the_push_fails_if_github_moved_after_the_list_was_made(self):
        mine, other = self.clones()
        self.commit(mine, 'ours')

        def answer(question):
            self.commit(other, 'pushed elsewhere meanwhile')
            self.git(other, 'push', '-q')
            return 'y'

        with mock.patch.object(sync_status, 'dotfiles_source', return_value=mine), \
                mock.patch.object(sync_status, 'interactive', return_value=True), \
                mock.patch('builtins.input', side_effect=answer), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(sync_status.sync_dotfiles(ask=True), 1)
        self.assertIn('pushed elsewhere meanwhile', self.git(self.root / 'remote.git', 'log', '--format=%s', 'main'))
        self.assertNotIn('ours', self.git(self.root / 'remote.git', 'log', '--format=%s', 'main').split())

    def test_sync_offers_to_push_unpushed_commits(self):
        mine, _ = self.clones()
        self.commit(mine, 'ours')
        code, _, out = self.run_sync(mine, ['y'])
        self.assertEqual(code, 0)
        self.assertIn('ours', out)
        self.assertIn('Pushed.', out)
        self.assertEqual(self.git(mine, 'rev-list', '--count', '@{upstream}..HEAD'), '0\n')

    def test_interactive_requires_both_stdin_and_stdout_to_be_ttys(self):
        for stdin_tty, stdout_tty, expected in (
            (True, True, True),
            (True, False, False),
            (False, True, False),
            (False, False, False),
        ):
            with self.subTest(stdin_tty=stdin_tty, stdout_tty=stdout_tty), \
                    mock.patch.object(sync_status.sys.stdin, 'isatty', return_value=stdin_tty), \
                    mock.patch.object(sync_status.sys.stdout, 'isatty', return_value=stdout_tty):
                self.assertEqual(sync_status.interactive(), expected)

    def test_prepare_does_not_prompt_when_stdout_is_captured_even_with_tty_stdin(self):
        mine, other = self.clones()
        self.commit(other, 'theirs')
        self.git(other, 'push', '-q')
        stub_bin = self.root / 'bin'
        stub_bin.mkdir()
        chezmoi = stub_bin / 'chezmoi'
        chezmoi.write_text(f'#!/bin/sh\nprintf "%s\\n" "{mine}"\n')
        chezmoi.chmod(0o755)
        env = dict(os.environ, PATH=f'{stub_bin}:{os.environ.get("PATH", "")}')
        master, slave = pty.openpty()
        try:
            result = subprocess.run(
                [sys.executable, str(REPO / 'scripts/sync_status.py'), 'dotfiles-before-capture', '--ask'],
                env=env, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=10, check=False,
            )
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(result.returncode, sync_status.PULL_DEFERRED, result.stderr)
        self.assertFalse((mine / 'theirs').exists())

    def test_apply_dotfiles_explains_conflicts_when_apply_fails(self):
        home = self.root / 'home'
        home.mkdir(parents=True, exist_ok=True)
        bashrc = home / '.bashrc'
        bashrc.write_text('# local\n')
        bashrc.chmod(0o644)
        status_out = 'DA .config/mise/locks/npm-old/1.0.0/aube-lock.yaml\nMM .bashrc\n'
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:2] == ['chezmoi', 'apply']:
                return subprocess.CompletedProcess(cmd, 1, '', '')
            if cmd[:2] == ['chezmoi', 'status']:
                return subprocess.CompletedProcess(cmd, 0, status_out, '')
            if cmd[:2] == ['chezmoi', 'source-path']:
                name = 'private_aube-lock.yaml' if 'aube-lock.yaml' in cmd[2] else 'dot_bashrc'
                return subprocess.CompletedProcess(cmd, 0, f'/src/{name}\n', '')
            if cmd[:2] == ['chezmoi', 'diff']:
                return subprocess.CompletedProcess(cmd, 0, '-# local\n+# upstream\n', '')
            raise AssertionError(f'Unexpected command: {cmd}')

        err = io.StringIO()
        with mock.patch.object(sync_status.subprocess, 'run', side_effect=fake_run), \
                mock.patch.object(sync_status.chezmoi_conflicts.subprocess, 'run', side_effect=fake_run), \
                redirect_stderr(err):
            ok = sync_status.apply_dotfiles()
        self.assertFalse(ok)
        output = err.getvalue()
        self.assertIn('~/.config/mise/locks/npm-old/1.0.0/aube-lock.yaml', output)
        self.assertIn('A private file, so not shown here', output)
        self.assertIn('~/.bashrc', output)
        self.assertIn('chezmoi apply --force ~/.bashrc', output)

    def test_apply_dotfiles_succeeds_without_running_status_and_handles_non_conflict_failure(self):
        calls = []

        def ok_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '', '')

        with mock.patch.object(sync_status.subprocess, 'run', side_effect=ok_run):
            self.assertTrue(sync_status.apply_dotfiles())
        self.assertEqual(calls, [['chezmoi', 'apply', '--no-tty', '--error-on-conflict']])

        def script_fail_run(cmd, **kwargs):
            if cmd[:2] == ['chezmoi', 'apply']:
                return subprocess.CompletedProcess(cmd, 1, '', '')
            if cmd[:2] == ['chezmoi', 'status']:
                return subprocess.CompletedProcess(cmd, 0, ' M .bashrc\n R mise-install.sh\n', '')
            raise AssertionError(f'Unexpected command: {cmd}')

        err = io.StringIO()
        with mock.patch.object(sync_status.subprocess, 'run', side_effect=script_fail_run), \
                redirect_stderr(err):
            self.assertFalse(sync_status.apply_dotfiles())
        self.assertEqual(err.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
