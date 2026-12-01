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
        tasks = [t for t in play['pre_tasks'] if 'legacy' in t['name'].lower() or 'duplicate' in t['name'].lower()]
        for task in tasks:
            task.pop('become', None)  # Scratch files: no sudo needed.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        stanza = 'Types: deb\nURIs: https://{host}/\nSuites: stable\nComponents: main\nSigned-By: /k.asc\n'
        files = {
            # No replacement yet: keep.
            'google-chrome.list': 'deb https://dl.google.com/linux/chrome/deb/ stable main\n',
            # Complete, enabled replacement for the same server: remove.
            'brave-browser-release.list': 'deb https://brave.example/ stable main\n',
            'pop-brave-browser.sources': stanza.format(host='brave.example'),
            # Replacement disabled: keep.
            'vscode.list': 'deb https://code.example/repos/code stable main\n',
            'vscode.sources': stanza.format(host='code.example') + 'Enabled: no\n',
            # Replacement truncated (no Components or Signed-By): keep.
            'mozilla.list': 'deb https://mozilla.example/apt mozilla main\n',
            'mozilla.sources': 'Types: deb\nURIs: https://mozilla.example/apt\nSuites: mozilla\n',
            # Replacement for a different server: keep.
            'llvm.list': 'deb https://apt.llvm.example/ noble main\n',
            'llvm.sources': stanza.format(host='somewhere-else.example'),
            # Same server, different repository path: keep.
            'kicad.list': 'deb https://ppa.example/kicad/kicad-10/ubuntu noble main\n',
            'kicad.sources': stanza.format(host='ppa.example/kicad/kicad-9/ubuntu'),
        }
        for name, text in files.items():
            (root / name).write_text(text)
        sources = [
            {'legacy': str(root / 'google-chrome.list'), 'replacement': str(root / 'pop-google-chrome.sources'),
             'tags': ['browsers', 'chrome']},
            {'legacy': str(root / 'brave-browser-release.list'), 'replacement': str(root / 'pop-brave-browser.sources'),
             'tags': ['browsers', 'brave']},
            {'legacy': str(root / 'vscode.list'), 'replacement': str(root / 'vscode.sources'),
             'tags': ['desktop_apps', 'desktop_gui', 'vscode']},
            {'legacy': str(root / 'mozilla.list'), 'replacement': str(root / 'mozilla.sources'),
             'tags': ['browsers', 'firefox']},
            {'legacy': str(root / 'llvm.list'), 'replacement': str(root / 'llvm.sources'),
             'tags': ['toolchains', 'llvm']},
            {'legacy': str(root / 'kicad.list'), 'replacement': str(root / 'kicad.sources'),
             'tags': ['desktop_apps', 'desktop_gui', 'kicad']},
        ]
        playbook = root / 'play.yml'
        playbook.write_text(yaml.safe_dump([{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                                             'vars': {'legacy_apt_sources': sources, 'repo_root': str(REPO)},
                                             'tasks': tasks}]))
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
        self.assertTrue((root / 'mozilla.list').exists())
        self.assertTrue((root / 'llvm.list').exists())
        self.assertTrue((root / 'kicad.list').exists())

    def test_an_unrelated_role_run_touches_no_sources(self):
        root = self.run_cleanup('--tags', 'completions')
        self.assertTrue((root / 'brave-browser-release.list').exists())
        root = self.run_cleanup('--tags', 'brave')
        self.assertFalse((root / 'brave-browser-release.list').exists())


if __name__ == '__main__':
    unittest.main()
