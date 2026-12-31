import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

from jsonschema import ValidationError
from tuf.api.exceptions import RepositoryError

from tools.catalog import records, validate
from tools.inspectors import decode, inspect_package
from tools.registry import init, publish, verify
from tools.validate_pr import check


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding='utf8')


def sample(loader):
    if loader == 'dfl':
        return {'dfl/plugins/demo/plugin.json': '{"id":"demo","version":"1.2.0","api":2}', 'dfl/plugins/demo/main.gd': 'extends Node'}
    return {'mods/SE.demo/mod.json': '{"id":"SE.demo","version":"v1.2.0","packs":["demo.pck"]}', 'mods/SE.demo/demo.pck': 'fixture'}


def pack(file, entries):
    with ZipFile(file, 'w', ZIP_DEFLATED) as archive:
        for path, data in entries.items():
            archive.writestr(path, data)
    return hashlib.sha256(file.read_bytes()).hexdigest()


class Registry(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / 'registry'
        self.keys = self.root / 'keys'
        self.anchor = self.keys / 'root.json'
        self.output = self.root / 'output'
        self.site = self.output / '1'
        self.file = self.root / 'example.zip'

    def seed(self, keep_root=False):
        init(self.keys)
        if not keep_root:
            (self.keys / 'root.pem').unlink()
        for loader, plugin in [('dfl', 'demo'), ('se', 'SE.demo')]:
            h = pack(self.file, sample(loader))
            size = self.file.stat().st_size
            self.file.rename(self.root / (h + '.zip'))
            mid = 'example.' + loader
            common = dict(schemaVersion=1, modId=mid, pluginId=plugin, loader=loader)
            source = dict(**common, name='示例', author='Tester', source=dict(type='local'), ownerGithubIds=[1], permissionRef=loader, sync=dict(mode='author-push', channel='stable', autoPublish=False))
            write(self.base / f'sources/local/{mid}.yaml', source)
            write(self.base / f'permissions/{loader}.json', dict(modId=mid, redistribution=True, evidenceSha256='1'*64))
            artifact = dict(id='main', kind='main', filename='example.zip', size=size, sha256=h, origin=dict(provider='local', fileId='upload'), install=dict(handler=loader+'-zip'))
            release = dict(**common, sequence=1, releaseId='r1', version='v1.2.0', channel='stable', dependencies=[], conflicts=[], gameVersions=[], artifacts=[artifact])
            if loader == 'dfl':
                release['dflApi'] = 2
            write(self.base / f'releases/{mid}/r1.json', release)

    def publish(self):
        return publish(self.keys, self.base, self.root, self.output)

    def test_trust_chain(self):
        self.seed()
        args = [sys.executable, '-m', 'tools.registry']
        subprocess.run([*args, 'publish', self.keys, self.base, self.root, self.output], check=True)
        subprocess.run([*args, 'verify', self.anchor, self.site], check=True)
        if os.getenv('GO_INTEROP'):
            binary = self.root / 'check.exe'
            subprocess.run([os.getenv('GO', 'go'), 'build', '-o', binary, '.'], cwd='tests/interop', check=True)
            subprocess.run([binary, self.anchor, self.site], check=True)
        for rel in ('targets/index.json', 'metadata/targets.json', 'snapshots/1/catalog.json'):
            path = self.site / rel
            original = path.read_bytes()
            path.write_bytes(original + b' ')
            with self.assertRaises((RepositoryError, ValueError)):
                verify(self.anchor, self.site)
            if os.getenv('GO_INTEROP'):
                result = subprocess.run([binary, self.anchor, self.site], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
            path.write_bytes(original)
        with self.assertRaisesRegex(ValueError, 'stale'):
            verify(self.anchor, self.site, 2)

    def test_document_vectors(self):
        import re
        import yaml
        docs = Path('docs/mod-registry-docs')
        text = (docs / '02-registry-spec.md').read_text(encoding='utf8')
        samples = re.findall(r'```(?:yaml|json)\n(.*?)```', text, re.S)
        for kind, raw in zip(('source', 'author', 'release', 'index', 'item'), samples, strict=True):
            obj = yaml.safe_load(raw.replace('<sha256>', 'a'*64))
            validate(kind, obj)
        yaml.safe_load(Path('.github/workflows/validate-pr.yml').read_text(encoding='utf8'))

    def test_failure_and_revocation(self):
        self.seed()
        self.publish()
        pkg = next(self.root.glob('*.zip'))
        pkg.write_bytes(b'x' * pkg.stat().st_size)
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.publish()
        self.assertFalse((self.output / '2').exists())
        verify(self.anchor, self.site)
        write(self.base / 'revocations/block.json', dict(scope='hash', sha256=pkg.stem, reason='withdrawn'))
        self.publish()
        catalog = decode((self.output / '2/snapshots/2/catalog.json').read_bytes())
        self.assertEqual(sum(m['latest'] is None for m in catalog['mods']), 1)
        self.assertEqual(len(list((self.output / '2/blobs').rglob('*.zip'))), 1)

    def test_pr_and_schema(self):
        self.seed()
        check(self.root, ['registry/sources/local/example.dfl.yaml'])
        with self.assertRaises(ValueError):
            check(self.root, ['registry/permissions/se.json'])
        with self.assertRaises(ValueError):
            decode(b'{"id":1,"id":2}')
        r = records(self.base)[1]['example.dfl'][0]
        r['artifacts'][0]['install']['root'] = '..'
        with self.assertRaises(ValidationError):
            validate('release', r)
        (self.base / 'permissions/se.json').unlink()
        with self.assertRaisesRegex(ValueError, 'permission'):
            records(self.base)

    def test_maintenance_pr(self):
        from contextlib import chdir
        import shutil
        self.seed()
        candidate = self.root / 'candidate'
        shutil.copytree(self.base, candidate / 'registry')
        new = 'registry/releases/example.se/r2.json'
        permission = 'registry/permissions/se.json'
        old = 'registry/releases/example.se/r1.json'
        release = dict(decode((self.root / old).read_bytes()), releaseId='r2', version='v1.3.0', sequence=2)
        write(candidate / new, release)
        with chdir(self.root):
            check(candidate, [new, permission], maintainer=True)
            for changes in ([old], [new, 'registry/sources/local/example.se.yaml'], [new, 'tools/review.py']):
                with self.assertRaises(ValueError):
                    check(candidate, changes, maintainer=True)
            with self.assertRaises(ValueError):
                check(candidate, [new])
            with self.assertRaises(ValueError):
                check(candidate, [new], revocation=True, maintainer=True)
            (candidate / permission).unlink()
            with self.assertRaises(ValueError):
                check(candidate, [permission], maintainer=True)

    def test_rejected_packages(self):
        dfl = sample('dfl')
        se = sample('se')
        for extra in ['../outside', 'C:/drive', 'con.txt', 'x:y', 'z.', 'a\\b', 'bad.exe', 'dfl/plugins/demo/MAIN.gd', 'dfl/plugins/demo/main.gd/sub']:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                pack(self.file, dfl | {extra: 'x'})
                inspect_package(self.file)
        for entries in [dfl | se, {f'wrapper/{k}': v for k, v in dfl.items()}, se | {'mods/SE.demo/config.json': '{}'}, se | {'mods/SE.demo/demo.pck': ''}, dfl | {'dfl/plugins/demo/big': 'x'*100000}, {f'f{i}': 'x' for i in range(4097)}]:
            with self.assertRaises(ValueError):
                pack(self.file, entries)
                inspect_package(self.file)
