"""Add one delivered vehicle's entries to higher-priority loose registries."""
import os
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile
import xml.etree.ElementTree as ET

from .native import parse_xml
from .package_integration import _merge_registry


def synchronize_vehicle_registries(package, sources, nation, name, backup_root):
    if not re.fullmatch(r'[a-z]+', nation) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name):
        raise ValueError('Invalid vehicle registry identity')
    prefix = f'scripts/item_defs/vehicles/{nation}/'
    tables = {'list.xml': '', 'components/chassis.xml': rf'Chassis_\d+_{name}',
              'components/turrets.xml': rf'Turret_\d+_{name}',
              'components/guns.xml': rf'Gun_{name}_.+', 'components/shells.xml': rf'Shell_{name}_.+'}
    changes = []
    with ZipFile(package) as archive:
        members = set(archive.namelist())
        for table, pattern in tables.items():
            match = re.compile(pattern or re.escape(name)).fullmatch
            rel = prefix + table
            path = sources.loose / rel
            if not path.is_file() or 'res/' + rel not in members:
                continue
            before = path.read_bytes()
            selected = parse_xml(archive.read('res/' + rel), item_defs=True)
            for node in list(selected):
                if node.tag in ('ids', 'shared') and table not in ('list.xml', 'components/shells.xml'):
                    for entry in list(node):
                        if not match(entry.tag):
                            node.remove(entry)
                    if not len(node):
                        selected.remove(node)
                elif not match(node.tag):
                    selected.remove(node)
            if not len(selected):
                continue
            original = parse_xml(before, item_defs=True)
            after = _merge_registry(rel, [before, ET.tostring(selected, encoding='utf-8')])
            if ET.tostring(original) != ET.tostring(parse_xml(after, item_defs=True)):
                changes.append((rel, path, before, after))
    if not changes:
        return {'updated': [], 'backup': None}
    backup = Path(backup_root) / ('vehicle_registries_' + uuid4().hex)
    for rel, path, before, _ in changes:
        saved = backup / rel
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(before)
        if saved.read_bytes() != before or path.read_bytes() != before:
            raise ValueError('Registry backup verification failed: ' + rel)

    def replace(path, data):
        temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    committed = []
    try:
        for rel, path, before, after in changes:
            if path.read_bytes() != before:
                raise ValueError('Registry changed during installation: ' + rel)
            replace(path, after)
            committed.append((path, before, after))
    except Exception:
        for path, before, after in reversed(committed):
            if path.read_bytes() == after:
                replace(path, before)
        raise
    return {'updated': [rel for rel, *_ in changes], 'backup': str(backup)}
