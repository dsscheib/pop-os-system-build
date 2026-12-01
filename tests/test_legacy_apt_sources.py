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
    def run_cleanup(self, *args):
        play = yaml.safe_load((REPO / 'ansible/playbook.yml').read_text())[0]
        tasks = [t for t in play['pre_tasks'] if 'legacy' in t['name'].lower()]
        for task in tasks:
            task.pop('become', None)  # Scratch files: no sudo needed.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        files = {
            'google-chrome.list': 'deb chrome\n',                 # No replacement yet: keep.
            'brave-browser-release.list': 'deb brave\n',          # Usable replacement: remove.
            'pop-brave-browser.sources': 'Types: deb\nURIs: https://brave.example/\nSuites: stable\n',
            'vscode.list': 'deb code\n',                          # Replacement disabled: keep.
            'vscode.sources': 'Types: deb\nURIs: https://code.example/\nEnabled: no\n',
        }
        for name, text in files.items():
            (root / name).write_text(text)
        sources = [
            {'legacy': str(root / 'google-chrome.list'), 'replacement': str(root / 'pop-google-chrome.sources'),
             'tags': ['browsers', 'chrome']},
            {'legacy': str(root / 'brave-browser-release.list'), 'replacement': str(root / 'pop-brave-browser.sources'),
             'tags': ['browsers', 'brave']},
            {'legacy': str(root / 'vscode.list'), 'replacement': str(root / 'vscode.sources'),
             'tags': ['desktop_apps', 'vscode']},
        ]
        playbook = root / 'play.yml'
        playbook.write_text(yaml.safe_dump([{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                                             'vars': {'legacy_apt_sources': sources}, 'tasks': tasks}]))
        env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false')
        result = subprocess.run(['ansible-playbook', str(playbook), *args], env=env, capture_output=True, text=True,
                                timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return root

    def test_only_duplicates_with_a_usable_replacement_are_removed(self):
        root = self.run_cleanup()
        self.assertTrue((root / 'google-chrome.list').exists())
        self.assertFalse((root / 'brave-browser-release.list').exists())
        self.assertTrue((root / 'vscode.list').exists())

    def test_an_unrelated_role_run_touches_no_sources(self):
        root = self.run_cleanup('--tags', 'completions')
        self.assertTrue((root / 'brave-browser-release.list').exists())
        root = self.run_cleanup('--tags', 'brave')
        self.assertFalse((root / 'brave-browser-release.list').exists())


if __name__ == '__main__':
    unittest.main()
