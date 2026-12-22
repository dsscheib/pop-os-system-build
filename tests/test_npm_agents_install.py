"""Run the rolling npm AI CLI tasks with real Ansible in a scratch home folder."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / 'ansible/roles/ai_agents/tasks/npm_agents.yml'

PLAYBOOK = '''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{home}"
    workstation_local_bin: "{home}/.local/bin"
    workstation_path: "{path}"
    ai_npm_prefix: "{home}/.local/share/pop-workstation/ai-npm"
    ai_npm_packages:
      - name: "@openai/codex"
        bin: codex
      - name: "@github/copilot"
        bin: copilot
  tasks:
    - name: Run the rolling npm AI CLI tasks
      ansible.builtin.include_tasks: "{tasks}"
'''


@unittest.skipUnless(shutil.which('ansible-playbook'), 'ansible-playbook is not installed')
class NpmAgentsAnsibleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='pop-npm-agents-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / 'home'
        (self.home / '.local/bin').mkdir(parents=True)
        self.prefix = self.home / '.local/share/pop-workstation/ai-npm'
        self.stub_bin = self.root / 'stub-bin'
        self.stub_bin.mkdir()
        self.npm_log = self.root / 'npm.log'

    def install_npm_stub(self):
        npm = self.stub_bin / 'npm'
        npm.write_text(f'''#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{self.npm_log}"
prefix=""
pkgs=()
while (( $# > 0 )); do
  case "$1" in
    --prefix) prefix="$2"; shift 2 ;;
    -g|install|--no-fund|--no-audit) shift ;;
    *) pkgs+=("$1"); shift ;;
  esac
done
mkdir -p "$prefix/bin"
for pkg in "${{pkgs[@]}}"; do
  case "$pkg" in
    @openai/codex@latest) bin=codex; ver="codex-cli 9.9.9" ;;
    @github/copilot@latest) bin=copilot; ver="GitHub Copilot CLI 8.8.8" ;;
    *) echo "Unexpected package: $pkg" >&2; exit 2 ;;
  esac
  printf '#!/bin/sh\\necho "%s"\\n' "$ver" > "$prefix/bin/$bin"
  chmod 0755 "$prefix/bin/$bin"
done
''')
        npm.chmod(0o755)

    def apply(self, check=False, include_npm=True):
        # Provide standard utilities (`which`, `bash`, etc.) while controlling whether `npm` is visible.
        search_dirs = [str(self.home / '.local/bin')]
        if include_npm:
            search_dirs.append(str(self.stub_bin))
        search_dirs.extend(['/usr/bin', '/bin'])
        playbook = self.root / 'playbook.yml'
        playbook.write_text(PLAYBOOK.format(
            home=self.home, path=':'.join(search_dirs), tasks=TASKS,
        ))
        env = dict(os.environ, HOME=str(self.home), ANSIBLE_ROLES_PATH=str(REPO / 'ansible/roles'),
                   ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                   ANSIBLE_NOCOLOR='1')
        cmd = ['ansible-playbook', str(playbook)]
        if check:
            cmd.append('--check')
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)

    def npm_calls(self):
        return self.npm_log.read_text().splitlines() if self.npm_log.exists() else []

    def test_skips_cleanly_when_npm_is_absent(self):
        for check in (True, False):
            result = self.apply(check=check, include_npm=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('changed=0', result.stdout)
        self.assertFalse(self.prefix.exists())

    def test_check_mode_reports_drift_without_running_npm(self):
        self.install_npm_stub()
        result = self.apply(check=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Would install latest @openai/codex, @github/copilot', result.stdout)
        self.assertEqual(self.npm_calls(), [])

    def test_installs_missing_packages_and_is_idempotent(self):
        self.install_npm_stub()
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.npm_calls(), [
            f'install -g --prefix {self.prefix} --no-fund --no-audit @openai/codex@latest @github/copilot@latest',
        ])
        for bin_name, expected in (('codex', 'codex-cli 9.9.9'), ('copilot', 'GitHub Copilot CLI 8.8.8')):
            out = subprocess.run([self.home / '.local/bin' / bin_name, '--version'],
                                 capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), expected)

        # Second check and apply passes must make zero changes and never invoke npm again.
        for check in (True, False):
            again = self.apply(check=check)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertIn('changed=0', again.stdout)
        self.assertEqual(len(self.npm_calls()), 1)

    def test_installs_only_missing_package_when_one_is_already_present(self):
        self.install_npm_stub()
        (self.prefix / 'bin').mkdir(parents=True)
        codex = self.prefix / 'bin/codex'
        codex.write_text('#!/bin/sh\necho codex-cli 1.0.0\n')
        codex.chmod(0o755)
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.npm_calls(), [
            f'install -g --prefix {self.prefix} --no-fund --no-audit @github/copilot@latest',
        ])

    def apply_role(self, install_codex=True, install_copilot=True, tags=None):
        search_dirs = [str(self.home / '.local/bin'), str(self.stub_bin), '/usr/bin', '/bin']
        playbook = self.root / 'role-playbook.yml'
        playbook.write_text(f'''- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    workstation_home: "{self.home}"
    workstation_local_bin: "{self.home}/.local/bin"
    workstation_path: "{':'.join(search_dirs)}"
    repo_root: "{REPO}"
    install_claude_code: false
    install_antigravity: false
    install_codex: {str(install_codex).lower()}
    install_copilot: {str(install_copilot).lower()}
    ai_npm_prefix: "{self.prefix}"
    ai_codex_npm_package:
      name: "@openai/codex"
      bin: codex
    ai_copilot_npm_package:
      name: "@github/copilot"
      bin: copilot
  roles:
    - role: ai_agents
''')
        env = dict(os.environ, HOME=str(self.home), ANSIBLE_ROLES_PATH=str(REPO / 'ansible/roles'),
                   ANSIBLE_LOCALHOST_WARNING='false', ANSIBLE_INVENTORY_UNPARSED_WARNING='false',
                   ANSIBLE_NOCOLOR='1')
        cmd = ['ansible-playbook', str(playbook)]
        if tags:
            cmd.extend(['--tags', tags])
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)

    def test_role_toggle_installs_only_codex(self):
        self.install_npm_stub()
        result = self.apply_role(install_codex=True, install_copilot=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.npm_calls(), [
            f'install -g --prefix {self.prefix} --no-fund --no-audit @openai/codex@latest',
        ])
        self.assertTrue((self.home / '.local/bin/codex').is_file())
        self.assertFalse((self.home / '.local/bin/copilot').exists())

    def test_role_toggle_installs_only_copilot(self):
        self.install_npm_stub()
        result = self.apply_role(install_codex=False, install_copilot=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.npm_calls(), [
            f'install -g --prefix {self.prefix} --no-fund --no-audit @github/copilot@latest',
        ])
        self.assertTrue((self.home / '.local/bin/copilot').is_file())
        self.assertFalse((self.home / '.local/bin/codex').exists())

    def test_role_tags_select_codex_and_copilot_independently(self):
        self.install_npm_stub()
        codex_res = self.apply_role(install_codex=True, install_copilot=True, tags='codex')
        self.assertEqual(codex_res.returncode, 0, codex_res.stdout + codex_res.stderr)
        self.assertEqual(self.npm_calls(), [
            f'install -g --prefix {self.prefix} --no-fund --no-audit @openai/codex@latest',
        ])
        self.assertTrue((self.home / '.local/bin/codex').is_file())
        self.assertFalse((self.home / '.local/bin/copilot').exists())

        copilot_res = self.apply_role(install_codex=True, install_copilot=True, tags='copilot')
        self.assertEqual(copilot_res.returncode, 0, copilot_res.stdout + copilot_res.stderr)
        self.assertEqual(self.npm_calls(), [
            f'install -g --prefix {self.prefix} --no-fund --no-audit @openai/codex@latest',
            f'install -g --prefix {self.prefix} --no-fund --no-audit @github/copilot@latest',
        ])
        self.assertTrue((self.home / '.local/bin/copilot').is_file())

    def test_role_with_all_ai_toggles_false_makes_no_changes(self):
        self.install_npm_stub()
        shutil.rmtree(self.home / '.local/bin')
        result = self.apply_role(install_codex=False, install_copilot=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('changed=0', result.stdout)
        self.assertEqual(self.npm_calls(), [])
        self.assertFalse((self.home / '.local/bin').exists())
        self.assertFalse(self.prefix.exists())


if __name__ == '__main__':
    unittest.main()
