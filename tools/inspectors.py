import json
import re
import stat
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

LIMIT = 64 << 20
PROTECTED = set('saves save logs config settings userdata cache autotest resume.json settings.json config.json user_config.json'.split())


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, f'duplicate key: {k}')
        result[k] = v
    return result


def decode(raw):
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique, parse_constant=lambda x: require(False, x))


def safe(path):
    require(isinstance(path, str) and not re.search(r'[\x00-\x1f\\:<>"|?*~]', path), f'unsafe path: {path}')
    for part in path.split('/'):
        stem = part.partition('.')[0].rstrip(' ').upper()
        reserved = re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]', stem)
        require(part and not part.endswith((' ', '.')) and not reserved, f'unsafe path: {path}')


def identity(loader, plugin):
    safe(plugin)
    if loader == 'dfl':
        require(re.fullmatch('[a-z0-9_-]{1,80}', plugin) and plugin not in {'dfl', 'dynamic_teams', 'defilade_optimizer', 'battle_reports'}, 'reserved or invalid DFL ID')
    else:
        require(loader == 'se' and re.fullmatch('[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,79}', plugin) and plugin.lower() not in {'defiladese', 'dumps'}, 'reserved or invalid SE ID')


def inspect_package(path, *, on_native=None):
    require(0 < path.stat().st_size <= LIMIT, 'ZIP size')
    nodes, explicit, files, manifests = {}, set(), {}, []
    total = compressed = 0
    with ZipFile(path) as archive:
        require(len(archive.filelist) <= 4096, 'entry count')
        for entry in archive.infolist():
            name = entry.orig_filename.removesuffix('/')
            safe(name)
            directory = entry.is_dir()
            mode = stat.S_IFMT(entry.external_attr >> 16)
            require(mode in (0, stat.S_IFDIR if directory else stat.S_IFREG) and not entry.flag_bits & 1, 'link, special or encrypted entry')
            require(entry.compress_type in (ZIP_STORED, ZIP_DEFLATED), 'unsupported compression')
            require(name not in explicit, 'duplicate entry')
            explicit.add(name)
            parts = name.split('/')
            for i in range(1, len(parts) + 1):
                p = '/'.join(parts[:i])
                node = (p, directory or i < len(parts))
                require(nodes.setdefault(p.casefold(), node) == node, 'path collision')
                require(len(nodes) <= 4096, 'node count')
            if directory:
                require(not entry.file_size, 'nonempty directory')
                continue
            native = name.lower().endswith(('.exe', '.dll', '.gdextension', '.so', '.dylib'))
            manifest = parts[-1] in ('plugin.json', 'mod.json')
            size = 0
            compressed += entry.compress_size
            data = bytearray()
            with archive.open(entry) as stream:
                while chunk := stream.read(65536):
                    if not size:
                        if on_native and chunk.startswith(b'MZ'):
                            on_native(chunk)
                        native = native or chunk.startswith((b'MZ', b'\x7fELF'))
                    size += len(chunk)
                    total += len(chunk)
                    require(size <= LIMIT and total <= 4 * LIMIT and size <= 100 * entry.compress_size, 'expanded size or ratio')
                    if manifest:
                        data.extend(chunk)
            require(not native, 'native executable')
            files[name] = size
            if manifest:
                manifests.append((name, decode(data)))
    require(total <= 100 * compressed and len(manifests) == 1, 'expected one plugin')
    name, m = manifests[0]
    require(isinstance(m, dict), 'manifest object required')
    base, _, leaf = name.rpartition('/')
    prefix = base + '/' if base else ''
    loader = 'se' if leaf == 'mod.json' else 'dfl'
    plugin = m.get('id')
    identity(loader, plugin)
    version = m.get('version')
    require(isinstance(version, str) and re.fullmatch(r'v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version), 'stable version required')
    require(all(p.startswith(prefix) for p in files), 'file outside plugin')
    for field in ('name', 'description', 'author', 'patches', 'entry'):
        require(isinstance(m.get(field, ''), str), f'invalid {field}')
    for field in ('packs', 'depends'):
        values = m.get(field, [])
        require(isinstance(values, list) and all(isinstance(v, str) for v in values), f'invalid {field}')
    if loader == 'dfl':
        require(base == f'dfl/plugins/{plugin}' and m.get('api') == 2 and files.get(prefix + 'main.gd'), 'DFL layout, API or entry')
    else:
        for p in files:
            rel = p[len(prefix):].lower()
            require(not PROTECTED.intersection(rel.split('/')) and not rel.endswith(('.log', '.sav', '_report.json', '.cfg', '.ini')), 'protected SE path')
        refs = list(m.get('packs', []))
        if m.get('patches'):
            refs.append(m['patches'])
        entry = m.get('entry', 'main.gd')
        if entry and ('entry' in m or not refs or files.get(prefix + entry)):
            refs.append(entry)
        require(refs, 'missing SE references')
        for ref in refs:
            safe(ref)
            require(files.get(prefix + ref), f'missing SE file: {ref}')
    return {'loader': loader, 'pluginId': plugin, 'version': 'v' + version.removeprefix('v')}
