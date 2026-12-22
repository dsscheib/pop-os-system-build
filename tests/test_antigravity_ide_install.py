"""Tests for the Antigravity IDE Ansible tasks using a synthetic local tarball."""
import hashlib
import http.server
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / 'ansible/roles/ai_agents/tasks/antigravity_ide.yml'
IDE_VERSION = '2.10.0-123456'


def make_ide_tar_gz():
    """Build an in-memory tarball matching the Antigravity IDE Linux layout."""
    buf = io.BytesIO()
    files = {
        'Antigravity IDE/antigravity-ide': (b'#!/bin/sh\nexit 0\n', 0o755),
        'Antigravity IDE/bin/antigravity-ide': (
            b'#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n',
            0o755,
        ),
        'Antigravity IDE/resources/app/resources/linux/code.png': (b'\x89PNG\r\n\x1a\n', 0o644),
    }
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name, (payload, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = mode
            tar.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


class _ArchiveHandler(http.server.BaseHTTPRequestHandler):
    payload = b''
    requests = []

    def do_GET(self):
        self.__class__.requests.append(self.path)
        self.send_response(200)
        self.send_header('Content-Type', 'application/gzip')
        self.send_header('Content-Length', str(len(self.__class__.payload)))
        self.end_headers()
        self.wfile.write(self.__class__.payload)

    def log_message(self, _format, *_args):
        pass


@unittest.skipUnless(
    shutil.which('ansible-playbook') and shutil.which('desktop-file-validate'),
    'needs ansible-playbook and desktop-file-validate',
)
class AntigravityIdeAnsibleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pop-agy-ide-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.archive = make_ide_tar_gz()
        self.sha256 = hashlib.sha256(self.archive).hexdigest()

        handler = type('IdeArchiveHandler', (_ArchiveHandler,), {'payload': self.archive, 'requests': []})
        self.handler = handler
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_address[1]
        self.url = f'http://127.0.0.1:{port}/Antigravity%20IDE.tar.gz'

    def run_playbook(self, content, check=False, skip_tags=None):
        playbook = self.root / 'playbook.yml'
        playbook.write_text(content)
        env = dict(
            os.environ,
            HOME=str(self.home),
            ANSIBLE_ROLES_PATH=str(REPO / 'ansible/roles'),
            ANSIBLE_LOCALHOST_WARNING='false',
            ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
            ANSIBLE_NOCOLOR='1',
        )
        cmd = ['ansible-playbook', str(playbook)]
        if check:
            cmd.append('--check')
        if skip_tags:
            cmd.extend(['--skip-tags', skip_tags])
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)

    def task_playbook(self):
        return f'''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{self.home}"
    workstation_local_bin: "{self.home}/.local/bin"
    repo_root: "{REPO}"
    pinned_downloads:
      antigravity_ide:
        version: "{IDE_VERSION}"
        url: "{self.url}"
        sha256: "{self.sha256}"
  handlers:
    - name: Refresh ai_agents desktop applications database
      ansible.builtin.command:
        argv:
          - /bin/true
      changed_when: true
  tasks:
    - name: Run Antigravity IDE tasks
      ansible.builtin.import_tasks: "{TASKS}"
'''

    def role_playbook(self, install_antigravity):
        return f'''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{self.home}"
    workstation_local_bin: "{self.home}/.local/bin"
    repo_root: "{REPO}"
    install_claude_code: false
    install_antigravity: {str(install_antigravity).lower()}
    install_codex: false
    install_copilot: false
    pinned_downloads:
      antigravity_ide:
        version: "{IDE_VERSION}"
        url: "{self.url}"
        sha256: "{self.sha256}"
  roles:
    - role: ai_agents
'''

    def test_check_mode_on_fresh_home_reports_drift_without_writing(self):
        result = self.run_playbook(self.task_playbook(), check=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'Would download and install Antigravity IDE {IDE_VERSION}', result.stdout)
        self.assertEqual(self.handler.requests, [])
        self.assertFalse((self.home / 'Applications').exists())
        self.assertFalse((self.home / '.local/bin/antigravity-ide').exists())
        self.assertFalse((self.home / '.local/share/applications/antigravity-ide.desktop').exists())

    def test_installs_links_wraps_validates_prunes_and_is_idempotent(self):
        (self.home / '.local/bin').mkdir(parents=True)
        versions_dir = self.home / 'Applications/.antigravity-ide.versions'
        old_dir = versions_dir / '2.9.0-000001'
        old_dir.mkdir(parents=True)

        result = self.run_playbook(self.task_playbook())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.handler.requests), 1)

        install_dir = versions_dir / IDE_VERSION
        link = self.home / 'Applications/antigravity-ide'
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), install_dir.resolve())
        self.assertFalse(old_dir.exists())
        self.assertEqual([p.name for p in versions_dir.iterdir()], [IDE_VERSION])

        wrapper = self.home / '.local/bin/antigravity-ide'
        out = subprocess.run([wrapper, 'two words', '--flag'], capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.splitlines(), ['two words', '--flag'])

        desktop = self.home / '.local/share/applications/antigravity-ide.desktop'
        self.assertTrue(desktop.is_file())
        val = subprocess.run(['desktop-file-validate', str(desktop)], capture_output=True, text=True)
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

        for check in (True, False):
            again = self.run_playbook(self.task_playbook(), check=check)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertIn('changed=0', again.stdout)
        self.assertEqual(len(self.handler.requests), 1)

    def test_role_toggle_false_skips_cli_and_ide(self):
        result = self.run_playbook(self.role_playbook(install_antigravity=False))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('changed=0', result.stdout)
        self.assertEqual(self.handler.requests, [])
        self.assertFalse((self.home / '.local/bin/agy').exists())
        self.assertFalse((self.home / '.local/bin/antigravity-ide').exists())
        self.assertFalse((self.home / 'Applications').exists())

    def test_skip_tags_desktop_gui_skips_ide_and_keeps_cli(self):
        agy_base = self.home / '.local/share/pop-workstation'
        agy_ver = agy_base / '.antigravity-cli.versions/1.5.30'
        agy_ver.mkdir(parents=True)
        agy_bin = agy_ver / 'antigravity'
        agy_bin.write_text('#!/bin/sh\necho 1.5.30\n')
        agy_bin.chmod(0o755)
        (agy_base / 'antigravity-cli').symlink_to(agy_ver)

        result = self.run_playbook(self.role_playbook(install_antigravity=True), skip_tags='desktop_gui')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.handler.requests, [])
        self.assertTrue((self.home / '.local/bin/agy').is_file())
        self.assertFalse((self.home / '.local/bin/antigravity-ide').exists())
        self.assertFalse((self.home / 'Applications/antigravity-ide').exists())


if __name__ == '__main__':
    unittest.main()
