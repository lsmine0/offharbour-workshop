"""Offline ship authoring: faithful model import, explicit anchors and design ZIPs.

No client discovery, runtime builder or vehicle registration is performed here.
Bindings are ship metadata; legacy Node.role and the imported graph stay intact.
"""
from copy import deepcopy
from dataclasses import asdict
from numbers import Real
from pathlib import Path
import json
import math
import re
import shutil
import tempfile
import uuid
import zipfile

import numpy as np

from .core import Node, Scene, compose
from .packages import extract_package
from .water_config import base_config as water_defaults, validate_config as validate_water

VERSION = 1
CATEGORY = 'ship_external'
ROLES = ('hull', 'turret', 'gun', 'rudder', 'propeller')
ROLE_LABELS = {'hull': 'Hull', 'turret': 'Turret', 'gun': 'Ship gun',
               'rudder': 'Rudder', 'propeller': 'Propeller'}
ROLE_AXES = {'hull': 'Y', 'turret': 'Y', 'gun': 'X', 'rudder': 'Y', 'propeller': 'Z'}
RUNTIME_NOTICE = ('Existing water_config validation corresponds to WoT amphibious small vehicles: draft 0.05–1.40 m,'
                  'must be below the 1.5 m drowning threshold; probe front/rear distance up to 8 m each, half-width up to 3 m.'
                  'This project is an offline design with no large-ship runtime, displacement or stability measurement yet.')
WEAPON_DEFAULTS = {'caliber_mm': 76., 'reload_s': 6., 'ammo_count': 60,
                   'yaw_min_deg': -180., 'yaw_max_deg': 180.,
                   'pitch_min_deg': -10., 'pitch_max_deg': 30.,
                   'yaw_speed_deg_s': 20., 'pitch_speed_deg_s': 10.}
MODULE_HEALTH = {'ammoBay': [200, 100], 'engine': [250, 125], 'fuelTank': [200, 100]}
MODULE_POSITIONS = {'ammoBay': [.65, .55, -.65], 'engine': [0., .55, -1.55],
                    'fuelTank': [-.65, .55, -.95]}
CREW_ROLES = ('commander', 'gunner', 'driver', 'loader', 'radioman')


def _number(value, label, low=-1000000., high=1000000.):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(label + ' should be a finite number.')
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError('%s should be in [%g, %g].' % (label, low, high))
    return value


def _point(value, label):
    if not isinstance(value, (tuple, list, np.ndarray)) or len(value) != 3:
        raise ValueError(label + ' should contain three XYZ values.')
    return [_number(v, label) for v in value]


