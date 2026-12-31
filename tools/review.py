"""Trusted host protocol. ZIP parsing and AV only run inside the offline worker."""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .catalog import records
from .inspectors import decode, require

ROOT = Path(__file__).resolve().parents[1]
POLICY = ('tools/scanner.py', 'tools/inspectors.py', 'tools/review.py', 'security/yara-rules/godot.yar', 'security/Scanner.Dockerfile', 'uv.lock')


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def candidates(base, commit):
    require(re.fullmatch('[0-9a-f]{40}', commit), 'expected full commit SHA')
    sources, releases, bans = records(base)
    require(releases, 'missing release records')
    batch = {}
    for mid, history in releases.items():
        for r in history:
            a = r['artifacts'][0]
            h = a['sha256']
            if any(x.get('sha256') == h or (x.get('modId'), x.get('releaseId')) == (mid, r['releaseId']) for x in bans):
                continue
            batch[mid + '/' + r['releaseId']] = dict(sha256=h, size=a['size'], owners=sources[mid]['ownerGithubIds'], identity={k: r[k] for k in ('loader', 'pluginId', 'version')})
    policy = sha(encode({name: sha((ROOT / name).read_bytes()) for name in POLICY}))
    tree = sha(encode({p.relative_to(base).as_posix(): sha(p.read_bytes()) for p in sorted(base.rglob('*')) if p.is_file()}))
    return dict(sourceCommit=commit, policyVersion=policy, treeSha256=tree, artifacts=batch)


def immutable(client, bucket, key, data):
    try:
        client.put_object(Bucket=bucket, Key=key, Body=data, IfNoneMatch='*')
    except ClientError as exc:
        if exc.response['ResponseMetadata']['HTTPStatusCode'] != 412:
            raise
        with client.get_object(Bucket=bucket, Key=key)['Body'] as existing:
            require(existing.read(len(data) + 1) == data, 'immutable object changed')


def freeze(client, bucket, packages, candidate, path):
    h = candidate['sha256']
    frozen = 'frozen/' + h + '.zip'
    for source, key in [(bucket, frozen), (packages, f'blobs/sha256/{h[:2]}/{h}.zip'), (bucket, f'incoming/{h}.zip')]:
        try:
            response = client.get_object(Bucket=source, Key=key)
        except ClientError as exc:
            if exc.response['Error']['Code'] != 'NoSuchKey' or key.startswith('incoming/'):
                raise
            continue
        with response['Body'] as stream:
            require(response['ContentLength'] == candidate['size'], 'staged length mismatch')
            data = stream.read(candidate['size'] + 1)
        require(len(data) == candidate['size'] and sha(data) == h, 'staged hash mismatch')
        if key.startswith('incoming/'):
            immutable(client, bucket, frozen, data)
        path.write_bytes(data)
        return


def sandbox(path):
    cmd = ['docker', 'run', '--rm', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=64', '--memory=3g', '--cpus=2', '--tmpfs=/tmp:rw,noexec,nosuid,size=320m', '--mount', f'type=bind,src={path.resolve()},dst=/input.zip,readonly', 'registry-scanner:local']
    result = subprocess.run(cmd, check=True, timeout=180, stdout=subprocess.PIPE)
    return decode(result.stdout)


def scan_batch(client, staging, packages, batch):
    reports = {}
    with TemporaryDirectory() as tmp:
        for key, candidate in batch['artifacts'].items():
            path = Path(tmp) / 'package.zip'
            freeze(client, staging, packages, candidate, path)
            path.chmod(0o644)  # Private parent; container UID can read the single bind mount.
            reports[key] = sandbox(path)
    return dict(batch=batch, reports=reports, scannedAt=datetime.now(UTC).isoformat(), runId=os.environ['GITHUB_RUN_ID'], submittedBy=int(os.environ['GITHUB_ACTOR_ID']))


def attest(report, private):
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private, validate=True))
    return encode(dict(report=report, signature=base64.b64encode(key.sign(encode(report))).decode()))


