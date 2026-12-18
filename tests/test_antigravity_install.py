"""Tests for scripts/antigravity_install.py and the Antigravity CLI Ansible tasks.

Antigravity CLI is rolling: a fresh install fetches the latest manifest over
HTTPS (verifying its SHA-512), and once a working binary is in place, `apply`
leaves it alone so `agy update` keeps it current without rolling back.
"""
import hashlib
import http.client
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / 'ansible/roles/ai_agents/tasks/antigravity.yml'
sys.path.insert(0, str(REPO / 'scripts'))
agy_install = importlib.import_module('antigravity_install')

PLAYBOOK = '''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{home}"
    workstation_local_bin: "{home}/.local/bin"
    repo_root: "{repo}"
    ai_agents_agy_manifest_url: "{manifest_url}"
  tasks:
    - name: Run the Antigravity tasks
      ansible.builtin.include_tasks: "{tasks}"
'''


def make_tar_gz(binary_script):
    """Build an in-memory .tar.gz containing an executable `antigravity` script."""
    buf = io.BytesIO()
    payload = binary_script.encode('utf-8')
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        info = tarfile.TarInfo('antigravity')
        info.size = len(payload)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


class FakeResponse:
    def __init__(self, url, body):
        self._url = url
        self._stream = io.BytesIO(body)

    def geturl(self):
        return self._url

    def read(self, size=-1):
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeOpener:
    def __init__(self, responses):
        self._responses = responses

    def open(self, req, timeout=None):
        url = req.full_url
        if url not in self._responses:
            raise AssertionError(f'Unexpected URL requested: {url}')
        final_url, body = self._responses[url]
        return FakeResponse(final_url, body)


class AntigravityInstallHelperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pop-agy-helper-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.versions = self.root / '.antigravity-cli.versions'
        self.link = self.root / 'antigravity-cli'

    def test_fetch_manifest_parses_and_validates_fields(self):
        manifest_url = 'https://example.com/manifests/linux_amd64.json'
        archive_url = 'https://example.com/releases/1.6.2/cli_linux_x64.tar.gz'
        sha512 = 'ABCDEF' + '0' * 122
        opener = FakeOpener({
            manifest_url: (manifest_url, json.dumps({
                'version': ' 1.6.2 ',
                'url': f' {archive_url} ',
                'sha512': f' {sha512} ',
            }).encode()),
        })
        result = agy_install.fetch_manifest(manifest_url, opener=opener)
        self.assertEqual(result, {
            'version': '1.6.2',
            'url': archive_url,
            'sha512': sha512.lower(),
        })

        bad_cases = [
            {'version': '', 'url': archive_url, 'sha512': sha512},
            {'version': '../escape', 'url': archive_url, 'sha512': sha512},
            {'version': '1.6.2/extra', 'url': archive_url, 'sha512': sha512},
            {'version': '1.6.2', 'url': 'http://example.com/insecure.tar.gz', 'sha512': sha512},
            {'version': '1.6.2', 'url': archive_url, 'sha512': 'not-a-sha512'},
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad):
                bad_opener = FakeOpener({manifest_url: (manifest_url, json.dumps(bad).encode())})
                with self.assertRaises((RuntimeError, ValueError)):
                    agy_install.fetch_manifest(manifest_url, opener=bad_opener)

    def test_rejects_non_https_urls_and_redirects(self):
        with self.assertRaises(ValueError):
            agy_install.fetch_manifest('http://example.com/manifest.json')

        handler = agy_install._HttpsOnlyRedirectHandler()
        req = agy_install._request('https://example.com/start')
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, 'Found', {}, 'http://insecure.example.com/next')
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, 'Found', {}, 'file:///etc/passwd')

        handler.parent = mock.MagicMock()
        headers = http.client.HTTPMessage()
        headers['Location'] = 'http://insecure.example.com/next'
        with self.assertRaises(ValueError):
            handler.http_error_302(req, mock.MagicMock(), 302, 'Found', headers)
        handler.parent.open.assert_not_called()

    def test_install_latest_verifies_sha512_extracts_and_links(self):
        archive = make_tar_gz('#!/bin/sh\necho 1.6.2\n')
        sha512 = hashlib.sha512(archive).hexdigest()
        manifest_url = 'https://example.com/manifests/linux_amd64.json'
        archive_url = 'https://example.com/releases/1.6.2/cli_linux_x64.tar.gz'
        opener = FakeOpener({
            manifest_url: (manifest_url, json.dumps({
                'version': '1.6.2', 'url': archive_url, 'sha512': sha512,
            }).encode()),
            archive_url: (archive_url, archive),
        })
        version = agy_install.install_latest(self.versions, self.link, manifest_url=manifest_url, opener=opener)
        self.assertEqual(version, '1.6.2')
        self.assertEqual(self.link.resolve(), (self.versions / '1.6.2').resolve())
        out = subprocess.run([self.link / 'antigravity', '--version'], capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), '1.6.2')
        self.assertEqual([p.name for p in self.versions.iterdir()], ['1.6.2'])

    def test_install_latest_rejects_sha512_mismatch_and_preserves_existing_link(self):
        existing = self.versions / '1.5.0'
        existing.mkdir(parents=True)
        (existing / 'antigravity').write_text('#!/bin/sh\necho 1.5.0\n')
        (existing / 'antigravity').chmod(0o755)
        self.link.symlink_to(existing)

        archive = make_tar_gz('#!/bin/sh\necho 1.6.2\n')
        manifest_url = 'https://example.com/manifests/linux_amd64.json'
        archive_url = 'https://example.com/releases/1.6.2/cli_linux_x64.tar.gz'
        opener = FakeOpener({
            manifest_url: (manifest_url, json.dumps({
                'version': '1.6.2', 'url': archive_url, 'sha512': '0' * 128,
            }).encode()),
            archive_url: (archive_url, archive),
        })
        with self.assertRaisesRegex(RuntimeError, 'SHA-512 mismatch'):
            agy_install.install_latest(self.versions, self.link, manifest_url=manifest_url, opener=opener)
        self.assertEqual(self.link.resolve(), existing.resolve())
        self.assertEqual([p.name for p in self.versions.iterdir()], ['1.5.0'])

    def test_install_latest_rejects_broken_binary_without_replacing_working_link(self):
        existing = self.versions / '1.5.0'
        existing.mkdir(parents=True)
        (existing / 'antigravity').write_text('#!/bin/sh\necho 1.5.0\n')
        (existing / 'antigravity').chmod(0o755)
        self.link.symlink_to(existing)

        archive = make_tar_gz('#!/bin/sh\nexit 1\n')
        sha512 = hashlib.sha512(archive).hexdigest()
        manifest_url = 'https://example.com/manifests/linux_amd64.json'
        archive_url = 'https://example.com/releases/1.6.2/cli_linux_x64.tar.gz'
        opener = FakeOpener({
            manifest_url: (manifest_url, json.dumps({
                'version': '1.6.2', 'url': archive_url, 'sha512': sha512,
            }).encode()),
            archive_url: (archive_url, archive),
        })
        with self.assertRaisesRegex(RuntimeError, 'failed --version'):
            agy_install.install_latest(self.versions, self.link, manifest_url=manifest_url, opener=opener)
        self.assertEqual(self.link.resolve(), existing.resolve())
        self.assertEqual([p.name for p in self.versions.iterdir()], ['1.5.0'])


@unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
class AntigravityAnsibleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pop-agy-test-')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / 'home'
        (self.home / '.local/bin').mkdir(parents=True)
        self.base = self.home / '.local/share/pop-workstation'
        self.versions = self.base / '.antigravity-cli.versions'
        self.link = self.base / 'antigravity-cli'

    def install(self, folder, reports, exit_code=0):
        """Put an agy binary that reports version `reports` in versions/`folder`."""
        binary = self.versions / folder / 'antigravity'
        binary.parent.mkdir(parents=True)
        binary.write_text(f'#!/bin/sh\necho {reports}\nexit {exit_code}\n')
        binary.chmod(0o755)

    def activate(self, folder):
        self.link.symlink_to(self.versions / folder)

    def apply(self, check=False, manifest_url='http://127.0.0.1:9/manifest.json'):
        playbook = self.home.parent / 'playbook.yml'
        playbook.write_text(PLAYBOOK.format(
            home=self.home, repo=REPO, tasks=TASKS, manifest_url=manifest_url,
        ))
        env = dict(os.environ, HOME=str(self.home), ANSIBLE_ROLES_PATH=str(REPO / 'ansible/roles'),
                   ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                   ANSIBLE_NOCOLOR='1')
        cmd = ['ansible-playbook', str(playbook)]
        if check:
            cmd.append('--check')
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)

    def folders(self):
        return sorted(p.name for p in self.versions.iterdir() if not p.name.startswith('.'))

    def test_keeps_existing_working_version_offline_and_prunes_older_ones(self):
        self.install('1.4.0', '1.4.0')
        self.install('1.5.20', '1.6.5')  # Self-updated in place.
        self.activate('1.5.20')
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.link.resolve(), self.versions / '1.5.20')
        self.assertEqual(self.folders(), ['1.5.20'])
        agy = subprocess.run([self.home / '.local/bin/agy', '--version'], capture_output=True, text=True, check=True)
        self.assertEqual(agy.stdout.strip(), '1.6.5')

        # Second pass (both --check and apply) must report zero changes.
        for check in (True, False):
            again = self.apply(check=check)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertIn('changed=0', again.stdout)

    def test_check_mode_reports_drift_without_downloading_when_absent(self):
        result = self.apply(check=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Would download and install latest Antigravity CLI', result.stdout)
        self.assertFalse(self.link.exists())

    def test_broken_active_binary_triggers_reinstall_and_preserves_state_on_failure(self):
        self.install('1.5.20', 'broken', exit_code=1)
        self.activate('1.5.20')
        # Non-HTTPS manifest URL is rejected immediately without hitting the network.
        result = self.apply(manifest_url='http://127.0.0.1:9/manifest.json')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Download and install latest Antigravity CLI when absent or broken', result.stdout)
        self.assertIn('Refusing non-HTTPS URL', result.stdout + result.stderr)
        self.assertEqual(self.link.resolve(), self.versions / '1.5.20')
        self.assertEqual(self.folders(), ['1.5.20'])


if __name__ == '__main__':
    unittest.main()
