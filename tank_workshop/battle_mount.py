"""Private battle-mount visuals for an independent new vehicle.

Garage mounts live in the vehicle XML (hull/turretPositions/turret,
turrets0/gunPosition); battle mounts live in the node matrices of each part's
processed visual: Hull -> HP_turretJoint, Turret -> HP_gunJoint, Gun ->
HP_gunFire (row3, second component = height, third = fore/aft).

A cloned vehicle keeps pointing at the shared host models, so battle keeps the
host pose. This module privatizes only the joints the caller explicitly asks
for: the original packed visual is copied byte-for-byte and only the requested
row3 float32 axes are rewritten in place (same file length, same structure,
same node order). The matching model is rebuilt only when the packed writer
reproduces the original bytes exactly; its nodefullVisual alone changes.
Unrequested joints and all client resources stay untouched.
"""
from pathlib import PurePosixPath
import hashlib
import io
import math
import re
import struct
import xml.etree.ElementTree as ET

from .component_library import _read_reference, _resource_path
from .native import packed_module

NATION_DIRS = {'ussr': 'russian', 'germany': 'german', 'usa': 'american',
               'china': 'chinese', 'france': 'french', 'uk': 'british',
               'japan': 'japanese', 'czech': 'czech', 'sweden': 'swedish',
               'poland': 'polish', 'italy': 'italian'}
JOINTS = {'hull': 'HP_turretJoint', 'turret': 'HP_gunJoint', 'gun': 'HP_gunFire'}
STATES = ('undamaged', 'destroyed', 'exploded')
STATE_BASIS = {'undamaged': 'normal', 'destroyed': 'crash', 'exploded': 'crash'}
TOLERANCE = 1e-6
_PACKED = b'\x45\x4e\xa1\x62'
STYLE = 'preserved_original_flat'


def _decoded(raw):
    """Return (root, type_map) for a packed XML/visual; plain XML gets no type map."""
    if raw[:4] == _PACKED:
        reader = packed_module().Reader()
        return reader.read(io.BytesIO(raw)), reader.type_map
    return ET.fromstring(raw), {}


def _component(value, label):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError('battle_mount/' + label + ' requires a finite number.') from None
    if not math.isfinite(number):
        raise ValueError('battle_mount/' + label + ' requires a finite number.')
    return number


def _requested(request, full_key, y_key, override_y):
    """Return [x, y, z]; None marks a component the caller left alone."""
    if override_y is not None:
        return [None, _component(override_y, 'turret_joint_y'), None]
    if full_key in request:
        value = request[full_key]
        if isinstance(value, str) or not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError('battle_mount/' + full_key + ' requires three coordinates.')
        return [_component(value[index], full_key) for index in range(3)]
    if y_key in request:
        return [None, _component(request[y_key], y_key), None]
    return None


def _rows(transform, label):
    """Return (4 rows of 3 numeric strings, style) without rewriting anything."""
    if transform is None:
        raise ValueError('Battle mount node is missing transform: ' + label)
    if transform.find('row0') is None:
        tokens = (transform.text or '').split()
        if len(tokens) != 12:
            raise ValueError('visual matrix should be 12 floats: ' + label)
        rows = [tokens[index:index + 3] for index in range(0, 12, 3)]
        style = STYLE
    else:
        rows = []
        for index in range(4):
            text = transform.findtext('row' + str(index))
            if text is None:
                raise ValueError('visual matrix is missing row' + str(index) + '：' + label)
            row = text.split()
            if len(row) != 3:
                raise ValueError('visual matrix row should be 3 numbers: ' + label)
            rows.append(row)
        style = 'preserved_original_rows'
    for row in rows:
        for token in row:
            if not math.isfinite(float(token)):
                raise ValueError('visual matrix contains non-finite numbers: ' + label)
    return rows, style


def _joint_node(root, identifier, label):
    for node in root.iter('node'):
        if (node.findtext('identifier') or '').strip() == identifier:
            return node
    raise ValueError('visual is missing battle mount node ' + identifier + '：' + label)


