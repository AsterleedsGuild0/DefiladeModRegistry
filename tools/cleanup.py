"""Plan R2 garbage collection. Only --apply may delete previously marked ZIPs."""
import argparse
import base64
import hashlib
import os
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from .catalog import Loader, records, validate
from .discover import api
from .inspectors import decode, require
from .r2 import storage
from .review import encode

STATE = 'maintenance/garbage.json'
POINTER = 'metadata/timestamp.json'
GRACE = timedelta(days=7)
LEASE = timedelta(days=3)


def inventory(client, bucket):
    pages = client.get_paginator('list_objects_v2').paginate(Bucket=bucket)
    return {obj['Key']: obj for page in pages for obj in page.get('Contents', [])}


def read(client, bucket, key, ref=None):
    with client.get_object(Bucket=bucket, Key=key)['Body'] as stream:
        raw = stream.read()
    if ref:
        require(len(raw) == ref['size'] and hashlib.sha256(raw).hexdigest() == ref['sha256'], 'invalid reference: ' + key)
    return decode(raw)


def snapshots(keys, load, now, refs):
    revisions = {int(m[1]) for key in keys if (m := re.match(r'revisions/([1-9]\d*)/', key))}
    if not revisions and POINTER not in keys:
        return
    current = load(POINTER)['signed']['version']
    complete = {rev for rev in revisions if f'revisions/{rev}/targets/index.json' in keys}
    require(current in complete, 'missing current revision')
    # The immutable index is uploaded last. A partial prefix is never a
    # rollback point. Reserve it forever and keep any surviving package refs.
    for rev in sorted(revisions - complete):
        print('::warning::Incomplete revision', rev, 'reserved; republish with a higher revision')
        prefix = f'revisions/{rev}/snapshots/{rev}/'
        for key in keys:
            if not key.startswith(prefix):
                continue
            if key == prefix + 'catalog.json':
                for item in validate('catalog', load(key))['mods']:
                    if item['latest']:
                        refs[item['latest']['sha256']].add(f'partial:{rev}')
            elif key.startswith(prefix + 'mods/') and key.endswith('.json'):
                for release in validate('manifest', load(key))['releases']:
                    if release['available']:
                        refs[release['artifacts'][0]['sha256']].add(f'partial:{rev}')
    rollback = set(sorted(r for r in complete if r <= current)[-2:])
    for rev in sorted(complete):
        prefix = f'revisions/{rev}/'
        index = validate('index', load(prefix + 'targets/index.json'))
        require(index['revision'] == rev, 'revision mismatch')
        if rev not in rollback and datetime.fromisoformat(index['expiresAt']) <= now:
            continue
        folder = f'snapshots/{rev}/'
        ref = index['catalog']
        require(ref['path'] == folder + 'catalog.json', 'catalog path mismatch')
        catalog = validate('catalog', load(prefix + ref['path'], ref))
        require(catalog['revision'] == rev, 'catalog revision mismatch')
        for item in catalog['mods']:
            mid, ref = item['modId'], item['manifest']
            require(ref['path'] == f'mods/{mid}.json', 'manifest path mismatch')
            manifest = validate('manifest', load(prefix + folder + ref['path'], ref))
            require(manifest['modId'] == mid, 'manifest mismatch')
            if item['latest']:
                refs[item['latest']['sha256']].add(f'latest:{rev}/{mid}')
            for release in manifest['releases']:
                if release['available']:
                    refs[release['artifacts'][0]['sha256']].add(f"snapshot:{rev}/{mid}/{release['releaseId']}")


def submission(record, reason, refs):
    if 'submission' in record:
        refs[validate('hash', record['submission']['sha256'])].add(reason)


