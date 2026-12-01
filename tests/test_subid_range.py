"""Unit tests for scripts/subid_range.py."""
import importlib
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
subid = importlib.import_module('subid_range')


class SubidRangeTests(unittest.TestCase):
    def files(self, subuid, subgid=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        uid, gid = Path(temp.name) / 'subuid', Path(temp.name) / 'subgid'
        uid.write_text(subuid)
        gid.write_text(subuid if subgid is None else subgid)
        return [str(uid), str(gid)]

    def test_own_full_range_is_fine(self):
        self.assertTrue(subid.check('me', names={'me', '1000'}, storage=False, files=self.files('other:100000:65536\nme:165536:65536\n'))['ok'])

    def test_missing_range_suggests_one_after_every_existing_range(self):
        result = subid.check('me', names={'me', '1000'}, storage=False, files=self.files('other:100000:65536\n', 'other:100000:65536\nthird:300000:65536\n'))
        self.assertFalse(result['ok'])
        self.assertIn('me has no range', result['problems'][0])
        # Free in both files: past third's range in subgid, not just other's in subuid.
        self.assertEqual(result['command'], 'sudo usermod --add-subuids 365536-431071 --add-subgids 365536-431071 me')

    def test_overlap_with_another_account_is_reported(self):
        result = subid.check('me', names={'me', '1000'}, storage=False, files=self.files('other:100000:65536\nme:120000:65536\n'))
        self.assertFalse(result['ok'])
        self.assertTrue(any("overlaps other's" in p for p in result['problems']))

    def test_too_small_a_range_is_reported(self):
        result = subid.check('me', names={'me', '1000'}, storage=False, files=self.files('me:100000:1000\n'))
        self.assertIn('fewer than 65536', result['problems'][0])


    def test_an_overlap_is_fixed_by_removing_the_bad_range_too(self):
        result = subid.check('me', names={'me', '1000'}, storage=False,
                             files=self.files('ubuntu:100000:65536\nme:100000:65536\n'))
        # No containers yet (the containers role checks before installing Podman): just move the range.
        self.assertEqual(result['command'], 'sudo usermod --del-subuids 100000-165535 --del-subgids 100000-165535 '
                                            '--add-subuids 165536-231071 --add-subgids 165536-231071 me')
        # Existing containers keep files owned by the old IDs, so their storage has to be reset first.
        with_storage = subid.check('me', names={'me', '1000'}, storage=True,
                                   files=self.files('ubuntu:100000:65536\nme:100000:65536\n'))
        self.assertTrue(with_storage['command'].startswith('podman system reset (back up any container data first'))
        self.assertIn('sudo usermod --del-subuids 100000-165535', with_storage['command'])

    def test_a_duplicated_range_is_not_counted_twice(self):
        result = subid.check('me', names={'me', '1000'}, storage=False, files=self.files('me:100000:40000\n1000:100000:40000\n'))
        self.assertIn('fewer than 65536', result['problems'][0])

    def test_entries_by_numeric_uid_count_as_the_users(self):
        self.assertTrue(subid.check('me', names={'me', '1000'}, storage=False, files=self.files('1000:165536:65536\n'))['ok'])

    def test_partly_overlapping_ranges_for_one_account_count_once(self):
        result = subid.check('me', names={'me'}, storage=False, files=self.files('me:100000:40000\nme:120000:40000\n'))
        self.assertIn('fewer than 65536', result['problems'][0])  # 60000 distinct IDs, not 80000.

    def test_unknown_container_storage_counts_as_existing(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as home:
            with mock.patch('shutil.which', return_value=None):
                self.assertFalse(subid.has_container_storage(home))  # Clean default: nothing there.
                (Path(home) / '.config/containers').mkdir(parents=True)
                (Path(home) / '.config/containers/storage.conf').write_text('[storage]\ngraphroot = "/srv/x"\n')
                self.assertTrue(subid.has_container_storage(home))   # Moved elsewhere: can't tell, so assume.

if __name__ == '__main__':
    unittest.main()
