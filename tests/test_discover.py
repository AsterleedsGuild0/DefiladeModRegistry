import unittest

from tools.discover import candidate, eligible
from tools.inspectors import LIMIT


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.record = {'source': {'type': 'github', 'repositoryId': 42}, 'sync': {'mode': 'automatic', 'assetPattern': 'mod-*.zip'}}
        self.repo = {'id': 42, 'private': False, 'archived': False}
        self.file = {'id': 9, 'state': 'uploaded', 'name': 'mod-stable.zip', 'size': LIMIT}
        self.release = {'draft': False, 'prerelease': False, 'assets': [self.file, dict(self.file, name='symbols.zip')]}

    def test_source_policy(self):
        for mode in ('automatic', 'assisted', 'disabled', 'author-push'):
            self.record['sync']['mode'] = mode
            self.assertEqual(eligible(self.record), mode in ('automatic', 'assisted'))
        self.record['sync']['mode'] = 'automatic'
        self.record['source']['type'] = 'nexus'
        self.assertFalse(eligible(self.record))

    def test_distinct_asset_only(self):
        history = [{'artifacts': [{'origin': {'fileId': '8'}}]}]
        self.assertEqual(candidate(self.record, self.repo, self.release, history)['id'], 9)
        self.record['submission'] = {'assetId': 9}
        self.assertIsNone(candidate(self.record, self.repo, self.release, history))
        self.file['id'] = 8
        self.assertIsNone(candidate(self.record, self.repo, self.release, history))

    def test_invalid_upstream(self):
        for changes in ({'id': 43}, {'private': True}, {'archived': True}):
            with self.assertRaises(ValueError):
                candidate(self.record, self.repo | changes, self.release, [])
        for changes in ({'draft': True}, {'prerelease': True}, {'assets': []}, {'assets': [self.file, self.file]},
                        {'assets': [dict(self.file, size=LIMIT + 1)]}, {'assets': [dict(self.file, state='new')]}):
            with self.assertRaises(ValueError):
                candidate(self.record, self.repo, self.release | changes, [])
