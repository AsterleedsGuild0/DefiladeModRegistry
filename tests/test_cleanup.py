import unittest
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import test_registry as fixtures
from tools.cleanup import POINTER, budget, leases, plan, snapshots, submission
from tools.inspectors import decode


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(UTC)
        self.h = 'a' * 64
        self.obj = dict(Size=45, ETag='original', LastModified=self.now - timedelta(days=14))
        self.key = f'blobs/sha256/aa/{self.h}.zip'
        self.objects = {'packages': {self.key: self.obj}, 'staging': {f'frozen/{self.h}.zip': self.obj}}

    def test_continuous_grace_and_revalidation(self):
        marks = {}
        for day in range(7):
            marks, expired = plan(self.objects, {}, marks, self.now + timedelta(days=day))
            self.assertEqual(expired, [])
        due = self.now + timedelta(days=7)
        self.assertEqual(set(plan(self.objects, {}, marks, due)[1]), {'packages/' + self.key, f'staging/frozen/{self.h}.zip'})
        self.assertEqual(plan(self.objects, {self.h: {'PR:42'}}, marks, due), ({}, []))
        self.assertEqual(plan(self.objects, {}, marks, due + timedelta(days=3))[1], [])
        self.obj['ETag'] = 'replacement'
        self.assertEqual(plan(self.objects, {}, marks, due)[1], [])

    def test_only_idle_staging_copy_can_be_retired(self):
        refs = {self.h: {'snapshot:1/demo/r1', 'release:demo/r1'}}
        marks = {}
        for day in range(8):
            marks, expired = plan(self.objects, refs, marks, self.now + timedelta(days=day))
        self.assertEqual(expired, [f'staging/frozen/{self.h}.zip'])
        for reason in ('PR:4', 'scan:review', 'intake:report', 'partial:2'):
            self.assertEqual(plan(self.objects, {self.h: refs[self.h] | {reason}}, marks, self.now + timedelta(days=7)), ({}, []))
        self.objects['packages'].clear()
        self.assertEqual(plan(self.objects, refs, marks, self.now + timedelta(days=7)), ({}, []))

    def test_unknown_paths_and_reports_never_selected(self):
        objects = {'packages': {self.key.replace('/aa/', '/ff/'): self.obj},
                   'staging': {k: self.obj for k in ['reviews/1/a.json', 'reports/a.json', 'frozen/manual.zip', 'metadata/timestamp.json']}}
        self.assertEqual(plan(objects, {}, {}, self.now), ({}, []))

    def test_pending_review_or_recent_scan_pins_shared_hash(self):
        refs = defaultdict(set)
        submission({'submission': {'sha256': self.h}}, 'PR:5', refs)
        data = {'intake-reports/a.json': {'report': {'artifactSha256': self.h}},
                'reports/b.json': {'report': {'batch': {'artifacts': {'mod/r1': {'sha256': self.h}}}}}}
        leases({key: {'LastModified': self.now} for key in data}, data.__getitem__, self.now, refs)
        self.assertEqual(refs[self.h], {'PR:5', 'intake:intake-reports/a.json', 'scan:reports/b.json'})
        refs[self.h].remove('PR:5')
        self.assertEqual(plan(self.objects, refs, {}, self.now), ({}, []))

    def test_history_expiry_and_rollback(self):
        f = fixtures.Registry()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.seed()
        h = decode((f.base / 'releases/example.dfl/r1.json').read_bytes())['artifacts'][0]['sha256']
        f.publish()
        fixtures.write(f.base / 'revocations/one.json', dict(scope='release', modId='example.dfl', releaseId='r1', reason='removed'))
        f.publish()
        f.publish()
        paths = {POINTER: f.output / '3/metadata/timestamp.json'}
        for path in f.output.rglob('*.json'):
            paths['revisions/' + path.relative_to(f.output).as_posix()] = path

        def load(key, ref=None):
            return decode(paths[key].read_bytes())

        refs = defaultdict(set)
        snapshots(paths, load, self.now, refs)
        self.assertIn('snapshot:1/example.dfl/r1', refs[h])
        refs.clear()
        snapshots(paths, load, self.now + timedelta(days=10), refs)
        self.assertNotIn(h, refs)
        reasons = set.union(*refs.values())
        self.assertIn('snapshot:2/example.se/r1', reasons)
        self.assertIn('snapshot:3/example.se/r1', reasons)
        paths['revisions/4/snapshots/4/mods/example.dfl.json'] = paths['revisions/1/snapshots/1/mods/example.dfl.json']
        refs.clear()
        snapshots(paths, load, self.now, refs)
        self.assertIn('partial:4', refs[h])
        current = paths.pop('revisions/3/targets/index.json')
        with self.assertRaisesRegex(ValueError, 'missing current'):
            snapshots(paths, load, self.now, refs)
        paths['revisions/3/targets/index.json'] = current
        del paths['revisions/2/snapshots/2/catalog.json']
        with self.assertRaises(KeyError):
            snapshots(paths, load, self.now, refs)

    def test_account_budget_thresholds(self):
        for n, warn, pause in [(7_999_999_999, False, False), (8_000_000_000, True, False),
                               (8_999_999_999, True, False), (9_000_000_000, True, True)]:
            status = budget(self.objects, n - 90)
            self.assertEqual((status['bytes'], status['warning'], status['paused']), (n, warn, pause))
