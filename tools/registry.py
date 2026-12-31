import argparse
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import yaml
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from jsonschema import ValidationError
from securesystemslib.signer import CryptoSigner
from tuf.api import exceptions
from tuf.api.metadata import Metadata, Root, Targets, Snapshot, Timestamp, MetaFile, TargetFile
from tuf.ngclient._internal.trusted_metadata_set import TrustedMetadataSet
from tuf.ngclient.config import EnvelopeType

from .catalog import build, read_record, records, validate
from .inspectors import decode, inspect_package, require


def signed(body, signer):
    md = Metadata(body)
    md.sign(signer)
    return md.to_bytes()


def init(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=False)
    root = Root(expires=datetime.now(UTC) + timedelta(days=365), consistent_snapshot=False)
    for role in ('root', 'targets', 'snapshot', 'timestamp'):
        key = CryptoSigner.generate_ed25519()
        root.add_key(key.public_key, role)
        file = home / (role + '.pem')
        file.touch(mode=0o600, exist_ok=False)
        file.write_bytes(key.private_bytes)
        if role == 'root':
            offline = key
    (home / 'root.json').write_bytes(signed(root, offline))


def rotate(old, new):
    """Offline transition: both old and replacement root authorize the same bytes."""
    previous = Metadata.from_bytes((old / 'root.json').read_bytes())
    previous.verify_delegate('root', previous)
    signer = CryptoSigner(load_pem_private_key((old / 'root.pem').read_bytes(), None))
    init(new)
    replacement = Metadata.from_bytes((new / 'root.json').read_bytes())
    replacement.signed.version = previous.signed.version + 1
    replacement.sign(signer)
    replacement.sign(CryptoSigner(load_pem_private_key((new / 'root.pem').read_bytes(), None)), append=True)
    previous.verify_delegate('root', replacement)
    replacement.verify_delegate('root', replacement)
    (new / 'root.json').write_bytes(replacement.to_bytes())


def verified_metadata(anchor, load, minimum=1, check_manifest=None):
    trusted = TrustedMetadataSet(anchor.read_bytes(), EnvelopeType.METADATA)
    trusted.update_timestamp(load('metadata/timestamp.json'))
    trusted.update_snapshot(load('metadata/snapshot.json'))
    trusted.update_targets(load('metadata/targets.json'))
    data = load('targets/index.json')
    trusted.targets.targets['index.json'].verify_length_and_hashes(data)
    index = validate('index', decode(data))
    rev = index['revision']
    require(rev >= minimum and rev == trusted.targets.version == trusted.snapshot.version == trusted.timestamp.version
            and datetime.fromisoformat(index['expiresAt']) > datetime.now(UTC), 'expired or stale index')

    def referenced(base, ref, expected, kind):
        require(ref['path'] == expected, 'cross-snapshot reference')
        raw = load(base + expected)
        require(len(raw) == ref['size'] and hashlib.sha256(raw).hexdigest() == ref['sha256'], 'snapshot mismatch')
        return validate(kind, decode(raw))

    folder = f'snapshots/{rev}'
    catalog = referenced('', index['catalog'], folder + '/catalog.json', 'catalog')
    require(catalog['revision'] == rev, 'revision mismatch')
    for m in catalog['mods']:
        manifest = referenced(folder + '/', m['manifest'], 'mods/' + m['modId'] + '.json', 'manifest')
        require(all(m[k] == manifest[k] for k in ('modId', 'pluginId', 'loader')), 'manifest mismatch')
        if check_manifest:
            check_manifest(manifest)
    return index, catalog


def verify(anchor, site, minimum=1):
    def check_manifest(manifest):
        for release in manifest['releases']:
            if release['available']:
                a = release['artifacts'][0]
                h = a['sha256']
                with (site / 'blobs/sha256' / h[:2] / (h + '.zip')).open('rb') as f:
                    require(hashlib.file_digest(f, 'sha256').hexdigest() == h and f.tell() == a['size'], 'blob mismatch')
    return verified_metadata(anchor, lambda path: (site / path).read_bytes(), minimum, check_manifest)[0]


def sign_site(home, site, rev, expires, review=None):
    meta = site / 'metadata'
    meta.mkdir()
    anchor = home / 'root.json'
    root = Metadata.from_bytes(anchor.read_bytes()).signed
    require(root.expires > expires, 'rotate the signing root before issuing this snapshot')
    (meta / f'{root.version}.root.json').write_bytes(anchor.read_bytes())

    def emit(role, body):
        key = load_pem_private_key((home / (role + '.pem')).read_bytes(), None)
        raw = signed(body, CryptoSigner(key))
        (meta / (role + '.json')).write_bytes(raw)
        return MetaFile.from_data(rev, raw, ['sha256'])

    target = TargetFile.from_data('index.json', (site / 'targets/index.json').read_bytes(), ['sha256'])
    targets = emit('targets', Targets(version=rev, expires=expires, targets={'index.json': target}))
    snapshot = emit('snapshot', Snapshot(version=rev, expires=expires, meta={'targets.json': targets}))
    fields = {'rootVersion': root.version}
    if review:
        fields['review'] = review
    emit('timestamp', Timestamp(version=rev, expires=expires, snapshot_meta=snapshot, unrecognized_fields=fields))


def publish(home, base, packages, output, revision=None, review=None):
    require(not home.resolve().is_relative_to(output.resolve()) and not output.resolve().is_relative_to(home.resolve()), 'keys and output must be separate')
    output.mkdir(parents=True, exist_ok=True)
    lock = output / '.publishing'
    lock.mkdir()
    try:
        next_revision = max((int(p.name) for p in output.iterdir() if p.is_dir() and p.name.isdecimal()), default=0) + 1
        rev = next_revision if revision is None else revision
        require(next_revision <= rev <= 9007199254740991, 'invalid revision')
        expires = datetime.now(UTC).replace(microsecond=0) + timedelta(days=7)
        with TemporaryDirectory(dir=output) as temp:
            site = Path(temp) / 'site'
            build(base, packages, site, rev, expires)
            sign_site(home, site, rev, expires, review)
            index = verify(home / 'root.json', site, rev)
            site.rename(output / str(rev))
            return index
    finally:
        lock.rmdir()


def main():
    parser = argparse.ArgumentParser(description='Defilade local test registry')
    commands = parser.add_subparsers(dest='command', required=True)
    for name, fields in {'init': 'keys', 'rotate': 'old new', 'inspect': 'zip', 'validate': 'registry', 'author': 'file', 'publish': 'keys registry packages output', 'verify': 'anchor site'}.items():
        command = commands.add_parser(name)
        for field in fields.split():
            command.add_argument(field, type=Path)
        if name == 'verify':
            command.add_argument('--minimum', type=int, default=1)
    args = parser.parse_args()
    try:
        match args.command:
            case 'init': init(args.keys)
            case 'rotate': rotate(args.old, args.new)
            case 'inspect': print(json.dumps(inspect_package(args.zip)))
            case 'validate': records(args.registry)
            case 'author': read_record(args.file, 'author')
            case 'publish': print(json.dumps(publish(args.keys, args.registry, args.packages, args.output)))
            case 'verify': print(json.dumps(verify(args.anchor, args.site, args.minimum)))
    except (ValueError, OSError, ValidationError, BadZipFile, yaml.YAMLError, exceptions.RepositoryError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