def _state(sources, model_path, identifier):
    """Read one model/visual pair plus the joint matrix; no bytes are written."""
    model_path = _resource_path(model_path)
    model_raw, _origin = sources.read(model_path)
    model_root, model_types = _decoded(model_raw)
    reference = (model_root.findtext('nodefullVisual') or model_root.findtext('nodelessVisual') or '').strip()
    if not reference:
        raise ValueError('model has no visual reference: ' + model_path)
    visual_path, visual_raw = _read_reference(sources, reference, model_path, '.visual_processed')
    visual_root, visual_types = _decoded(visual_raw)
    transform = _joint_node(visual_root, identifier, visual_path).find('transform')
    rows, style = _rows(transform, visual_path + ' ' + identifier)
    matrix = [float(token) for row in rows for token in row]
    return {'model_path': model_path, 'model_raw': model_raw, 'model_root': model_root,
            'model_types': model_types, 'reference': reference,
            'visual_path': visual_path, 'visual_raw': visual_raw,
            'visual_root': visual_root, 'visual_types': visual_types,
            'transform': transform, 'style': style, 'matrix': matrix,
            'row3': matrix[9:12],
            'source_visual_sha256': hashlib.sha256(visual_raw).hexdigest(),
            'source_model_sha256': hashlib.sha256(model_raw).hexdigest()}


def battle_turret_joint_visual(sources, model_path, identifier='HP_turretJoint'):
    """Read one model's battle joint; nothing is written."""
    data = _state(sources, model_path, identifier)
    return {'model': data['model_path'], 'visual': data['visual_path'],
            'identifier': identifier, 'row3': data['row3'], 'style': data['style'],
            'source_visual_sha256': data['source_visual_sha256'],
            'source_model_sha256': data['source_model_sha256']}


def _patch_visual(data, target):
    """In-place float32 patch of the requested row3 axes; length never changes."""
    raw = data['visual_raw']
    pattern = struct.pack('<12f', *data['matrix'])
    hits = []
    start = 0
    while True:
        index = raw.find(pattern, start)
        if index < 0:
            break
        hits.append(index)
        start = index + 1
    if len(hits) != 1:
        raise ValueError('Battle mount matrix hits in visual' + str(len(hits)) + ' places, cannot safely replace in place: '
                         + data['visual_path'])
    offset = hits[0]
    patched = bytearray(raw)
    axes = []
    for axis in range(3):
        if target[axis] is None:
            continue
        value = struct.pack('<f', target[axis])
        at = offset + 36 + axis * 4
        if patched[at:at + 4] != value:
            patched[at:at + 4] = value
            axes.append(axis)
    out = bytes(patched)
    if len(out) != len(raw):
        raise ValueError('Private visual length changed: ' + data['visual_path'])
    check_root, _types = _decoded(out)
    node = _joint_node(check_root, data['identifier_node'], data['visual_path'])
    rows, _style = _rows(node.find('transform'), data['visual_path'])
    matrix = [float(token) for row in rows for token in row]
    expected = [target[axis] if target[axis] is not None else data['matrix'][9 + axis]
                for axis in range(3)]
    for axis in range(3):
        if abs(matrix[9 + axis] - expected[axis]) > TOLERANCE:
            raise ValueError('Private visual read-back battle mount inconsistent: ' + data['visual_path'])
    return out, {'mode': 'in_place_float32', 'matrix_offset': offset, 'changed_axes': axes,
                 'bytes_changed': sum(1 for index in range(len(raw)) if out[index] != raw[index]),
                 'length_preserved': True, 'read_back_row3': matrix[9:12]}


def _private_model(data, new_reference):
    """Rebuild the model with a new nodefullVisual; original must round-trip exactly."""
    raw = data['model_raw']
    if raw[:4] == _PACKED:
        module = packed_module()
        original_root, original_types = _decoded(raw)
        if module.pack_full(original_root, original_types) != raw:
            raise ValueError('model pack write-back cannot byte-for-byte restore the original file; no private model generated: ' + data['model_path'])
        root, types = _decoded(raw)
        node = root.find('nodefullVisual')
        if node is None:
            node = root.find('nodelessVisual')
        if node is None:
            raise ValueError('model has no visual reference: ' + data['model_path'])
        node.text = new_reference
        out = module.pack_full(root, types)
    else:
        root = ET.fromstring(raw)
        node = root.find('nodefullVisual')
        if node is None:
            node = root.find('nodelessVisual')
        if node is None:
            raise ValueError('model has no visual reference: ' + data['model_path'])
        node.text = new_reference
        out = ET.tostring(root, encoding='utf-8', xml_declaration=True)
    check_root, _types = _decoded(out)
    if ((check_root.findtext('nodefullVisual') or check_root.findtext('nodelessVisual') or '').strip()
            != new_reference):
        raise ValueError('Private model read-back nodefullVisual inconsistent: ' + data['model_path'])
    return out


