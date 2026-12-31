"""Publish a locally verified TUF site. Only timestamp.json is mutable."""
import argparse
import base64
import hashlib
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from .catalog import records
from .inspectors import require
from .registry import publish, verify


def upload(client, registry, packages, anchor, site):
    revision = verify(anchor, site)['revision']
    pointer = 'metadata/timestamp.json'
    try:
        old = client.get_object(Bucket=registry, Key=pointer)
    except ClientError as exc:
        if exc.response['Error']['Code'] != 'NoSuchKey':
            raise
        condition = {'IfNoneMatch': '*'}
    else:
        from .inspectors import decode
        with old['Body'] as stream:
            previous = decode(stream.read())['signed']['version']
        require(revision > previous, 'revision must increase')
        condition = {'IfMatch': old['ETag']}
    for file in sorted(site.rglob('*')):
        if not file.is_file():
            continue
        path = file.relative_to(site).as_posix()
        if path == pointer:
            continue
        blob = path.startswith('blobs/')
        bucket = packages if blob else registry
        key = path if blob else f'revisions/{revision}/{path}'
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


def deploy(revision, base):
    account = os.environ['R2_ACCOUNT_ID']
    require(re.fullmatch('[a-f0-9]{32}', account), 'invalid R2 account ID')
    staging, registry, packages = (os.environ['R2_' + name + '_BUCKET'] for name in ('STAGING', 'REGISTRY', 'PACKAGES'))
    require(len({staging, registry, packages}) == 3, 'separate buckets required')
    client = boto3.client('s3', endpoint_url=f'https://{account}.r2.cloudflarestorage.com', region_name='auto',
                          aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'], aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'],
                          config=Config(request_checksum_calculation='when_required', response_checksum_validation='when_required'))
    _, releases, revocations = records(base)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        keys = work / 'keys'
        keys.mkdir(mode=0o700)
        for role in ('root', 'targets', 'snapshot', 'timestamp'):
            suffix = '.json' if role == 'root' else '.pem'
            (keys / (role + suffix)).write_bytes(base64.b64decode(os.environ[f'TUF_{role.upper()}_B64'], validate=True))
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
        publish(keys, base, work, output, revision)
        return upload(client, registry, packages, keys / 'root.json', output / str(revision))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision', type=int)
    args = parser.parse_args()
    print('Published revision', deploy(args.revision, Path('registry')))