def git_refs(base, refs):
    if base.exists():
        sources, releases, bans = records(base)
        blocked = {b['sha256'] for b in bans if b['scope'] == 'hash'}
        removed = {(b['modId'], b['releaseId']) for b in bans if b['scope'] == 'release'}
        for mid, source in sources.items():
            submission(source, 'submission:' + mid, refs)
            for release in releases.get(mid, []):
                h = release['artifacts'][0]['sha256']
                if h not in blocked and (mid, release['releaseId']) not in removed:
                    refs[h].add(f"release:{mid}/{release['releaseId']}")
    repo = 'repos/{owner}/{repo}/'
    for page in api(repo + 'pulls?state=open&per_page=100', '--paginate', '--slurp'):
        for pr in page:
            n = pr['number']
            files = api(repo + f'pulls/{n}/files?per_page=100', '--paginate', '--slurp')
            require(sum(map(len, files)) < 3000, 'truncated PR')
            for group in files:
                for file in group:
                    name = file['filename']
                    if file['status'] == 'removed' or not name.startswith(('registry/sources/', 'registry/releases/')):
                        continue
                    raw = base64.b64decode(api(repo + 'git/blobs/' + file['sha'])['content'])
                    data = yaml.load(raw.decode(), Loader) if name.endswith('.yaml') else decode(raw)
                    if name.startswith('registry/releases/'):
                        refs[validate('release', data)['artifacts'][0]['sha256']].add(f'PR:{n}')
                    else:
                        submission(data, f'PR:{n}', refs)


def redundant(objects, h, reasons):
    # A verified CAS copy can replace staging, never the reverse. A fresh
    # scan or open PR still owns its frozen artifact independently.
    if not any(r.startswith('snapshot:') for r in reasons):
        return False
    if any(r.startswith(('PR:', 'intake:', 'scan:', 'partial:')) for r in reasons):
        return False
    return f'blobs/sha256/{h[:2]}/{h}.zip' in objects['packages']


def plan(objects, refs, old, now):
    marks, expired = {}, []
    for role, pattern in [('staging', r'(?:incoming|frozen)/([a-f0-9]{64})\.zip'),
                          ('packages', r'blobs/sha256/[a-f0-9]{2}/([a-f0-9]{64})\.zip')]:
        for key, obj in objects[role].items():
            match = re.fullmatch(pattern, key)
            if not match:
                continue
            h = match[1]
            duplicate = role == 'staging' and redundant(objects, h, refs.get(h, ()))
            if h in refs and not duplicate:
                continue
            if role == 'packages' and key.split('/')[2] != match[1][:2]:
                continue
            name = role + '/' + key
            stamp = [obj['ETag'], obj['Size'], obj['LastModified'].isoformat()]
            if duplicate:
                backup = objects['packages'][f'blobs/sha256/{h[:2]}/{h}.zip']
                if backup['Size'] != obj['Size']:
                    continue
                stamp.append(backup['ETag'])
            prior = old.get(name)
            since = now
            if prior and prior['stamp'] == stamp and timedelta(0) <= now - datetime.fromisoformat(prior['checked']) <= timedelta(days=2):
                since = datetime.fromisoformat(prior['since'])
            marks[name] = dict(stamp=stamp, since=since.isoformat(), checked=now.isoformat())
            if now - since >= GRACE and now - obj['LastModified'] >= GRACE:
                expired.append(name)
    return marks, expired


def leases(objects, load, now, refs):
    for key, obj in objects.items():
        if now - obj['LastModified'] > LEASE:
            continue
        if key.startswith('intake-reports/'):
            report = load(key)['report']
            refs[validate('hash', report['artifactSha256'])].add('intake:' + key)
        elif key.startswith('reports/'):
            report = load(key)['report']
            for artifact in report['batch']['artifacts'].values():
                refs[validate('hash', artifact['sha256'])].add('scan:' + key)