def _private_reference(reference, private_visual):
    lower = reference.lower()
    stem = private_visual[:-len('.visual_processed')]
    if '/' not in reference:
        return PurePosixPath(stem).name
    if lower.endswith('.visual_processed'):
        return private_visual
    if lower.endswith('.visual'):
        return stem + '.visual'
    return stem


def _held_models(holder, label):
    models = holder.find('models') if holder is not None else None
    if models is None:
        raise ValueError('Vehicle XML is missing ' + label + '/models。')
    found = {}
    for child in models:
        if child.tag not in STATES:
            continue
        path = (child.text or '').strip()
        if not path:
            continue
        basis = STATE_BASIS[child.tag]
        if '/crash/' in path:
            basis = 'crash'
        elif '/normal/' in path:
            basis = 'normal'
        found[child.tag] = (basis, _resource_path(path))
    if not found:
        raise ValueError(label + '/models is missing a usable model state.')
    return found


def _entry(vehicle_root, kind):
    if kind == 'hull':
        holder = vehicle_root.find('hull')
        if holder is None:
            raise ValueError('Vehicle XML is missing hull.')
        return holder
    turrets = vehicle_root.find('turrets0')
    if turrets is None or not len(turrets):
        raise ValueError('Vehicle XML is missing turrets0.')
    return turrets[0]


def _gun_models(vehicle_root, sources, nation):
    turrets = vehicle_root.find('turrets0')
    if turrets is None or not len(turrets):
        return {}
    guns = turrets[0].find('guns')
    if guns is None or not len(guns):
        return {}
    gun = guns[0]
    models = gun.find('models')
    if models is None and (gun.text or '').strip() == 'shared':
        registry_reader = getattr(sources, 'xml', None)
        if registry_reader is None:
            return {}
        try:
            registry = registry_reader('scripts/item_defs/vehicles/' + nation + '/components/guns.xml', True)
        except (FileNotFoundError, ValueError):
            registry = None
        shared = None if registry is None else registry.find('shared/' + gun.tag)
        models = None if shared is None else shared.find('models')
    if models is None:
        return {}
    found = {}
    for child in models:
        if child.tag not in STATES or not (child.text or '').strip():
            continue
        basis = STATE_BASIS[child.tag]
        if '/crash/' in child.text:
            basis = 'crash'
        elif '/normal/' in child.text:
            basis = 'normal'
        found[child.tag] = (basis, _resource_path(child.text))
    return found


def _variants(sources, states, identifier):
    by_basis = {}
    for _state_name, (basis, path) in states.items():
        current = by_basis.get(basis)
        if current is not None:
            if current['model_path'] != path:
                raise ValueError('The same ' + basis + ' states point to different models: ' + path)
            continue
        data = _state(sources, path, identifier)
        data['identifier_node'] = identifier
        by_basis[basis] = data
    return by_basis


def _variant_report(data, requested):
    target = [requested[index] if requested is not None and requested[index] is not None
              else data['row3'][index] for index in range(3)]
    return {'model_path': data['model_path'], 'visual_path': data['visual_path'],
            'style': data['style'], 'before_row3': list(data['row3']),
            'after_row3': target,
            'source_visual_sha256': data['source_visual_sha256'],
            'source_model_sha256': data['source_model_sha256'],
            'private': False, 'private_model': None, 'private_visual': None}


def battle_request_from_xml(vehicle_xml_root):
    """Garage mounts as a battle request, so battle matches the hangar by default.

    Both surfaces use the same convention: HP_turretJoint row3 == turretPositions
    and HP_gunJoint row3 == gunPosition, so copying the XML values keeps hangar
    and battle identical without asking the user for numbers twice.
    """
    request = {}
    turret_position = vehicle_xml_root.findtext('hull/turretPositions/turret')
    turrets = vehicle_xml_root.find('turrets0')
    gun_position = None
    if turrets is not None and len(turrets):
        gun_position = turrets[0].findtext('gunPosition')
    for key, text in (('turret_joint', turret_position), ('gun_joint', gun_position)):
        if not text:
            continue
        try:
            values = [float(v) for v in text.split()]
        except ValueError:
            continue
        if len(values) == 3 and all(math.isfinite(v) for v in values):
            request[key] = values
    return request


