import base64
import os
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import test_registry as fixtures
from tools.review import approval, attest, authenticate, candidates, sandbox, sha
from tools.scanner import scan, static_checks


class Review(unittest.TestCase):
    def setUp(self):
        f = fixtures.Registry()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.seed()
        self.f = f
        self.batch = candidates(f.base, 'a' * 40)
        self.now = datetime.now(UTC)
        self.report = dict(batch=self.batch, reports={}, submittedBy=2, scannedAt=self.now.isoformat())
        for key, candidate in self.batch['artifacts'].items():
            self.report['reports'][key] = dict(result='PASS', identity=candidate['identity'], artifactSha256=candidate['sha256'],
                                               scannedAt=self.now.isoformat(), submittedBy=2, scannerVersions=dict(yara='4', pefile='1', clamav='1'), findings=[])

    def test_native_and_script_rules(self):
        files = fixtures.sample('dfl')
        files['dfl/plugins/demo/main.gd'] = '# HTTPRequest\n# FileAccess\n# OS.execute'
        fixtures.pack(self.f.file, files)
        with TemporaryDirectory() as work:
            _, findings = static_checks(self.f.file, Path(work))
        self.assertEqual({r['ruleId'] for r in findings}, {'ExternalProcess', 'ExternalFiles', 'NetworkAccess'})
        files['dfl/plugins/demo/icon.png'] = 'MZ'
        fixtures.pack(self.f.file, files)
        self.assertEqual(scan(self.f.file)['result'], 'BLOCK')

    def test_missing_av_fails_closed(self):
        if os.getenv('SCANNER_DOCKER'):
            self.skipTest('use container check')
        import shutil
        if shutil.which('clamscan'):
            self.skipTest('AV is installed')
        fixtures.pack(self.f.file, fixtures.sample('dfl'))
        self.assertEqual(scan(self.f.file)['result'], 'ERROR')

    @unittest.skipUnless(os.getenv('SCANNER_DOCKER'), 'requires the offline worker image')
    def test_container(self):
        versions = sandbox()
        for loader, expected in [('dfl', 'PASS'), ('se', 'WARNING')]:
            fixtures.pack(self.f.file, fixtures.sample(loader))
            result = sandbox(self.f.file)
            self.assertEqual(result['result'], expected)
            self.assertEqual(result['scannerVersions'], versions)

    def test_attestation(self):
        signer = Ed25519PrivateKey.generate()
        public = base64.b64encode(signer.public_key().public_bytes_raw())
        raw = attest(self.report, base64.b64encode(signer.private_bytes_raw()))
        self.assertEqual(authenticate(raw, sha(raw), public), self.report)
        replaced = raw.replace(b'PASS', b'FAIL')
        with self.assertRaises(InvalidSignature):
            authenticate(replaced, sha(replaced), public)
        with self.assertRaises(ValueError):
            authenticate(raw, sha(replaced), public)

    def test_warning_and_authorization(self):
        scan = self.report['reports']['example.se/r1']
        scan.update(result='WARNING', findings=[dict(ruleId='OpaqueResource', entry=1)])
        reasons = {'example.se/r1:0': 'inspected the resource bundle'}
        allowed = {1, 2, 3}
        for actor, notes in [(1, reasons), (2, reasons), (4, reasons), (3, {}), (3, {'example.se/r1:0': ' '})]:
            with self.assertRaises(ValueError):
                approval(self.batch, self.report, actor, allowed, notes, self.now)
        decision = approval(self.batch, self.report, 3, allowed, reasons, self.now)
        self.assertEqual(decision['resolutions'], reasons)
        for status in ('ERROR', 'BLOCK', 'unknown'):
            scan['result'] = status
            with self.assertRaises(ValueError):
                approval(self.batch, self.report, 3, allowed, reasons, self.now)

    def test_changed_releases_only(self):
        first, second = 'example.dfl/r1', 'example.se/r1'
        scan = self.report['reports'][first]
        scan.update(result='WARNING', findings=[dict(ruleId='NetworkAccess', entry=1)])
        previous = approval(self.batch, self.report, 3, {3}, {first + ':0': 'checked'}, self.now)['approvals']
        self.batch['artifacts'][second]['owners'] = [4]
        decision = approval(self.batch, self.report, 1, {1}, {}, self.now, previous)
        self.assertEqual(decision['approvals'][first]['reviewer'], 3)
        self.assertEqual(decision['approvals'][second]['reviewer'], 1)
        with self.assertRaisesRegex(ValueError, 'author'):
            approval(self.batch, self.report, 4, {4}, {}, self.now, previous)
        scan['findings'][0]['entry'] = 2
        with self.assertRaisesRegex(ValueError, 'author'):
            approval(self.batch, self.report, 1, {1}, {}, self.now, previous)
        with self.assertRaisesRegex(ValueError, 'disposition'):
            approval(self.batch, self.report, 3, {3}, {}, self.now, previous)

    def test_permission_change_invalidates_only_affected_approval(self):
        fixtures.write(self.f.base / 'permissions/dfl.json',
                       dict(modId='example.dfl', redistribution=True, evidenceSha256='2'*64))
        changed = candidates(self.f.base, 'b'*40)['artifacts']
        self.assertEqual(changed['example.se/r1'], self.batch['artifacts']['example.se/r1'])
        self.assertNotEqual(changed['example.dfl/r1'], self.batch['artifacts']['example.dfl/r1'])

    def test_reissued_batch_cannot_refresh_scan(self):
        scan = self.report['reports']['example.se/r1']
        scan['submittedBy'] = 3
        with self.assertRaisesRegex(ValueError, 'original scanner'):
            approval(self.batch, self.report, 3, {3}, {}, self.now)
        scan['scannedAt'] = (self.now - timedelta(hours=25)).isoformat()
        with self.assertRaisesRegex(ValueError, 'expired scan'):
            approval(self.batch, self.report, 4, {4}, {}, self.now)

    def test_stale_report(self):
        for field in ('sourceCommit', 'policyVersion', 'treeSha256'):
            batch = dict(self.batch, **{field: 'changed'})
            with self.assertRaises(ValueError):
                approval(batch, self.report, 3, {3}, {}, self.now)
        with self.assertRaises(ValueError):
            approval(self.batch, self.report, 3, {3}, {}, self.now + timedelta(hours=25))
        report = deepcopy(self.report)
        report['reports']['example.se/r1']['artifactSha256'] = 'f' * 64
        with self.assertRaises(ValueError):
            approval(self.batch, report, 3, {3}, {}, self.now)
