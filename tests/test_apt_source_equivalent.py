"""Unit tests for scripts/apt_source_equivalent.py."""
import importlib
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
equivalent = importlib.import_module('apt_source_equivalent')

STANZA = 'Types: deb\nURIs: {uri}\nSuites: {suite}\nComponents: {comp}\nSigned-By: /etc/apt/keyrings/k.asc\n'


class AptSourceEquivalentTests(unittest.TestCase):
    def check(self, legacy, replacement):
        with tempfile.TemporaryDirectory() as temp:
            a, b = Path(temp) / 'a.list', Path(temp) / 'b.sources'
            a.write_text(legacy)
            b.write_text(replacement)
            return equivalent.main([str(a), str(b)])

    def test_same_uri_suite_and_components_is_equivalent(self):
        legacy = 'deb [arch=amd64 signed-by=/x.gpg] https://dl.google.com/linux/chrome/deb/ stable main\n'
        self.assertEqual(self.check(legacy, STANZA.format(uri='https://dl.google.com/linux/chrome/deb', suite='stable',
                                                          comp='main')), 0)

    def test_any_difference_keeps_the_legacy_file(self):
        legacy = 'deb https://ppa.example/kicad-10/ubuntu noble main\n'
        for name, replacement in {
            'other path': STANZA.format(uri='https://ppa.example/kicad-9/ubuntu', suite='noble', comp='main'),
            'other suite': STANZA.format(uri='https://ppa.example/kicad-10/ubuntu', suite='jammy', comp='main'),
            'missing component': STANZA.format(uri='https://ppa.example/kicad-10/ubuntu', suite='noble', comp='contrib'),
            'disabled': STANZA.format(uri='https://ppa.example/kicad-10/ubuntu', suite='noble', comp='main')
                        + 'Enabled: no\n',
            'unsigned': STANZA.format(uri='https://ppa.example/kicad-10/ubuntu', suite='noble', comp='main')
                        .replace('Signed-By: /etc/apt/keyrings/k.asc\n', ''),
            'empty': '',
        }.items():
            with self.subTest(name):
                self.assertEqual(self.check(legacy, replacement), 1)

    def test_deb822_legacy_files_and_flat_repositories(self):
        legacy = 'Types: deb\nURIs: https://downloads.example/apt/latest\nSuites: latest\nComponents: main\n'
        self.assertEqual(self.check(legacy, STANZA.format(uri='https://downloads.example/apt/latest/', suite='latest',
                                                          comp='main')), 0)
        flat = 'deb https://flat.example/repo ./\n'
        flat_replacement = ('Types: deb\nURIs: https://flat.example/repo\nSuites: ./\n'
                            'Signed-By: /etc/apt/keyrings/k.asc\n')
        self.assertEqual(self.check(flat, flat_replacement), 0)


if __name__ == '__main__':
    unittest.main()