def apply_battle_turret_joint(scene, vehicle_xml_root, sources, new_name, nation='ussr',
                              host='R45_IS-7', target_y=None, request=None):
    """Privatize Hull/Turret battle joints for an independent new vehicle.

    battle_mount = {'turret_joint': [x, y, z]} / {'turret_joint_y': v} selects the
    Hull HP_turretJoint; 'gun_joint' / 'gun_joint_y' selects the Turret
    HP_gunJoint. A None component means "keep this file's own value". Nothing is
    written when no component changes, so the default export keeps referring to
    the shared host resources. {'crash_states': False} keeps destroyed/exploded
    states on the shared host model.
    """
    settings = getattr(scene, 'settings', None) or {}
    if request is None:
        request = settings.get('battle_mount') or {}
    if not isinstance(request, dict):
        raise ValueError('battle_mount requires a dict.')
    if nation not in NATION_DIRS:
        raise ValueError('Unknown nation: ' + str(nation))
    if not isinstance(new_name, str) or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', new_name):
        raise ValueError('Vehicle internal name uses ASCII letters, numbers, underscore.')
    resource_dir = NATION_DIRS[nation]
    private = 'vehicles/' + resource_dir + '/' + new_name
    force = bool(request.get('force'))
    crash_states = request.get('crash_states', True) is not False
    requests = {'hull': _requested(request, 'turret_joint', 'turret_joint_y', target_y),
                'turret': _requested(request, 'gun_joint', 'gun_joint_y', None)}
    if requests['hull'] is None and requests['turret'] is None and not force:
        # Nothing requested: read no visuals and copy no resources, so a default
        # export remains a reference-only clone of the host.
        return {'enabled': False, 'resource_dir': resource_dir, 'private_dir': private,
                'host': host, 'name': new_name, 'target_y': None, 'joints': {},
                'private_files': {}, 'private_paths': [], 'changed_states': {},
                'gun_fire_reference': {}, 'write_style': 'row0-row3', 'requested': False,
                'note': 'Battle mount modification not requested; using original shared visual resources.'}
    states = {kind: _held_models(_entry(vehicle_xml_root, kind), kind) for kind in ('hull', 'turret')}
    variants = {kind: _variants(sources, states[kind], JOINTS[kind]) for kind in ('hull', 'turret')}
    changed = {}
    for kind in ('hull', 'turret'):
        requested = requests[kind]
        if requested is None:
            changed[kind] = False
            continue
        differs = any(
            any(abs(requested[index] - data['row3'][index]) > TOLERANCE
                for index in range(3) if requested[index] is not None)
            for data in variants[kind].values())
        changed[kind] = bool(differs or force)
    gun_variants = {}
    gun_paths = {}
    for _state_name, (basis, path) in _gun_models(vehicle_xml_root, sources, nation).items():
        gun_paths.setdefault(basis, path)
    for basis, path in sorted(gun_paths.items()):
        try:
            data = _state(sources, path, JOINTS['gun'])
            gun_variants[basis] = {'model_path': data['model_path'], 'visual_path': data['visual_path'],
                                   'style': data['style'], 'before_row3': data['row3'],
                                   'source_visual_sha256': data['source_visual_sha256'],
                                   'source_model_sha256': data['source_model_sha256'],
                                   'read_only': True}
        except (OSError, ValueError) as error:
            gun_variants[basis] = {'model_path': path, 'resolved': False, 'reason': str(error),
                                   'read_only': True}
    report = {'enabled': bool(changed['hull'] or changed['turret']),
              'resource_dir': resource_dir, 'private_dir': private, 'host': host, 'name': new_name,
              'target_y': None if target_y is None else float(target_y),
              'write_style': 'in_place_float32_minimal_bytes', 'style': STYLE,
              'joints': {}, 'private_files': {}, 'private_paths': [], 'changed_states': {},
              'gun_fire_reference': gun_variants, 'crash_state_private': False}
    joints_report = {}
    for kind in ('hull', 'turret'):
        joints_report[kind] = {
            'identifier': JOINTS[kind], 'changed': changed[kind], 'requested': requests[kind],
            'changed_states': [], 'variants': {basis: _variant_report(data, requests[kind])
                                               for basis, data in variants[kind].items()}}
    report['joints'] = joints_report
    if not report['enabled']:
        hull = joints_report['hull']['variants'].get('normal') or next(iter(joints_report['hull']['variants'].values()))
        report.update(before_row3=hull['before_row3'], after_row3=hull['before_row3'],
                      visual_path=None, model_path=None, changed_states={},
                      hull_changed_states=[],
                      source_visual_sha256=hull['source_visual_sha256'],
                      source_model_sha256=hull['source_model_sha256'])
        return report
    files = {}
    for kind in ('hull', 'turret'):
        if not changed[kind]:
            continue
        requested = requests[kind]
        holder = _entry(vehicle_xml_root, kind)
        for basis, data in variants[kind].items():
            variant = joints_report[kind]['variants'][basis]
            if basis == 'crash' and not crash_states:
                variant['reason'] = 'crash_states_disabled'
                continue
            private_visual = private + '/' + basis + '/lod0/' + PurePosixPath(data['visual_path']).name
            private_model = private + '/' + basis + '/lod0/' + PurePosixPath(data['model_path']).name
            if private_visual in files or private_model in files:
                raise ValueError('Private battle resource path conflict: ' + private_model)
            try:
                patched, patch = _patch_visual(data, requested)
                model_bytes = _private_model(data, _private_reference(data['reference'], private_visual))
            except ValueError as error:
                variant['reason'] = str(error)
                if basis == 'crash':
                    continue
                raise
            files[private_visual] = patched
            files[private_model] = model_bytes
            # The client resolves <model>.primitives_processed next to the model,
            # so a privatised model must carry its geometry too. Copy it verbatim:
            # only the visual differs, and the engine reports an empty primitive
            # group (and can crash) when this file is missing.
            primitives = str(PurePosixPath(data['model_path']).with_suffix('.primitives_processed'))
            try:
                primitives_raw, _origin = sources.read(primitives)
            except (OSError, ValueError) as error:
                raise ValueError('Private model is missing companion geometry ' + primitives + '：' + str(error))
            private_primitives = private + '/' + basis + '/lod0/' + PurePosixPath(primitives).name
            files[private_primitives] = primitives_raw
            variant.update(private=True, private_model=private_model, private_visual=private_visual,
                           private_primitives=private_primitives,
                           primitives_sha256=hashlib.sha256(primitives_raw).hexdigest(),
                           patch=patch)
            for state, (state_basis, _path) in states[kind].items():
                if state_basis != basis:
                    continue
                element = holder.find('models/' + state)
                if element is not None:
                    element.text = private_model
                    joints_report[kind]['changed_states'].append(state)
        joints_report[kind]['changed_states'] = sorted(set(joints_report[kind]['changed_states']))
        joints_report[kind]['changed'] = bool(joints_report[kind]['changed_states'])
    report['joints'] = joints_report
    report['private_files'] = files
    report['private_paths'] = sorted(files)
    report['enabled'] = bool(files)
    report['changed_states'] = {kind: joints_report[kind]['changed_states']
                                for kind in ('hull', 'turret')
                                if joints_report[kind]['changed_states']}
    report['changed_states_by_joint'] = report['changed_states']
    report['crash_state_private'] = any(
        joints_report[kind]['variants'].get('crash', {}).get('private') for kind in ('hull', 'turret'))
    for kind, basis in (('hull', 'crash'), ('turret', 'crash')):
        variant = joints_report[kind]['variants'].get(basis)
        if variant is not None and not variant.get('private') and not variant.get('reason'):
            variant['reason'] = 'no_requested_change'
    hull_report = joints_report['hull']['variants'].get('normal') or next(iter(joints_report['hull']['variants'].values()))
    report.update(before_row3=hull_report['before_row3'], after_row3=hull_report['after_row3'],
                  visual_path=hull_report.get('private_visual'), model_path=hull_report.get('private_model'),
                  hull_changed_states=joints_report['hull']['changed_states'],
                  source_visual_sha256=hull_report['source_visual_sha256'],
                  source_model_sha256=hull_report['source_model_sha256'])
    return report
