"""Run the Synology Drive install decision with real Ansible (check mode) and a fake dpkg-query."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / 'ansible/roles/desktop_apps/tasks/vendor_apps.yml'
PLAYBOOK = '''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    pinned_downloads:
      synology: {{deb_version: "4.0.2-17889", url: "http://127.0.0.1:9/x.deb", sha256: "{sha}"}}
  tasks:
    - name: Run the vendor app tasks
      ansible.builtin.import_tasks: "{tasks}"
'''


@unittest.skipUnless(shutil.which('ansible-playbook') and shutil.which('dpkg'), 'needs ansible-playbook and dpkg')
class VendorDebTests(unittest.TestCase):
    def plan(self, installed, state='install ok installed'):
        temp = tempfile.TemporaryDirectory(prefix='pop-deb-test-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        status = f'{state}|{installed}' if installed else ''
        (bin_dir / 'dpkg-query').write_text(f"#!/bin/sh\nprintf '%s' '{status}'\n[ -n '{status}' ]\n")
        (bin_dir / 'dpkg-query').chmod(0o755)
        playbook = root / 'playbook.yml'
        playbook.write_text(PLAYBOOK.format(sha='0' * 64, tasks=TASKS))
        env = dict(os.environ, HOME=str(root), PATH=f'{bin_dir}:{os.environ["PATH"]}',
                   ANSIBLE_ROLES_PATH=str(REPO / 'ansible/roles'),
                   ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                   ANSIBLE_NOCOLOR='1')
        result = subprocess.run(['ansible-playbook', '--check', '--tags', 'synology', str(playbook)],
                                env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_missing_or_older_package_is_installed(self):
        self.assertIn('Would install Synology Drive 4.0.2-17889', self.plan(installed=''))
        self.assertIn('Would install Synology Drive 4.0.2-17889', self.plan(installed='3.5.0-16084'))

    def test_newer_package_is_kept_not_downgraded(self):
        out = self.plan(installed='4.1.0-18000')
        self.assertIn('Keeping Synology Drive 4.1.0-18000', out)
        self.assertNotIn('Would install', out)

    def test_a_held_newer_package_counts_as_installed(self):
        out = self.plan(installed='4.1.0-18000', state='hold ok installed')
        self.assertIn('Keeping Synology Drive 4.1.0-18000', out)
        self.assertNotIn('Would install', out)

    def test_pinned_package_is_left_alone(self):
        out = self.plan(installed='4.0.2-17889')
        self.assertNotIn('Would install', out)
        self.assertNotIn('Keeping', out)


if __name__ == '__main__':
    unittest.main()