def json_value(value):
    """Convert scene-side NumPy metadata without silently replacing invalid numbers."""
    if isinstance(value, np.ndarray):
        return json_value(value.tolist())
    if isinstance(value, np.generic):
        return json_value(value.item())
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_value(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Project config contains a non-finite number.')
    return value


def default_ship_config(scene=None, vessel_name=None):
    """Return a detached config; inspecting a scene never adds settings to it."""
    settings = scene.settings if scene is not None else {}
    vehicle = settings.get('vehicle', {})
    name = vessel_name or vehicle.get('display_name') or vehicle.get('name') or 'New ship'
    water = water_defaults()
    water.update(deepcopy(settings.get('water') or {}))
    modules = {'health': deepcopy(MODULE_HEALTH), 'positions': deepcopy(MODULE_POSITIONS),
               'crew_positions': {}, 'attachments': {}}
    for key, values in (settings.get('internal_module_health') or {}).items():
        if key in modules:
            modules[key].update(deepcopy(values))
    result = {'version': VERSION, 'vessel_name': str(name), 'water': water,
              'waterline_y_m': float(water.get('draft_m', .55)), 'bindings': [],
              'weapon_defaults': deepcopy(WEAPON_DEFAULTS),
              'armor': {'default_thickness_mm': 20., 'notes': ''},
              'crew': [{'role': role, 'duties': ''} for role in CREW_ROLES],
              'modules': modules, 'notes': ''}
    saved = settings.get('ship')
    if saved is not None:
        if not isinstance(saved, dict):
            raise ValueError('ship should be a config object.')
        for key, value in saved.items():
            if key in ('water', 'weapon_defaults', 'armor') and isinstance(value, dict):
                result[key].update(deepcopy(value))
            elif key == 'modules' and isinstance(value, dict):
                for field, content in value.items():
                    if field in result['modules'] and isinstance(content, dict):
                        result['modules'][field] = deepcopy(content)
                    else:
                        result['modules'][field] = deepcopy(content)
            else:
                result[key] = deepcopy(value)
    if vessel_name is not None:
        result['vessel_name'] = str(vessel_name)
    return result


def _descendants(scene, node_ids):
    selected = set(node_ids)
    result = set()
    for uid, node in scene.nodes.items():
        current, seen = uid, set()
        while current in scene.nodes and current not in seen:
            if current in selected:
                if node.mesh_id:
                    result.add(uid)
                break
            seen.add(current)
            current = scene.nodes[current].parent
    return result


def _binding_order(bindings):
    by_id = {b['id']: b for b in bindings}
    order, visiting, visited = [], set(), set()

    def visit(key):
        if key in visiting:
            raise ValueError('Ship mount parent-child relationship has a cycle.')
        if key in visited:
            return
        visiting.add(key)
        parent = by_id[key].get('parent_id')
        if parent is not None:
            if parent not in by_id:
                raise ValueError('Mount parent mount is missing: ' + str(parent))
            visit(parent)
        visiting.remove(key)
        visited.add(key)
        order.append(key)
    for key in by_id:
        visit(key)
    return order


def validate_ship_config(config, scene=None):
    """Normalize a complete or partial authoring config, or raise before any write."""
    if not isinstance(config, dict):
        raise ValueError('Ship config should be an object.')
    result = default_ship_config()
    for key, value in config.items():
        if key in ('water', 'weapon_defaults', 'armor') and isinstance(value, dict):
            result[key].update(deepcopy(value))
        else:
            result[key] = deepcopy(value)
    if type(result.get('version')) is not int or result['version'] != VERSION:
        raise ValueError('Ship config version should be 1.')
    name = result.get('vessel_name')
    if not isinstance(name, str) or not name.strip():
        raise ValueError('Please fill in the ship name.')
    result['vessel_name'] = name.strip()
    result['water'] = validate_water(result.get('water'))
    result['waterline_y_m'] = _number(result.get('waterline_y_m'), 'Offline waterline Y')
    weapons = result.get('weapon_defaults')
    if not isinstance(weapons, dict):
        raise ValueError('Ship weapon parameters should be an object.')
    for key, low, high in [('caliber_mm', 1., 2000.), ('reload_s', .01, 3600.),
                            ('yaw_min_deg', -180., 180.), ('yaw_max_deg', -180., 180.),
                            ('pitch_min_deg', -90., 90.), ('pitch_max_deg', -90., 90.),
                            ('yaw_speed_deg_s', .01, 360.), ('pitch_speed_deg_s', .01, 360.)]:
        weapons[key] = _number(weapons.get(key), 'Ship weapon.' + key, low, high)
    ammo = weapons.get('ammo_count')
    if type(ammo) is not int or not 0 <= ammo <= 100000:
        raise ValueError('Ammo capacity should be an integer 0–100000.')
    for axis in ('yaw', 'pitch'):
        if weapons[axis + '_min_deg'] > weapons[axis + '_max_deg']:
            raise ValueError('Weapon minimum elevation limit should be less than or equal to the maximum: ' + axis)
    bindings = result.get('bindings')
    if not isinstance(bindings, list):
        raise ValueError('Ship mounts should be a list.')
    used = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise ValueError('Mount record should be an object.')
        key = binding.get('id')
        if not isinstance(key, str) or not key or key in used:
            raise ValueError('Mount id should be unique non-empty text.')
        used.add(key)
        role = binding.get('role')
        if role not in ROLES:
            raise ValueError('Unknown ship component role: ' + str(role))
        ids = binding.get('node_ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(n, str) for n in ids):
            raise ValueError('Mount should explicitly bind at least one object: ' + key)
        if len(set(ids)) != len(ids):
            raise ValueError('Mount binds the same object twice: ' + key)
        if scene is not None:
            missing = set(ids) - set(scene.nodes)
            if missing:
                raise ValueError('Mount object is missing: ' + ', '.join(sorted(missing)))
            if not _descendants(scene, ids):
                raise ValueError('Mount selection has no geometry mesh: ' + key)
        # No inferred/zero-origin pivots: the caller must supply this field.
        binding['pivot_world_m'] = _point(binding.get('pivot_world_m'), 'Mount ' + key + ' world pivot')
        binding.setdefault('axis', ROLE_AXES[role])
        sign = binding.get('pose_sign', 1)
        if isinstance(sign, bool) or not isinstance(sign, Real) or sign not in (-1, 1):
            raise ValueError('Mount pose_sign should be -1 or 1.')
        binding['pose_sign'] = int(sign)
        if binding['axis'] not in ('X', 'Y', 'Z'):
            raise ValueError('Mount axis should be X / Y / Z.')
        if binding.get('parent_id') is not None and not isinstance(binding['parent_id'], str):
            raise ValueError('Parent mount id should be text or null.')
        binding.setdefault('parent_id', None)
        binding.setdefault('name', ROLE_LABELS[role])
    _binding_order(bindings)
    if scene is not None:
        by_id = {b['id']: b for b in bindings}
        geometry = {b['id']: _descendants(scene, b['node_ids']) for b in bindings}
        def ancestors(key):
            result = set()
            while by_id[key].get('parent_id'):
                key = by_id[key]['parent_id']
                result.add(key)
            return result
        for index, left in enumerate(bindings):
            for right in bindings[index + 1:]:
                a, b = left['id'], right['id']
                if geometry[a] & geometry[b] and a not in ancestors(b) and b not in ancestors(a):
                    raise ValueError('Mounts on the same mesh should have an explicit parent-child relation: %s / %s' % (left['name'], right['name']))
    armor = result.get('armor')
    if not isinstance(armor, dict):
        raise ValueError('Armor design parameters should be an object.')
    armor['default_thickness_mm'] = _number(armor.get('default_thickness_mm'), 'Default armor thickness', 0., 2000.)
    crew = result.get('crew')
    if not isinstance(crew, list) or len(crew) > 100:
        raise ValueError('Crew roster should be a list of at most 100 items.')
    crew_keys, counts = set(), {}
    for seat in crew:
        if not isinstance(seat, dict) or seat.get('role') not in CREW_ROLES:
            raise ValueError('Crew role should be from commander/gunner/driver/loader/radioman.')
        duties = seat.get('duties', '')
        if not isinstance(duties, str) or any(role not in CREW_ROLES for role in duties.split()):
            raise ValueError('Crew dual duties should use crew role codes separated by spaces.')
        seat['duties'] = duties
        role = seat['role']
        counts[role] = counts.get(role, 0) + 1
        crew_keys.add(role + str(counts[role]))
    modules = result.get('modules')
    if not isinstance(modules, dict):
        raise ValueError('Internal module design should be an object.')
    for field in ('health', 'positions', 'crew_positions', 'attachments'):
        modules.setdefault(field, {})
        if not isinstance(modules[field], dict):
            raise ValueError('Internal module.' + field + ' should be an object.')
    for key, health in modules['health'].items():
        if (key not in MODULE_HEALTH or not isinstance(health, (tuple, list)) or len(health) != 2
                or any(type(v) is not int for v in health) or not 1 <= health[0] <= 65535
                or not 0 <= health[1] <= health[0]):
            raise ValueError('Module durability should be [max, repair], range 1–65535: ' + str(key))
        modules['health'][key] = list(health)
    for field, allowed in [('positions', set(MODULE_HEALTH)), ('crew_positions', crew_keys)]:
        for key, point in modules[field].items():
            if key not in allowed:
                raise ValueError('Position record module/crew is missing: ' + str(key))
            modules[field][key] = _point(point, field + '.' + key)
    attachment_ids = {'hull'} | {'ship:' + key for key in used}
    marker_ids = {'module:' + key for key in MODULE_HEALTH} | {'crew:' + key for key in crew_keys}
    for marker, attachment in modules['attachments'].items():
        if marker not in marker_ids or attachment not in attachment_ids:
            raise ValueError('Module/crew follow mount is missing: ' + str(marker))
    return json_value(result)


def apply_ship_config(scene, config):
    """Explicit accepted update: settings only, with legacy roles/graph untouched."""
    normalized = validate_ship_config(config, scene)
    from .vehicle_setup import default_vehicle_settings
    vehicle = default_vehicle_settings(normalized['vessel_name'])
    vehicle.update(deepcopy(scene.settings.get('vehicle') or {}))
    vehicle['display_name'] = normalized['vessel_name']
    updates = {'ship': normalized, 'water': deepcopy(normalized['water']),
               'internal_module_health': deepcopy(normalized['modules']),
               'workbench_category': CATEGORY, 'vehicle': vehicle}
    scene.settings.update(updates)
    return deepcopy(normalized)


def ship_binding(scene, role, node_ids, pivot_world_m, *, name=None, parent_id=None,
                 axis=None, pose_sign=1, binding_id=None, config=None):
    """Return an updated detached config for a user-authored component anchor."""
    result = deepcopy(config) if config is not None else default_ship_config(scene)
    binding = {'id': binding_id or uuid.uuid4().hex, 'name': name or ROLE_LABELS.get(role, str(role)),
               'role': role, 'node_ids': list(node_ids), 'pivot_world_m': pivot_world_m,
               'axis': axis or ROLE_AXES.get(role, 'Y'), 'pose_sign': pose_sign, 'parent_id': parent_id}
    result['bindings'] = [b for b in result['bindings'] if b['id'] != binding['id']] + [binding]
    return validate_ship_config(result, scene)


def ship_attachment_context(scene, config=None):
    """Virtual anchor rigs for module preview; no installed vehicle or graph edits.

    The fallback hull frame is explicitly world coordinates. Authored frames are
    translated to the entered world pivots and inherit only explicit parent IDs.
    """
    config = validate_ship_config(config if config is not None else default_ship_config(scene), scene)
    bindings = {b['id']: b for b in config['bindings']}
    order = _binding_order(config['bindings'])
    members = {key: _descendants(scene, b['node_ids']) for key, b in bindings.items()}
    parts = {'hull': ('Hull · World basis XYZ', 'hull', 'ship:world')}
    for key in order:
        binding = bindings[key]
        frame_id = 'ship:' + key
        parts[frame_id] = (ROLE_LABELS[binding['role']] + ' · ' + binding['name'], binding['role'], frame_id)
        if binding['role'] == 'hull':
            parts['hull'] = (binding['name'], 'hull', frame_id)

    def posed(poses):
        result = {uid: scene.world_matrix(uid) for uid in scene.nodes}
        result['ship:world'] = np.eye(4)
        deltas = {}
        for key in order:
            binding = bindings[key]
            values = poses.get('ship:' + key, poses.get(key, {}))
            if not isinstance(values, dict):
                raise ValueError('Mount preview attitude should be an object.')
            role = binding['role']
            angle_key = 'pitch' if role == 'gun' else 'angle' if role == 'propeller' else 'yaw'
            angle = _number(values.get(angle_key, 0.), 'Mount preview angle')
            rotation = [0., 0., 0.]
            rotation['XYZ'.index(binding['axis'])] = -angle * binding['pose_sign'] if role == 'gun' else angle
            neutral = compose(Node('ship neutral frame', position=binding['pivot_world_m']))
            parent_delta = deltas.get(binding.get('parent_id'), np.eye(4))
            frame = parent_delta @ neutral @ compose(Node('ship preview pose', rotation=rotation))
            result['ship:' + key] = frame
            deltas[key] = frame @ np.linalg.inv(neutral)
        # Parent-first order means a child binding overrides its ancestor exactly once.
        for key in order:
            for uid in members[key]:
                result[uid] = deltas[key] @ scene.world_matrix(uid)
        return result
    return parts, posed


def _import_obj(scene, path, asset_root):
    """Reuse the Scene OBJ reader while keeping object/group names distinct."""
    path, asset_root = Path(path).resolve(), Path(asset_root).resolve()
    metadata, used, object_no = {}, set(), 0
    object_name, group_name = path.stem, ''
    scoped_names = {}
    def label():
        key = (object_no, group_name)
        if key not in scoped_names:
            base = object_name + (' / ' + group_name if group_name else '')
            name, ordinal = base, 2
            while name in used:
                name = '%s (%s)' % (base, ordinal)
                ordinal += 1
            used.add(name)
            scoped_names[key] = name
            metadata[name] = {'object_name': object_name, 'group_name': group_name,
                              'source_obj': str(path)}
        return scoped_names[key]
    with tempfile.TemporaryDirectory(prefix='workshop_ship_obj_') as scratch:
        prepared = Path(scratch) / path.name
        with path.open(encoding='utf-8-sig', errors='replace') as source, prepared.open('w', encoding='utf-8') as target:
            target.write('o ' + label() + '\n')
            for line in source:
                words = line.strip().split(maxsplit=1)
                key = words[0] if words else ''
                rest = words[1] if len(words) > 1 else ''
                if key == 'o':
                    object_no += 1
                    object_name, group_name = rest or path.stem, ''
                    target.write('o ' + label() + '\n')
                elif key == 'g':
                    group_name = '' if rest.casefold() == 'default' else rest
                    target.write('o ' + label() + '\n')
                elif key == 'mtllib':
                    mtl = (path.parent / rest).resolve()
                    if not mtl.is_file():
                        fallback = path.with_suffix('.mtl')
                        siblings = [p for p in path.parent.iterdir() if p.is_file() and p.suffix.lower() == '.mtl']
                        mtl = fallback if fallback.is_file() else siblings[0] if len(siblings) == 1 else mtl
                    if mtl.is_file() and mtl.is_relative_to(asset_root):
                        target.write('mtllib ' + str(mtl) + '\n')
                else:
                    target.write(line)
        imported = scene.import_obj(prepared)
    for node in imported:
        mesh = scene.meshes[node.mesh_id]
        node.settings['ship_import'] = deepcopy(metadata.get(mesh.name, {}))
    return imported


def import_ship_model(path, display_name=None):
    """Import OBJ / ZIP to a fresh Scene, returning (scene, read-only report)."""
    source = Path(path).resolve()
    if source.is_dir():
        preferred = source / (source.name + '.obj')
        choices = sorted(p for p in source.iterdir() if p.is_file() and p.suffix.lower() in ('.obj', '.zip'))
        if preferred.is_file():
            source = preferred
        elif len(choices) == 1:
            source = choices[0]
        else:
            raise ValueError('Please select a specific OBJ / ZIP ship model in the directory.')
    if not source.is_file() or source.suffix.lower() not in ('.obj', '.zip'):
        raise ValueError('Please select an existing OBJ / ZIP ship model.')
    name = str(display_name if display_name is not None else source.stem).strip()
    if not name:
        raise ValueError('Please fill in the ship name.')
    scene = Scene()
    if source.suffix.lower() == '.zip':
        root = Path(tempfile.mkdtemp(prefix='workshop_ship_assets_'))
        scene._temporary.append(str(root))
        extract_package(source, root)
        models = sorted(p for p in root.rglob('*') if p.is_file() and p.suffix.lower() == '.obj')
        if not models:
            raise ValueError('The archive contains no OBJ ship model.')
    else:
        root, models = source.parent, [source]
    imported = []
    for model in models:
        imported.extend(_import_obj(scene, model, root))
    if not imported or not any(len(mesh.indices) for mesh in scene.meshes.values()):
        raise ValueError('The ship model has no displayable triangular faces.')
    scene.settings.update(model_source='obj', external_model_import={'path': str(source),
        'format': source.suffix.lower()[1:], 'object_count': len(imported)},
        workflow={'mode': 'new', 'source': 'obj', 'vessel_type': 'ship', 'step': 'model_import'},
        export_normal_sign=-1, normal_conversion_rule='wot_N_only_v1')
    apply_ship_config(scene, default_ship_config(scene, name))
    report = validate_ship(scene)
    if not report['ok']:
        raise ValueError('\n'.join(report['errors']))
    return scene, report


def validate_ship(scene):
    """Inspect design data, not game physics. Never normalize the supplied Scene."""
    errors, warnings, points = [], [], []
    config = None
    try:
        config = validate_ship_config(default_ship_config(scene), scene)
    except (ValueError, TypeError, KeyError) as exc:
        errors.append(str(exc))
    triangles, mesh_nodes = 0, 0
    for uid, node in scene.nodes.items():
        try:
            for field in ('position', 'rotation', 'scale'):
                _point(getattr(node, field), node.name + '.' + field)
            if any(abs(float(v)) < 1e-10 for v in node.scale):
                raise ValueError('Object contains zero scale: ' + node.name)
            matrix = scene.world_matrix(uid)
            if not np.isfinite(matrix).all():
                raise ValueError('Object world transform contains non-finite values: ' + node.name)
            if not node.mesh_id:
                continue
            mesh_nodes += 1
            mesh = scene.meshes[node.mesh_id]
            p = np.asarray(mesh.positions)
            indices = np.asarray(mesh.indices)
            if p.ndim != 2 or p.shape[1:] != (3,) or not np.isfinite(p).all():
                raise ValueError('Vertex array should be finite Nx3: ' + node.name)
            if (indices.ndim != 2 or indices.shape[1:] != (3,) or not np.issubdtype(indices.dtype, np.integer)
                    or (indices.size and (indices.min() < 0 or indices.max() >= len(p)))):
                raise ValueError('Triangle face index invalid: ' + node.name)
            for field, columns in (('normals', 3), ('uvs', 2)):
                values = np.asarray(getattr(mesh, field))
                if values.shape != (len(p), columns) or not np.isfinite(values).all():
                    raise ValueError('Mesh %s array invalid: %s' % (field, node.name))
            triangles += len(indices)
            if len(p):
                lo, hi = p.min(0), p.max(0)
                corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
                points.extend(corners @ matrix[:3, :3].T + matrix[:3, 3])
            if mesh.material and mesh.material not in scene.materials:
                warnings.append('Mesh material definition is missing: ' + node.name)
        except (ValueError, TypeError, KeyError, IndexError, np.linalg.LinAlgError) as exc:
            errors.append(str(exc))
    if not triangles:
        errors.append('Project has no triangular faces.')
    for material in scene.materials.values():
        if material.diffuse_map and not Path(material.diffuse_map).is_file():
            warnings.append('Texture reference is missing: ' + material.name)
    bounds = None
    if points:
        low, high = np.min(points, axis=0), np.max(points, axis=0)
        bounds = {'min_m': low.tolist(), 'max_m': high.tolist(), 'size_m': (high - low).tolist()}
        if high[0] - low[0] > 6. or high[2] - low[2] > 16.:
            warnings.append('Model extent exceeds the existing small amphibious probe coverage scale; large ships are offline designs only.')
    if config is not None:
        roles = {binding['role'] for binding in config['bindings']}
        if 'hull' not in roles:
            warnings.append('Hull mounts to be bound; modules currently use the marked world XYZ basis.')
        if not roles.intersection(('turret', 'gun')):
            warnings.append('Ship weapons not yet bound; can be kept as an unarmed ship design.')
        if bounds and not bounds['min_m'][1] <= config['waterline_y_m'] <= bounds['max_m'][1]:
            warnings.append('Offline waterline Y does not pass through the model bounding range.')
        if not math.isclose(config['waterline_y_m'], config['water']['draft_m'], abs_tol=1e-5):
            warnings.append('Offline waterline Y and runtime draft_m are saved separately; runtime adaptation needs to check the model origin.')
    surfaces = scene.settings.get('armor_surfaces') or []
    if not surfaces:
        warnings.append('No dedicated collision OBJ imported yet; the appearance mesh does not represent a collision entity.')
    else:
        try:
            if not isinstance(surfaces, list):
                raise ValueError('Armor surfaces should be a list.')
            seen = set()
            for surface in surfaces:
                key = surface['id']
                if key in seen:
                    raise ValueError('Collision surface id duplicate: ' + str(key))
                seen.add(key)
                p = np.asarray(surface['positions'], dtype=float)
                indices = np.asarray(surface['indices'])
                matrix = np.asarray(surface.get('matrix', np.eye(4)), dtype=float)
                if (p.ndim != 2 or p.shape[1:] != (3,) or not np.isfinite(p).all()
                        or indices.ndim != 2 or indices.shape[1:] != (3,)
                        or not np.issubdtype(indices.dtype, np.integer)
                        or (indices.size and (indices.min() < 0 or indices.max() >= len(p)))
                        or matrix.shape != (4, 4) or not np.isfinite(matrix).all()):
                    raise ValueError('Collision OBJ design geometry invalid: ' + str(key))
                for value in surface.get('thickness', []):
                    if value is not None:
                        _number(value, 'Armor thickness', 0., 2000.)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append(str(exc))
    try:
        json.dumps(json_value(scene.settings), ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError) as exc:
        errors.append('Project settings serialization failed: ' + str(exc))
    vehicle = deepcopy(scene.settings.get('vehicle') or {})
    report = {'schema': VERSION, 'ok': not errors, 'errors': errors, 'warnings': warnings,
              'vehicle': vehicle,
              'offline_editable': True, 'game_runtime_validated': False,
              'water_profile_in_range': config is not None,
              'runtime_notice': RUNTIME_NOTICE, 'mesh_objects': mesh_nodes,
              'triangles': triangles, 'materials': len(scene.materials), 'bounds': bounds,
              'bindings': len(config['bindings']) if config else 0,
              'collision_surfaces': len(surfaces) if isinstance(surfaces, list) else 0,
              'vessel_name': config['vessel_name'] if config else 'Ship'}
    from .vehicle_setup import CLASS_OPTIONS, NATION_OPTIONS
    nation, kind = vehicle.get('nation', ''), vehicle.get('class', '')
    identity = 'Identity: %s (%s) · tier %s · %s (%s) · internal name %s' % (
        dict(NATION_OPTIONS).get(nation, nation), nation, vehicle.get('level', ''),
        dict(CLASS_OPTIONS).get(kind, kind), kind, vehicle.get('name', ''))
    lines = ['Ship: ' + report['vessel_name'], identity,
             'Offline design check: ' + ('Pass' if report['ok'] else 'To fix'),
             'Appearance objects %d · triangular faces %d · materials %d · mounts %d' %
             (mesh_nodes, triangles, len(scene.materials), report['bindings']),
             'Game runtime validation: not done yet; output contains only editable design materials.', RUNTIME_NOTICE]
    lines.extend('Error: ' + text for text in errors)
    lines.extend('Hint: ' + text for text in warnings)
    report['text'] = '\n'.join(lines)
    return report


def _destination(scene, output_dir):
    target = Path(output_dir).resolve()
    if target.exists():
        raise FileExistsError('Design package output directory must be a new directory: ' + str(target))
    if any(part.casefold() in ('mods', 'res_mods') for part in target.parts):
        raise ValueError('Design package: please choose a directory outside the client mods / res_mods.')
    for key in ('client', 'prepared_base'):
        settings = scene.settings.get(key) or {}
        root = settings.get('root') if isinstance(settings, dict) else None
        if root and target.is_relative_to(Path(root).resolve()):
            raise ValueError('Design package: please choose a directory outside the client directory.')
    for ancestor in target.parents:
        if (ancestor / 'WorldOfTanks.exe').is_file() or (ancestor / 'WorldOfTanks64.exe').is_file():
            raise ValueError('Design package: please choose a directory outside the client directory.')
    return target


def _write_obj(scene, directory):
    directory.mkdir()
    material_ids = {key: 'material_%d' % index for index, key in enumerate(scene.materials, 1)}
    with (directory / 'ship.mtl').open('w', encoding='utf-8') as mtl:
        for key, material in scene.materials.items():
            mtl.write('newmtl ' + material_ids[key] + '\n')
            mtl.write('Kd ' + ' '.join(str(float(v)) for v in material.diffuse) + '\n')
            for field, value in material.properties.items():
                if field in ('Ka', 'Ks', 'Ns', 'd', 'Tr', 'illum'):
                    mtl.write(str(field) + ' ' + str(value).replace('\n', ' ') + '\n')
            if material.diffuse_map and Path(material.diffuse_map).is_file():
                textures = directory / 'textures'
                textures.mkdir(exist_ok=True)
                name = material_ids[key] + Path(material.diffuse_map).suffix
                shutil.copy2(material.diffuse_map, textures / name)
                mtl.write('map_Kd textures/' + name + '\n')
    offset = 1
    with (directory / 'ship.obj').open('w', encoding='utf-8') as obj:
        obj.write('# Offline ship design; Y up, metres, world-space geometry\nmtllib ship.mtl\n')
        for uid, node in scene.nodes.items():
            if not node.mesh_id:
                continue
            mesh, matrix = scene.meshes[node.mesh_id], scene.world_matrix(uid)
            positions = mesh.positions @ matrix[:3, :3].T + matrix[:3, 3]
            normals = mesh.normals @ np.linalg.inv(matrix[:3, :3])
            normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
            obj.write('o ' + node.name.replace('\n', '_').replace('\r', '_') + '\n')
            obj.write('usemtl ' + material_ids.get(mesh.material, 'unassigned') + '\n')
            for tag, values in [('v', positions), ('vt', mesh.uvs), ('vn', normals)]:
                for vector in values:
                    obj.write(tag + ' ' + ' '.join('%.9g' % value for value in vector) + '\n')
            indices = mesh.indices[:, ::-1] if np.linalg.det(matrix[:3, :3]) < 0 else mesh.indices
            for triangle in indices:
                obj.write('f ' + ' '.join('%d/%d/%d' % ((int(i) + offset,) * 3) for i in triangle) + '\n')
            offset += len(positions)


def export_ship_project(scene, output_dir, *, include_obj=True):
    """Return an exclusive new ZIP path; original scene and client files stay read-only."""
    target = _destination(scene, output_dir)
    report = validate_ship(scene)
    if not report['ok']:
        raise ValueError('\n'.join(report['errors']))
    candidate = deepcopy(scene)
    config = apply_ship_config(candidate, default_ship_config(candidate))
    candidate.settings = json_value(candidate.settings)
    # Explicitly stamp design-only capability rather than a physics certification.
    candidate.settings['ship_export'] = {'format': 'offline_ship_design', 'schema': VERSION,
                                          'game_runtime_validated': False}
    from .vehicle_setup import filename_stem_from_display
    stem = filename_stem_from_display(config['vessel_name'])
    with tempfile.TemporaryDirectory(prefix='workshop_ship_export_') as scratch:
        staging = Path(scratch)
        project = staging / (stem + '.wotproj')
        candidate.save(project)
        loaded = Scene.load(project)
        if (loaded.settings != candidate.settings or set(loaded.nodes) != set(candidate.nodes)
                or set(loaded.meshes) != set(candidate.meshes)):
            raise ValueError('Design project write read-back verification failed.')
        for key, mesh in candidate.meshes.items():
            if any(not np.array_equal(getattr(mesh, field), getattr(loaded.meshes[key], field))
                   for field in ('positions', 'normals', 'uvs', 'indices')):
                raise ValueError('Design project mesh read-back verification failed.')
        report['project_readback_verified'] = True
        report['package_kind'] = 'offline_ship_design'
        (staging / 'ship_config.json').write_text(json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        (staging / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        (staging / 'README.txt').write_text(
            'Ship offline design package\n\n' + report['text'] + '\n\n'
            'Open .wotproj in the workshop to continue editing. ship_config.json records buoyancy parameters, explicit mounts, weapon design, crew and modules.\n'
            'geometry/ is optional OBJ+MTL world-coordinate exchange material; full hierarchy and material settings are authoritative in .wotproj.\n'
            'This package has no wotmod, runtime scripts, vehicle registration, Havok compound solids or client install operation.\n'
            'Collision OBJ, armor thickness and module durability are design inputs only, with no game physics validation.\n', encoding='utf-8')
        if include_obj:
            _write_obj(candidate, staging / 'geometry')
        # All validation and staging complete before the exclusive destination appears.
        target.mkdir(parents=True, exist_ok=False)
        archive = target / (stem + '_ship_design.zip')
        with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as package:
            for item in sorted(p for p in staging.rglob('*') if p.is_file()):
                package.write(item, item.relative_to(staging).as_posix())
    return archive
