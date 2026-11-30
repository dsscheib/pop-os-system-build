"""Run the Neovim post-sync tasks with real Ansible and a fake nvim."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / 'ansible/roles/workstation/tasks/nvim_post_sync.yml'
PLAYBOOK = '''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{home}"
    workstation_local_bin: "{home}/.local/bin"
    workstation_path: "{home}/bin:/usr/bin:/bin"
    workstation_nvim_restored_file: "{home}/state/nvim-restored-lazy-lock.sha256"
    workstation_nvim_sync_result: {{merged: false}}
    workstation_nvim_lazy_stat: {{stat: {{exists: true}}}}
    workstation_nvim_lock_stat: {{stat: {{exists: true, checksum: "new-lock-sum"}}}}
    workstation_nvim_restore_needed: true
  tasks:
    - name: Run the post-sync tasks
      ansible.builtin.include_tasks: "{tasks}"
'''


@unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
class NvimPostSyncTests(unittest.TestCase):
    def run_post_sync(self, restore_exit):
        temp = tempfile.TemporaryDirectory(prefix='pop-nvim-test-')
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        bin_dir = home / 'bin'
        bin_dir.mkdir()
        log = home / 'nvim.log'
        (bin_dir / 'nvim').write_text(
            f'#!/bin/sh\necho "$*" >> {log}\ncase "$*" in *restore*) exit {restore_exit};; esac\nexit 0\n')
        (bin_dir / 'nvim').chmod(0o755)
        playbook = home / 'playbook.yml'
        playbook.write_text(PLAYBOOK.format(home=home, tasks=TASKS))
        env = dict(os.environ, HOME=str(home), PATH=f'{bin_dir}:{os.environ["PATH"]}',
                   ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                   ANSIBLE_NOCOLOR='1')
        result = subprocess.run(['ansible-playbook', str(playbook)], env=env, capture_output=True,
                                text=True, timeout=300)
        return result, home / 'state/nvim-restored-lazy-lock.sha256', log

    def test_a_successful_restore_is_recorded(self):
        result, record, log = self.run_post_sync(restore_exit=0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Lazy! restore', log.read_text())
        self.assertEqual(record.read_text(), 'new-lock-sum\n')

    def test_a_failed_restore_is_not_recorded_so_it_is_retried(self):
        result, record, log = self.run_post_sync(restore_exit=1)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)  # Warns, doesn't stop apply.
        self.assertIn('Neovim post-sync step failed', result.stdout)
        self.assertFalse(record.exists())


if __name__ == '__main__':
    unittest.main()
