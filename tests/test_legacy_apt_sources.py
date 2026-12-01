"""Run the playbook's legacy APT source cleanup with real Ansible on scratch files."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
class LegacyAptSourceTests(unittest.TestCase):
    def test_a_legacy_source_is_removed_only_once_its_replacement_exists(self):
        play = yaml.safe_load((REPO / 'ansible/playbook.yml').read_text())[0]
        tasks = [t for t in play['pre_tasks'] if 'legacy' in t['name'].lower()]
        for task in tasks:
            task.pop('become', None)  # Scratch files: no sudo needed.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'google-chrome.list').write_text('deb chrome\n')      # Only source so far: keep.
            (root / 'brave-browser-release.list').write_text('deb brave\n')  # Replaced: remove.
            (root / 'pop-brave-browser.sources').write_text('Types: deb\n')
            sources = [{'legacy': str(root / 'google-chrome.list'), 'replacement': str(root / 'pop-google-chrome.sources')},
                       {'legacy': str(root / 'brave-browser-release.list'),
                        'replacement': str(root / 'pop-brave-browser.sources')}]
            playbook = root / 'play.yml'
            playbook.write_text(yaml.safe_dump([{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                                                 'vars': {'legacy_apt_sources': sources}, 'tasks': tasks}]))
            env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false')
            result = subprocess.run(['ansible-playbook', str(playbook)], env=env, capture_output=True, text=True,
                                    timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((root / 'google-chrome.list').exists())
            self.assertFalse((root / 'brave-browser-release.list').exists())


if __name__ == '__main__':
    unittest.main()
