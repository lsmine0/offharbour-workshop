"""Bundle, check and auto-install the two prerequisite wotmods.

The prerequisites are shipped inside the tool package under
``tank_workshop/prerequisites``.  At startup the Workshop checks
``<client>/mods/<version>``; missing files are copied from the bundle.  Existing
files (including duplicate names such as ``nosecrettanks (1).wotmod``) are
never overwritten or duplicated.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

PREREQUISITES = ('nosecrettanks.wotmod', 'offline_limiter_remover.wotmod')
BUNDLED_SHA256 = {
    'nosecrettanks.wotmod': '8b7cc9751598d6b259820980952bfd3052e269a5b74b635adf39f1f068f48ce5',
    'offline_limiter_remover.wotmod': 'cde4e44d5b35f730e6da485fd2fe874358556ad3fc4e08c9f14a3ae4914065aa',
}
VERSION_RE = re.compile(r'[0-9]+(?:\.[0-9]+){1,4}')


def resource_dir():
    candidates = [Path(__file__).resolve().parent / 'prerequisites']
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.append(Path(meipass) / 'tank_workshop' / 'prerequisites')
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def bundled_status(source_dir=None):
    """Return manifest rows for the bundled prerequisites without installing."""
    folder = Path(source_dir) if source_dir is not None else resource_dir()
    rows = []
    for name in PREREQUISITES:
        path = folder / name
        exists = path.is_file()
        value = sha256(path) if exists else ''
        rows.append({'name': name, 'path': str(path), 'exists': exists,
                     'bytes': path.stat().st_size if exists else 0,
                     'sha256': value,
                     'expected_sha256': BUNDLED_SHA256[name],
                     'hash_ok': value == BUNDLED_SHA256[name]})
    return rows


def client_is_valid(client_root):
    if not client_root:
        return False
    root = Path(client_root)
    return (root / 'res' / 'packages' / 'scripts.pkg').is_file()


def installed_variants(mods_dir, name):
    """Exact file plus duplicate variants like ``nosecrettanks (1).wotmod``."""
    stem = Path(name).stem
    if not Path(mods_dir).is_dir():
        return []
    return [path for path in sorted(Path(mods_dir).glob('*.wotmod'))
            if path.name == name or path.stem == stem or path.stem.startswith(stem + ' (')]


def check_and_install(client_root, version='2.3.1.2', *, source_dir=None, verify=True):
    """Check the client mods folder and copy missing prerequisites.

    Only new files are written; an existing exact file or duplicate variant is
    reported as present and left untouched.  The function never raises for a
    missing client/version folder; the returned report carries the status.
    """
    root_text = str(client_root or '').strip()
    report = {
        'status': '', 'client_root': root_text, 'version': str(version or ''),
        'mods_dir': '', 'present': [], 'installed': [], 'variants': {},
        'checked': [], 'errors': [], 'bundled_dir': '',
    }
    if not root_text:
        report['status'] = 'no_client'
        return report
    if not client_is_valid(root_text):
        report['status'] = 'invalid_client'
        return report
    if not VERSION_RE.fullmatch(str(version or '')):
        report['errors'].append({'name': '*', 'error': 'invalid client version'})
        report['status'] = 'error'
        return report
    mods_dir = Path(root_text) / 'mods' / str(version)
    report['mods_dir'] = str(mods_dir)
    folder = Path(source_dir) if source_dir is not None else resource_dir()
    report['bundled_dir'] = str(folder)
    for name in PREREQUISITES:
        report['checked'].append(name)
        variants = installed_variants(mods_dir, name)
        if variants:
            report['present'].append(name)
            if not any(path.name == name for path in variants):
                report['variants'][name] = variants[0].name
            continue
        source = folder / name
        if not source.is_file():
            report['errors'].append({'name': name, 'error': 'bundled prerequisite missing'})
            continue
        if verify and sha256(source) != BUNDLED_SHA256.get(name):
            report['errors'].append({'name': name, 'error': 'bundled prerequisite hash mismatch'})
            continue
        try:
            mods_dir.mkdir(parents=True, exist_ok=True)
            target = mods_dir / name
            if target.exists():
                report['present'].append(name)
                continue
            shutil.copy2(source, target)
            if verify and sha256(target) != BUNDLED_SHA256.get(name):
                try:
                    target.unlink()
                except OSError:
                    pass
                raise ValueError('installed copy hash mismatch')
            report['installed'].append(name)
        except Exception as exc:  # keep the other prerequisite processed
            report['errors'].append({'name': name, 'error': str(exc)})
    ready = len(report['present']) + len(report['installed'])
    if not report['errors'] and ready == len(PREREQUISITES):
        report['status'] = 'ok'
    elif ready:
        report['status'] = 'partial'
    else:
        report['status'] = 'error'
    return report
