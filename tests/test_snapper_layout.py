"""Run the Snapper layout preflight with real Ansible and a fake findmnt."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
LAYOUT = REPO / 'ansible/roles/snapper/tasks/layout.yml'
PLAYBOOK = '''- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Run the layout preflight
      ansible.builtin.include_tasks: "{layout}"
'''


class SnapperLayoutTests(unittest.TestCase):
    def test_playbook_checks_the_layout_before_any_role(self):
        play = yaml.safe_load((REPO / 'ansible/playbook.yml').read_text())[0]
        preflight = [t for t in play['pre_tasks'] if t.get('ansible.builtin.include_role', {}).get('tasks_from') == 'layout.yml']
        self.assertEqual(len(preflight), 1)
        self.assertIn('always', preflight[0]['tags'])
        self.assertEqual(preflight[0]['when'], [
            'enable_snapper | bool',
            "'snapper' not in ansible_skip_tags",
            "'all' in ansible_run_tags or 'snapper' in ansible_run_tags or 'tagged' in ansible_run_tags",
        ])
        main = yaml.safe_load((REPO / 'ansible/roles/snapper/tasks/main.yml').read_text())
        self.assertNotIn('Verify @ and @snapshots Btrfs mount layout', [t['name'] for t in main])

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
    def test_missing_snapshot_mount_stops_with_an_explanation(self):
        with tempfile.TemporaryDirectory(prefix='pop-snapper-test-') as temp:
            root = Path(temp)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            # / is ext4 and /.snapshots isn't mounted: findmnt prints nothing and exits 1 for it.
            (bin_dir / 'findmnt').write_text(
                '#!/bin/sh\n'
                'for last; do :; done\n'
                'case "$*" in *FSTYPE*) [ "$last" = / ] && echo ext4 && exit 0;; esac\n'
                '[ "$last" = / ] && echo /dev/sda2 && exit 0\n'
                'exit 1\n')
            (bin_dir / 'findmnt').chmod(0o755)
            playbook = root / 'playbook.yml'
            playbook.write_text(PLAYBOOK.format(layout=LAYOUT))
            env = dict(os.environ, HOME=str(root), PATH=f'{bin_dir}:{os.environ["PATH"]}',
                       ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                       ANSIBLE_NOCOLOR='1')
            result = subprocess.run(['ansible-playbook', str(playbook)], env=env, capture_output=True,
                                    text=True, timeout=300)
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Nothing has been changed yet', output)
        self.assertIn('enable_snapper: false', output)


    @unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
    def test_preflight_runs_only_when_the_snapper_role_would(self):
        play = yaml.safe_load((REPO / 'ansible/playbook.yml').read_text())[0]
        when = next(t['when'] for t in play['pre_tasks']
                    if t.get('ansible.builtin.include_role', {}).get('tasks_from') == 'layout.yml')
        probe = yaml.safe_dump([{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                                 'vars': {'enable_snapper': True},
                                 'tasks': [{'name': 'Preflight', 'ansible.builtin.debug': {'msg': 'PREFLIGHT RAN'},
                                            'when': when, 'tags': ['always']}]}])
        with tempfile.TemporaryDirectory() as temp:
            playbook = Path(temp) / 'probe.yml'
            playbook.write_text(probe)
            env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                       ANSIBLE_NOCOLOR='1')
            for args, runs in (([], True), (['--tags', 'snapper'], True), (['--tags', 'tagged'], True),
                               (['--skip-tags', 'snapper,systemd_live'], False), (['--tags', 'browsers'], False)):
                with self.subTest(args=args):
                    result = subprocess.run(['ansible-playbook', str(playbook), *args], env=env,
                                            capture_output=True, text=True, timeout=120)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual('PREFLIGHT RAN' in result.stdout, runs, result.stdout)

if __name__ == '__main__':
    unittest.main()