def collect(client, buckets, objects, now, apply):
    refs = defaultdict(set)
    git_refs(Path('registry'), refs)
    require(not objects['packages'] or POINTER in objects['registry'], 'cannot verify distribution without timestamp')
    snapshots(objects['registry'], lambda *args: read(client, buckets['registry'], *args), now, refs)
    staging = buckets['staging']
    leases(objects['staging'], lambda key: read(client, staging, key), now, refs)
    old = read(client, staging, STATE) if STATE in objects['staging'] else {}
    marks, expired = plan(objects, refs, old, now)
    for h in sorted(refs):
        print('KEEP', h, *sorted(refs[h]))
    for name, mark in marks.items():
        print('DUPLICATE' if len(mark['stamp']) == 4 else 'UNREFERENCED', name, mark['since'])
    print('DRY RUN', len(expired), 'eligible:', *expired, flush=True)
    if not apply:
        return
    require(api('repos/{owner}/{repo}/commits/main')['sha'] == os.environ['GITHUB_SHA'], 'main changed; rerun cleanup')
    client.put_object(Bucket=staging, Key=STATE, Body=encode(marks))
    for name in expired:
        remove(client, buckets, name, marks[name]['stamp'])


def remove(client, buckets, name, stamp):
    role, key = name.split('/', 1)
    if len(stamp) == 4:
        require(role == 'staging', 'only staging can be redundant')
        h = Path(key).stem
        backup = f'blobs/sha256/{h[:2]}/{h}.zip'
        with client.get_object(Bucket=buckets['packages'], Key=backup, IfMatch=stamp[3])['Body'] as stream:
            require(hashlib.file_digest(stream, 'sha256').hexdigest() == h, 'invalid backup; retaining staged copy')
    head = client.head_object(Bucket=buckets[role], Key=key)
    require([head['ETag'], head['ContentLength'], head['LastModified'].isoformat()] == stamp[:3], 'object changed')
    client.delete_object(Bucket=buckets[role], Key=key)
    print('DELETED', name)


def budget(objects, extra_bytes=0):
    sizes = {role: sum(obj['Size'] for obj in bucket.values()) for role, bucket in objects.items()}
    total = sum(sizes.values()) + extra_bytes
    return dict(bytes=total, buckets=sizes, otherBytes=extra_bytes,
                warning=total >= 8_000_000_000, paused=total >= 9_000_000_000)


def notify(status):
    env = os.environ['REGISTRY_ENV']
    title = f'[R2] {env} storage budget'
    message = f"{env}: {status['bytes'] / 1e9:.3f} GB; GitHub mirrors paused: {status['paused']}"
    print('::warning::' + message if status['warning'] else message)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as summary:
        print('### R2 storage', message, '', *[f'- {k}: {n} bytes' for k, n in status['buckets'].items()], sep='\n', file=summary)
    return title, message


def alert(title, message, status):
    path = 'repos/{owner}/{repo}/issues'
    pages = api(path + '?state=open&creator=github-actions%5Bbot%5D&per_page=100', '--paginate', '--slurp')
    existing = next((i for page in pages for i in page if i['title'] == title and 'pull_request' not in i), None)
    if existing:
        if not status['warning']:
            api(path + '/' + str(existing['number']), '--method', 'PATCH', '-f', 'state=closed')
        elif existing['body'] != message:
            api(path + '/' + str(existing['number']), '--method', 'PATCH', '-f', 'body=' + message)
    elif status['warning']:
        api(path, '--method', 'POST', '-f', 'title=' + title, '-f', 'body=' + message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    client, staging, registry, packages = storage()
    buckets = dict(staging=staging, registry=registry, packages=packages, intake=os.environ['PORTAL_BUCKET'])
    require(len(set(buckets.values())) == 4 and all(buckets.values()), 'four distinct buckets required')
    objects = {role: inventory(client, name) for role, name in buckets.items()}
    other = {s.strip() for s in os.getenv('R2_OTHER_BUCKETS', '').split(',') if s.strip()} - set(buckets.values())
    extra = sum(obj['Size'] for bucket in other for obj in inventory(client, bucket).values())
    now = datetime.now(UTC)
    status = budget(objects, extra)
    title, message = notify(status)
    if args.apply:
        client.put_object(Bucket=buckets['intake'], Key='maintenance/budget.json',
                          Body=encode(dict(**status, checkedAt=now.isoformat())))
        alert(title, message, status)
    collect(client, buckets, objects, now, args.apply)


if __name__ == '__main__':
    main()
