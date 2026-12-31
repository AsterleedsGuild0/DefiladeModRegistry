import base64
import json
from datetime import UTC, datetime, timedelta
import hashlib
from email.utils import format_datetime
import os
import subprocess
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import boto3
from botocore.config import Config

import test_registry as fixtures
from tools.r2 import renew, upload
from tools.cleanup import remove
from tools.portal import check_budget
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tuf.api.metadata import Metadata
from tools.registry import publish, rotate
from tools.review import CACHE, attest, candidates, encode, freeze, published_reviews, scan_batch, sha, authorize


class Objects(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        file = self.server.root / self.path.lstrip('/')
        self.send_response(200)
        self.send_header('ETag', '"test"')
        self.send_header('Content-Length', str(file.stat().st_size))
        self.send_header('Last-Modified', format_datetime(datetime.fromtimestamp(int(file.stat().st_mtime), UTC), usegmt=True))
        self.end_headers()

    def do_DELETE(self):
        (self.server.root / self.path.lstrip('/')).unlink()
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if self.path.startswith('/meta?list-type=2'):
            entries = ''.join(f'<CommonPrefixes><Prefix>revisions/{p.name}/</Prefix></CommonPrefixes>'
                              for p in (self.server.root / 'meta/revisions').iterdir())
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f'<ListBucketResult><IsTruncated>false</IsTruncated>{entries}</ListBucketResult>'.encode())
            return
        file = self.server.root / self.path.lstrip('/')
        if not file.exists():
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'<Error><Code>NoSuchKey</Code></Error>')
            return
        self.send_response(200)
        self.send_header('ETag', '"test"')
        self.send_header('Content-Length', str(file.stat().st_size))
        self.end_headers()
        self.wfile.write(file.read_bytes())

    def do_PUT(self):
        file = self.server.root / self.path.lstrip('/')
        content = self.rfile.read(int(self.headers['Content-Length']))
        if file.exists() and self.headers.get('If-Match') != '"test"' or not file.exists() and self.headers.get('If-None-Match') != '*':
            self.send_error(412)
            return
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        self.send_response(200)
        self.end_headers()


