"""Unit tests for scripts/update.sh using stub commands on an isolated PATH."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
UPDATE_SH = REPO / 'scripts/update.sh'
BASH = shutil.which('bash')
PYTHON = shutil.which('python3')


class UpdateScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pop-update-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.log = self.root / 'calls.log'
        # Only these real tools are visible; everything else must be stubbed.
        # Git's recursive pull invokes its submodule shell helper, even in a repo with none.
        for tool in ('timeout', 'git', 'cat', 'basename', 'sed', 'uname'):
            real = shutil.which(tool)
            if real:
                (self.bin / tool).symlink_to(real)

    def stub(self, name, body='exit 0'):
        path = self.bin / name
        path.write_text(f'#!{BASH}\nprintf "%s\\n" "{name} $*" >> "{self.log}"\n{body}\n')
        path.chmod(0o755)

    def run_update(self, *arguments):
        env = {'HOME': str(self.home), 'PATH': str(self.bin), 'LC_ALL': 'C'}
        return subprocess.run([BASH, str(UPDATE_SH), *arguments], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_apt_runs_full_upgrade_through_sudo_and_asks_by_default(self):
        self.stub('sudo', 'exec "$@"')
        self.stub('apt-get')
        result = self.run_update('--only', 'apt')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('apt-get update', self.calls())
        self.assertIn('apt-get full-upgrade', self.calls())
        self.assertNotIn('apt-get full-upgrade -y', self.calls())

    def test_yes_passes_assume_yes_to_apt(self):
        self.stub('sudo', 'exec "$@"')
        self.stub('apt-get')
        result = self.run_update('--only', 'apt', '--yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('apt-get full-upgrade -y', self.calls())

    def test_missing_tools_are_skipped_not_failed(self):
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        for step in ('apt', 'flatpak', 'firmware', 'nvim', 'tmux', 'mise'):
            self.assertIn(f'{step}: skipped (not installed or not configured)', result.stdout)

    def test_failed_step_is_reported_and_later_steps_still_run(self):
        self.stub('flatpak', 'exit 1')
        self.stub('mise', 'exit 0')
        result = self.run_update('--only', 'flatpak,mise')
        self.assertEqual(result.returncode, 1)
        self.assertIn('flatpak: FAILED', result.stdout)
        self.assertIn('mise: ok', result.stdout)
        self.assertIn('mise outdated --bump', self.calls())

    def test_firmware_exit_code_2_means_no_updates(self):
        self.stub('fwupdmgr', '[[ $1 == get-updates ]] && exit 2; exit 0')
        result = self.run_update('--only', 'firmware')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('No firmware updates.', result.stdout)
        self.assertNotIn('fwupdmgr update', self.calls())

    def test_skip_and_unknown_steps(self):
        self.stub('flatpak')
        result = self.run_update('--only', 'flatpak,mise', '--skip', 'flatpak')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('flatpak update -y', self.calls())
        bad = self.run_update('--skip', 'bogus')
        self.assertEqual(bad.returncode, 2)
        self.assertIn('Unknown step: bogus', bad.stderr)

    def test_empty_step_lists_are_refused_before_anything_runs(self):
        self.stub('sudo', 'exec "$@"')
        self.stub('apt-get')
        for option in ('--only', '--skip'):
            with self.subTest(option=option):
                result = self.run_update(option, '')
                self.assertEqual(result.returncode, 2)
                self.assertIn(f'{option} needs a list of steps', result.stderr)
                self.assertEqual(self.calls(), [])

    def test_tmux_updates_plugins_with_tpm(self):
        tpm = self.home / '.local/share/tmux/plugins/tpm/bin'
        tpm.mkdir(parents=True)
        script = tpm / 'update_plugins'
        script.write_text(f'#!{BASH}\nprintf "%s\\n" "tpm $* $TMUX_PLUGIN_MANAGER_PATH" >> "{self.log}"\n')
        script.chmod(0o755)
        result = self.run_update('--only', 'tmux')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'tpm all {self.home}/.local/share/tmux/plugins', self.calls())

    def test_bump_mise_readds_only_chezmoi_managed_files(self):
        config = self.home / '.config/mise'
        config.mkdir(parents=True)
        (config / 'config.toml').write_text('[tools]\n')
        (config / 'mise.lock').write_text('')
        self.stub('mise', '[[ $1 == outdated ]] && echo "node 24 26"; exit 0')
        # Chezmoi manages config.toml but not mise.lock.
        self.stub('chezmoi', '[[ $1 == source-path && $2 == *mise.lock ]] && exit 1; exit 0')
        self.stub('python3')
        result = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('mise upgrade --bump', self.calls())
        self.assertIn(f'chezmoi re-add {config}/config.toml', self.calls())
        self.assertFalse(any('re-add' in c and 'mise.lock' in c for c in self.calls()))
        self.assertFalse(any(c.startswith('chezmoi add') for c in self.calls()))

    def test_help_describes_mise_capture_but_not_agent_memories(self):
        result = self.run_update('--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('changed Mise lockfiles', result.stdout)
        self.assertNotIn('memories', result.stdout)

    def test_dotfiles_step_captures_mise_lockfiles(self):
        (self.home / 'dotfiles/.git').mkdir(parents=True)
        self.stub('chezmoi', f'[[ $1 == source-path ]] && echo {self.home}/dotfiles; exit 0')
        self.stub('python3')
        result = self.run_update('--only', 'dotfiles')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in self.calls() if c.startswith('python3 ')], [
            f'python3 {REPO}/scripts/sync_status.py dotfiles-before-capture --ask',
            f'python3 {REPO}/scripts/chezmoi_capture.py --no-hint',
            f'python3 {REPO}/scripts/sync_status.py dotfiles --ask',
        ])
        self.assertIn('dotfiles: ok', result.stdout)

    def test_dotfiles_step_skips_without_a_chezmoi_repo(self):
        self.stub('chezmoi', f'[[ $1 == source-path ]] && echo {self.home}/missing; exit 0')
        self.stub('python3')
        result = self.run_update('--only', 'dotfiles')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('python3', ' '.join(self.calls()))
        self.assertIn('dotfiles: skipped', result.stdout)

    def test_dotfiles_step_reports_capture_failure(self):
        (self.home / 'dotfiles/.git').mkdir(parents=True)
        self.stub('chezmoi', f'[[ $1 == source-path ]] && echo {self.home}/dotfiles; exit 0')
        self.stub('python3', '[[ $1 == */chezmoi_capture.py ]] && exit 1; exit 0')
        result = self.run_update('--only', 'dotfiles')
        self.assertEqual(result.returncode, 1)
        self.assertIn('dotfiles: FAILED', result.stdout)

    def test_dotfiles_step_does_not_capture_when_the_pull_is_deferred(self):
        self.bump_stubs(self.dotfiles_repo(behind=1))
        result = self.run_update('--only', 'dotfiles')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('dotfiles sync deferred', result.stdout)
        self.assertFalse(any('chezmoi_capture.py' in c for c in self.calls()))

    def test_bump_mise_adds_new_per_package_lockfiles(self):
        config = self.home / '.config/mise'
        (config / 'locks/npm-openai-codex/0.172.0').mkdir(parents=True)
        (config / 'config.toml').write_text('[tools]\n')
        (config / 'mise.lock').write_text('')
        self.stub('mise', '[[ $1 == outdated ]] && echo "npm:@openai/codex 0.171.0 0.172.0"; exit 0')
        self.stub('chezmoi')  # Manages config.toml and mise.lock.
        self.stub('python3')
        result = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'chezmoi re-add {config}/config.toml {config}/mise.lock', self.calls())
        # New version folders and deleted old ones are both captured (with one commit hint, below).
        self.assertIn(f'python3 {REPO}/scripts/chezmoi_capture.py --no-hint', self.calls())
        output = result.stdout + result.stderr
        self.assertIn("chezmoi git -- commit -m 'Bump Mise tools' -- dot_config/mise", output)  # Hint commits lock folders...
        self.assertNotIn('add -A', output)  # ...but never stray unencrypted files elsewhere.

    def dotfiles_repo(self, behind):
        """Clone a dotfiles repo into HOME, with `behind` newer commits on its remote."""
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')

        def git(*args, cwd=self.root):
            subprocess.run(['git', *args], cwd=cwd, env=env, check=True, capture_output=True)

        remote = self.root / 'remote.git'
        git('init', '--bare', '-b', 'main', str(remote))
        other = self.root / 'other-machine'
        git('clone', str(remote), str(other))
        git('commit', '--allow-empty', '-m', 'first', cwd=other)
        git('push', 'origin', 'HEAD:main', cwd=other)
        source = self.home / 'dotfiles'
        git('clone', str(remote), str(source))
        for number in range(behind):
            git('commit', '--allow-empty', '-m', f'other machine {number}', cwd=other)
        git('push', 'origin', 'HEAD:main', cwd=other)
        return source

    def bump_stubs(self, source, chezmoi_apply='exit 0'):
        self.stub('mise', '[[ $1 == outdated ]] && echo "node 24 26"; exit 0')
        self.stub('chezmoi', f'[[ $1 == source-path && -z $2 ]] && echo {source}\n'
                             f'[[ $1 == apply ]] && {{ {chezmoi_apply}; }}\nexit 0')
        self.stub('python3', f'[[ $1 == */sync_status.py ]] && exec "{PYTHON}" "$@"; exit 0')

    def test_bump_mise_pulls_newer_dotfiles_before_bumping(self):
        self.bump_stubs(self.dotfiles_repo(behind=2))
        result = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('2 commits behind', result.stdout)
        calls = self.calls()
        self.assertLess(calls.index('chezmoi apply --no-tty --error-on-conflict'), calls.index('mise outdated --bump'))
        self.assertIn('mise upgrade --bump', calls)

    def test_bump_mise_skips_pull_when_dotfiles_are_current(self):
        self.bump_stubs(self.dotfiles_repo(behind=0))
        result = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith('chezmoi apply') for c in self.calls()))
        self.assertIn('mise upgrade --bump', self.calls())

    def test_bump_mise_retries_failed_apply_before_bumping(self):
        source = self.dotfiles_repo(behind=1)
        self.bump_stubs(source, chezmoi_apply='exit 1')
        result = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(result.returncode, 1)
        self.assertIn('mise: FAILED', result.stdout)
        self.assertIn('No local files were copied or bumped', result.stderr)
        self.assertNotIn('mise upgrade --bump', self.calls())
        self.assertIn('chezmoi apply --no-tty --error-on-conflict', self.calls())
        self.log.unlink()
        self.bump_stubs(source)
        retry = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertNotIn('behind GitHub', retry.stdout)
        calls = self.calls()
        self.assertLess(calls.index('chezmoi apply --no-tty --error-on-conflict'), calls.index('mise upgrade --bump'))

    def test_bump_mise_stops_when_remote_is_unreachable(self):
        source = self.dotfiles_repo(behind=0)
        shutil.rmtree(self.root / 'remote.git')
        self.bump_stubs(source)
        result = self.run_update('--only', 'mise', '--bump-mise')
        self.assertEqual(result.returncode, 1)
        self.assertIn("Couldn't fetch your dotfiles", result.stderr)
        self.assertNotIn('mise upgrade --bump', self.calls())

    def test_update_does_not_write_when_chezmoi_source_is_unavailable(self):
        self.stub('mise', '[[ $1 == outdated ]] && echo "node 24 26"; exit 0')
        self.stub('chezmoi', '[[ $1 == source-path ]] && exit 1; exit 0')
        self.stub('python3', f'[[ $1 == */sync_status.py ]] && exec "{PYTHON}" "$@"; exit 0')
        result = self.run_update('--only', 'mise,dotfiles', '--bump-mise')
        self.assertEqual(result.returncode, 1)
        self.assertIn('mise: FAILED', result.stdout)
        self.assertIn('dotfiles: FAILED', result.stdout)
        self.assertFalse(any('chezmoi_capture.py' in c or 'mise upgrade' in c for c in self.calls()))

    def test_report_without_bump_does_not_pull_dotfiles(self):
        self.bump_stubs(self.dotfiles_repo(behind=1))
        result = self.run_update('--only', 'mise')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith('chezmoi apply') for c in self.calls()))

    def mise_config(self, tools):
        config = self.home / '.config/mise'
        config.mkdir(parents=True)
        (config / 'config.toml').write_text('[tools]\n' + ''.join(f'"{t}" = "1.0.0"\n' for t in tools))
        (config / 'mise.lock').write_text('')
        return config

    def test_ai_step_bumps_only_the_ai_tools_in_the_config_and_updates_agy(self):
        config = self.mise_config(['npm:@openai/codex', 'node'])
        self.stub('mise')
        self.stub('chezmoi')
        self.stub('python3')
        self.stub('agy')
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        # Copilot isn't in this config, and node isn't an AI tool.
        self.assertIn('mise upgrade --bump npm:@openai/codex', calls)
        self.assertIn(f'chezmoi re-add {config}/config.toml {config}/mise.lock', calls)
        # The dotfiles step, not this one, offers the commit.
        self.assertIn(f'python3 {REPO}/scripts/chezmoi_capture.py --no-hint', calls)
        self.assertIn('agy update', calls)
        self.assertIn('ai: ok', result.stdout)

    def test_ai_step_pulls_newer_dotfiles_before_bumping(self):
        self.mise_config(['npm:@github/copilot'])
        self.bump_stubs(self.dotfiles_repo(behind=1))
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertLess(calls.index('chezmoi apply --no-tty --error-on-conflict'),
                        calls.index('mise upgrade --bump npm:@github/copilot'))

    def test_ai_step_reads_only_real_tools_entries(self):
        config = self.home / '.config/mise'
        config.mkdir(parents=True)
        (config / 'config.toml').write_text(
            '[settings]\n"npm:@github/copilot" = "not a tool"\n'
            '[tools] # pinned versions\n'                   # A comment after the header is valid TOML.
            '# "npm:@openai/codex" = "0.172.0"\n'           # Commented out: not configured.
            "'npm:@github/copilot' = '1.0.117'\n")         # Single-quoted keys are valid TOML.
        (config / 'mise.lock').write_text('')
        self.stub('mise')
        self.stub('chezmoi')
        self.stub('python3')
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('mise upgrade --bump npm:@github/copilot', self.calls())

    def test_agy_still_updates_when_the_dotfiles_cannot_be_pulled(self):
        self.mise_config(['npm:@openai/codex'])
        self.bump_stubs(self.dotfiles_repo(behind=1), chezmoi_apply='exit 1')
        self.stub('agy')
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 1)  # Still reported: Codex wasn't bumped.
        self.assertIn('agy update', self.calls())
        self.assertFalse(any(c.startswith('mise upgrade') for c in self.calls()))

    def test_no_dotfiles_pull_without_ai_tools_to_bump(self):
        self.mise_config(['node'])
        self.bump_stubs(self.dotfiles_repo(behind=1))
        self.stub('agy')
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith('chezmoi apply') for c in self.calls()))
        self.assertIn('agy update', self.calls())

    def test_ai_step_skips_without_ai_tools(self):
        self.mise_config(['node'])
        self.stub('mise')
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any('upgrade' in c for c in self.calls()))
        self.assertIn('ai: skipped', result.stdout)

    def test_ai_step_failure_is_reported(self):
        self.mise_config(['npm:@openai/codex'])
        self.stub('mise', '[[ $1 == upgrade ]] && exit 1; exit 0')
        result = self.run_update('--only', 'ai')
        self.assertEqual(result.returncode, 1)
        self.assertIn('ai: FAILED', result.stdout)

    def test_report_without_bump_does_not_upgrade(self):
        self.stub('mise', '[[ $1 == outdated ]] && echo "node 24 26"; exit 0')
        result = self.run_update('--only', 'mise')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('node 24 26', result.stdout)
        self.assertNotIn('mise upgrade --bump', self.calls())

    def test_mise_outdated_failure_surfaces_stderr(self):
        self.stub('mise', 'printf "mise rate limit error\\n" >&2; exit 1')
        result = self.run_update('--only', 'mise')
        self.assertEqual(result.returncode, 1)
        self.assertIn('mise: FAILED', result.stdout)
        self.assertIn('mise rate limit error', result.stderr)

    def test_run_update_detaches_stdin_from_terminal(self):
        self.stub('flatpak', '[[ /dev/stdin -ef /dev/null ]] || exit 99')
        result = self.run_update('--only', 'flatpak')
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
