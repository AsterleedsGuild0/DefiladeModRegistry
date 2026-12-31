"""Trusted intake task; never runs repository or archive code."""
import hashlib
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import urllib3
from botocore.config import Config
from botocore.exceptions import ClientError
import boto3

from .inspectors import LIMIT, decode, require
from .review import attest, immutable, sandbox


def asset_url(job):
    repo = job['repo']
    require(re.fullmatch(r'[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*', repo), 'invalid repository')
    require(type(job['assetId']) is int and job['assetId'] > 0, 'invalid asset')
    require(type(job['repositoryId']) is int and job['repositoryId'] > 0, 'invalid repository ID')
    return f"https://api.github.com/repositories/{job['repositoryId']}/releases/assets/{job['assetId']}"


def github_bytes(job):
    url = asset_url(job)
    with urllib3.PoolManager(timeout=urllib3.Timeout(connect=5, read=20), retries=False) as http:
        for _ in range(3):
            with http.request('GET', url, headers={'Accept': 'application/octet-stream', 'User-Agent': 'DefiladeRegistry', 'Accept-Encoding': 'identity'}, redirect=False, preload_content=False) as response:
                if response.status == 200:
                    return response.read(job['size'] + 1)
                require(response.status in (301, 302, 307, 308), 'GitHub attachment unavailable')
                url = response.headers['Location']
                target = urlsplit(url)
                require(target.scheme == 'https' and target.netloc in ('release-assets.githubusercontent.com', 'objects.githubusercontent.com'), 'untrusted redirect')
    raise ValueError('redirect limit')


def check_budget(intake, incoming):
    try:
        response = intake.get_object(Bucket=incoming, Key='maintenance/budget.json')
    except ClientError as exc:
        if exc.response['Error']['Code'] == 'NoSuchKey':
            return
        raise
    with response['Body'] as stream:
        require(decode(stream.read())['paused'] is False, 'GitHub mirroring paused by storage budget')


def inspect(job, intake, staging, incoming, frozen):
    require(type(job['size']) is int and 0 < job['size'] <= LIMIT, 'size')
    if job['type'] == 'local':
        key = f"uploads/{job['owner']}/{job['id']}.zip"
        response = intake.get_object(Bucket=incoming, Key=key)
        with response['Body'] as stream:
            require(response['ContentLength'] == job['size'], 'length')
            data = stream.read(job['size'] + 1)
    else:
        require(job['type'] == 'github', 'source type')
        check_budget(intake, incoming)
        data = github_bytes(job)
    digest = hashlib.sha256(data).hexdigest()
    require(len(data) == job['size'] and (job['type'] != 'local' or digest == job['sha256']), 'wrong object')
    with TemporaryDirectory() as work:
        path = Path(work) / 'candidate.zip'
        path.write_bytes(data)
        path.chmod(0o644)
        result = sandbox(path)
    require(result['artifactSha256'] == digest and result['result'] in ('PASS', 'WARNING'), 'candidate failed inspection')
    immutable(staging, frozen, f'frozen/{digest}.zip', data)
    raw = attest(result, os.environ['SCAN_PRIVATE_B64'])
    immutable(staging, frozen, f"intake-reports/{job['id']}.json", raw)
    return dict(status='ready', size=len(data), sha256=digest, warnings=[f['ruleId'] for f in result['findings']], **result['identity'])


def main():
    job = decode(os.environ['CANDIDATE'].encode())
    require(re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', job['id']) and re.fullmatch(r'[1-9][0-9]{0,14}', job['owner']), 'invalid job')
    account = os.environ['R2_ACCOUNT_ID']
    require(re.fullmatch('[0-9a-f]{32}', account), 'account')
    def client(prefix):
        return boto3.client('s3', region_name='auto', endpoint_url=f'https://{account}.r2.cloudflarestorage.com',
                            aws_access_key_id=os.environ[prefix+'R2_ACCESS_KEY_ID'], aws_secret_access_key=os.environ[prefix+'R2_SECRET_ACCESS_KEY'],
                            config=Config(request_checksum_calculation='when_required', response_checksum_validation='when_required'))
    intake, incoming = client('PORTAL_'), os.environ['PORTAL_BUCKET']
    if sys.argv[1:] == ['--started']:
        immutable(intake, incoming, f"started/{job['id']}", b'started')
        return
    frozen = os.environ['R2_STAGING_BUCKET']
    require(incoming != frozen, 'separate intake bucket required')
    result = dict(status='failed')
    try:
        result = inspect(job, intake, client(''), incoming, frozen)
    finally:
        result.update(id=job['id'], owner=job['owner'])
        if job['type'] == 'github':
            result.update(assetId=job['assetId'], repositoryId=job['repositoryId'])
        immutable(intake, incoming, f"results/{job['id']}.json", attest(result, os.environ['SCAN_PRIVATE_B64']))
        if job['type'] == 'local':
            intake.delete_object(Bucket=incoming, Key=f"uploads/{job['owner']}/{job['id']}.zip")


if __name__ == '__main__':
    main()
