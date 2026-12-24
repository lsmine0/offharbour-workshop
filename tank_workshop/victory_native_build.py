"""Build the Victory native candidate without editing projects or deploying clients.

Run with Python 3.11 from the workspace root::
    python -m tank_workshop.victory_native_build --client-root H:/WOT_DEV

The public build(project, profile, client_root, out_dir) API returns build_report.json.
Only the selected output directory and this module are build-owned.  All client
reads use ClientSources' loose/mod/base precedence, including merged registries.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import struct
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath
from unittest.mock import patch
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image

from . import assembly_export as assembly
from .core import Material, Mesh, Node, Scene, set_matrix
from .exporter import pack_wotmod
from .native import parse_xml, read_sections
from .native_assembly import _closure, _effective_gun
from .pitch_limits import apply_pitch_limits
from .vehicles import ClientSources, _free, _ids, _set, serialize_xml

WORKSPACE = Path(__file__).resolve().parent.parent
NAME = 'HMS_Victory'
GUN_NAME = 'Gun_HMS_Victory_Broadside'
NATION = 'uk'
PREFIX = 'scripts/item_defs/vehicles/uk/'
DEFAULT_PROJECT = WORKSPACE / 'Model production/HMS_Victory_broadside_mechanism_20261203/HMS Victory_broadside_by_deck.wotproj'
DEFAULT_PROFILE = DEFAULT_PROJECT.parent / 'HMS_Victory_mechanism_config.json'
DEFAULT_OUTPUT = WORKSPACE / 'artifacts/victory_native_20261203'
HOSTS = ('GB91_Super_Conqueror', 'GB13_FV215b')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def mesh_digest(scene):
    value = hashlib.sha256()
    for key, mesh in sorted(scene.meshes.items()):
        value.update(key.encode('ascii'))
        for attr in ('positions', 'normals', 'uvs', 'indices'):
            array = getattr(mesh, attr)
            value.update(str(array.shape).encode('ascii'))
            value.update(array.dtype.str.encode('ascii'))
            value.update(array.tobytes())
    return value.hexdigest()


def emit_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def load_project(project, extraction):
    """Extract only into the declared artifact directory, preserving source bytes."""
    extraction.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(project) as archive:
        for member in archive.infolist():
            target = (extraction / member.filename).resolve()
            if not target.is_relative_to(extraction.resolve()):
                raise ValueError('Project member escapes its extraction directory')
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))
    data = json.loads((extraction / 'project.json').read_text(encoding='utf-8'))
    if data.get('format') != 1:
        raise ValueError('Expected workshop project schema 1')
    scene = Scene()
    scene.settings = data.get('settings', {})
    with np.load(extraction / 'geometry.npz', allow_pickle=False) as arrays:
        for desc in data['meshes']:
            key = desc['id']
            scene.meshes[key] = Mesh(**desc, **{a: arrays[key + '_' + a].copy() for a in ('positions', 'normals', 'uvs', 'indices')})
    for desc in data['materials']:
        item = copy.deepcopy(desc)
        if item.get('diffuse_map') and not Path(item['diffuse_map']).is_absolute():
            item['diffuse_map'] = str(extraction / item['diffuse_map'])
        material = Material(**item)
        scene.materials[material.name] = material
    for desc in data['nodes']:
        item = copy.deepcopy(desc)
        settings = item.get('settings', {})
        if settings.get('preview_texture') and not Path(settings['preview_texture']).is_absolute():
            settings['preview_texture'] = str(extraction / settings['preview_texture'])
        for slot, path in list(settings.get('material_maps', {}).items()):
            if path and not Path(path).is_absolute():
                settings['material_maps'][slot] = str(extraction / path)
        node = Node(**item)
        scene.nodes[node.uuid] = node
    for key in scene.nodes:
        scene.world_matrix(key)
    return scene


def effective_profile(profile):
    result = copy.deepcopy(profile)
    if result.get('vehicle_tag') != 'uk:' + NAME or result.get('gun_name') != GUN_NAME:
        raise ValueError('Victory vehicle_tag/gun_name must match the runtime contract')
    rows = sorted(result['guns'], key=lambda row: row['native_index'])
    if len(rows) != 106 or [row['native_index'] for row in rows] != list(range(106)):
        raise ValueError('Expected 106 consecutive native gun indices')
    for index, row in enumerate(rows, 1):
        row['muzzle_node'] = 'HP_Victory_Gun_%03d' % index
        row['pivot_node'] = 'HP_Victory_Pivot_%03d' % index
        row.update(yaw_min_deg=-15.0, yaw_max_deg=15.0,
                   pitch_min_deg=-15.0, pitch_max_deg=15.0)
    result['muzzle_effect'] = 'shot_medium'
    result['guns'] = rows
    result['native_nodes_already_installed'] = True
    result['native_binding'] = 'Hull.model nodefullVisual; all barrels use hull-space independent static renderSets'
    return result


def mapped_scene(original, profile, run):
    """Create virtual export roles; never mutate the user's scene or its arrays."""
    scene = Scene()
    scene.meshes = dict(original.meshes)
    scene.materials = copy.deepcopy(original.materials)
    scene.settings = {key: copy.deepcopy(original.settings[key]) for key in ('export_normal_sign', 'normal_conversion_rule', 'vehicle_health') if key in original.settings}
    scene.settings['vehicle_health'] = {'hull': 3199, 'turret': 1}
    scene.settings['gun_export_normal_sign'] = scene.settings.get('export_normal_sign', -1)
    scene.settings['gun_pitch_limits'] = {'min_pitch': 0.0, 'max_pitch': 0.0}
    scene.settings['turret_limits'] = {'yaw_min': 0.0, 'yaw_max': 0.0, 'full_rotation': False}
    scene.settings['armor_native_enabled'] = False
    hull = Node('Victory_Hull_Root', uuid='victory_virtual_hull', role='hull')
    chassis = Node('Victory_Chassis_Root', uuid='victory_virtual_chassis', role='chassis')
    turret = Node('Victory_Invisible_Turret', uuid='victory_virtual_turret', role='turret', parent=hull.uuid, settings={'weapon': {'control': 'main', 'yaw_min': 0., 'yaw_max': 0.}})
    gun = Node('Victory_Invisible_Gun', uuid='victory_virtual_gun', role='gun', parent=turret.uuid, settings={'weapon': {'control': 'main', 'pitch_min': 0., 'pitch_max': 0.}})
    for node in (hull, chassis, turret, gun):
        scene.nodes[node.uuid] = node
    inputs = run / 'material_inputs'
    inputs.mkdir(parents=True)
    canonical = {}
    texture_records = {}
    auxiliary = []

    def canonical_texture(path):
        if not path:
            return path
        source = Path(path)
        raw = source.read_bytes()
        sha = digest(raw)
        if sha not in canonical:
            target = inputs / (sha + source.suffix.lower())
            target.write_bytes(raw)
            canonical[sha] = str(target)
            with Image.open(io.BytesIO(raw)) as image:
                alpha = np.asarray(image.convert('RGBA'))[:, :, 3]
                texture_records[sha] = {'path': str(target), 'size': list(image.size), 'bytes': len(raw), 'source_sha256': sha,
                                       'alpha_min': int(alpha.min()), 'alpha_max': int(alpha.max())}
        return canonical[sha]

    for material in scene.materials.values():
        if material.diffuse_map:
            material.diffuse_map = canonical_texture(material.diffuse_map)
    for key, source in original.nodes.items():
        node = copy.deepcopy(source)
        node.parent = hull.uuid
        node.role = 'mesh'
        set_matrix(node, original.world_matrix(key))
        node.settings.pop('rotation_pivot', None)
        if node.settings.get('preview_texture'):
            node.settings['preview_texture'] = canonical_texture(node.settings['preview_texture'])
        maps = node.settings.get('material_maps', {})
        for slot, path in list(maps.items()):
            if not path:
                continue
            canonical_path = canonical_texture(path)
            if slot in ('specular_source', 'mask'):
                auxiliary.append({'node': key, 'slot': slot, 'path': canonical_path, 'source_sha256': digest(Path(path).read_bytes()), 'adapter': 'ANM R cutout mask' if slot == 'mask' else 'source retained; authored roughness and metallic used for native GMM'})
                del maps[slot]
                if slot == 'mask':
                    with Image.open(canonical_path) as image:
                        mask = np.asarray(image.convert('L'))
                    normal = np.empty((*mask.shape, 4), dtype=np.uint8)
                    normal[:] = [255, 128, 0, 128]
                    normal[:, :, 0] = mask
                    normal_path = inputs / (digest(normal.tobytes()) + '_mask_anm.png')
                    if not normal_path.exists():
                        Image.fromarray(normal, 'RGBA').save(normal_path)
                    maps['normal'] = str(normal_path)
                    node.settings.setdefault('material_settings', {}).update({'normal_encoding': 'anm', 'alpha_mask_source': 'normal_r', 'alpha_test': True})
            else:
                maps[slot] = canonical_path
        scene.nodes[key] = node
    transparent = inputs / 'invisible_carrier.png'
    Image.new('RGBA', (4, 4), (0, 0, 0, 0)).save(transparent)
    mesh = Mesh('victory_carrier_mesh', 'Invisible native carrier', np.array([[0, 0, 0], [.001, 0, 0], [0, .001, 0]], dtype=np.float32), np.array([[0, 0, 1]] * 3, dtype=np.float32), np.array([[0, 0], [1, 0], [0, 1]], dtype=np.float32), np.array([[0, 1, 2]], dtype=np.uint32))
    scene.meshes[mesh.id] = mesh
    for role, parent in (('chassis', chassis), ('turret', turret), ('gun', gun)):
        node = Node('Invisible_' + role + '_carrier', uuid='victory_carrier_' + role, parent=parent.uuid, mesh_id=mesh.id,
                    settings={'preview_texture': str(transparent), 'material_settings': {'alpha_test': True, 'alpha_mask_source': 'am_alpha'}})
        scene.nodes[node.uuid] = node
    original_world = {uid: original.world_matrix(uid) for uid in original.nodes}
    if any(not np.allclose(scene.world_matrix(uid), frame, atol=1e-9) for uid, frame in original_world.items()):
        raise AssertionError('Temporary export mapping changed ship world transforms')
    barrel_nodes = [uid for row in profile['guns'] for uid in row['barrel_node_ids']]
    if len(set(barrel_nodes)) != len(barrel_nodes) or any(uid not in original.nodes or not original.nodes[uid].mesh_id for uid in barrel_nodes):
        raise ValueError('Profile barrel assignments overlap or reference missing mesh nodes')
    muzzle = Node('Native invisible gun muzzle', uuid='victory_carrier_muzzle', role='muzzle', parent=gun.uuid, position=[0., 0., .001])
    scene.nodes[muzzle.uuid] = muzzle
    return scene, {'source_mesh_count': len(original.nodes), 'barrel_mesh_count': len(barrel_nodes), 'texture_sources': list(texture_records.values()), 'auxiliary_specular_sources': auxiliary, 'original_world_transforms_preserved': True}


