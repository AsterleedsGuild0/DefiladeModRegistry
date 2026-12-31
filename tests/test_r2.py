import json
from datetime import UTC, datetime
from email.utils import format_datetime
import os
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import boto3
from botocore.config import Config

import test_registry as fixtures
from tools.r2 import upload
from tools.cleanup import remove
from tools.portal import check_budget
from tools.registry import rotate
from tools.review import candidates, freeze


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
