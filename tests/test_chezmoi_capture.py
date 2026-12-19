"""Tests for scripts/chezmoi_capture.py: helpers in-process, capture end to end with real chezmoi."""
import contextlib
import importlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
capture = importlib.import_module('chezmoi_capture')
CHEZMOI = shutil.which('chezmoi')


class HelperTests(unittest.TestCase):
    def test_in_root_matches_the_root_and_below_only(self):
        pattern = '.claude/projects/*/memory'
        self.assertTrue(capture.in_root('.claude/projects/p/memory', pattern))
        self.assertTrue(capture.in_root('.claude/projects/p/memory/MEMORY.md', pattern))
        self.assertFalse(capture.in_root('.claude/projects/p/session.jsonl', pattern))
        self.assertFalse(capture.in_root('.claude/projects', pattern))
        self.assertTrue(capture.in_root('.codex/memories/a.md', '.codex/memories'))
        self.assertFalse(capture.in_root('.codex/memories_v2/a.md', '.codex/memories'))

    def test_status_paths_lists_both_sides_of_a_rename_but_not_a_copy_source(self):
        # -z output: a rename or copy entry is followed by its old path as a separate field.
        porcelain = 'R  new/lock.json\0old/lock.json\0C  copy.md\0orig.md\0 M edited.md\0?? new file.md\0'
        self.assertEqual(capture.status_paths(porcelain),
                         ['new/lock.json', 'old/lock.json', 'copy.md', 'edited.md', 'new file.md'])

    def test_outermost_drops_nested_paths(self):
        self.assertEqual(capture.outermost(['/h/a/b', '/h/a', '/h/ab', '/h/a/b/c', '/h/a']),
                         ['/h/a', '/h/ab'])

    def test_chezmoi_failure_is_reported(self):
        error = subprocess.CalledProcessError(1, ('chezmoi', '--no-tty', 'status'), stderr='boom\n')
        err = io.StringIO()
        with mock.patch.object(capture, 'plan', side_effect=error), contextlib.redirect_stderr(err):
            self.assertEqual(capture.main([]), 1)
        self.assertIn('chezmoi status failed: boom', err.getvalue())

    def test_referenced_mise_locks_parses_paths_and_ignores_unsafe_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertIsNone(capture.referenced_mise_locks(home))
            lockfile = home / '.config/mise/mise.lock'
            lockfile.parent.mkdir(parents=True)
            lockfile.write_text(
                'lockfile_version = 4\n'
                '[[tools."npm:neovim"]]\n'
                'version = "5.5.0"\n'
                'aube = { path = "locks/npm-neovim/5.5.0", digest = "sha256:aaa" }\n'
                '[[tools."pipx:django"]]\n'
                'version = "6.1.4"\n'
                'uv = { path = "locks/pipx-django/6.1.4", digest = "sha256:bbb" }\n'
                '[[tools.bad]]\n'
                'a = { path = "/etc/passwd" }\n'
                'b = { path = "locks/../secret" }\n'
                'c = { path = "locks" }\n'
                'd = { path = "other/dir" }\n'
            )
            self.assertEqual(
                capture.referenced_mise_locks(home),
                {
                    home / '.config/mise/locks/npm-neovim/5.5.0',
                    home / '.config/mise/locks/pipx-django/6.1.4',
                },
            )

    def test_filter_unmanaged_mise_locks_drops_orphans_and_narrows_parent_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            locks = home / '.config/mise/locks'
            for rel in (
                'npm-old-tool/1.0.0/package.json',
                'npm-neovim/5.4.0/package.json',
                'npm-neovim/5.6.0/package.json',
                'npm-new-tool/0.9.0/package.json',
                'npm-new-tool/1.0.0/package.json',
                'npm-neovim/5.5.0/extra.json',
            ):
                p = locks / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('{}\n')
            referenced = {
                locks / 'npm-neovim/5.5.0',
                locks / 'npm-neovim/5.6.0',
                locks / 'npm-new-tool/1.0.0',
            }
            unmanaged = [
                str(locks / 'npm-old-tool'),
                str(locks / 'npm-neovim/5.4.0'),
                str(locks / 'npm-neovim/5.6.0'),
                str(locks / 'npm-new-tool'),
                str(locks / 'npm-neovim/5.5.0/extra.json'),
            ]
            self.assertEqual(
                capture.filter_unmanaged_mise_locks(unmanaged, referenced),
                [
                    str(locks / 'npm-neovim/5.6.0'),
                    str(locks / 'npm-new-tool/1.0.0'),
                    str(locks / 'npm-neovim/5.5.0/extra.json'),
                ],
            )
            self.assertEqual(capture.filter_unmanaged_mise_locks(unmanaged, set()), [])

    def test_invalid_mise_lock_is_reported_and_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            lockfile = home / '.config/mise/mise.lock'
            lockfile.parent.mkdir(parents=True)
            lockfile.write_text('not valid toml = [[\n')
            err = io.StringIO()
            with mock.patch.dict(os.environ, {'HOME': str(home)}), \
                    mock.patch.object(capture, 'plan', side_effect=lambda h: capture.referenced_mise_locks(h)), \
                    contextlib.redirect_stderr(err):
                self.assertEqual(capture.main([]), 1)
            self.assertIn('Failed to parse ~/.config/mise/mise.lock', err.getvalue())