def authenticate(raw, expected, public):
    require(sha(raw) == expected, 'report hash mismatch')
    envelope = decode(raw)
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
    key.verify(base64.b64decode(envelope['signature'], validate=True), encode(envelope['report']))
    return envelope['report']


def approval(batch, report, actor, allowed, reasons, now):
    require(report['batch'] == batch and report['reports'].keys() == batch['artifacts'].keys(), 'changed candidate, commit, policy or report set')
    require(0 <= (now - datetime.fromisoformat(report['scannedAt'])).total_seconds() <= timedelta(hours=24).total_seconds(), 'expired report')
    require(actor in allowed and actor != report['submittedBy'], 'independent reviewer required')
    expected = set()
    for key, candidate in batch['artifacts'].items():
        require(actor not in candidate['owners'], 'author cannot approve own release')
        scan = report['reports'][key]
        require(scan['result'] in ('PASS', 'WARNING') and scan['artifactSha256'] == candidate['sha256'] and scan['identity'] == candidate['identity'], 'blocked, failed or mismatched scan')
        require(all(scan['scannerVersions'].get(k) for k in ('yara', 'clamav', 'pefile')), 'incomplete scanner evidence')
        require(bool(scan['findings']) == (scan['result'] == 'WARNING'), 'inconsistent findings')
        for i, finding in enumerate(scan['findings']):
            expected.add(f'{key}:{i}')
    require(isinstance(reasons, dict) and set(reasons) == expected and all(isinstance(r, str) and r.strip() for r in reasons.values()), 'each warning needs a disposition')
    return dict(reviewer=actor, reviewedAt=now.isoformat(), resolutions=reasons, batch=batch)


def authorize(client, bucket, base, revision):
    report_hash = os.environ['REPORT_SHA256']
    require(re.fullmatch('[0-9a-f]{64}', report_hash), 'invalid report hash')
    with client.get_object(Bucket=bucket, Key=f'reports/{report_hash}.json')['Body'] as stream:
        raw = stream.read(8 << 20)
    report = authenticate(raw, report_hash, os.environ['SCAN_PUBLIC_B64'])
    allowed = {int(x) for x in os.environ['REVIEWER_IDS'].split(',')}
    decision = approval(candidates(base, os.environ['GITHUB_SHA']), report, int(os.environ['GITHUB_ACTOR_ID']), allowed, decode(os.environ['RESOLUTIONS'].encode()), datetime.now(UTC))
    decision.update(reportSha256=report_hash, revision=revision, runId=os.environ['GITHUB_RUN_ID'])
    immutable(client, bucket, f"reviews/{revision}/{sha(encode(decision))}.json", encode(decision))


def main():
    if sys.argv[1:] == ['keygen']:
        private = Ed25519PrivateKey.generate()
        path = Path('scan.pem')
        with path.open('xb') as out:
            path.chmod(0o600)
            out.write(base64.b64encode(private.private_bytes_raw()))
        print('SCAN_PUBLIC_B64=' + base64.b64encode(private.public_key().public_bytes_raw()).decode())
        return
    from .r2 import storage
    client, staging, _, packages = storage()
    batch = candidates(Path('registry'), os.environ['GITHUB_SHA'])
    report = scan_batch(client, staging, packages, batch)
    raw = attest(report, os.environ['SCAN_PRIVATE_B64'])
    require(len(raw) < 8 << 20, 'report too large')
    immutable(client, staging, 'reports/' + sha(raw) + '.json', raw)
    print('Report SHA256:', sha(raw))
    for key, scan in report['reports'].items():
        print(key, encode([scan['result'], scan.get('ruleId', ''), scan['artifactSha256']]).decode())
        for i, finding in enumerate(scan['findings']):
            print(f"{key}:{i}", encode(finding).decode())
    require(all(s['result'] in ('PASS', 'WARNING') for s in report['reports'].values()), 'release blocked')


if __name__ == '__main__':
    main()
