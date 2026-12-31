"""Publish a locally verified TUF site. Only timestamp.json is mutable."""
import argparse
from datetime import UTC, datetime, timedelta
import base64
import hashlib
import os
import re
import json
from urllib.parse import urlsplit
from http.client import HTTPSConnection
from tuf.api.metadata import Metadata
from pathlib import Path
from tempfile import TemporaryDirectory

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from .catalog import records, save
from .inspectors import decode, require
from .registry import publish, sign_site, verified_metadata, verify
from .review import authorize


def upload(client, registry, packages, anchor, site):
    revision = verify(anchor, site)['revision']
    return _upload(client, registry, packages, anchor, site, revision)


def _upload(client, registry, packages, anchor, site, revision, expected=None):
    pointer = 'metadata/timestamp.json'
    try:
        old = client.get_object(Bucket=registry, Key=pointer)
    except ClientError as exc:
        if exc.response['Error']['Code'] != 'NoSuchKey':
            raise
        require(expected is None, 'published timestamp disappeared')
        condition = {'IfNoneMatch': '*'}
    else:
        with old['Body'] as stream:
            raw = stream.read()
            require(expected is None or raw == expected, 'published timestamp changed')
            prior = decode(raw)['signed']
        previous = prior['version']
        require(revision > previous, 'revision must increase')
        current = prior.get('rootVersion', 1)
        replacement = Metadata.from_bytes(anchor.read_bytes())
        version = replacement.signed.version
        require(version in (current, current + 1), 'invalid root transition')
        if version != current:
            with client.get_object(Bucket=registry, Key=f'metadata/{current}.root.json')['Body'] as stream:
                old_root = Metadata.from_bytes(stream.read())
            old_root.verify_delegate('root', replacement)
            replacement.verify_delegate('root', replacement)
        catalog = f'snapshots/{previous}/catalog.json'
        with client.get_object(Bucket=registry, Key=f'revisions/{previous}/{catalog}')['Body'] as stream:
            prior_bans = decode(stream.read())['revocations']
        new_bans = decode((site / f'snapshots/{revision}/catalog.json').read_bytes())['revocations']
        require(all(ban in new_bans for ban in prior_bans), 'revocations cannot be removed')
        condition = {'IfMatch': old['ETag']}
    for file in sorted(site.rglob('*')):
        if not file.is_file():
            continue
        path = file.relative_to(site).as_posix()
        if path == pointer:
            continue
        blob = path.startswith('blobs/')
        bucket = packages if blob else registry
        key = path if blob or path.endswith('.root.json') else f'revisions/{revision}/{path}'
        with file.open('rb') as body:
            try:
                client.put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch='*',
                                  ContentType='application/zip' if blob else 'application/json',
                                  CacheControl='public,max-age=31536000,immutable')
            except ClientError as exc:
                if exc.response['ResponseMetadata']['HTTPStatusCode'] != 412:
                    raise
                with client.get_object(Bucket=bucket, Key=key)['Body'] as existing:
                    body.seek(0)
                    require(hashlib.file_digest(existing, 'sha256').digest() == hashlib.file_digest(body, 'sha256').digest(), 'immutable object conflict: ' + key)
    client.put_object(Bucket=registry, Key=pointer, Body=(site / pointer).read_bytes(),
                      ContentType='application/json', CacheControl='no-store', **condition)
    return revision


def connection():
    account = os.environ['R2_ACCOUNT_ID']
    require(re.fullmatch('[a-f0-9]{32}', account), 'invalid R2 account ID')
    return boto3.client('s3', endpoint_url=f'https://{account}.r2.cloudflarestorage.com', region_name='auto',
                          aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'], aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'],
                          config=Config(request_checksum_calculation='when_required', response_checksum_validation='when_required'))


def storage():
    staging, registry, packages = (os.environ['R2_' + name + '_BUCKET'] for name in ('STAGING', 'REGISTRY', 'PACKAGES'))
    require(len({staging, registry, packages}) == 3, 'separate buckets required')
    return connection(), staging, registry, packages