# CI installs chezmoi, so a skip there means these tests silently stopped running.
@unittest.skipUnless(CHEZMOI or os.environ.get('CI') == 'true', 'Requires chezmoi')
class CaptureTests(unittest.TestCase):
    """Runs the script against a scratch source and home through a chezmoi wrapper."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home, self.source = self.base / 'home', self.base / 'source'
        self.home.mkdir()
        self.source.mkdir()
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        wrapper = bin_dir / 'chezmoi'
        wrapper.write_text(
            '#!/bin/sh\n'
            # Config and state live apart from the home: chezmoi refuses to add
            # anything inside the directory that holds its own config.
            f'exec {CHEZMOI} --config {self.base}/config/chezmoi.toml --source {self.source} '
            f'--destination {self.home} --persistent-state {self.base}/config/state.boltdb "$@"\n')
        wrapper.chmod(0o755)
        # Inherited Git paths can point outside the scratch source, even with git -C.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.env.update(HOME=str(self.home), PATH=f'{bin_dir}:{os.environ["PATH"]}')
        files = {
            '.claude/projects/tracked/memory/MEMORY.md': 'tracked\n',
            '.claude/projects/tracked/memory/topic.md': 'topic\n',
            '.claude/projects/tracked/session.jsonl': 'transcript\n',
            '.codex/memories/MEMORY.md': 'codex\n',
            '.codex/memories/rollout_summaries/old.md': 'old\n',
            '.codex/memories_v2/MEMORY.md': 'codex v2\n',
            '.config/mise/locks/npm-tool/1.0.0/package.json': '{}\n',
            '.bashrc': 'bash\n',
        }
        for name, text in files.items():
            self.write(name, text)
        # Init before add so Chezmoi never picks up the repo enclosing a workspace-local TMPDIR.
        # Disable hooks so the scratch repository cannot run project or global hooks.
        git = ['git', '-C', str(self.source), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
               '-c', 'core.hooksPath=/dev/null']
        subprocess.run(git + ['init', '-q'], check=True, env=self.env)
        self.chezmoi('add', *(str(self.home / name) for name in (
            '.claude/projects/tracked/memory', '.codex/memories', '.codex/memories_v2',
            '.config/mise/locks', '.bashrc')))
        subprocess.run(git + ['add', '-A'], check=True, env=self.env)
        subprocess.run(git + ['commit', '-q', '-m', 'init'], check=True, env=self.env)

    def write(self, name, text):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def chezmoi(self, *args):
        return subprocess.run(['chezmoi', *args], env=self.env, check=True, text=True,
                              capture_output=True).stdout

    def run_capture(self, *args):
        return subprocess.run([sys.executable, str(REPO / 'scripts/chezmoi_capture.py'), *args],
                              env=self.env, check=True, text=True, capture_output=True).stdout

    def source_text(self, name):
        return Path(self.chezmoi('source-path', str(self.home / name)).strip()).read_text()

    def test_capture_updates_mise_locks_but_leaves_legacy_managed_memories_alone(self):
        self.write('.claude/projects/tracked/memory/MEMORY.md', 'tracked, edited by Claude\n')
        self.write('.claude/projects/tracked/memory/new-topic.md', 'new\n')
        self.write('.codex/memories/rollout_summaries/new.md', 'new\n')
        (self.home / '.codex/memories/rollout_summaries/old.md').unlink()
        self.write('.codex/memories_v2/MEMORY.md', 'v2, edited by Codex\n')
        shutil.rmtree(self.home / '.config/mise/locks/npm-tool/1.0.0')
        self.write('.config/mise/locks/npm-tool/2.0.0/package.json', '{"v": 2}\n')
        self.write('.bashrc', 'bash, edited by hand\n')

        dry = self.run_capture('--dry-run')
        self.assertIn('Would capture: ~/.config/mise/locks/npm-tool/2.0.0', dry)
        self.assertIn('Would capture deletion: ~/.config/mise/locks/npm-tool/1.0.0', dry)
        self.assertNotIn('Commit when ready', dry)
        self.assertNotIn('claude', dry)
        self.assertNotIn('codex', dry)
        self.assertEqual(self.source_text('.config/mise/locks/npm-tool/1.0.0/package.json'), '{}\n')
        self.assertNotIn('2.0.0', self.chezmoi('managed'))

        out = self.run_capture()
        self.assertIn('Captured deletion: ~/.config/mise/locks/npm-tool/1.0.0', out)
        self.assertNotIn('claude', out)
        self.assertNotIn('codex', out)
        report = '\n'.join(line for line in out.splitlines() if not line.startswith('Commit when ready'))
        self.assertNotIn('1.0.0/package.json', report)  # Only the outermost deleted folder is reported.
        # The hint names exactly the captured files, never stray files elsewhere in the source.
        hint = next(line for line in out.splitlines() if line.startswith('Commit when ready'))
        self.assertIn("commit -m 'Capture Mise lockfiles' -- ", hint)
        self.assertNotIn('--literal-pathspecs', hint)  # Exported to hooks; see test_sync_status.
        self.assertIn('dot_config/mise/locks/npm-tool/1.0.0/package.json', hint)  # Deletions too.
        self.assertIn('dot_config/mise/locks/npm-tool/2.0.0/package.json', hint)
        self.assertNotIn('dot_bashrc', hint)
        self.assertNotIn('add -A', out)
        self.assertEqual(self.source_text('.claude/projects/tracked/memory/MEMORY.md'), 'tracked\n')
        self.assertEqual(self.source_text('.codex/memories_v2/MEMORY.md'), 'codex v2\n')
        self.assertEqual(self.source_text('.codex/memories/rollout_summaries/old.md'), 'old\n')
        self.assertEqual(self.source_text('.config/mise/locks/npm-tool/2.0.0/package.json'), '{"v": 2}\n')
        managed = self.chezmoi('managed')
        self.assertNotIn('new-topic.md', managed)
        self.assertNotIn('rollout_summaries/new.md', managed)
        self.assertNotIn('1.0.0', managed)
        self.assertNotIn('session.jsonl', managed)
        self.assertEqual((self.home / '.claude/projects/tracked/memory/MEMORY.md').read_text(),
                         'tracked, edited by Claude\n')
        self.assertEqual((self.home / '.codex/memories_v2/MEMORY.md').read_text(), 'v2, edited by Codex\n')
        self.assertFalse((self.home / '.codex/memories/rollout_summaries/old.md').exists())
        self.assertIn('MM .bashrc', self.chezmoi('status').splitlines())
        self.assertEqual(self.chezmoi('status', str(self.home / '.config/mise/locks')), '')

    def test_changes_pulled_into_the_source_are_not_overwritten(self):
        # Another machine's lockfile edit, pulled into the source but not applied yet.
        target = self.home / '.config/mise/locks/npm-tool/1.0.0/package.json'
        source = Path(self.chezmoi('source-path', str(target)).strip())
        source.write_text('{"from": "other machine"}\n')
        self.assertEqual(self.run_capture(), '')
        self.assertEqual(source.read_text(), '{"from": "other machine"}\n')
        self.chezmoi('apply', str(target))
        self.assertEqual(target.read_text(), '{"from": "other machine"}\n')

    def test_untracked_memories_are_neither_listed_nor_added(self):
        self.write('.claude/projects/new-project/memory/MEMORY.md', 'new project\n')
        codex = self.home / '.codex/memories_v2'
        self.chezmoi('forget', '--force', str(codex))
        self.assertEqual(self.run_capture(), '')
        self.assertNotIn('new-project', self.chezmoi('managed'))
        self.assertNotIn('.codex/memories_v2', self.chezmoi('managed'))
        self.assertEqual((codex / 'MEMORY.md').read_text(), 'codex v2\n')

    def test_mise_locks_the_dotfiles_do_not_manage_are_skipped(self):
        self.chezmoi('forget', '--force', str(self.home / '.config/mise/locks'))
        self.write('.config/mise/locks/npm-tool/2.0.0/package.json', '{"v": 2}\n')
        self.assertEqual(self.run_capture(), '')
        self.assertNotIn('.config/mise/locks', self.chezmoi('managed'))

    def test_orphaned_mise_locks_not_in_mise_lock_are_not_recaptured(self):
        # Simulates a second machine after another machine removed npm-removed and
        # upgraded npm-new to 2.0.0: leftover lock folders on disk must not be re-added.
        self.write(
            '.config/mise/mise.lock',
            'lockfile_version = 4\n'
            '[[tools."npm:tool"]]\n'
            'version = "1.0.0"\n'
            'aube = { path = "locks/npm-tool/1.0.0" }\n'
            '[[tools."npm:new"]]\n'
            'version = "2.0.0"\n'
            'aube = { path = "locks/npm-new/2.0.0" }\n',
        )
        self.write('.config/mise/locks/npm-removed/1.0.0/package.json', '{"old": true}\n')
        self.write('.config/mise/locks/npm-new/1.0.0/package.json', '{"stale": true}\n')
        self.write('.config/mise/locks/npm-new/2.0.0/package.json', '{"current": true}\n')

        out = self.run_capture()
        self.assertIn('Captured: ~/.config/mise/locks/npm-new/2.0.0', out)
        self.assertNotIn('npm-removed', out)
        self.assertNotIn('npm-new/1.0.0', out)
        managed = self.chezmoi('managed')
        self.assertIn('.config/mise/locks/npm-new/2.0.0/package.json', managed)
        self.assertNotIn('npm-removed', managed)
        self.assertNotIn('npm-new/1.0.0', managed)


if __name__ == '__main__':
    unittest.main()
