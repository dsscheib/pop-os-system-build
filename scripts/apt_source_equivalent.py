#!/usr/bin/env python3
"""Say whether a deb822 .sources file fully replaces a legacy APT source file.

  apt_source_equivalent.py LEGACY REPLACEMENT

Exits 0 when every enabled entry in LEGACY (one-line .list or deb822 .sources)
is served by an enabled, signed entry in REPLACEMENT with the same URI, suite
and components, so deleting LEGACY changes nothing APT can install. Exits 1
otherwise (and when either file can't be read), printing why.
"""
from pathlib import Path
import sys


def norm_uri(uri):
    return uri.rstrip('/') + '/'


def one_line_entries(text):
    for line in text.splitlines():
        words = line.split('#', 1)[0].split()
        if not words or words[0] != 'deb':
            continue
        words = words[1:]
        if words and words[0].startswith('['):
            while words and not words[0].endswith(']'):
                words.pop(0)
            if words:
                words.pop(0)  # The closing "[...]" word.
        if len(words) >= 2:
            uri, suite, components = words[0], words[1], tuple(sorted(words[2:]))
            yield norm_uri(uri), suite, components


def deb822_stanzas(text):
    stanza, key = {}, None
    for line in text.splitlines() + ['']:
        if not line.strip():
            if stanza:
                yield stanza
            stanza, key = {}, None
        elif line.startswith('#'):
            continue
        elif line[0].isspace() and key:
            stanza[key] += ' ' + line.strip()
        elif ':' in line:
            key, _, value = line.partition(':')
            key = key.strip().lower()
            stanza[key] = value.strip()


def deb822_entries(text, need_signed=False):
    for stanza in deb822_stanzas(text):
        if stanza.get('enabled', 'yes').lower() == 'no' or 'deb' not in stanza.get('types', '').split():
            continue
        if need_signed and not stanza.get('signed-by'):
            continue
        components = tuple(sorted(stanza.get('components', '').split()))
        for uri in stanza.get('uris', '').split():
            for suite in stanza.get('suites', '').split():
                # A flat repository ("suite/") has no components.
                if components or suite.endswith('/'):
                    yield norm_uri(uri), suite, components


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        raise SystemExit(__doc__.splitlines()[2].strip())
    try:
        legacy_text, replacement_text = (Path(a).read_text() for a in args)
    except (OSError, UnicodeDecodeError) as error:
        print(f"can't read: {error}")
        return 1
    legacy = set(one_line_entries(legacy_text)) | set(deb822_entries(legacy_text))
    replacement = set(deb822_entries(replacement_text, need_signed=True))
    if not legacy:
        print('the legacy file has no enabled entries')
        return 0  # Nothing in it for APT to read.
    missing = legacy - replacement
    if missing:
        print('not served by the replacement: ' + ', '.join(' '.join([u, s, *c]) for u, s, c in sorted(missing)))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
