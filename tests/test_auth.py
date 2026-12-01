"""Unit tests for scripts/auth.sh."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import pty
import select
import shlex
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
AUTH_SH = REPO / 'scripts/auth.sh'


CHEZMOI_PIN = yaml.safe_load((REPO / 'ansible/group_vars/all/00-defaults.yml').read_text())['chezmoi_bootstrap_version'].lstrip('v')


class AuthScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pop-auth-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def isolated_env(self, **extra):
        """The test process's environment, cut off from this desktop session.

        Without a session bus, a real `systemctl --user` can't reach (and so can't
        stop or disable) the machine's own units, and state stays in the test folder.
        """
        environment = dict(os.environ, HOME=str(self.root), TMPDIR=str(self.root),
                           XDG_STATE_HOME=str(self.root / 'state'), XDG_CONFIG_HOME=str(self.root / '.config'),
                           XDG_RUNTIME_DIR=str(self.root / 'no-runtime-dir'))
        environment.pop('DBUS_SESSION_BUS_ADDRESS', None)
        environment.update(extra)
        return environment

    def bash(self, code, *arguments, env=None, stdin=subprocess.DEVNULL):
        # No terminal by default, so results don't depend on how the tests are run.
        environment = self.isolated_env()
        if env:
            environment.update(env)
        return subprocess.run(
            ['bash', '-euo', 'pipefail', '-c',
             f'source {shlex.quote(str(AUTH_SH))}\n{code}',
             'test', *map(str, arguments)],
            cwd=self.root,
            env=environment,
            stdin=stdin,
            capture_output=True,
            text=True,
        )

    def test_help_and_invalid_step(self):
        help_res = subprocess.run(['bash', str(AUTH_SH), '--help'], capture_output=True, text=True)
        self.assertEqual(help_res.returncode, 0)
        self.assertIn('github', help_res.stdout)

        bad_res = subprocess.run(['bash', str(AUTH_SH), '--step', 'bogus'], capture_output=True, text=True)
        self.assertNotEqual(bad_res.returncode, 0)
        self.assertIn('Unknown step', bad_res.stderr)

    def test_gdrive_oauth_env_rejects_loose_permissions(self):
        oauth = self.root / 'gdrive-oauth.env'
        oauth.write_text('GDRIVE_CLIENT_ID=id\nGDRIVE_CLIENT_SECRET=secret\n')
        oauth.chmod(0o644)
        res = self.bash('load_gdrive_oauth_env', env={'GDRIVE_OAUTH_ENV': str(oauth)})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('chmod 600', res.stderr)

        oauth.chmod(0o600)
        ok = self.bash(
            'load_gdrive_oauth_env && printf "%s:%s" "$GDRIVE_CLIENT_ID" "$GDRIVE_CLIENT_SECRET"',
            env={'GDRIVE_OAUTH_ENV': str(oauth)},
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(ok.stdout, 'id:secret')

    def test_gdrive_baseline_id_tracks_filters_hash(self):
        filters = self.root / 'filters.txt'
        filters.write_text('+ Docs/**\n- **\n')
        r1 = self.bash('gdrive_baseline_id', env={'GDRIVE_FILTERS_FILE': str(filters)})
        self.assertEqual(r1.returncode, 0, r1.stderr)

        filters.write_text('+ Code/**\n- **\n')
        r2 = self.bash('gdrive_baseline_id', env={'GDRIVE_FILTERS_FILE': str(filters)})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertNotEqual(r1.stdout, r2.stdout)

    def test_gdrive_baseline_is_bound_to_the_config_file_and_client(self):
        base = self.bash('gdrive_baseline_id', env={'GDRIVE_CLIENT_ID': 'a.apps.googleusercontent.com'}).stdout
        other_conf = self.bash('gdrive_baseline_id', env={'GDRIVE_CLIENT_ID': 'a.apps.googleusercontent.com',
                                                          'RCLONE_CONFIG': str(self.root / 'second.conf')}).stdout
        other_client = self.bash('gdrive_baseline_id', env={'GDRIVE_CLIENT_ID': 'b.apps.googleusercontent.com'}).stdout
        self.assertNotEqual(base, other_conf)
        self.assertNotEqual(base, other_client)

    def test_auth_github_skips_when_already_authenticated(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        gh = bin_dir / 'gh'
        gh.write_text('#!/usr/bin/env bash\nexit 0\n')
        gh.chmod(0o755)
        res = self.bash('auth_github', env={'PATH': f'{bin_dir}:{os.environ["PATH"]}'})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('already authenticated', res.stdout)

    def test_auth_gdrive_skips_cleanly_when_credentials_unset(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        rclone = bin_dir / 'rclone'
        rclone.write_text('#!/usr/bin/env bash\nexit 0\n')
        rclone.chmod(0o755)
        res = self.bash(
            'auth_gdrive',
            env={
                'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                'GDRIVE_OAUTH_ENV': str(self.root / 'missing.env'),
                'GDRIVE_CLIENT_ID': '',
                'GDRIVE_CLIENT_SECRET': '',
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('not configured', res.stdout)

    def test_auth_gdrive_rejects_a_placeholder_client_before_touching_rclone(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        rclone = bin_dir / 'rclone'
        rclone.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$HOME/rclone.log"\n')
        rclone.chmod(0o755)
        oauth = self.root / 'gdrive-oauth.env'
        oauth.write_text('GDRIVE_CLIENT_ID=your-client-id\nGDRIVE_CLIENT_SECRET=your-client-secret\n')
        oauth.chmod(0o600)
        res = self.bash('auth_gdrive', env={'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                                            'GDRIVE_OAUTH_ENV': str(oauth)})
        self.assertEqual(res.returncode, 1)
        self.assertIn("isn't a Google OAuth client ID", res.stderr)
        self.assertNotIn('your-client', res.stdout + res.stderr)  # Never echo the values.
        self.assertFalse((self.root / 'rclone.log').exists())

    def test_auth_chezmoi_falls_back_to_mise_exec(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        mise = bin_dir / 'mise'
        mise.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "$HOME/mise.log"\n')
        mise.chmod(0o755)
        gh = bin_dir / 'gh'
        gh.write_text('#!/usr/bin/env bash\nexit 1\n')
        gh.chmod(0o755)

        res = self.bash(
            'auth_chezmoi',
            env={
                'PATH': f'{bin_dir}:/usr/bin:/bin',
                'DOTFILES_REPO': 'https://github.com/example/dotfiles.git',
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            (self.root / 'mise.log').read_text().strip(),
            f'exec chezmoi@{CHEZMOI_PIN} -- chezmoi init --apply https://github.com/example/dotfiles.git',
        )

    def test_auth_chezmoi_passes_github_token_in_environment_only(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        gh = bin_dir / 'gh'
        gh.write_text('#!/usr/bin/env bash\n'
                      '[[ "$1 $2" == "auth token" ]] && { printf "tok-123"; exit 0; }\n'
                      '[[ "$1 $2" == "auth status" ]] && exit 0\nexit 1\n')
        gh.chmod(0o755)
        chezmoi = bin_dir / 'chezmoi'
        chezmoi.write_text('#!/usr/bin/env bash\n'
                           'printf "%s\\n" "$*" > "$HOME/chezmoi.argv"\n'
                           'printf "%s|%s" "${MISE_GITHUB_TOKEN-unset}" "${GITHUB_TOKEN-unset}" > "$HOME/chezmoi.token"\n'
                           'printf "%s|%s|%s" "${GIT_CONFIG_COUNT-unset}" "${GIT_CONFIG_KEY_0-unset}" '
                           '"${GIT_CONFIG_VALUE_0-unset}" > "$HOME/chezmoi.gitconfig"\n')
        chezmoi.chmod(0o755)

        res = self.bash(
            'auth_chezmoi; printf "after=%s" "${MISE_GITHUB_TOKEN-unset}"',
            env={'PATH': f'{bin_dir}:/usr/bin:/bin', 'GITHUB_TOKEN': '',
                 'DOTFILES_REPO': 'https://github.com/example/dotfiles.git'},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        # Only Mise's own variable carries it; the generic GITHUB_TOKEN stays empty.
        self.assertEqual((self.root / 'chezmoi.token').read_text(), 'tok-123|')
        # The gh credential helper must reach git (regression: quoted assignments ran as a command).
        self.assertEqual((self.root / 'chezmoi.gitconfig').read_text(),
                         '1|credential.https://github.com.helper|!gh auth git-credential')
        self.assertNotIn('tok-123', (self.root / 'chezmoi.argv').read_text())
        self.assertIn('init --apply https://github.com/example/dotfiles.git',
                      (self.root / 'chezmoi.argv').read_text())
        self.assertIn('after=', res.stdout)
        self.assertNotIn('tok-123', res.stdout)  # not left behind in the caller

    def test_gdrive_paths_follow_chezmoi_data_unless_already_set(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        chezmoi = bin_dir / 'chezmoi'
        chezmoi.write_text('#!/usr/bin/env bash\n[[ "$1" == data ]] || exit 1\n'
                           'printf \'{"gdrive_local_dir": "/data/Drive", "gdrive_remote_path": "Work Docs", "other": 1}\'\n')
        chezmoi.chmod(0o755)
        env = {'PATH': f'{bin_dir}:/usr/bin:/bin'}
        show = 'load_gdrive_chezmoi_paths; printf "%s|%s" "${GDRIVE_LOCAL_DIR-unset}" "${GDRIVE_REMOTE_PATH-unset}"'

        res = self.bash(f'unset GDRIVE_LOCAL_DIR GDRIVE_REMOTE_PATH; {show}', env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout, '/data/Drive|Work Docs')

        res = self.bash(f'GDRIVE_LOCAL_DIR=/mine; unset GDRIVE_REMOTE_PATH; {show}', env=env)
        self.assertEqual(res.stdout, '/mine|Work Docs')

        res = self.bash(f'unset GDRIVE_LOCAL_DIR GDRIVE_REMOTE_PATH; {show}',
                        env={'PATH': '/usr/bin:/bin'} if not Path('/usr/bin/chezmoi').exists() else env)
        if not Path('/usr/bin/chezmoi').exists():
            self.assertEqual(res.stdout, 'unset|unset')  # no chezmoi: nothing changes

    def test_gdrive_oauth_env_parses_as_data_without_shell_expansion(self):
        oauth = self.root / 'gdrive-oauth.env'
        pwned = self.root / 'pwned'
        oauth.write_text(
            '# OAuth credentials\n'
            'export GDRIVE_CLIENT_ID="id-$LITERAL"\n'
            f"GDRIVE_CLIENT_SECRET='$(touch {pwned})'\n"
        )
        oauth.chmod(0o600)
        res = self.bash(
            'load_gdrive_oauth_env && printf "%s\\n%s\\n" "$GDRIVE_CLIENT_ID" "$GDRIVE_CLIENT_SECRET"',
            env={'GDRIVE_OAUTH_ENV': str(oauth)},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.splitlines(), ['id-$LITERAL', f'$(touch {pwned})'])
        self.assertFalse(pwned.exists())

        bad = self.root / 'bad-oauth.env'
        bad.write_text('UNRELATED_VAR=oops\n')
        bad.chmod(0o600)
        bad_res = self.bash('load_gdrive_oauth_env', env={'GDRIVE_OAUTH_ENV': str(bad)})
        self.assertNotEqual(bad_res.returncode, 0)

    def fake_rclone(self):
        # A stand-in rclone that keeps its config in $RCLONE_CONFIG, like the real one.
        bin_dir = self.root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        rclone = bin_dir / 'rclone'
        rclone.write_text(
            '#!/usr/bin/env bash\n'
            'printf "%s\\n" "$*" >> "$RCLONE_LOG"\n'
            'if [[ $1 == listremotes ]]; then\n'
            '  if [[ -f "$RCLONE_CONFIG" ]]; then grep -E "^\\[.+\\]$" "$RCLONE_CONFIG" | tr -d "[]" | sed "s/$/:/"; fi\n'
            'elif [[ "$1 ${2:-}" == "config file" ]]; then\n'
            '  printf "Configuration file is stored at:\\n%s\\n" "$RCLONE_CONFIG"\n'
            'elif [[ "$1 ${2:-}" == "config dump" ]]; then\n'
            '  python3 -c "import configparser,json,os; c=configparser.RawConfigParser(); '
            'c.read(os.environ[\'RCLONE_CONFIG\']); print(json.dumps({s: dict(c[s]) for s in c.sections()}))"\n'
            'elif [[ "$1 ${2:-}" == "config reconnect" ]]; then\n'
            '  [[ -z ${RECONNECT_FAIL:-} ]] || exit 1\n'
            '  [[ -z ${RECONNECT_INTERRUPT:-} ]] || { kill -INT "$PPID"; sleep 1; exit 1; }\n'
            '  [[ -z ${RECONNECT_ALSO_EDITS:-} ]] || echo "# edited meanwhile" >> "$RECONNECT_ALSO_EDITS"\n'
            '  printf "token = {\\"access_token\\":\\"new\\"}\\n" >> "$RCLONE_CONFIG"\n'
            'fi\n'
        )
        rclone.chmod(0o755)
        return bin_dir

    def run_remote_setup(self, tty=True, **env):
        bin_dir = self.fake_rclone()
        # A stand-in systemctl: the sync units are reported stopped, and nothing real is touched.
        (bin_dir / 'systemctl').write_text('#!/usr/bin/env bash\n'
                                           'printf "%s\\n" "$*" >> "$HOME/systemctl.log"\n'
                                           '[[ $2 == show ]] && printf "LoadState=loaded\\nActiveState=inactive\\n"\n'
                                           'exit 0\n')
        (bin_dir / 'systemctl').chmod(0o755)
        full_env = self.isolated_env(PATH=f'{bin_dir}:/usr/bin:/bin',
                                     RCLONE_CONFIG=str(self.root / 'rclone.conf'),
                                     RCLONE_LOG=str(self.root / 'rclone.log'),
                                     GDRIVE_CLIENT_ID='cid-123', GDRIVE_CLIENT_SECRET='super%secret$value', **env)
        command = ['bash', '-euo', 'pipefail', '-c',
                   f'source {shlex.quote(str(AUTH_SH))}\nswitch_or_create_gdrive_remote']
        if not tty:
            result = subprocess.run(command, cwd=self.root, env=full_env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=30)
            return result.returncode, result.stdout + result.stderr
        master, slave = pty.openpty()
        proc = subprocess.Popen(command, cwd=self.root, env=full_env, stdin=slave, stdout=slave,
                                stderr=slave, close_fds=True)
        os.close(slave)
        output = bytearray()
        while True:
            ready, _, _ = select.select([master], [], [], 10)
            if not ready:
                break
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
        os.close(master)
        return proc.wait(timeout=10), output.decode(errors='replace')

    def rclone_log(self):
        log = self.root / 'rclone.log'
        return log.read_text() if log.exists() else ''

    def test_auth_tests_never_reach_this_desktop_session(self):
        # Guards the tests themselves: a real systemctl --user must not reach the user's units.
        res = self.bash('systemctl --user is-active default.target', env={'PATH': '/usr/bin:/bin'})
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn('DBUS_SESSION_BUS_ADDRESS', self.isolated_env())
        self.assertTrue(self.isolated_env()['XDG_STATE_HOME'].startswith(str(self.root)))

    def test_gdrive_remote_setup_keeps_client_secret_out_of_rclone_argv(self):
        rc, output = self.run_remote_setup()
        self.assertEqual(rc, 0, output)
        rclone_conf = self.root / 'rclone.conf'
        self.assertEqual(rclone_conf.stat().st_mode & 0o777, 0o600)
        cfg = configparser.RawConfigParser()
        cfg.read(rclone_conf, encoding='utf-8')
        self.assertEqual(cfg.get('gdrive', 'client_id'), 'cid-123')
        self.assertEqual(cfg.get('gdrive', 'client_secret'), 'super%secret$value')
        self.assertIn('config reconnect gdrive:', self.rclone_log())
        self.assertNotIn('super%secret$value', self.rclone_log())
        self.assertEqual(list(self.root.glob('.rclone.conf.sign-in.*')), [])

    def test_gdrive_sign_in_cancelled_last_time_is_retried(self):
        # The right client but no token: the browser tab was closed last time.
        (self.root / 'rclone.conf').write_text('[gdrive]\ntype = drive\nclient_id = cid-123\n')
        rc, output = self.run_remote_setup()
        self.assertEqual(rc, 0, output)
        self.assertIn("didn't finish, or the client changed; signing in again", output)
        self.assertIn('config reconnect gdrive:', self.rclone_log())

    def test_gdrive_without_a_token_is_not_treated_as_signed_in_without_a_terminal(self):
        (self.root / 'rclone.conf').write_text('[gdrive]\ntype = drive\nclient_id = cid-123\n')
        rc, output = self.run_remote_setup(tty=False)
        self.assertEqual(rc, 1)
        self.assertIn('needs signing in', output)

    def test_gdrive_failed_sign_in_changes_nothing(self):
        before = '[gdrive]\ntype = drive\nclient_id = old-cid\ntoken = {"access_token":"old"}\n'
        (self.root / 'rclone.conf').write_text(before)
        (self.root / 'rclone.conf').chmod(0o600)
        rc, output = self.run_remote_setup(RECONNECT_FAIL='1')
        self.assertEqual(rc, 1)
        self.assertIn("your rclone settings weren't changed", output)
        self.assertEqual((self.root / 'rclone.conf').read_text(), before)
        self.assertEqual(list(self.root.glob('.rclone.conf.sign-in.*')), [])  # No copy of the credentials left.

    def test_gdrive_ctrl_c_during_sign_in_changes_nothing_and_leaves_no_copy(self):
        before = '[gdrive]\ntype = drive\nclient_id = old-cid\ntoken = {"access_token":"old"}\n'
        (self.root / 'rclone.conf').write_text(before)
        rc, output = self.run_remote_setup(RECONNECT_INTERRUPT='1')
        self.assertNotEqual(rc, 0, output)
        self.assertEqual((self.root / 'rclone.conf').read_text(), before)
        self.assertEqual(list(self.root.glob('.rclone.conf.sign-in.*')), [])

    def test_gdrive_refuses_a_symlinked_rclone_config(self):
        real = self.root / 'real.conf'
        real.write_text('[other]\ntype = s3\n')
        (self.root / 'rclone.conf').symlink_to(real)
        rc, output = self.run_remote_setup()
        self.assertEqual(rc, 1)
        self.assertIn('is a symlink or not a regular file', output)
        self.assertNotIn('reconnect', self.rclone_log())
        self.assertTrue((self.root / 'rclone.conf').is_symlink())

    def test_gdrive_never_overwrites_a_config_changed_during_sign_in(self):
        (self.root / 'rclone.conf').write_text('[gdrive]\ntype = drive\nclient_id = old\n')
        rc, output = self.run_remote_setup(RECONNECT_ALSO_EDITS=str(self.root / 'rclone.conf'))
        self.assertEqual(rc, 1)
        self.assertIn('changed while you were signing in', output)
        # Caught before anything was stopped, so the sync keeps running.
        log = self.root / 'systemctl.log'
        self.assertNotIn('disable', log.read_text() if log.exists() else '')
        self.assertIn('edited meanwhile', (self.root / 'rclone.conf').read_text())
        self.assertEqual(list(self.root.glob('.rclone.conf.sign-in.*')), [])

    def test_gdrive_rotated_client_secret_needs_signing_in_again(self):
        (self.root / 'rclone.conf').write_text('[gdrive]\ntype = drive\nclient_id = cid-123\n'
                                               'client_secret = old-secret\ntoken = {"a":"b"}\n')
        rc, output = self.run_remote_setup()
        self.assertEqual(rc, 0, output)
        self.assertIn('config reconnect gdrive:', self.rclone_log())

    def gdrive_env(self, unit_line='rclone-gdrive-bisync.timer disabled', data=None, marker=True, **extra):
        # Stand-ins for rclone, chezmoi and systemctl; jq is the real one. Returns an env for auth_gdrive.
        bin_dir = self.root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / 'rclone').write_text(
            '#!/usr/bin/env bash\n'
            'printf "%s\\n" "$*" >> "$RCLONE_LOG"\n'
            'case $1 in\n'
            '  listremotes) printf "gdrive:\\n" ;;\n'
            '  config) printf \'{"gdrive":{"client_id":"cid.apps.googleusercontent.com","client_secret":"sec","token":"{}"}}\' ;;\n'
            '  bisync) prev=""; for a in "$@"; do [[ $prev == --filters-file ]] && md5sum < "$a" | cut -d" " -f1 > "$a.md5"; prev=$a; done ;;\n'
            '  backend) printf \'[{"parents":["%s"]}]\' "${DRIVE_ROOT:-ROOT-A}" ;;\n'
            'esac\n'
        )
        (bin_dir / 'rclone').chmod(0o755)
        data = data if data is not None else {'gdrive_local_dir': str(self.root / 'GoogleDrive'), 'gdrive_remote_path': ''}
        (bin_dir / 'chezmoi').write_text(f"#!/usr/bin/env bash\nprintf '%s' {shlex.quote(json.dumps(data))}\n")
        (bin_dir / 'chezmoi').chmod(0o755)
        (bin_dir / 'systemctl').write_text(
            '#!/usr/bin/env bash\n'
            'printf "%s\\n" "$*" >> "$SC_LOG"\n'
            'if [[ $2 == list-unit-files ]]; then\n'
            '  if [[ -n ${UNIT_LINE:-} ]]; then printf "%s\\n" "$UNIT_LINE"; fi\n'
            '  exit 0\n'
            'fi\n'
            'if [[ $2 == show ]]; then\n'
            '  [[ -z ${SHOW_FAILS:-} ]] || exit 1\n'
            '  printf "Environment=%s\\nEnvironmentFiles=%s\\nUnsetEnvironment=%s\\nLoadState=loaded\\nActiveState=%s\\nNeedDaemonReload=%s\\n" '
            '"${UNIT_ENV:-}" "${UNIT_ENV_FILES:-}" "${UNIT_UNSET:-}" "${ACTIVE_STATE:-inactive}" "${NEED_RELOAD:-no}"\n'
            '  exit 0\n'
            'fi\n'
            '[[ $2 == cat ]] && { printf "%s\\n" "$UNIT_TEXT"; exit 0; }\n'
            '[[ $2 == show-environment ]] && { printf "HOME=%s\\n%s" "$HOME" "${MANAGER_ENV:-}"; exit 0; }\n'
            '[[ $2 == stop && -n ${STOP_REMOVES:-} ]] && rm -f "$STOP_REMOVES"\n'
            'exit "${ENABLE_RC:-0}"\n'
        )
        (bin_dir / 'systemctl').chmod(0o755)
        filters = self.root / '.config/rclone/gdrive-filters.txt'
        filters.parent.mkdir(parents=True, exist_ok=True)
        filters.write_text('- .Trash/**\n')
        state_dir = self.root / 'state'
        marker_file = state_dir / 'pop-workstation/gdrive-bisync-initialized'
        marker_file.parent.mkdir(parents=True, exist_ok=True)
        write_marker = marker
        unit = (f'[Service]\nExecStart={self.root}/.local/share/mise/shims/rclone bisync "gdrive:" '
                f'"{self.root / "GoogleDrive"}" --resilient --filters-file "{filters}" --verbose')
        env = dict({
            'UNIT_TEXT': unit,
            'PATH': f'{bin_dir}:/usr/bin:/bin',
            'XDG_STATE_HOME': str(state_dir),
            'GDRIVE_OAUTH_ENV': str(self.root / 'missing.env'),
            'GDRIVE_CLIENT_ID': 'cid.apps.googleusercontent.com',
            'GDRIVE_CLIENT_SECRET': 'sec',
            'SC_LOG': str(self.root / 'systemctl.log'),
            'RCLONE_LOG': str(self.root / 'rclone.log'),
            'UNIT_LINE': unit_line,
        }, **extra)
        if write_marker:
            # Made by the script's own function, so it always matches the current format.
            baseline = self.bash('gdrive_baseline_id', env=env)
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            marker_file.write_text(baseline.stdout)
        return env

    def test_auth_gdrive_timer_check_requires_matching_unit_and_warns_on_enable_failure(self):
        sc_log = self.root / 'systemctl.log'
        empty_res = self.bash('auth_gdrive', env=self.gdrive_env(unit_line=''))
        self.assertEqual(empty_res.returncode, 0, empty_res.stderr)
        self.assertNotIn('enable --now', sc_log.read_text())

        sc_log.unlink()
        fail_res = self.bash('auth_gdrive', env=self.gdrive_env(ENABLE_RC='1'))
        self.assertEqual(fail_res.returncode, 0, fail_res.stderr)
        self.assertIn('enable --now rclone-gdrive-bisync.timer', sc_log.read_text())
        self.assertIn('Could not enable rclone-gdrive-bisync.timer', fail_res.stderr)

    def test_auth_gdrive_never_resyncs_without_a_terminal_unless_confirmed(self):
        env = self.gdrive_env(marker=False)
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 1)
        self.assertIn('Run \'mise run auth -- --step gdrive\' in a terminal to review and confirm', res.stderr)
        self.assertNotIn('--resync', (self.root / 'rclone.log').read_text())
        # Refusing changes nothing: the sync timer and service are left alone.
        self.assertNotIn('stop', (self.root / 'systemctl.log').read_text())
        self.assertNotIn('disable', (self.root / 'systemctl.log').read_text())
        res = self.bash('auth_gdrive', env=dict(env, GDRIVE_RESYNC_CONFIRMED='1'), stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('--resync', (self.root / 'rclone.log').read_text())
        # Once confirmed, a running sync is stopped before the resync.
        self.assertIn('--user stop rclone-gdrive-bisync.service', (self.root / 'systemctl.log').read_text())

    def test_auth_gdrive_never_resyncs_while_a_sync_still_runs(self):
        for state in ({'ACTIVE_STATE': 'active'}, {'ACTIVE_STATE': 'deactivating'}, {'SHOW_FAILS': '1'}):
            with self.subTest(state=state):  # Running, stopping, or unknown: none counts as stopped.
                env = self.gdrive_env(marker=False, GDRIVE_RESYNC_CONFIRMED='1', **state)
                res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
                self.assertEqual(res.returncode, 1)
                # Refused at the stop, or earlier if systemctl can't even report the settings.
                self.assertTrue("Couldn't confirm the Google Drive sync stopped" in res.stderr
                                or "couldn't read rclone-gdrive-bisync.service's settings" in res.stderr, res.stderr)
                self.assertNotIn('--resync', (self.root / 'rclone.log').read_text())
        self.assertNotIn('--resync', (self.root / 'rclone.log').read_text())

    def test_auth_gdrive_reads_every_form_of_the_service_settings(self):
        other = self.root / 'other.conf'
        base = self.gdrive_env(marker=False, GDRIVE_RESYNC_CONFIRMED='1')
        cases = {
            'config=': (dict(UNIT_TEXT=base['UNIT_TEXT'] + f' --config={other}'), f'the timer uses {other}'),
            'environment': (dict(UNIT_ENV='RCLONE_CONFIG=/elsewhere'), 'sets rclone options in its environment'),
            'not reloaded': (dict(NEED_RELOAD='yes'), 'systemctl --user daemon-reload'),
            'environment file': (dict(UNIT_ENV_FILES='/etc/rclone.env (ignore_errors=no)'),
                                 'sets rclone options in its environment'),
            'unit config home': (dict(UNIT_ENV='XDG_CONFIG_HOME=/srv/other-config'),
                                 'sets rclone options in its environment'),
            'unit home': (dict(UNIT_ENV='HOME=/srv/other-home'), 'sets rclone options in its environment'),
            'unit unsets': (dict(UNIT_UNSET='XDG_CONFIG_HOME'), 'sets rclone options in its environment'),
            'manager config home': (dict(MANAGER_ENV='XDG_CONFIG_HOME=/srv/other-config\n'),
                                    'the timer uses /srv/other-config/rclone/rclone.conf'),
        }
        for name, (extra, expected) in cases.items():
            with self.subTest(name):
                res = self.bash('auth_gdrive', env=dict(base, **extra), stdin=subprocess.DEVNULL)
                self.assertEqual(res.returncode, 1)
                self.assertIn(expected, res.stderr)

    def test_auth_gdrive_resyncs_from_a_snapshot_of_the_approved_filters(self):
        filters = self.root / '.config/rclone/gdrive-filters.txt'
        env = self.gdrive_env(marker=False, GDRIVE_RESYNC_CONFIRMED='1')
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 0, res.stderr)
        resync = next(line for line in (self.root / 'rclone.log').read_text().splitlines() if '--resync' in line)
        snapshot_dir = self.root / 'state/pop-workstation'
        self.assertRegex(resync, rf'--filters-file {snapshot_dir}/approved-filters\.\w+/filters ')
        # The checksum bisync records sits next to the real file, so the timer can carry on.
        self.assertEqual((filters.parent / (filters.name + '.md5')).read_text().strip(),
                         hashlib.md5(filters.read_bytes()).hexdigest())
        self.assertEqual(list(snapshot_dir.glob('approved-filters.*')), [])

    def test_auth_gdrive_baseline_follows_the_drive_account(self):
        env = self.gdrive_env()  # The baseline was made for account ROOT-A.
        res = self.bash('auth_gdrive', env=dict(env, DRIVE_ROOT='ROOT-B'), stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 1)  # Another account: a new resync must be confirmed.
        self.assertIn('needs a full two-way sync', res.stderr)
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_auth_gdrive_runs_one_setup_at_a_time(self):
        env = self.gdrive_env(marker=False, GDRIVE_RESYNC_CONFIRMED='1')
        lock = self.root / 'state/pop-workstation/gdrive-auth.lock'
        lock.parent.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen(['flock', str(lock), 'sleep', '5'])
        self.addCleanup(holder.kill)
        import time
        time.sleep(0.3)
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 1)
        self.assertIn('Another Google Drive setup is already running', res.stderr)

    def test_auth_gdrive_never_resyncs_without_the_filters_it_showed(self):
        filters = self.root / '.config/rclone/gdrive-filters.txt'
        env = self.gdrive_env(marker=False, GDRIVE_RESYNC_CONFIRMED='1', STOP_REMOVES=str(filters))
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 1)
        self.assertIn('filters changed before the sync started', res.stderr)
        self.assertNotIn('--resync', (self.root / 'rclone.log').read_text())

    def test_auth_gdrive_refuses_a_different_rclone_config_than_the_timer_uses(self):
        other = self.root / 'other-rclone.conf'
        other.write_text('')
        env = self.gdrive_env(marker=False, RCLONE_CONFIG=str(other), GDRIVE_RESYNC_CONFIRMED='1')
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 1)
        self.assertIn(f'rclone config is {other}', res.stderr)
        self.assertNotIn('reconnect', (self.root / 'rclone.log').read_text() if (self.root / 'rclone.log').exists() else '')

    def test_auth_gdrive_refuses_settings_the_timer_would_not_use(self):
        env = self.gdrive_env(marker=False, GDRIVE_LOCAL_DIR=str(self.root / 'Elsewhere'),
                              GDRIVE_RESYNC_CONFIRMED='1')
        res = self.bash('auth_gdrive', env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 1)
        self.assertIn("don't match what the sync timer uses", res.stderr)
        self.assertIn(f'local folder is {self.root / "Elsewhere"}', res.stderr)
        self.assertNotIn('--resync', (self.root / 'rclone.log').read_text())
        # Without the dotfiles' timer there is nothing to disagree with.
        res = self.bash('auth_gdrive', env=dict(env, UNIT_LINE=''), stdin=subprocess.DEVNULL)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_write_gdrive_rclone_config_preserves_other_remotes(self):
        conf = self.root / 'rclone.conf'
        conf.write_text(
            '[b2]\n'
            'type = b2\n'
            'account = acct-123\n\n'
            '[gdrive]\n'
            'type = drive\n'
            'token = {"access_token":"old"}\n'
        )
        res = self.bash(
            'write_gdrive_rclone_config',
            env={
                'RCLONE_CONFIG': str(conf),
                'GDRIVE_REMOTE': 'gdrive',
                'GDRIVE_CLIENT_ID': 'new-cid',
                'GDRIVE_CLIENT_SECRET': 'new-sec',
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        written = conf.read_text()
        self.assertIn('[b2]', written)
        self.assertIn('account = acct-123', written)
        self.assertIn('client_id = new-cid', written)
        self.assertNotIn('access_token', written)

    def test_write_gdrive_rclone_config_refuses_unreadable_or_unparseable_config(self):
        encrypted = self.root / 'encrypted.conf'
        encrypted_body = '# Encrypted rclone configuration File\nRCLONE_ENCRYPT_V0:opaque\n'
        encrypted.write_text(encrypted_body)
        enc_res = self.bash(
            'write_gdrive_rclone_config',
            env={
                'RCLONE_CONFIG': str(encrypted),
                'GDRIVE_REMOTE': 'gdrive',
                'GDRIVE_CLIENT_ID': 'cid',
                'GDRIVE_CLIENT_SECRET': 'sec',
            },
        )
        self.assertNotEqual(enc_res.returncode, 0)
        self.assertIn('Refusing to overwrite', enc_res.stderr)
        self.assertEqual(encrypted.read_text(), encrypted_body)

        if os.geteuid() != 0:
            locked = self.root / 'locked.conf'
            locked_body = '[other]\ntype = s3\n'
            locked.write_text(locked_body)
            locked.chmod(0o000)
            try:
                lock_res = self.bash(
                    'write_gdrive_rclone_config',
                    env={
                        'RCLONE_CONFIG': str(locked),
                        'GDRIVE_REMOTE': 'gdrive',
                        'GDRIVE_CLIENT_ID': 'cid',
                        'GDRIVE_CLIENT_SECRET': 'sec',
                    },
                )
                self.assertNotEqual(lock_res.returncode, 0)
                self.assertIn('Refusing to overwrite', lock_res.stderr)
            finally:
                locked.chmod(0o600)
            self.assertEqual(locked.read_text(), locked_body)

    def test_write_gdrive_rclone_config_uses_rclone_config_file_path(self):
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        custom_conf = self.root / 'legacy/.rclone.conf'
        custom_conf.parent.mkdir(parents=True)
        custom_conf.write_text('[other]\ntype = s3\n')
        (bin_dir / 'rclone').write_text(
            '#!/usr/bin/env bash\n'
            'if [[ "$1 ${2:-}" == "config file" ]]; then\n'
            '  if [[ -n ${FAIL_CONFIG_FILE:-} ]]; then exit 1; fi\n'
            '  printf "Configuration file is stored at:\\n%s\\n" "$CUSTOM_RCLONE_CONF"\n'
            'fi\n'
        )
        (bin_dir / 'rclone').chmod(0o755)

        res = self.bash(
            'unset RCLONE_CONFIG; write_gdrive_rclone_config',
            env={
                'PATH': f'{bin_dir}:/usr/bin:/bin',
                'CUSTOM_RCLONE_CONF': str(custom_conf),
                'GDRIVE_REMOTE': 'gdrive',
                'GDRIVE_CLIENT_ID': 'custom-cid',
                'GDRIVE_CLIENT_SECRET': 'custom-sec',
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        written = custom_conf.read_text()
        self.assertIn('[other]', written)
        self.assertIn('client_id = custom-cid', written)
        self.assertFalse((self.root / '.config/rclone/rclone.conf').exists())

        fallback_conf = self.root / 'fallback.conf'
        fallback_res = self.bash(
            'rclone_config_path',
            env={
                'PATH': f'{bin_dir}:/usr/bin:/bin',
                'CUSTOM_RCLONE_CONF': str(custom_conf),
                'RCLONE_CONFIG': str(fallback_conf),
                'FAIL_CONFIG_FILE': '1',
            },
        )
        self.assertEqual(fallback_res.returncode, 0, fallback_res.stderr)
        self.assertEqual(fallback_res.stdout.strip(), str(fallback_conf))