def child_node(parent, name, position, rotation=None):
    node = ET.SubElement(parent, 'node')
    ET.SubElement(node, 'identifier').text = name
    transform = ET.SubElement(node, 'transform')
    rows = (np.eye(3) if rotation is None else np.asarray(rotation)).T
    for index, values in enumerate((*rows, np.asarray(position))):
        ET.SubElement(transform, 'row' + str(index)).text = ' '.join('%.12g' % float(v) for v in values)
    return node


def bore_rotation(vector):
    z = np.asarray(vector, dtype=float)
    z /= np.linalg.norm(z)
    up = np.array([0., 1., 0.])
    if abs(np.dot(up, z)) > .99:
        up = np.array([1., 0., 0.])
    x = np.cross(up, z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    return np.column_stack((x, y, z))


def make_binder(profile, original_ids, binding_report):
    def bind(scene, plan, resource, base, manifest, *, animation_profiles=None):
        # The standard four-model API still handles invisible carriers.  The ship
        # has its own hull binder because its artillery lives in the hull frame.
        donor_hull = plan['objects']['hull']
        barrel_ids = {uid for row in profile['guns'] for uid in row['barrel_node_ids']}
        if set(donor_hull) != set(original_ids):
            raise AssertionError('Temporary hull does not own the complete ship')
        static_ids = [uid for uid in donor_hull if uid not in barrel_ids]
        standard_write = assembly._write_model

        def hull_write(res, path, data_name, visual, sections, points):
            if data_name != 'Hull':
                return standard_write(res, path, data_name, visual, sections, points)
            # Rebuild from explicit slots, avoiding the exporter's turret-relative
            # multi-gun assumptions and avoiding every skin palette entirely.
            output = ET.Element('root')
            root = assembly._nodes(output, 'x', [('HP_turretJoint', (0., 0., 0.))])
            payload, all_points, count = assembly._sections_for(scene, static_ids, np.zeros(3))
            materials = [assembly._material_from_candidate(res, path, uid, manifest, 'hull') for uid in static_ids]
            assembly._render_sets(output, count, 'hull', materials)
            records = []
            for row in profile['guns']:
                pivot = np.asarray(row['pivot_world_m'], dtype=float)
                muzzle = np.asarray(row['muzzle_world_m'], dtype=float)
                pivot_node = child_node(root, row['pivot_node'], pivot)
                child_node(pivot_node, row['muzzle_node'], muzzle - pivot, bore_rotation(row['outward_bore_vector']))
                raw, local_points, groups = assembly._sections_for(scene, row['barrel_node_ids'], pivot)
                prefix = 'victory_barrel_%03d.' % (row['native_index'] + 1)
                payload.update((prefix + key, data) for key, data in raw.items())
                all_points.extend(vertices + pivot for vertices in local_points)
                materials = [assembly._material_from_candidate(res, path, uid, manifest, 'gun') for uid in row['barrel_node_ids']]
                assembly._render_sets(output, groups, 'gun', materials, node=row['pivot_node'], vertices=prefix + 'vertices', indices=prefix + 'indices')
                records.append({'native_index': row['native_index'], 'gun_id': row['gun_id'], 'pivot_node': row['pivot_node'], 'muzzle_node': row['muzzle_node'], 'pivot_parent': 'Scene Root', 'muzzle_parent': row['pivot_node'], 'render_node': row['pivot_node'], 'vertices': prefix + 'vertices', 'indices': prefix + 'indices', 'source_nodes': row['barrel_node_ids'], 'pivot_world_m': row['pivot_world_m'], 'muzzle_world_m': row['muzzle_world_m'], 'bore_world': row['outward_bore_vector']})
            binding_report.update({'barrels': records, 'static_hull_nodes': static_ids, 'static_hull_primitive_groups': count, 'barrel_render_sets': len(records), 'coordinate_frame': 'hull, X starboard/Y up/Z bow; no scale or origin shift', 'skinning': False})
            return standard_write(res, path, data_name, output, payload, all_points)

        with patch.object(assembly, '_write_model', hull_write):
            return assembly.bind_scene_original_victory(scene, plan, resource, base, manifest, animation_profiles=animation_profiles)
    return bind


def normalize_visual_matrices(visual):
    # Packed client XML decodes Matrix34 as 12 text floats; generated visuals
    # use row0..row3.  Emit one unambiguous representation, keeping overrides.
    for transform in visual.iter('transform'):
        flat = (transform.text or '').split()
        if len(flat) == 12:
            for index in range(4):
                if transform.find('row' + str(index)) is None:
                    ET.SubElement(transform, 'row' + str(index)).text = ' '.join(flat[index * 3:index * 3 + 3])
        transform.text = None
    return visual


def restore_native_chassis(stage, sources, donor, vehicle, models):
    """Copy the stock primitive bytes, retaining the precise native node order."""
    current = vehicle.find('chassis')[0]
    name = current.tag
    block = copy.deepcopy(donor.find('chassis')[0])
    block.tag = name
    for child in list(vehicle.find('chassis')):
        vehicle.find('chassis').remove(child)
    vehicle.find('chassis').append(block)
    _set(block, 'hullPosition', '0 0 0')
    for old in block.findall('unlocks'):
        block.remove(old)
    source_model = block.findtext('models/undamaged')
    model_raw, model_origin = sources.read(source_model)
    model = parse_xml(model_raw)
    source_visual = model.findtext('nodefullVisual')
    if not source_visual:
        raise ValueError('Donor chassis needs a nodefull visual')
    if not source_visual.endswith('.visual_processed'):
        source_visual += '.visual_processed'
    visual_raw, visual_origin = sources.read(source_visual)
    visual = parse_xml(visual_raw)
    old_names = [node.findtext('identifier') for node in visual.iter('node')]
    nodes = [node for node in visual.iter('node') if node.findtext('identifier') == 'V']
    if len(nodes) != 1:
        raise ValueError('Expected exactly one existing V attachment in donor chassis')
    _set(nodes[0].find('transform'), 'row3', '0 0 0')
    native_primitive_ref = visual.findtext('primitivesName')
    if native_primitive_ref:
        source_primitives = native_primitive_ref.removesuffix('.primitives')
        if not source_primitives.endswith('.primitives_processed'):
            source_primitives += '.primitives_processed'
    else:
        source_primitives = str(PurePosixPath(source_visual).with_suffix('.primitives_processed'))
    primitive_raw, primitive_origin = sources.read(source_primitives)
    destination = models['chassis'].removesuffix('.model')
    _set(model, 'nodefullVisual', destination)
    if visual.find('primitivesName') is not None:
        _set(visual, 'primitivesName', destination)
    for suffix, raw in (('.model', serialize_xml(model)), ('.visual_processed', serialize_xml(visual)), ('.primitives_processed', primitive_raw)):
        (stage / (destination + suffix)).write_bytes(raw)
    if old_names != [node.findtext('identifier') for node in visual.iter('node')]:
        raise AssertionError('Donor skeleton order changed')
    for state in ('undamaged', 'destroyed', 'exploded'):
        _set(block.find('models'), state, models['chassis'])
    for holder in block.findall('models/sets'):
        block.find('models').remove(holder)
    return {'source_model': source_model, 'source_visual': source_visual, 'source_primitives': source_primitives, 'origins': [model_origin, visual_origin, primitive_origin], 'primitive_sha256': digest(primitive_raw), 'skeleton_node_order_preserved': True, 'skeleton_node_count': len(old_names), 'changed_existing_attachment': 'V.row3 = 0 0 0', 'new_skeleton_nodes': 0, 'new_havok': False}


def finalize_registration(stage, sources, host, profile, models):
    vehicle = parse_xml((stage / (PREFIX + NAME + '.xml')).read_bytes(), item_defs=True)
    guns = parse_xml((stage / (PREFIX + 'components/guns.xml')).read_bytes(), item_defs=True)
    donor = sources.xml(PREFIX + host + '.xml')
    donor_gun = donor.find('turrets0/*/guns/*')
    shared = _effective_gun(donor_gun, sources.xml(PREFIX + 'components/guns.xml', True))
    turret = vehicle.find('turrets0')[0]
    # Native _readTurret reads maxHealth with minimum=1.  VehicleDescr sums
    # hull and installed turret health; the invisible carrier still needs 1 HP.
    _set(vehicle.find('hull'), 'maxHealth', 3199)
    _set(turret, 'maxHealth', 1)
    holder = turret.find('guns')
    gun = holder[0]
    gun.tag = shared.tag = GUN_NAME
    gun.text = 'shared'
    for parent in (gun, shared):
        for tag in ('clip', 'burst', 'autoShoot', 'autoreload', 'doubleGun', 'dualGun', 'multiGunEffects'):
            for item in list(parent.findall(tag)):
                parent.remove(item)
        _set(parent, 'maxAmmo', int(profile['required_native_vehicle_ammo_capacity']))
        _set(parent, 'reloadTime', float(profile['interval_s']))
        _set(parent, 'turretYawLimits', '-180 180')
        apply_pitch_limits(parent, (-20., 45.))
        model_holder = parent.find('models')
        if model_holder is None:
            model_holder = ET.SubElement(parent, 'models')
        for child in list(model_holder):
            model_holder.remove(child)
        for state in ('undamaged', 'destroyed', 'exploded'):
            _set(model_holder, state, models['gun'])
    shell_registry = sources.xml(PREFIX + 'components/shells.xml', True)
    shots = shared.find('shots')
    if shots is None:
        raise ValueError('Donor gun shots missing')
    for shot in list(shots):
        shell = shell_registry.find(shot.tag)
        if shell is None or shell.findtext('kind') not in profile['allowed_shell_kinds']:
            shots.remove(shot)
    if not len(shots):
        raise ValueError('Donor has no AP/APCR shots')
    for inherited_shots in list(gun.findall('shots')):
        gun.remove(inherited_shots)
    gun.append(copy.deepcopy(shots))
    all_used = {int(node.text) for kind in ('chassis', 'turrets', 'guns') for node in parse_xml((stage / (PREFIX + 'components/' + kind + '.xml')).read_bytes(), item_defs=True).find('ids')}
    if guns.find('ids/' + GUN_NAME) is not None or guns.find('shared/' + GUN_NAME) is not None:
        raise ValueError('Victory gun registration is already present')
    gun_id = _free(all_used)
    ET.SubElement(guns.find('ids'), GUN_NAME).text = str(gun_id)
    guns.find('shared').append(shared)
    for old in list(turret.findall('multiGun')):
        turret.remove(old)
    multi = ET.SubElement(turret, 'multiGun')
    for row in profile['guns']:
        entry = ET.SubElement(multi, 'gun')
        _set(entry, 'gunNode', row['pivot_node'])
        _set(entry, 'gunFire', row['muzzle_node'])
        _set(entry, 'position', ' '.join('%.12g' % float(v) for v in row['muzzle_world_m']))
    effect = gun.findtext('effects') or shared.findtext('effects') or 'shot_large'
    _set(gun, 'multiGunEffects', ' '.join([effect] * len(profile['guns'])))
    _set(turret, 'gunPosition', '0 0 0')
    _set(turret, 'rotationSpeed', donor.findtext('turrets0/*/rotationSpeed') or 32)
    for role, block in (('hull', vehicle.find('hull')), ('turret', turret), ('gun', gun)):
        for item in list(block.findall('models/sets')):
            block.find('models').remove(item)
        # Stock decal and 3D-style anchors describe the donor tank, not this ship.
        for item in list(block.findall('customizationSlots')):
            block.remove(item)
        for state in ('undamaged', 'destroyed', 'exploded'):
            _set(block.find('models'), state, models[role])
    chassis = restore_native_chassis(stage, sources, donor, vehicle, models)
    for model in models.values():
        visual_path = stage / model.replace('.model', '.visual_processed')
        visual_path.write_bytes(serialize_xml(normalize_visual_matrices(ET.parse(visual_path).getroot())))
    for suffix, root in ((NAME + '.xml', vehicle), ('components/guns.xml', guns)):
        (stage / (PREFIX + suffix)).write_bytes(serialize_xml(root))
    return vehicle, {'gun_name': GUN_NAME, 'gun_id': gun_id, 'native_cycle': {'clip_count': 1, 'burst_count': 1, 'reload_time_s': float(profile['interval_s']), 'per_barrel_reload_s': float(profile['reload_s']), 'per_barrel_reload_owner': 'existing broadside runtime'}, 'ammo_capacity': int(profile['required_native_vehicle_ammo_capacity']), 'multiGun_count': len(profile['guns']), 'multiGunEffects_count': len(profile['guns']), 'carrier_yaw_deg': [-180., 180.], 'carrier_pitch_deg': [-20., 45.], 'carrier_rotation_speed_deg_s': float(turret.findtext('rotationSpeed')), 'native_chassis': chassis}


class StagedSources:
    def __init__(self, stage, sources):
        self.stage, self.sources = stage, sources
    def read(self, rel):
        target = self.stage / rel
        return (target.read_bytes(), 'candidate/staging/res/' + rel) if target.is_file() else self.sources.read(rel)


def signature(node):
    return (node.tag, tuple(sorted(node.attrib.items())), (node.text or '').strip(), tuple(signature(child) for child in node))


def hierarchy(visual):
    result = {}
    def visit(node, parent):
        name = node.findtext('identifier')
        rows = [[float(v) for v in node.findtext('transform/row' + str(i)).split()] for i in range(4)]
        local = np.eye(4)
        local[:3, :3] = np.asarray(rows[:3]).T
        local[:3, 3] = rows[3]
        world = parent @ local
        if name in result:
            raise AssertionError('Duplicate native visual node: ' + name)
        result[name] = world
        for child in node.findall('node'):
            visit(child, world)
    visit(visual.find('node'), np.eye(4))
    return result


def audit(stage, sources, baseline, profile, original, report):
    errors = []
    xml_count = 0
    for path in stage.rglob('*'):
        if path.suffix in ('.xml', '.model', '.visual_processed'):
            ET.fromstring(path.read_bytes())
            xml_count += 1
    vehicle = parse_xml((stage / (PREFIX + NAME + '.xml')).read_bytes(), item_defs=True)
    listing = parse_xml((stage / (PREFIX + 'list.xml')).read_bytes(), item_defs=True)
    registry_results = {}
    for kind, before in baseline.items():
        suffix = 'list.xml' if kind == 'vehicle' else 'components/' + kind + '.xml'
        after = parse_xml((stage / (PREFIX + suffix)).read_bytes(), item_defs=True)
        if kind == 'vehicle':
            existing = {node.tag: int(node.findtext('id')) for node in before if node.find('id') is not None}
            final = {node.tag: int(node.findtext('id')) for node in after if node.find('id') is not None}
        elif kind == 'shells':
            existing = {node.tag: int(node.findtext('id')) for node in before if node.find('id') is not None}
            final = {node.tag: int(node.findtext('id')) for node in after if node.find('id') is not None}
        else:
            existing, final = _ids(before), _ids(after)
        if len(set(final.values())) != len(final):
            errors.append(kind + ': duplicate IDs')
        if any(final.get(name) != value for name, value in existing.items()):
            errors.append(kind + ': existing IDs changed')
        for child in before:
            candidate = after.find(child.tag)
            if candidate is None:
                errors.append(kind + ': existing top-level entry removed ' + child.tag)
            elif child.tag in ('ids', 'shared'):
                for nested in child:
                    same = candidate.find(nested.tag)
                    if same is None or signature(same) != signature(nested):
                        errors.append(kind + ': existing definition changed ' + nested.tag)
            elif signature(candidate) != signature(child):
                errors.append(kind + ': existing definition changed ' + child.tag)
        registry_results[kind] = {'existing_count': len(existing), 'final_count': len(final), 'existing_entries_preserved': True, 'duplicate_ids': len(final) - len(set(final.values()))}
    hull_rel = report['models']['hull'].removesuffix('.model')
    visual = ET.parse(stage / (hull_rel + '.visual_processed')).getroot()
    tree = hierarchy(visual)
    sections = read_sections((stage / (hull_rel + '.primitives_processed')).read_bytes())
    render_nodes = Counter(node.findtext('node') for node in visual.findall('renderSet'))
    max_pivot_error = max_muzzle_error = max_bore_error = 0.
    for row in profile['guns']:
        pivot, muzzle = tree[row['pivot_node']], tree[row['muzzle_node']]
        max_pivot_error = max(max_pivot_error, float(np.max(np.abs(pivot[:3, 3] - row['pivot_world_m']))))
        max_muzzle_error = max(max_muzzle_error, float(np.max(np.abs(muzzle[:3, 3] - row['muzzle_world_m']))))
        max_bore_error = max(max_bore_error, float(np.max(np.abs(muzzle[:3, 2] - np.asarray(row['outward_bore_vector']) / np.linalg.norm(row['outward_bore_vector'])))))
        if render_nodes[row['pivot_node']] != 1:
            errors.append('Missing unique barrel renderSet: ' + row['pivot_node'])
    if max(max_pivot_error, max_muzzle_error, max_bore_error) > 1e-6:
        errors.append('Profile hardpoint transform differs')
    triangle_count = 0
    static_formats = set()
    for key, raw in sections.items():
        if key.endswith('indices'):
            triangle_count += struct.unpack_from('<I', raw, 64)[0] // 3
        elif key.endswith('vertices'):
            static_formats.add(raw[:64].split(b'\0', 1)[0].decode('ascii'))
    expected_triangles = sum(len(mesh.indices) for mesh in original.meshes.values())
    if triangle_count != expected_triangles or static_formats != {'BPVTxyznuvtb'}:
        errors.append('Ship topology/static vertex format differs')
    positions = [mesh.positions @ original.world_matrix(node.uuid)[:3, :3].T + original.world_matrix(node.uuid)[:3, 3] for node in original.nodes.values() if node.mesh_id for mesh in [original.meshes[node.mesh_id]]]
    low, high = np.concatenate(positions).min(0), np.concatenate(positions).max(0)
    exported_low = np.array([float(v) for v in visual.findtext('boundingBox/min').split()])
    exported_high = np.array([float(v) for v in visual.findtext('boundingBox/max').split()])
    if not np.allclose(low, exported_low, atol=1e-5) or not np.allclose(high, exported_high, atol=1e-5):
        errors.append('Ship bounds changed')
    hp_names = []
    for role, model in report['models'].items():
        item = ET.parse(stage / model.replace('.model', '.visual_processed')).getroot()
        hp_names.extend(node.findtext('identifier') for node in item.iter('node') if (node.findtext('identifier') or '').startswith('HP_'))
    counts = Counter(hp_names)
    if counts['HP_gunFire'] != 1:
        errors.append('Expected one default carrier HP_gunFire')
    for row in profile['guns']:
        if counts[row['muzzle_node']] != 1 or counts[row['pivot_node']] != 1:
            errors.append('Profile hardpoint is ambiguous: ' + row['gun_id'])
    multi = vehicle.findall('turrets0/*/multiGun/gun')
    if len(multi) != 106 or [(entry.findtext('gunNode'), entry.findtext('gunFire')) for entry in multi] != [(row['pivot_node'], row['muzzle_node']) for row in profile['guns']]:
        errors.append('Native multiGun is not profile ordered')
    models = list(report['models'].values())
    collision_models = sorted({node.text.strip() for node in vehicle.iter() if node.tag in ('collisionModelServer', 'collisionModelClient') and node.text})
    deps, edges = _closure(StagedSources(stage, sources), models)
    from .havok_mesh import collision_reference
    for model in collision_models:
        reference = collision_reference(model)
        requested = reference
        try:
            raw, origin = sources.read(reference)
        except FileNotFoundError:
            if '/collision/' not in reference:
                raise
            reference = reference.replace('/collision/', '/collision_client/')
            raw, origin = sources.read(reference)
        deps.append({'path': reference, 'requested_stock_path': requested, 'stock_server_only_reference': requested != reference, 'origin': origin, 'exists': True, 'bytes': len(raw), 'sha256': digest(raw), 'reference_method': 'stock virtual hitTester .model -> sibling .havok; server-only resources use verified same-role client sibling for local audit'})
        edges.append({'from': model, 'to': reference})
    # Chassis segment models are outside the main four-model tree.
    extra_models = sorted({node.text.strip() for node in vehicle.iter('model') if node.text and node.text.strip().endswith('.model')})
    if extra_models:
        extra_deps, extra_edges = _closure(StagedSources(stage, sources), extra_models)
        deps.extend(extra_deps)
        edges.extend(extra_edges)
    custom_havok = [str(path.relative_to(stage)) for path in stage.rglob('*') if path.suffix.lower() in ('.havok', '.hkx')]
    if custom_havok:
        errors.append('New Havok resources were produced')
    gun = vehicle.find('turrets0/*/guns/*')
    if gun.tag != GUN_NAME or int(gun.findtext('maxAmmo')) != 6360:
        errors.append('Native gun runtime identity/ammo capacity mismatch')
    health_checks = {}
    for path in ('hull', 'turrets0/*'):
        parts = vehicle.findall(path)
        if not parts:
            errors.append('Native health owner missing: ' + path)
        for part in parts:
            text = (part.findtext('maxHealth') or '').strip()
            if not text.isdecimal() or int(text) < 1:
                errors.append('Native maxHealth must be a positive integer: ' + path + '/' + part.tag)
            else:
                health_checks[path + '/' + part.tag] = int(text)
    if sum(health_checks.values()) != 3200:
        errors.append('VehicleDescr hull+installed turret health must total 3200')
    result = {'passed': not errors, 'errors': errors, 'native_positive_health_checks': health_checks, 'native_total_max_health': sum(health_checks.values()), 'xml_documents_parsed': xml_count, 'registry_checks': registry_results,
              'hull_node_count': len(tree), 'profile_pivots': 106, 'profile_muzzles': 106, 'barrel_render_sets': 106,
              'hull_render_sets': len(visual.findall('renderSet')), 'ship_triangles': triangle_count, 'ship_vertex_formats': sorted(static_formats),
              'ship_bounds_m': {'min': low.tolist(), 'max': high.tolist(), 'extent': (high - low).tolist()},
              'max_pivot_error_m': max_pivot_error, 'max_muzzle_error_m': max_muzzle_error, 'max_bore_component_error': max_bore_error,
              'default_HP_gunFire_count': counts['HP_gunFire'], 'ambiguous_profile_hardpoints': [],
              'duplicate_HP_names': {name: count for name, count in counts.items() if count > 1}, 'new_havok_files': custom_havok,
              'collision_models': collision_models, 'resource_dependencies': deps, 'resource_edges': edges}
    if errors:
        raise AssertionError(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def build(project=DEFAULT_PROJECT, profile=DEFAULT_PROFILE, client_root='H:/WOT_DEV', out_dir=DEFAULT_OUTPUT):
    project, profile_path, output = Path(project).resolve(), Path(profile).resolve(), Path(out_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    source_hashes = {'project': digest(project.read_bytes()), 'profile': digest(profile_path.read_bytes())}
    profile_value = effective_profile(json.loads(profile_path.read_text(encoding='utf-8')))
    emit_json(output / 'effective_profile.json', profile_value)
    index = 1
    run = output / 'build_001'
    while run.exists():
        index += 1
        run = output / ('build_%03d' % index)
    run.mkdir()
    print('Victory: loading immutable source scene', flush=True)
    original = load_project(project, run / 'input_scene')
    before_geometry = mesh_digest(original)
    scene, material_report = mapped_scene(original, profile_value, run)
    sources = ClientSources(client_root)
    with sources.batch():
        available = {entry['name'] for entry in sources.catalog(NATION)}
        host = next((name for name in HOSTS if name in available), None)
        if host is None:
            raise ValueError('Expected a British tier-X heavy donor')
        baseline = {'vehicle': sources.xml(PREFIX + 'list.xml', True), **{kind: sources.xml(PREFIX + 'components/' + kind + '.xml', True) for kind in ('chassis', 'turrets', 'guns', 'shells')}}
        registry_layers = {key: [{'source': origin, 'sha256': digest(raw), 'bytes': len(raw)} for raw, origin in sources.layers(PREFIX + ('list.xml' if key == 'vehicle' else 'components/' + key + '.xml'))] for key in baseline}
        binding = {}
        bound_output = run / 'candidate'
        standard = assembly.bind_scene
        # The extra attribute is scoped to this process and exists only during
        # the call; it avoids recursively calling the patched entry point.
        bind = make_binder(profile_value, list(original.nodes), binding)
        print('Victory: exporting hull and 106 independent barrel renderSets; donor=' + host, flush=True)
        with patch.object(assembly, 'bind_scene_original_victory', standard, create=True), patch.object(assembly, 'bind_scene', bind), patch.object(assembly, 'pack_wotmod', lambda *args, **kwargs: {'deferred': True}):
            bound = assembly.export_bound_vehicle(scene, sources, NATION, host, NAME, bound_output, display_name='HMS Victory', level=10, vehicle_class='heavyTank', price=6100000)
        stage = bound_output / 'staging/res'
        print('Victory: finalizing native registration and retained stock chassis', flush=True)
        vehicle, registration = finalize_registration(stage, sources, host, profile_value, bound['models'])
        binding['standard_carrier_muzzle'] = 'HP_gunFire'
        binding['native_index_order'] = list(range(106))
        emit_json(run / 'native_bindings.json', binding)
        emit_json(stage / 'tank_workshop/native/uk/HMS_Victory.json', {'schema': 1, 'vehicle_tag': profile_value['vehicle_tag'], 'gun_name': GUN_NAME, 'profile_path': str(output / 'effective_profile.json'), 'models': bound['models'], 'barrels': binding['barrels'], 'runtime_mechanism_included': False})
        report = {'schema': 1, 'vehicle_tag': profile_value['vehicle_tag'], 'gun_name': GUN_NAME, 'host': host, 'models': bound['models'], 'vehicle_id': bound['vehicle_id'],
                  'source_project': str(project), 'source_profile': str(profile_path), 'source_hashes': source_hashes, 'effective_profile': str(output / 'effective_profile.json'),
                  'run_directory': str(run), 'staging': str(stage.parent), 'resource_root': str(stage), 'registry_sources': registry_layers, 'registration': registration,
                  'material_adapter': material_report, 'binding_manifest': str(run / 'native_bindings.json'), 'deployed': False, 'launched': False, 'new_havok': False,
                  'mechanism_package_separate': True, 'mechanism_runtime_owner': 'parent agent integrates existing HMS_Victory_Broadside_20261203.wotmod and effective_profile',
                  'runtime_node_access': 'compoundModel.node(unique profile muzzle_node/pivot_node); standard HP_gunFire belongs only to hidden carrier',
                  'original_source_geometry_sha256': before_geometry, 'runtime_verified': False}
        print('Victory: auditing XML, IDs, hardpoints, topology, and model/texture closure', flush=True)
        report['validation'] = audit(stage, sources, baseline, profile_value, original, report)
    if before_geometry != mesh_digest(original):
        raise AssertionError('Source scene arrays changed during export')
    if source_hashes != {'project': digest(project.read_bytes()), 'profile': digest(profile_path.read_bytes())}:
        raise AssertionError('Source project/profile bytes changed')
    report['source_geometry_unmodified'] = True
    print('Victory: packing candidate after successful native audit', flush=True)
    package = pack_wotmod(stage.parent, run / 'HMS_Victory_Native_20261203.wotmod', {'id': 'tank_workshop.hms_victory_native', 'name': NAME, 'version': '2026.12.03', 'description': 'Victory native candidate; 106 hull-space artillery hardpoints; stock donor collision and physics'})
    package['registration_checked'] = True
    report['package'] = package
    emit_json(run / 'build_report.json', report)
    emit_json(output / 'build_report.json', report)
    print(json.dumps({'package': package, 'build_report': str(output / 'build_report.json'), 'effective_profile': report['effective_profile'], 'vehicle_id': report['vehicle_id'], 'gun_id': registration['gun_id'], 'validation_passed': True}, ensure_ascii=False, indent=2), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=DEFAULT_PROJECT)
    parser.add_argument('--profile', type=Path, default=DEFAULT_PROFILE)
    parser.add_argument('--client-root', default='H:/WOT_DEV')
    parser.add_argument('--out-dir', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    build(args.project, args.profile, args.client_root, args.out_dir)


if __name__ == '__main__':
    main()
