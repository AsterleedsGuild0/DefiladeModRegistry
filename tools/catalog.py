import hashlib
import json
import shutil
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker

from .inspectors import decode, identity, inspect_package, require, unique

SCHEMA = decode((Path(__file__).resolve().parents[1] / 'packages/schemas/registry.json').read_bytes())
Draft202012Validator.check_schema(SCHEMA)


def validate(kind, record):
    schema = {'$defs': SCHEMA['$defs'], '$ref': '#/$defs/' + kind}
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(record)
    return record


class Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        return unique(self.construct_pairs(node, deep=True))


def read_record(path, kind):
    raw = path.read_bytes()
    obj = yaml.load(raw.decode(), Loader) if path.suffix == '.yaml' else decode(raw)
    return validate(kind, obj)


def records(base):
    sources, plugins, permissions, releases, revocations = {}, set(), {}, {}, []
    require(base.is_dir() and not base.is_symlink(), 'missing or linked registry directory')
    for path in sorted(base.rglob('*')):
        rel = path.relative_to(base)
        require(not path.is_symlink(), f'link: {rel}')
        if path.is_dir():
            continue
        require(path.suffix in ('.json', '.yaml'), f'unexpected file: {rel}')
        group = rel.parts[0]
        if group == 'sources':
            s = read_record(path, 'source')
            mid, loader, plugin = s['modId'], s['loader'], s['pluginId']
            identity(loader, plugin)
            require(rel.parts == (group, s['source']['type'], mid + path.suffix), 'source path mismatch')
            key = (loader, plugin.lower())
            require(mid not in sources and key not in plugins, 'duplicate mod or plugin')
            sources[mid] = s
            plugins.add(key)
        elif group == 'permissions':
            require(len(rel.parts) == 2 and path.stem not in permissions, 'permission path')
            permissions[path.stem] = read_record(path, 'permission')
        elif group == 'releases':
            r = read_record(path, 'release')
            require(rel.parts == (group, r['modId'], r['releaseId'] + path.suffix), 'release path mismatch')
            releases.setdefault(r['modId'], []).append(r)
        elif group == 'revocations':
            revocations.append(read_record(path, 'revocation'))
        else:
            raise ValueError(f'unknown record: {rel}')
    require(sources.keys() >= releases.keys(), 'unregistered release')
    for mid, history in releases.items():
        s = sources[mid]
        require(permissions.get(s['permissionRef'], {}).get('modId') == mid, 'missing redistribution permission')
        seen, ids = set(), set()
        previous = 0
        history.sort(key=lambda r: r['sequence'])
        for r in history:
            a = r['artifacts'][0]
            require(r['sequence'] > previous and r['releaseId'] not in ids and (r['version'], a['sha256']) not in seen, 'duplicate revision')
            previous = r['sequence']
            ids.add(r['releaseId'])
            seen.add((r['version'], a['sha256']))
            require(r['pluginId'] == s['pluginId'] and r['loader'] == s['loader'] and a['install']['handler'] == s['loader'] + '-zip', 'identity mismatch')
            require(a['origin']['provider'] == s['source']['type'], 'origin mismatch')
            for dep in r['dependencies'] + r['conflicts']:
                require(dep['modId'] in sources and dep['modId'] != mid and dep.get('minSequence', 1) <= dep.get('maxSequence', 2**53-1), 'invalid constraint')
    return sources, releases, revocations


def save(root, path, obj):
    data = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    return {'path': path, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def package(packages, root, r):
    a = r['artifacts'][0]
    h = a['sha256']
    source = packages / (h + '.zip')
    require(source.stat().st_size == a['size'], 'wrong package size')
    dst = root / 'blobs/sha256' / h[:2] / source.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dst)
    with dst.open('rb') as f:
        require(hashlib.file_digest(f, 'sha256').hexdigest() == h, 'package hash mismatch')
    require(inspect_package(dst) == {k: r[k] for k in ('pluginId', 'loader', 'version')}, 'package identity mismatch')


def build(base, packages, root, revision, expiry):
    sources, releases, revocations = records(base)
    require(releases, 'no release records')
    blocked = {x['sha256'] for x in revocations if x['scope'] == 'hash'}
    removed = {(x['modId'], x['releaseId']) for x in revocations if x['scope'] == 'release'}
    header = dict(schemaVersion=1, registryId='official-community', revision=revision)
    folder = f'snapshots/{revision}'
    mods = []
    for mid, history in sorted(releases.items()):
        s = sources[mid]
        keys = {k: s[k] for k in ('modId', 'pluginId', 'loader')}
        latest = None
        for r in history:
            a = r['artifacts'][0]
            r['available'] = a['sha256'] not in blocked and (mid, r['releaseId']) not in removed
            if not r['available']:
                continue
            package(packages, root, r)
            latest = {k: r[k] for k in SCHEMA['$defs']['revision']['properties'] if k in r}
            latest.update(artifactId=a['id'], handler=a['install']['handler'], size=a['size'], sha256=a['sha256'])
        manifest = validate('manifest', dict(**keys, releases=history))
        ref = save(root / folder, f'mods/{mid}.json', manifest)
        origin = s['source']
        item = dict(**keys, name=s['name'], author=s['author'], description=s.get('description', ''), sourceType=origin['type'], distribution='registry', latest=latest, manifest=ref)
        if origin['type'] == 'github':
            item['sourceUrl'] = origin['url']
        elif origin['type'] == 'nexus':
            item['sourceUrl'] = f"https://www.nexusmods.com/{origin['gameDomain']}/mods/{origin['modId']}"
        mods.append(item)
    catalog = validate('catalog', dict(**header, mods=mods, revocations=revocations))
    ref = save(root, folder + '/catalog.json', catalog)
    index = validate('index', dict(**header, expiresAt=expiry.isoformat(), catalog=ref))
    save(root, 'targets/index.json', index)
