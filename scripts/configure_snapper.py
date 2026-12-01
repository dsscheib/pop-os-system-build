#!/usr/bin/env python3
"""Update Snapper shell-style config as data; preserve other registered configs."""
from pathlib import Path
import re
import shlex
import sys
from st_assets import atomic_text


def read_assignments(text):
    return {m[1]: shlex.split(m[2])[0] if shlex.split(m[2]) else ''
            for m in re.finditer(r'^([A-Z_]+)=(.*)$', text, re.MULTILINE)}


def update(text, settings):
    for key, value in settings.items():
        replacement = key + '=' + '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
        pattern = r'^' + re.escape(key) + '=.*$'
        if re.search(pattern, text, re.MULTILINE):
            text = re.sub(pattern, lambda _: replacement, text, flags=re.MULTILINE)
        else:
            text = text.rstrip() + '\n' + replacement + '\n'
    return text


TEMPLATES = ('/etc/snapper/config-templates/default', '/usr/share/snapper/config-templates/default')


def configure(root_config, default_config, initialize=False, templates=TEMPLATES, dry_run=False):
    root = Path(root_config)
    defaults = Path(default_config)
    text = root.read_text()
    # A config still identical to Snapper's template was copied by a run that stopped
    # before this script finished: finish initializing it instead of treating it as
    # someone's existing config (some templates even leave SUBVOLUME empty).
    if not initialize and any(Path(t).is_file() and Path(t).read_text() == text for t in templates):
        initialize = True
    values = read_assignments(text)
    if not initialize and values.get('SUBVOLUME', '/') != '/':
        raise ValueError('Existing root Snapper config describes another subvolume')
    settings = {'SUBVOLUME': '/', 'FSTYPE': 'btrfs'}
    if initialize:
        settings.update(NUMBER_CLEANUP='yes', NUMBER_MIN_AGE='1800', NUMBER_LIMIT='10',
                        NUMBER_LIMIT_IMPORTANT='5', TIMELINE_CREATE='no', TIMELINE_CLEANUP='yes')
    # Existing retention and access settings are preserved. Add the admin group.
    import grp
    group = 'sudo' if any(g.gr_name == 'sudo' for g in grp.getgrall()) else 'root'
    groups = list(dict.fromkeys(values.get('ALLOW_GROUPS', '').split() + [group]))
    settings.update(ALLOW_GROUPS=' '.join(groups), SYNC_ACL='yes')
    changed = False
    root_backup = root.with_name(root.name + '.pre-pop-setup')
    if not root_backup.exists() and not dry_run:
        atomic_text(root_backup, text, 0o600)
    updated_root = update(text, settings)
    if updated_root != text or (root.stat().st_mode & 0o777) != 0o640:
        if not dry_run:
            atomic_text(root, updated_root, 0o640)
        changed = True
    defaults_text = defaults.read_text() if defaults.exists() else ''
    default_values = read_assignments(defaults_text)
    names = list(dict.fromkeys(default_values.get('SNAPPER_CONFIGS', '').split() + ['root']))
    defaults_backup = defaults.with_name(defaults.name + '.pre-pop-setup')
    if not defaults_backup.exists() and not dry_run:
        atomic_text(defaults_backup, defaults_text, 0o600)
    # Disable distribution-provided APT hooks; our helper provides the paired ones.
    updated_defaults = update(defaults_text, {'SNAPPER_CONFIGS': ' '.join(names), 'DISABLE_APT_SNAPSHOT': 'yes'})
    if not defaults.exists() or updated_defaults != defaults_text or (defaults.stat().st_mode & 0o777) != 0o644:
        if not dry_run:
            atomic_text(defaults, updated_defaults, 0o644)
        changed = True
    return changed


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--initialize', action='store_true')
    parser.add_argument('--check', action='store_true', help='Report whether anything would change; write nothing')
    parser.add_argument('root', nargs='?', default='/etc/snapper/configs/root')
    parser.add_argument('defaults', nargs='?', default='/etc/default/snapper')
    args = parser.parse_args()
    changed = configure(args.root, args.defaults, args.initialize, dry_run=args.check)
    if args.check:
        print('Snapper configuration would be updated.' if changed else 'Snapper configuration already up to date.')
    else:
        print('Snapper configuration updated.' if changed else 'Snapper configuration already up to date.')
