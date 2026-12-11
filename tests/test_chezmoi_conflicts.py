"""Unit tests for scripts/chezmoi_conflicts.py."""
import importlib
import io
import os
from pathlib import Path
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
chezmoi_conflicts = importlib.import_module('chezmoi_conflicts')

# Status lines captured from chezmoi v2.74.2 against a scratch source and destination.
STATUS = '\n'.join([
    'MM .config/cosmic/com.system76.CosmicTerm/v1/font_name',  # edited locally, prompts
    'MM .config/systemd/user',                                   # dir mode changed locally, prompts
    'DA .cfg/sub/other',                                         # deleted locally, prompts
    ' M .cfg/untouched',                                         # only the source changed
    ' M .cfg/preexisting',                                       # never written by chezmoi
    ' R x.sh',                                                   # script to run
    ' A .cfg/new file with spaces',
    '',
])


class ChezmoiConflictsTests(unittest.TestCase):
    def test_reports_only_entries_changed_on_both_sides(self):
        self.assertEqual(
            chezmoi_conflicts.conflicts(STATUS),
            [
                '.config/cosmic/com.system76.CosmicTerm/v1/font_name',
                '.config/systemd/user',
                '.cfg/sub/other',
            ],
        )

    def test_clean_status_reports_nothing(self):
        self.assertEqual(chezmoi_conflicts.conflicts(''), [])
        self.assertEqual(chezmoi_conflicts.conflicts(' M .bashrc\n R x.sh\n'), [])

    def test_ignores_malformed_lines(self):
        self.assertEqual(chezmoi_conflicts.conflicts('MM\nMMX.bashrc\nchezmoi: warning\n'), [])

    def test_targets_built_by_modify_scripts_never_prompt(self):
        # chezmoi reruns a modify_ script on the current file instead of asking.
        names = {'.claude/settings.json': 'modify_private_settings.json',
                 '.bashrc': 'dot_bashrc', '.gone': ''}
        self.assertEqual(chezmoi_conflicts.prompting(list(names), lookup=names.get),
                         ['.bashrc', '.gone'])

    def test_main_prints_one_path_per_line(self):
        out = io.StringIO()
        with mock.patch('sys.stdin', io.StringIO(STATUS)), redirect_stdout(out), \
                mock.patch.object(chezmoi_conflicts, 'source_name', return_value='dot_file'):
            self.assertEqual(chezmoi_conflicts.main([]), 0)
        self.assertEqual(out.getvalue().splitlines()[0], '.config/cosmic/com.system76.CosmicTerm/v1/font_name')
        self.assertEqual(len(out.getvalue().splitlines()), 3)

    def test_main_leaves_out_modify_targets(self):
        out = io.StringIO()
        status = 'MM .claude/settings.json\nMM .bashrc\n'
        names = {'.claude/settings.json': 'modify_private_settings.json', '.bashrc': 'dot_bashrc'}
        with mock.patch('sys.stdin', io.StringIO(status)), redirect_stdout(out), \
                mock.patch.object(chezmoi_conflicts, 'source_name', side_effect=names.get):
            chezmoi_conflicts.main([])
        self.assertEqual(out.getvalue().splitlines(), ['.bashrc'])

    def test_main_rejects_arguments(self):
        with self.assertRaises(SystemExit):
            chezmoi_conflicts.main(['extra'])


    def test_explain_shows_the_change_and_both_commands(self):
        diff = """diff --git a/.bashrc b/.bashrc
index 1947862..e5fd5b8 100664
--- a/.bashrc
+++ b/.bashrc
@@ -100,5 +100,3 @@ # ---
 show_banner
-
-export STM32_PRG_PATH=/opt/st/bin
"""
        message = chezmoi_conflicts.explain(['.bashrc'], diff=lambda p: diff, lookup=lambda p: 'dot_bashrc',
                                            readable=lambda p: True)
        self.assertIn('-export STM32_PRG_PATH=/opt/st/bin', message)
        self.assertNotIn('index 1947862', message)  # File headers are noise here.
        self.assertIn('chezmoi apply --force ~/.bashrc', message)
        self.assertIn('chezmoi re-add ~/.bashrc', message)

    def test_explain_never_shows_encrypted_files(self):
        message = chezmoi_conflicts.explain(
            ['.config/rclone/gdrive-oauth.env'],
            diff=lambda p: '-GDRIVE_CLIENT_SECRET=hunter2\n',
            lookup=lambda p: 'encrypted_private_gdrive-oauth.env.age')
        self.assertNotIn('hunter2', message)
        self.assertIn('Encrypted in your dotfiles', message)

    def test_explain_recommends_unmanaging_legacy_memories_without_reading_the_diff(self):
        paths = ['.codex/memories/old.md', '.codex/memories_v2',
                 '.claude/projects/example/memory/project.md']
        diff = mock.Mock(return_value='private generated content')
        message = chezmoi_conflicts.explain(paths, diff=diff, lookup=lambda p: 'memory.md')
        diff.assert_not_called()
        for path in paths:
            self.assertIn(f'~/{path}', message)
        self.assertIn('stop managing it with Chezmoi', message)
        self.assertNotIn('chezmoi apply --force', message)
        self.assertNotIn('chezmoi re-add', message)

    def test_explain_hides_templates_and_lines_that_look_like_secrets(self):
        diff = ('-export PATH=$HOME/bin:$PATH\n'
                '+export OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz123456\n'
                '+gh auth token is ghp_abcdefghijklmnopqrstuvwxyz0123456789\n')
        message = chezmoi_conflicts.explain(['.bashrc'], diff=lambda p: diff, lookup=lambda p: 'dot_bashrc',
                                            readable=lambda p: True)
        self.assertIn('-export PATH=$HOME/bin:$PATH', message)
        self.assertNotIn('sk-abcdef', message)
        self.assertNotIn('ghp_abcdef', message)
        self.assertEqual(message.count('+(line hidden: it looks like it holds a secret)'), 2)
        message = chezmoi_conflicts.explain(['.netrc'], diff=lambda p: '+machine x password hunter2\n',
                                            lookup=lambda p: 'dot_netrc.tmpl', readable=lambda p: True)
        self.assertNotIn('hunter2', message)
        self.assertIn('Built from a template', message)

    def test_explain_shows_contents_only_for_plain_dotfiles(self):
        secret_diff = lambda p: '+opaque-credential-without-a-label\n'
        for source, reason in (('private_dot_netrc', 'A private file'),
                               ('', "Couldn't tell how your dotfiles build it")):
            with self.subTest(source=source):
                message = chezmoi_conflicts.explain(['.netrc'], diff=secret_diff, lookup=lambda p: source)
                self.assertNotIn('opaque-credential', message)
                self.assertIn(reason, message)
                self.assertIn('chezmoi diff ~/.netrc', message)

    def test_a_file_only_you_can_read_is_never_shown_even_with_a_plain_source(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            secret = Path(home) / '.apikey'
            secret.write_text('opaque\n')
            secret.chmod(0o600)
            with mock.patch.dict('os.environ', {'HOME': home}):
                message = chezmoi_conflicts.explain(['.apikey'], diff=lambda p: '+opaque-unlabelled-value\n',
                                                    lookup=lambda p: 'dot_apikey')
                self.assertNotIn('opaque-unlabelled-value', message)
                self.assertIn('A private file', message)
                secret.chmod(0o644)
                Path(home).chmod(0o700)  # Readable file in a private folder: still private.
                self.assertNotIn('opaque-unlabelled-value', chezmoi_conflicts.explain(
                    ['.apikey'], diff=lambda p: '+opaque-unlabelled-value\n', lookup=lambda p: 'dot_apikey'))
                Path(home).chmod(0o755)  # Readable all the way down: showing it reveals nothing new.
                readable_all_the_way = all(os.stat(f).st_mode & 0o001 for f in Path(home).parents)
                shown = 'opaque-unlabelled-value' in chezmoi_conflicts.explain(
                    ['.apikey'], diff=lambda p: '+opaque-unlabelled-value\n', lookup=lambda p: 'dot_apikey')
                self.assertEqual(shown, readable_all_the_way)

    def test_explain_reports_permission_only_and_long_changes(self):
        mode_only = 'diff --git a/x b/x\nold mode 040755\nnew mode 040775\n'
        long_diff = ''.join(f'+line {n}\n' for n in range(100))
        diffs = {'.config/systemd/user': mode_only, '.big': long_diff, '.gone': None}
        message = chezmoi_conflicts.explain(list(diffs), diff=diffs.get, lookup=lambda p: 'dot_x',
                                            readable=lambda p: True)
        self.assertIn('(Only its permissions differ.)', message)
        self.assertIn('+line 39', message)
        self.assertNotIn('+line 40', message)
        self.assertIn('and 60 more lines', message)
        self.assertIn("Couldn't show the difference. See it with: chezmoi diff ~/.gone", message)

    def test_skip_captured_leaves_only_captured_mise_files_out_of_the_report(self):
        status = ('MM .claude/projects/-home-me-repo/memory/MEMORY.md\n'
                  'MM .codex/memories/memory_summary.md\n'
                  'MM .codex/memories_v2/memory_summary.md\n'
                  'MM .config/mise/locks/npm-tool/1.0.0/package.json\n'
                  'MM .bashrc\n')
        home = Path('/home/me')
        plan = [home / '.config/mise/locks/npm-tool/1.0.0']
        with mock.patch('sys.stdin', io.StringIO(status)), redirect_stdout(io.StringIO()) as out, \
                mock.patch.dict('os.environ', {'HOME': str(home)}), \
                mock.patch.object(chezmoi_conflicts, '_CAPTURE_PLAN', plan), \
                mock.patch.object(chezmoi_conflicts, 'prompting', side_effect=lambda paths: paths):
            chezmoi_conflicts.main(['--skip-captured'])
        self.assertEqual(out.getvalue().splitlines(), [
            '.claude/projects/-home-me-repo/memory/MEMORY.md',
            '.codex/memories/memory_summary.md',
            '.codex/memories_v2/memory_summary.md',
            '.bashrc',
        ])

    def test_a_change_in_a_capture_area_that_capture_skips_is_still_reported(self):
        # A permissions-only change to a Mise lock folder: in the area, but not captured.
        home = Path('/home/me')
        lock_dir = '.config/mise/locks/npm-tool/1.0.0'
        with mock.patch.dict('os.environ', {'HOME': str(home)}):
            self.assertFalse(chezmoi_conflicts.captured(lock_dir, plan=[]))
            lock = f'{lock_dir}/package.json'
            self.assertTrue(chezmoi_conflicts.captured(lock, plan=[home / lock]))

    def test_explain_flag_prints_nothing_without_conflicts(self):
        with mock.patch('sys.stdin', io.StringIO(' M .bashrc\n')), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(chezmoi_conflicts.main(['--explain']), 0)
        self.assertEqual(out.getvalue(), '')
        with self.assertRaises(SystemExit):
            chezmoi_conflicts.main(['--bogus'])

if __name__ == '__main__':
    unittest.main()
