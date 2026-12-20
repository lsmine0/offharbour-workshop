"""Vehicle-local durability overrides for internal damage modules."""
from copy import deepcopy
from .mobility_dynamics import registry_reader, effective
from .native import parse_xml
from .vehicles import serialize_xml

HOLDERS = {'engine': 'engines', 'fuelTank': 'fuelTanks'}
FIELDS = ('maxHealth', 'maxRegenHealth')


def _module(vehicle, key, registry):
    if key == 'ammoBay':
        node = vehicle.find('hull/ammoBayHealth')
        return node, node
    holder = HOLDERS[key]
    mounted = vehicle.find(holder + '/*')
    return mounted, effective(mounted, holder, registry)


def _health(node):
    if node is None:
        return None
    try:
        values = tuple(int(node.findtext(tag, '')) for tag in FIELDS)
    except ValueError:
        return None
    return values if 1 <= values[0] <= 65535 and 0 <= values[1] <= values[0] else None


def module_health(sources, nation, vehicle):
    registry = registry_reader(sources, nation)
    return {key: hp for key in ('ammoBay', *HOLDERS)
            if (hp := _health(_module(vehicle, key, registry)[1])) is not None}


def _patch(vehicle, overrides, registry, private):
    changes = []
    for key, health in overrides.items():
        local, base = _module(vehicle, key, registry)
        before = _health(base)
        if before is None:
            raise ValueError('Module durability definition missing: ' + key)
        if key in private:
            name, old = private[key]
            if local.tag != old or local is base:
                raise ValueError('Mode variant uses a different module: ' + key)
            local.tag = name
            local.text = 'shared'
            for node in vehicle.findall('physics/detailed/' + HOLDERS[key] + '/*'):
                if node.tag == old:
                    node.tag = name
            changes.append({'module': key, 'before': list(before), 'after': list(health), 'component': local.tag})
            continue
        if tuple(health) == before:
            continue
        for tag, value in zip(FIELDS, health):
            node = local.find(tag)
            if node is None:
                raise ValueError('Module durability field missing: ' + key + '/' + tag)
            node.text = str(value)
        changes.append({'module': key, 'before': list(before), 'after': list(health)})
    return changes


def apply_module_health(scene, sources, nation, vehicle, files):
    settings = getattr(scene, 'settings', {})
    settings = settings.get('internal_module_health', {})
    overrides = settings.get('health', {}) if isinstance(settings, dict) else {}
    if not isinstance(overrides, dict):
        raise ValueError('Invalid internal_module_health')
    if not overrides:
        return []
    for key, hp in overrides.items():
        if (key not in ('ammoBay', *HOLDERS) or not isinstance(hp, (tuple, list)) or len(hp) != 2
                or any(type(value) is not int for value in hp)
                or not 1 <= hp[0] <= 65535 or not 0 <= hp[1] <= hp[0]):
            raise ValueError('Invalid module durability: ' + str(key))
    prefix = f'scripts/item_defs/vehicles/{nation}/components/'
    tables, private, updates = {}, {}, {}
    base_registry = registry_reader(sources, nation)
    for key, kind in HOLDERS.items():
        if key not in overrides:
            continue
        path = prefix + kind + '.xml'
        table = parse_xml(files[path], item_defs=True) if path in files else deepcopy(base_registry(kind))
        if table is None or table.find('ids') is None or table.find('shared') is None:
            raise ValueError('Module registry missing: ' + path)
        tables[kind] = table
        local, base = _module(vehicle, key, tables.get)
        before = _health(base)
        if before is None:
            raise ValueError('Module durability definition missing: ' + key)
        if before == tuple(overrides[key]):
            continue
        if local is base:
            continue
        if not private:
            from .id_inventory import scan_installed_ids
            inventory = scan_installed_ids(sources, [nation])
            if inventory['errors']:
                raise ValueError('Cannot verify private module IDs')
        name = ('Engine_' if key == 'engine' else 'FuelTank_') + vehicle.tag
        if any(row['nation'] == nation and row['kind'] == kind and row['name'] == name
               for row in inventory['records']) or table.find('ids/' + name) is not None:
            raise ValueError('Private module name already registered: ' + name)
        from .vehicles import _free, _ids
        from xml.etree.ElementTree import SubElement
        used = set(_ids(table).values()) | set(inventory['occupied'].get(nation, {}).get(kind, []))
        SubElement(table.find('ids'), name).text = str(_free(used))
        definition = deepcopy(base)
        definition.tag = name
        for tag, value in zip(FIELDS, overrides[key]):
            definition.find(tag).text = str(value)
        table.find('shared').append(definition)
        private[key] = (name, local.tag)
        updates[path] = serialize_xml(table)
    registry = lambda kind: tables.get(kind) if kind in tables else base_registry(kind)
    candidate = deepcopy(vehicle)
    changes = _patch(candidate, overrides, registry, private)
    for path, raw in files.items():
        if path.endswith('_siege_mode.xml'):
            variant = parse_xml(raw, item_defs=True)
            if _patch(variant, overrides, registry, private):
                updates[path] = serialize_xml(variant)
    from .package_integration import _merge_registry
    for kind, table in tables.items():
        if not any(HOLDERS[key] == kind for key in private):
            continue
        path = prefix + kind + '.xml'
        raw = serialize_xml(table)
        if path in files:
            files[path] = _merge_registry(path, [files[path], raw], replace_layer_indices=(1,))
        else:
            files[path] = raw
    vehicle[:] = list(candidate)
    files.update(updates)
    return changes
