"""Read-only all-layer item-definition inventory; shadow IDs stay occupied."""
from collections import defaultdict
from pathlib import Path
import re
import zipfile

from .native import parse_xml
from .vehicles import NATIONS

KINDS = ('vehicle', 'chassis', 'turrets', 'guns', 'shells', 'engines', 'radios', 'fuelTanks')
SCHEMA = 'tank_workshop.id_inventory.v1'
_PREFIX = 'scripts/item_defs/vehicles/'
_RESOURCE = re.compile(r'(?:^|/)(scripts/item_defs/vehicles/([^/]+)/(list\.xml|components/([^/]+)\.xml))$')


def _local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _text(node, name):
    return next(((child.text or '').strip() for child in node if _local(child.tag) == name), None)


def scan_installed_ids(sources, nations=None):
    """Return JSON-ready raw records, conflicts, errors and per-namespace IDs.

    Reads each archive once, including prefixed resource members. Only the
    selected client version is searched. Explicit exclusions in sources.mods
    are respected for top-level packages. effective uses deterministic
    loose/extensions/mods/base precedence; extension order is client-dependent.
    All raw IDs remain occupied regardless of precedence. This reports rather
    than repairs or rejects collisions.
    """
    selected = sorted(set(NATIONS if nations is None else
                          [nations] if isinstance(nations, str) else nations))
    records, errors = [], []
    file_count = 0
    origins = set()

    def error(kind, path, exc, **extra):
        errors.append(dict(kind=kind, path=str(path), message=str(exc), **extra))

    def resource(path):
        match = _RESOURCE.search(str(path).replace('\\', '/'))
        if not match or match[2] not in selected:
            return None
        kind = 'vehicle' if match[3] == 'list.xml' else match[4]
        return (match[1], match[2], kind) if kind in KINDS else None

    def consume(raw, rel, nation, kind, origin, source_type, rank, **metadata):
        nonlocal file_count
        file_count += 1
        origins.add(origin)
        try:
            root = parse_xml(raw, item_defs=True)
        except Exception as exc:
            error('xml', origin + ':' + rel, exc, origin=origin, rel=rel)
            return
        if kind == 'vehicle':
            entries = [(entry, _text(entry, 'id')) for entry in root
                       if _text(entry, 'id') is not None]
        else:
            entries = [(entry, (entry.text or '').strip()) for ids in root
                       if _local(ids.tag) == 'ids' for entry in ids]
            entries += [(entry, _text(entry, 'id')) for entry in root
                        if _local(entry.tag) not in ('ids', 'shared')
                        and _text(entry, 'id') is not None]
        for entry, text in entries:
            name = _local(entry.tag)
            if not name or name == 'xmlns' or name.startswith('xmlns:'):
                continue
            try:
                if not re.fullmatch(r'[+-]?\d+', text or ''):
                    raise ValueError('invalid integer ID: ' + repr(text))
                number = int(text)
                if number < 0:
                    raise ValueError('negative ID: ' + str(number))
            except ValueError as exc:
                error('id', origin + ':' + rel, exc, nation=nation,
                      component_kind=kind, name=name)
                continue
            records.append(dict(nation=nation, kind=kind, name=name, id=number,
                                origin=origin, rel=rel, source_type=source_type,
                                _rank=rank, **metadata))

    def scan_directory(directory, origin, source_type, rank, **metadata):
        for nation in selected:
            base = directory / _PREFIX / nation
            paths = [base / 'list.xml'] + [base / 'components' / (kind + '.xml')
                                          for kind in KINDS if kind != 'vehicle']
            for path in paths:
                if not path.is_file():
                    continue
                rel = path.relative_to(directory).as_posix()
                try:
                    raw = path.read_bytes()
                except OSError as exc:
                    error('read', path, exc)
                    continue
                consume(raw, rel, nation, resource(rel)[2], origin, source_type, rank, **metadata)

    loose = Path(sources.loose) if getattr(sources, 'loose', None) is not None else None
    if loose is not None and loose.is_dir():
        scan_directory(loose, str(loose), 'loose', (0, ''))

        def extensions(directory):
            try:
                children = sorted(directory.iterdir(), key=lambda p: p.name)
            except OSError as exc:
                error('directory', directory, exc)
                return
            for child in children:
                if not child.is_dir() or child.is_symlink() or child.name in ('scripts', 'res'):
                    continue
                descriptor = child / 'extension.xml'
                if descriptor.is_file():
                    try:
                        root = parse_xml(descriptor.read_bytes(), item_defs=True)
                        feature = next(((n.text or '').strip() for n in root.iter()
                                        if _local(n.tag) == 'FeatureName'), '')
                        enabled = next(((n.text or '').strip().lower() for n in root.iter()
                                        if _local(n.tag) == 'IsEnabled'), '')
                        if not feature or enabled not in ('true', 'false', '1', '0'):
                            raise ValueError('extension.xml requires FeatureName and IsEnabled')
                    except Exception as exc:
                        error('extension', descriptor, exc)
                        continue
                    if enabled in ('false', '0'):
                        continue
                    scan_directory(child, str(child), 'extension', (1, child.as_posix()), feature=feature)
                extensions(child)
        extensions(loose)

    mods = {Path(p) for p in getattr(sources, 'mods', [])}
    mod_root = None
    if getattr(sources, 'root', None) is not None and getattr(sources, 'version', None):
        mod_root = Path(sources.root) / 'mods' / sources.version
    elif mods:
        mod_root = sorted(mods)[0].parent
    if mod_root is not None and mod_root.is_dir():
        mods.update(p for p in mod_root.rglob('*.wotmod') if p.parent != mod_root)
    packages = set()
    if getattr(sources, 'packages', None) is not None:
        packages.update(Path(sources.packages).glob('*.pkg'))
    if getattr(sources, 'scripts', None) is not None:
        packages.add(Path(sources.scripts))
    archives = [(p, 'mod', (2, i)) for i, p in enumerate(sorted(mods, reverse=True))]
    archives += [(p, 'base', (3, i)) for i, p in enumerate(sorted(packages,
                 key=lambda p: (p.name != 'scripts.pkg', str(p))))]
    for path, source_type, rank in archives:
        try:
            with zipfile.ZipFile(path) as archive:
                for info in sorted(archive.infolist(), key=lambda i: i.filename):
                    found = resource(info.filename)
                    if found is None:
                        continue
                    rel, nation, kind = found
                    try:
                        raw = archive.read(info)
                    except Exception as exc:
                        error('archive_member', str(path) + ':' + info.filename, exc)
                        continue
                    consume(raw, rel, nation, kind, str(path), source_type, rank,
                            member=info.filename)
        except Exception as exc:
            error('archive', path, exc)

    records.sort(key=lambda r: (r['nation'], r['kind'], r['name'], r['_rank'],
                                r['origin'], r['rel'], r['id']))
    names, ids = defaultdict(list), defaultdict(list)
    occupied = {nation: {kind: set() for kind in KINDS} for nation in selected}
    for record in records:
        key = (record['nation'], record['kind'], record['name'])
        record['effective'] = not names[key]
        names[key].append(record)
        ids[(record['nation'], record['kind'], record['id'])].append(record)
        occupied[record['nation']][record['kind']].add(record['id'])
        record.pop('_rank')
    conflicts = []
    for (nation, kind, name), group in sorted(names.items()):
        values = sorted({r['id'] for r in group})
        if len(values) > 1:
            conflicts.append(dict(type='shadowed_name_id', nation=nation, kind=kind,
                                  name=name, ids=values, severity='warning', records=group))
    for (nation, kind, number), group in sorted(ids.items()):
        values = sorted({r['name'] for r in group})
        if len(values) > 1:
            effective = len({r['name'] for r in group if r['effective']}) > 1
            conflicts.append(dict(type='id_collision', nation=nation, kind=kind,
                                  id=number, names=values, effective=effective,
                                  severity='error' if effective else 'warning', records=group))
    records.sort(key=lambda r: (r['nation'], r['kind'], r['name'], r['id'], r['origin'], r['rel']))
    conflicts.sort(key=lambda c: (c['nation'], c['kind'], c['type'], c.get('id', -1), c.get('name', '')))
    errors.sort(key=lambda e: (e['kind'], e['path'], e['message']))
    return dict(schema=SCHEMA, records=records, conflicts=conflicts, errors=errors,
                counts=dict(records=len(records), conflicts=len(conflicts), errors=len(errors),
                            files=file_count, origins=len(origins),
                            occupied=sum(len(values) for kinds in occupied.values() for values in kinds.values())),
                occupied={nation: {kind: sorted(values) for kind, values in kinds.items()}
                          for nation, kinds in occupied.items()})