def purge(client, packages, revocations):
    hashes = sorted({r['sha256'] for r in revocations if r['scope'] == 'hash'})
    if not hashes:
        return
    zone = os.environ['CF_ZONE_ID']
    base = os.environ['PACKAGES_URL'].rstrip('/')
    url = urlsplit(base)
    require(re.fullmatch('[0-9a-f]{32}', zone) and url.scheme == 'https' and url.hostname and not url.username and not url.query and not url.fragment, 'invalid purge configuration')
    headers = {'Authorization': 'Bearer ' + os.environ['CF_PURGE_TOKEN'], 'Content-Type': 'application/json'}
    for offset in range(0, len(hashes), 30):
        urls = []
        for h in hashes[offset:offset + 30]:
            key = f'blobs/sha256/{h[:2]}/{h}.zip'
            client.delete_object(Bucket=packages, Key=key)
            urls.append(base + '/' + key)
        conn = HTTPSConnection('api.cloudflare.com', timeout=20)
        try:
            conn.request('POST', f'/client/v4/zones/{zone}/purge_cache', json.dumps({'files': urls}), headers)
            response = conn.getresponse()
            require(response.status == 200 and decode(response.read()).get('success') is True, 'signed revocation active; CDN purge failed')
        finally:
            conn.close()


def credentials(work):
    keys = work / 'keys'
    keys.mkdir(mode=0o700)
    for role in ('root', 'targets', 'snapshot', 'timestamp'):
        suffix = '.json' if role == 'root' else '.pem'
        (keys / (role + suffix)).write_bytes(base64.b64decode(os.environ[f'TUF_{role.upper()}_B64'], validate=True))
    return keys


def renew(client, registry, keys, site, now):
    pointer = 'metadata/timestamp.json'
    with client.get_object(Bucket=registry, Key=pointer)['Body'] as stream:
        stamp = stream.read()
    current = decode(stamp)['signed']['version']
    require(type(current) is int and current > 0, 'invalid revision')
    anchor = keys / 'root.json'

    def load(path):
        if path == pointer:
            return stamp
        with client.get_object(Bucket=registry, Key=f'revisions/{current}/{path}')['Body'] as stream:
            raw = stream.read()
        if path.startswith('snapshots/'):
            dest = site / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
        return raw

    index, catalog = verified_metadata(anchor, load, current)
    if datetime.fromisoformat(index['expiresAt']) > now + timedelta(days=3):
        return current
    # Never reuse an immutable prefix left by a failed upload.
    pages = client.get_paginator('list_objects_v2').paginate(Bucket=registry, Prefix='revisions/', Delimiter='/')
    used = (int(p['Prefix'].split('/')[1]) for page in pages for p in page.get('CommonPrefixes', []))
    revision = max(current, max(used, default=0)) + 1
    expires = now.replace(microsecond=0) + timedelta(days=7)
    (site / 'snapshots' / str(current)).rename(site / 'snapshots' / str(revision))
    catalog['revision'] = revision
    ref = save(site, f'snapshots/{revision}/catalog.json', catalog)
    index.update(revision=revision, expiresAt=expires.isoformat(), catalog=ref)
    save(site, 'targets/index.json', index)
    sign_site(keys, site, revision, expires, decode(stamp)['signed'].get('review'))
    verified_metadata(anchor, lambda path: (site / path).read_bytes(), revision)
    return _upload(client, registry, None, anchor, site, revision, stamp)


def deploy(revision, base):
    client, staging, registry, packages = storage()
    review = authorize(client, staging, registry, base, revision)
    _, releases, revocations = records(base)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        keys = credentials(work)
        for history in releases.values():
            for r in history:
                a = r['artifacts'][0]
                h = a['sha256']
                if any(x.get('sha256') == h or (x.get('modId'), x.get('releaseId')) == (r['modId'], r['releaseId']) for x in revocations):
                    continue
                dest = work / (h + '.zip')
                if dest.exists():
                    continue
                key = f'blobs/sha256/{h[:2]}/{h}.zip'
                try:
                    response = client.get_object(Bucket=packages, Key=key)
                except ClientError as exc:
                    if exc.response['Error']['Code'] != 'NoSuchKey':
                        raise
                    response = client.get_object(Bucket=staging, Key=f'frozen/{h}.zip')
                with response['Body'] as stream, dest.open('xb') as out:
                    require(response['ContentLength'] == a['size'], 'wrong staged size')
                    while part := stream.read(65536):
                        out.write(part)
        output = work / 'out'
        publish(keys, base, work, output, revision, review)
        published = upload(client, registry, packages, keys / 'root.json', output / str(revision))
        purge(client, packages, revocations)
        return published


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('revision', type=int, nargs='?')
    mode.add_argument('--renew', action='store_true')
    args = parser.parse_args()
    if args.renew:
        client, registry = connection(), os.environ['R2_REGISTRY_BUCKET']
        with TemporaryDirectory() as tmp:
            print('Current revision', renew(client, registry, credentials(Path(tmp)), Path(tmp) / 'site', datetime.now(UTC)))
    else:
        print('Published revision', deploy(args.revision, Path('registry')))
