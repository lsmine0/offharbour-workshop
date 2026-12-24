"""Persistent package cache: unpack once, reuse until the package set changes.

The first run reads the client packages and answers the part catalog; the
result is stored on disk together with a fingerprint of every input that can
change it (res/packages/*.pkg, installed mods, loose res_mods vehicle XML).
Later runs only stat those inputs: an unchanged fingerprint reads the cache
directly, a new or updated package rebuilds it.

Nothing here writes into the client directory and nothing here trusts a stale
entry: a version bump or a fingerprint mismatch discards the file.
"""
from __future__ import annotations
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

CACHE_VERSION = 2
ROLES = ('hull', 'chassis', 'turret', 'gun')


def cache_root():
    override = os.environ.get('TANK_WORKSHOP_CACHE')
    if override:
        return Path(override)
    root = Path(__file__).resolve().parent.parent
    return root / 'artifacts' / 'pkgcache'


def _stat_entry(label, path):
    try:
        stamp = path.stat()
    except OSError:
        return [label, 0, 0]
    return [label, stamp.st_size, stamp.st_mtime_ns]


def fingerprint(sources):
    """Cheap identity of everything that can change package-derived answers."""
    entries = []
    packages = getattr(sources, 'packages', None)
    if packages is None:
        return None
    global_ = Path(str(packages)).resolve()
    for package in sorted(global_.glob('*.pkg')):
        entries.append(_stat_entry('pkg:' + package.name, package))
    for mod in getattr(sources, 'mods', ()) or ():
        entries.append(_stat_entry('mod:' + Path(mod).name, Path(mod)))
    loose = getattr(sources, 'loose', None)
    if loose is not None:
        vehicles = Path(str(loose)) / 'scripts' / 'item_defs' / 'vehicles'
        if vehicles.is_dir():
            for xml in sorted(vehicles.rglob('*.xml')):
                entries.append(_stat_entry('loose:' + xml.relative_to(Path(str(loose))).as_posix(), xml))
    return hashlib.sha256(json.dumps(entries, separators=(',', ':')).encode('utf-8')).hexdigest()


def _client_tag(sources):
    root = Path(str(getattr(sources, 'root', 'client'))).resolve()
    version = str(getattr(sources, 'version', ''))
    return hashlib.sha256((str(root) + '|' + version).encode('utf-8')).hexdigest()[:16]


def parts_path(sources, nation):
    return cache_root() / ('parts_%s_%s.json' % (_client_tag(sources), nation))


def _read(path):
    try:
        payload = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get('version') != CACHE_VERSION:
        return None
    return payload


def load_parts(sources, nation):
    """Cached part catalog for one nation, or None when it must be rebuilt."""
    current = fingerprint(sources)
    if current is None:
        return None
    payload = _read(parts_path(sources, nation))
    if payload is None or payload.get('fingerprint') != current:
        return None
    roles = payload.get('roles')
    if not isinstance(roles, dict):
        return None
    for role in ROLES:
        items = roles.get(role)
        if not isinstance(items, list):
            return None
    return roles


def store_parts(sources, nation, roles):
    """Write the catalog atomically; returns the stored path or None."""
    current = fingerprint(sources)
    if current is None:
        return None
    target = parts_path(sources, nation)
    payload = {'version': CACHE_VERSION, 'fingerprint': current, 'nation': nation,
               'client': str(getattr(sources, 'root', '')),
               'built_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
               'roles': {role: list(roles.get(role) or ()) for role in ROLES}}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        temporary.replace(target)
    except OSError:
        return None
    return target


def extraction_marker(root, model):
    return Path(root) / ('part_' + hashlib.sha1(str(model).encode('utf-8')).hexdigest()[:16])


def can_reuse_extraction(sources, root, model):
    """True when this exact model was already unpacked for this package set."""
    current = fingerprint(sources)
    marker = extraction_marker(root, model)
    if current is None:
        return None
    payload = _read(marker / '.cache.json')
    if payload is None or payload.get('fingerprint') != current or payload.get('model') != model:
        return None
    return marker


def mark_extraction(sources, root, model):
    current = fingerprint(sources)
    marker = extraction_marker(root, model)
    if current is None:
        return None
    payload = {'version': CACHE_VERSION, 'fingerprint': current, 'model': str(model),
               'unpacked_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    try:
        marker.mkdir(parents=True, exist_ok=True)
        (marker / '.cache.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    except OSError:
        return None
    return marker
