"""Unit tests for scripts/doctor.py, with every outside command replaced."""
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
doctor = importlib.import_module('doctor')
Problem = doctor.Problem


class DoctorTests(unittest.TestCase):
    def setUp(self):
        # Never ask the real capture script about the real home folder.
        patcher = mock.patch.object(doctor.chezmoi_conflicts, '_CAPTURE_PLAN', [])
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_returning(self, code, out):
        return mock.patch.object(doctor, 'run', return_value=(code, out))

    def test_chezmoi_files_that_would_stop_apply_are_fixes_and_waiting_ones_tips(self):
        status = 'MM .bashrc\n M .config/new\n R run_script.sh\n'
        with self.run_returning(0, status), \
                mock.patch.object(doctor.sync_status, 'dotfiles_source', return_value=Path('/src')), \
                mock.patch.object(doctor.chezmoi_conflicts, 'prompting', side_effect=lambda paths: paths):
            problems = doctor.check_chezmoi_apply()
        self.assertEqual(len(problems), 2)
        self.assertTrue(problems[0].blocking)
        self.assertIn('chezmoi apply --force ~/.bashrc', problems[0].fix)
        self.assertFalse(problems[1].blocking)
        self.assertEqual('1 dotfile change not applied yet:\n      - ~/.config/new', problems[1].summary)

    def test_captured_mise_locks_are_a_tip_pointing_at_update_not_a_force(self):
        lock = '.config/mise/locks/npm-tool/1.0.0/package.json'
        status = f'MM {lock}\nMM .bashrc\n'
        home = Path(os.environ['HOME'])
        with self.run_returning(0, status), \
                mock.patch.object(doctor.sync_status, 'dotfiles_source', return_value=Path('/src')), \
                mock.patch.object(doctor.chezmoi_conflicts, '_CAPTURE_PLAN', [home / lock]), \
                mock.patch.object(doctor.chezmoi_conflicts, 'prompting', side_effect=lambda paths: paths):
            problems = doctor.check_chezmoi_apply()
        fix, tip = problems
        self.assertTrue(fix.blocking)
        self.assertIn('~/.bashrc', fix.summary)
        self.assertFalse(tip.blocking)
        self.assertIn(f'1 Mise lockfile changed on this machine, not saved to your dotfiles yet:\n      - ~/{lock}',
                      tip.summary)
        self.assertIn('update --only dotfiles', tip.fix)
        self.assertNotIn('--force', tip.fix)

    def test_legacy_generated_memory_stops_apply_and_points_to_unmanaging(self):
        memory = '.codex/memories_v2/rollout_summaries/context.md'
        with self.run_returning(0, f'MM {memory}\n'), \
                mock.patch.object(doctor.sync_status, 'dotfiles_source', return_value=Path('/src')), \
                mock.patch.object(doctor.chezmoi_conflicts, 'prompting', side_effect=lambda paths: paths):
            (problem,) = doctor.check_chezmoi_apply()
        self.assertTrue(problem.blocking)
        self.assertIn(f'~/{memory}', problem.summary)
        self.assertEqual(problem.fix, 'Back it up and stop managing generated memory with Chezmoi; keep the home copy')

    def test_a_failed_chezmoi_status_is_not_reported_as_applied(self):
        with mock.patch.object(doctor.sync_status, 'dotfiles_source', return_value=Path('/src')), \
                self.run_returning(1, ''):
            (problem,) = doctor.check_chezmoi_apply()
        self.assertIn("Couldn't check whether your dotfiles are applied", problem.summary)
        self.assertTrue(problem.blocking)

    def test_reboot_flag_names_the_packages(self):
        with tempfile.TemporaryDirectory() as temp:
            flag = Path(temp) / 'reboot-required'
            self.assertEqual(doctor.check_reboot(flag), [])
            flag.touch()
            flag.with_name('reboot-required.pkgs').write_text('linux-base\nlinux-base\ndbus\n')
            (problem,) = doctor.check_reboot(flag)
        self.assertIn('(for dbus, linux-base)', problem.summary)

    def test_firmware_lists_only_devices_with_releases(self):
        data = {'Devices': [{'Name': 'UEFI dbx', 'Releases': [{'Version': '2'}]}, {'Name': 'SSD'}]}
        with self.run_returning(0, json.dumps(data)):
            (problem,) = doctor.check_firmware()
        self.assertIn('UEFI dbx', problem.summary)
        self.assertNotIn('SSD', problem.summary)
        with self.run_returning(None, ''), self.assertRaisesRegex(doctor.NotChecked, 'not installed'):
            doctor.check_firmware()
        with self.run_returning(0, 'not json'), self.assertRaises(doctor.NotChecked):
            doctor.check_firmware()
        with self.run_returning(1, '{"Error": {"Message": "daemon not running"}}'), self.assertRaises(doctor.NotChecked):
            doctor.check_firmware()
        with mock.patch.object(doctor.sync_status, 'dotfiles_source', return_value=None), \
                self.assertRaises(doctor.NotChecked):
            doctor.check_chezmoi_apply()

    def test_dev_tools_report_uses_mise_json(self):
        with self.run_returning(0, json.dumps({'node': {}})):
            (problem,) = doctor.check_mise_tools()
        self.assertEqual(problem.summary, '1 dev tool has newer versions: node')
        with self.run_returning(0, '{}'):
            self.assertEqual(doctor.check_mise_tools(), [])
        with self.run_returning(1, ''):
            self.assertIn("Couldn't check", doctor.check_mise_tools()[0].summary)

    def test_pins_report_updates_and_failed_lookups(self):
        rows = [(SimpleNamespace(name='uv'), '1', None, 'update available: mise run pins --bump uv'),
                (SimpleNamespace(name='llvm'), '1', None, 'check failed: timeout'),
                (SimpleNamespace(name='mise'), '1', None, 'up to date')]
        with mock.patch.object(doctor.check_pins, 'check', return_value=rows):
            problems = doctor.check_repo_pins()
        self.assertEqual([p.summary for p in problems],
                         ['1 pin has newer versions: uv', "Couldn't check llvm for newer versions"])

    def run_main(self, checks):
        out = io.StringIO()
        with mock.patch.object(doctor, 'CHECKS', checks), redirect_stdout(out):
            code = doctor.main([])
        return code, out.getvalue()

    def test_exit_code_and_output_separate_fixes_from_tips(self):
        code, out = self.run_main([('Area', 'All fine', lambda: [])])
        self.assertEqual(code, 0)
        self.assertIn('ok  All fine', out)
        self.assertIn('Everything is in order.', out)
        code, out = self.run_main([('Area', 'x', lambda: [Problem('tip text', 'do it', blocking=False)])])
        self.assertEqual(code, 0)
        self.assertIn('tip Area: tip text', out)
        code, out = self.run_main([('Area', 'x', lambda: [Problem('broken', 'mend it')])])
        self.assertEqual(code, 1)
        self.assertIn('FIX Area: broken', out)
        self.assertIn('-> mend it', out)

    def test_checks_that_cannot_run_are_never_reported_as_fine(self):
        def cannot():
            raise doctor.NotChecked('fwupdmgr gave no answer within 120 seconds')
        code, out = self.run_main([('Firmware', 'No firmware updates', cannot)])
        self.assertEqual(code, 0)
        self.assertIn('--  Firmware: not checked (fwupdmgr gave no answer', out)
        self.assertNotIn('No firmware updates', out)
        self.assertNotIn('Everything is in order', out)
        with mock.patch.object(doctor.subprocess, 'run', side_effect=doctor.subprocess.TimeoutExpired('x', 1)), \
                self.assertRaises(doctor.NotChecked):
            doctor.run('fwupdmgr')

    def test_a_crashing_check_does_not_hide_the_others(self):
        def crash():
            raise RuntimeError('boom')
        code, out = self.run_main([('A', 'x', crash), ('B', 'B is fine', lambda: [])])
        self.assertEqual(code, 0)
        self.assertIn('This check failed: boom', out)
        self.assertIn('ok  B is fine', out)


if __name__ == '__main__':
    unittest.main()