class Distribution(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.Registry()
        f.setUp()
        self.addCleanup(f.doCleanups)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Objects)
        server.root = f.root / 'buckets'
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        client = boto3.client('s3', region_name='auto', endpoint_url=f'http://127.0.0.1:{server.server_port}', aws_access_key_id='test', aws_secret_access_key='test', config=Config(request_checksum_calculation='when_required'))
        self.server, self.client = server, client

    def test_storage_guard_and_cleanup(self):
        server, client = self.server, self.client
        budget = server.root / 'intake/maintenance/budget.json'
        check_budget(client, 'intake')
        fixtures.write(budget, {'paused': True})
        with self.assertRaisesRegex(ValueError, 'paused'):
            check_budget(client, 'intake')
        fixtures.write(budget, {'paused': False})
        check_budget(client, 'intake')
        name = 'staging/incoming/' + 'a' * 64 + '.zip'
        file = server.root / name
        file.parent.mkdir(parents=True)
        file.write_bytes(b'abc')
        buckets = {'staging': 'staging'}
        stamp = ['"old"', 3, datetime.fromtimestamp(int(file.stat().st_mtime), UTC).isoformat()]
        with self.assertRaisesRegex(ValueError, 'object changed'):
            remove(client, buckets, name, stamp)
        self.assertEqual(file.read_bytes(), b'abc')
        stamp[0] = '"test"'
        remove(client, buckets, name, stamp)
        self.assertFalse(file.exists())
        self.assertTrue(budget.exists())

    def test_signed_scan_cache(self):
        f = self.f
        f.seed()
        batch = candidates(f.base, 'a'*40)
        signer = base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw()).decode()
        versions = dict(yara='4', pefile='1', clamav='1/db1')
        calls = []

        def worker(path=None):
            if path is None:
                return versions
            h = sha(path.read_bytes())
            calls.append(h)
            item = next(a for a in batch['artifacts'].values() if a['sha256'] == h)
            return dict(result='PASS', scannerVersions=versions, artifactSha256=h, identity=item['identity'], findings=[])

        staging = self.server.root / 'staging'
        for item in batch['artifacts'].values():
            name = item['sha256'] + '.zip'
            incoming = staging / 'incoming' / name
            incoming.parent.mkdir(parents=True, exist_ok=True)
            incoming.write_bytes((f.root / name).read_bytes())

        def run(force=False):
            calls.clear()
            return scan_batch(self.client, 'staging', 'packages', batch, force)

        with patch.dict(os.environ, GITHUB_ACTOR_ID='2', GITHUB_RUN_ID='8', SCAN_PRIVATE_B64=signer), patch('tools.review.sandbox', worker):
            report = run()
            self.assertEqual(len(calls), 2)
            cache = staging / CACHE
            cache.parent.mkdir()
            raw = attest(report, signer)
            cache.write_bytes(raw)
            batch['sourceCommit'] = 'b'*40
            self.assertEqual(run()['reports'], report['reports'])
            self.assertEqual(calls, [])
            run(True)
            self.assertEqual(len(calls), 2)
            versions = dict(versions, clamav='1/db2')
            run()
            self.assertEqual(len(calls), 2)
            versions = dict(versions, clamav='1/db1')
            cache.write_bytes(raw.replace(b'PASS', b'FAIL'))
            run()
            self.assertEqual(len(calls), 2)
            item = report['reports']['example.se/r1']
            item['scannedAt'] = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
            cache.write_bytes(attest(report, signer))
            run()
            self.assertEqual(calls, [item['artifactSha256']])
            batch['policyVersion'] = 'c'*64
            run()
            self.assertEqual(len(calls), 2)

    def test_renew_only_published_snapshot(self):
        f = self.f
        f.seed()
        root = Metadata.from_bytes(f.anchor.read_bytes())
        def baseline():
            return published_reviews(self.client, 'staging', 'meta', root)
        batch = candidates(f.base, 'a'*40)
        signer = Ed25519PrivateKey.generate()
        now = datetime.now(UTC).isoformat()
        scans = {k: dict(result='PASS', identity=a['identity'], artifactSha256=a['sha256'], findings=[],
                         scannedAt=now, submittedBy=2, scannerVersions=dict(yara='4', pefile='1', clamav='1'))
                 for k, a in batch['artifacts'].items()}
        raw = attest(dict(batch=batch, reports=scans, submittedBy=2, scannedAt=now), base64.b64encode(signer.private_bytes_raw()))
        self.client.put_object(Bucket='staging', Key=f'reports/{sha(raw)}.json', Body=raw, IfNoneMatch='*')
        with patch.dict(os.environ, REPORT_SHA256=sha(raw), GITHUB_SHA='a'*40, GITHUB_RUN_ID='1', GITHUB_ACTOR_ID='3',
                        REVIEWER_IDS='3', RESOLUTIONS='{}', TUF_ROOT_B64=base64.b64encode(f.anchor.read_bytes()).decode(),
                        SCAN_PUBLIC_B64=base64.b64encode(signer.public_key().public_bytes_raw()).decode()):
            ref = authorize(self.client, 'staging', 'meta', f.base, 1)
        self.assertEqual(baseline(), {})
        publish(f.keys, f.base, f.root, f.output, review=ref)
        upload(self.client, 'meta', 'packages', f.anchor, f.site)
        now = datetime.now(UTC)
        def run(name, days):
            return renew(self.client, 'meta', f.keys, f.root / name, now + timedelta(days=days))
        self.assertEqual(run('early', 0), 1)
        meta = self.server.root / 'meta'
        (meta / 'revisions/2').mkdir()
        fixtures.write(f.base / 'revocations/unapproved.json', dict(scope='release', modId='example.dfl', releaseId='r1', reason='pending'))
        self.assertEqual(run('due', 5), 3)
        self.assertEqual(baseline()['example.se/r1']['reportSha256'], sha(raw))
        (self.server.root / 'staging' / ref).write_bytes(encode({'approvals': {}}))
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            baseline()
        previous = json.loads((meta / 'revisions/1/snapshots/1/catalog.json').read_bytes())
        current = json.loads((meta / 'revisions/3/snapshots/3/catalog.json').read_bytes())
        self.assertEqual(current, previous | {'revision': 3})
        self.assertEqual(json.loads((meta / 'metadata/timestamp.json').read_bytes())['signed']['version'], 3)
        manifest = meta / 'revisions/3/snapshots/3/mods/example.se.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
            run('corrupt', 10)
        self.assertFalse((meta / 'revisions/4').exists())

    def test_duplicate_requires_intact_public_copy(self):
        h = hashlib.sha256(b'abc').hexdigest()
        name = f'staging/frozen/{h}.zip'
        file = self.server.root / name
        backup = self.server.root / f'packages/blobs/sha256/{h[:2]}/{h}.zip'
        for path in [file, backup]:
            path.parent.mkdir(parents=True)
        file.write_bytes(b'abc')
        backup.write_bytes(b'bad')
        stamp = ['"test"', 3, datetime.fromtimestamp(int(file.stat().st_mtime), UTC).isoformat(), '"test"']
        buckets = {'staging': 'staging', 'packages': 'packages'}
        with self.assertRaisesRegex(ValueError, 'invalid backup'):
            remove(self.client, buckets, name, stamp)
        self.assertTrue(file.exists())
        backup.write_bytes(b'abc')
        remove(self.client, buckets, name, stamp)
        self.assertFalse(file.exists())
        self.assertEqual(backup.read_bytes(), b'abc')

    def test_conditional_release(self):
        f, server, client = self.f, self.server, self.client
        f.seed(keep_root=True)
        original = f.anchor.read_bytes()
        pointer = server.root / 'meta/metadata/timestamp.json'
        record = candidates(f.base, 'a'*40)['artifacts']['example.se/r1']
        name = record['sha256'] + '.zip'
        incoming = server.root / 'staging/incoming' / name
        incoming.parent.mkdir(parents=True)
        incoming.write_bytes((f.root / name).read_bytes())
        artifact = f.root / 'staged'
        freeze(client, 'staging', 'packages', record, artifact)
        incoming.write_bytes(b'x'*record['size'])
        freeze(client, 'staging', 'packages', record, artifact)
        self.assertEqual(artifact.read_bytes(), (f.root / name).read_bytes())
        (server.root / 'staging/frozen' / name).write_bytes(incoming.read_bytes())
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            freeze(client, 'staging', 'packages', record, artifact)

        def send(rev):
            return upload(client, 'meta', 'packages', f.anchor, f.output / str(rev))

        for rev in range(1, 4):
            if rev == 2:
                rotate(f.keys, f.root / 'rotated')
                f.keys = f.root / 'rotated'
                f.anchor = f.keys / 'root.json'
                for loader in ('se', 'dfl'):
                    folder = f.base / 'releases' / ('example.' + loader)
                    r = json.loads((folder / 'r1.json').read_bytes())
                    data = fixtures.sample(loader)
                    if loader == 'se':
                        data['mods/SE.demo/mod.json'] = data['mods/SE.demo/mod.json'].replace('1.2.0', '1.3.0')
                        r['version'] = 'v1.3.0'
                    else:
                        data['dfl/plugins/demo/main.gd'] += '\n# revision 2'
                    h = fixtures.pack(f.file, data)
                    r.update(sequence=2, releaseId='r2')
                    r['artifacts'][0].update(sha256=h, size=f.file.stat().st_size)
                    f.file.rename(f.root / (h + '.zip'))
                    fixtures.write(folder / 'r2.json', r)
            if rev == 3:
                fixtures.write(f.base / 'revocations/bad.json', dict(scope='hash', sha256=h, reason='withdrawn'))
            f.publish()
            self.assertEqual(send(rev), rev)
            self.assertEqual(json.loads(pointer.read_bytes())['signed']['version'], rev)
            (server.root / f'stamp{rev}').write_bytes(pointer.read_bytes())
        with self.assertRaisesRegex(ValueError, 'increase'):
            send(2)
        self.assertEqual(pointer.read_bytes(), (server.root / 'stamp3').read_bytes())
        if os.getenv('MANAGER_REPO'):
            (server.root / 'root.json').write_bytes(original)
            subprocess.run([os.getenv('GO', 'go'), 'test', '-count=1', '-run', '^TestSignedRegistry$', '-v', '.'], cwd=Path(os.environ['MANAGER_REPO']), env=dict(os.environ, REGISTRY_FIXTURE=str(server.root)), check=True)
