"""Opt-in native J-5 airbrake binding and Python 2.7 runtime staging.

Primitive groups move between renderSets; geometry streams and materials are
never rebuilt by this module. Samples come from airbrake_preview.preview_worlds.
"""
from collections import Counter
from pathlib import Path
import hashlib
import json
import math
import subprocess
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
from . import airbrake_preview
from .core import Scene
from .tap import PY27, PY2_MAGIC
from .vehicles import serialize_xml

BASE = 'vehicles/chinese/Ch_J5Ground/normal/lod0/'
MODULE = 'mod_zzzzzzzz_j5_airbrake'
JOINT_PREFIX = 'HP_j5airbrake_h'


def animation_config(scene):
    """Return a validated, fresh opt-in configuration, or None for legacy scenes."""
    saved = scene.settings.get('fixed_wing', {}).get('airbrake_animation')
    if saved is None:
        return None
    if not isinstance(saved, dict) or saved.get('version') != 2:
        raise ValueError('Native airbrake export requires animation version 2')
    if saved.get('state') != '_j5AirBrake':
        raise ValueError('Airbrake state must be actual braking: _j5AirBrake')
    if saved.get('normal_fraction') != 0 or saved.get('brake_fraction') != 1:
        raise ValueError('Airbrake endpoints must be closed=0 and braking=1')
    result = dict(saved)
    for key in ('open_seconds', 'close_seconds'):
        value = saved.get(key, .7)
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                not math.isfinite(value) or value <= 0.):
            raise ValueError('Airbrake ' + key + ' must be positive and finite')
        result[key] = float(value)
    return result


def _translation(position):
    result = np.eye(4)
    result[:3, 3] = position
    return result


def _matrix_rows(value):
    return [float(v) for v in np.asarray(value).T[:, :3].ravel()]


def _identity_node(name):
    node = ET.Element('node')
    ET.SubElement(node, 'identifier').text = name
    transform = ET.SubElement(node, 'transform')
    for i, row in enumerate(np.eye(4).T[:, :3]):
        ET.SubElement(transform, 'row%d' % i).text = ' '.join('%.12g' % v for v in row)
    return node


def _members(scene, data):
    members = data.get('member_ids')
    if members is None:
        roots = set()
        for group in data.get('groups', []):
            for name in group.get('left_nodes', []) + group.get('right_nodes', []):
                found = [uid for uid, node in scene.nodes.items() if uid == name or node.name == name]
                if len(found) != 1:
                    raise ValueError('Airbrake member must resolve uniquely: %s' % name)
                roots.add(found[0])
        roots.update(track['node_id'] for track in data.get('tracks', []))
        if any(uid not in scene.nodes for uid in roots):
            raise ValueError('Airbrake track references a missing scene node')
        members = []
        for uid, node in scene.nodes.items():
            if not node.mesh_id:
                continue
            parent, seen = uid, set()
            while parent is not None:
                if parent in seen:
                    raise ValueError('Airbrake hierarchy contains a cycle')
                seen.add(parent)
                if parent in roots:
                    members.append(uid)
                    break
                parent = scene.nodes[parent].parent
    if not isinstance(members, (list, tuple)) or not members or len(set(members)) != len(members):
        raise ValueError('Airbrake requires unique animated mesh member_ids')
    if any(uid not in scene.nodes or not scene.nodes[uid].mesh_id for uid in members):
        raise ValueError('Airbrake members must reference existing mesh nodes')
    return list(members)


def animated_mesh_ids(scene):
    """Explicit panel ownership, including detached editor hinge hierarchies."""
    data = animation_config(scene)
    return [] if data is None else _members(scene, data)


def export_hull_mesh_ids(scene):
    """Opt-in ownership for meshes below detached, preserved editor pivots."""
    data = animation_config(scene)
    if data is None:
        return []
    members = _members(scene, data)
    surfaces = scene.settings.get('fixed_wing', {}).get('control_surfaces')
    if surfaces is not None:
        if not isinstance(surfaces, dict) or surfaces.get('version') != 1:
            raise ValueError('Expected control surface bindings version 1')
        for binding in surfaces.get('bindings', []):
            uid = binding.get('node_id')
            if uid not in scene.nodes or not scene.nodes[uid].mesh_id:
                raise ValueError('Control surface binding must reference an existing mesh')
            if uid not in members:
                members.append(uid)
    return members


def build_profile(scene, hull_origin=None, mesh_ids=None, sample_hz=480.):
    """Sample the shared evaluator in exported mesh order, in the hull-origin frame.

    mesh_ids is the full Hull primitiveGroup order (optional); only configured
    panel meshes get tracks. The saved geometry must be the fraction-zero pose.
    """
    data = animation_config(scene)
    if data is None:
        return None
    members = _members(scene, data)
    if mesh_ids is not None:
        if len(set(mesh_ids)) != len(mesh_ids) or not set(members).issubset(mesh_ids):
            raise ValueError('Every airbrake panel must occur once in the exported Hull')
        members = [uid for uid in mesh_ids if uid in set(members)]
    if hull_origin is None:
        hulls = [node.uuid for node in scene.nodes.values() if node.role == 'hull']
        if len(hulls) != 1:
            raise ValueError('Airbrake export requires exactly one hull origin')
        hull_origin = scene.world_matrix(hulls[0])[:3, 3]
    origin = np.asarray(hull_origin, dtype=float)
    if origin.shape != (3,) or not np.isfinite(origin).all():
        raise ValueError('Expected a finite three-coordinate hull origin')
    sample_hz = float(sample_hz)
    if not math.isfinite(sample_hz) or sample_hz <= 0.:
        raise ValueError('Airbrake sample rate must be positive and finite')
    count = max(2, int(math.ceil(max(data['open_seconds'], data['close_seconds']) * sample_hz)) + 1)
    closed = airbrake_preview.preview_worlds(scene, 0.)
    inverse = {}
    for uid in members:
        if uid not in closed:
            raise ValueError('Airbrake evaluator omitted panel: ' + uid)
        world = np.asarray(closed[uid], dtype=float)
        if world.shape != (4, 4) or not np.isfinite(world).all():
            raise ValueError('Airbrake evaluator returned an invalid closed matrix')
        if not np.allclose(world, scene.world_matrix(uid), atol=1.e-7, rtol=0.):
            raise ValueError('Save the closed fraction-zero airbrake geometry before export')
        inverse[uid] = np.linalg.inv(world)
    profile = dict(version=2, state='_j5AirBrake', normal_fraction=0., brake_fraction=1.,
                   open_seconds=data['open_seconds'], close_seconds=data['close_seconds'],
                   sample_count=count, sample_hz=sample_hz, hull_origin=origin.tolist(), tracks=[])
    for index, uid in enumerate(members):
        track = dict(node=JOINT_PREFIX + str(index), node_id=uid,
                     mesh_name=scene.nodes[uid].name, samples=[])
        if mesh_ids is not None:
            track['group'] = mesh_ids.index(uid)
        profile['tracks'].append(track)
    left, right = _translation(-origin), _translation(origin)
    for frame in range(count):
        worlds = closed if frame == 0 else airbrake_preview.preview_worlds(scene, frame / float(count - 1))
        for track in profile['tracks']:
            uid = track['node_id']
            if uid not in worlds:
                raise ValueError('Airbrake evaluator omitted panel: ' + uid)
            world = np.asarray(worlds[uid], dtype=float)
            if world.shape != (4, 4) or not np.isfinite(world).all():
                raise ValueError('Airbrake evaluator returned an invalid matrix')
            delta = left @ world @ inverse[uid] @ right
            rotation = delta[:3, :3]
            if (not np.allclose(delta[3], (0, 0, 0, 1), atol=1.e-7, rtol=0.) or
                    not np.allclose(rotation.T @ rotation, np.eye(3), atol=1.e-6, rtol=0.) or
                    not np.isclose(np.linalg.det(rotation), 1., atol=1.e-6, rtol=0.)):
                raise ValueError('Airbrake panel movement must be rigid: ' + uid)
            track['samples'].append(_matrix_rows(np.eye(4) if frame == 0 else delta))
    from .j5_airbrake_runtime import sample as runtime_sample
    max_error, max_rigidity = 0., 0.
    for frame in range(1, count):
        fraction = (frame - .5) / (count - 1.)
        worlds = airbrake_preview.preview_worlds(scene, fraction)
        for track in profile['tracks']:
            interpolated = np.asarray(runtime_sample(track['samples'], fraction))
            matrix = np.eye(4)
            matrix[:3, :] = interpolated.reshape(4, 3).T
            exact = left @ worlds[track['node_id']] @ inverse[track['node_id']] @ right
            max_error = max(max_error, float(np.max(np.abs(matrix - exact))))
            max_rigidity = max(max_rigidity, float(np.max(np.abs(matrix[:3, :3].T @ matrix[:3, :3] - np.eye(3)))))
    profile['max_midpoint_matrix_error'] = max_error
    profile['max_midpoint_rigidity_error'] = max_rigidity
    return profile


def _group_inventory(visual):
    return Counter((geometry.findtext('vertices'), geometry.findtext('primitive'), int(group.text))
                   for geometry in visual.findall('renderSet/geometry')
                   for group in geometry.findall('primitiveGroup'))


def bind_airbrake(scene, plan, visual, hull_uids, sample_hz=480.):
    """Move existing Hull groups onto named identity joints; return their profile."""
    if animation_config(scene) is None:
        return None
    profile = build_profile(scene, plan['origins'][plan['roots']['hull']], hull_uids, sample_hz)
    root = visual.find('node')
    if root is None:
        raise ValueError('Hull visual has no native root node')
    names = {node.findtext('identifier') for node in root.iter('node')}
    before = _group_inventory(visual)
    selected = []
    for track in profile['tracks']:
        if track['node'] in names:
            raise ValueError('Airbrake native joint already exists: ' + track['node'])
        found = [(render, geometry, group) for render in visual.findall('renderSet')
                 for geometry in render.findall('geometry')
                 if geometry.findtext('vertices') == 'vertices' and geometry.findtext('primitive') == 'indices'
                 for group in geometry.findall('primitiveGroup') if int(group.text) == track['group']]
        if len(found) != 1:
            raise ValueError('Airbrake primitiveGroup must occur exactly once: %s' % track['group'])
        render, geometry, group = found[0]
        if render.findtext('node') != 'Scene Root':
            raise ValueError('Airbrake panel is already assigned to another moving joint')
        selected.append((track, geometry, group))
    for track, geometry, group in selected:
        root.append(_identity_node(track['node']))
        render = ET.SubElement(visual, 'renderSet')
        ET.SubElement(render, 'node').text = track['node']
        ET.SubElement(render, 'treatAsWorldSpaceObject').text = 'false'
        target = ET.SubElement(render, 'geometry')
        ET.SubElement(target, 'vertices').text = geometry.findtext('vertices')
        ET.SubElement(target, 'primitive').text = geometry.findtext('primitive')
        geometry.remove(group)
        target.append(group)
    if _group_inventory(visual) != before:
        raise ValueError('Airbrake binding duplicated or lost native primitive groups')
    return profile


def compile_runtime(output, profile):
    """Embed the sampled profile and compile the runtime using the bundled PY27."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    text = json.dumps(profile, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    template = Path(__file__).with_name('j5_airbrake_runtime.py').read_text(encoding='utf-8')
    generated = template.replace('PROFILE = None  # populated by the airbrake builder',
                                 'import json\nPROFILE = json.loads(' + repr(text) + ')')
    source = output / (MODULE + '.py')
    source.write_text(generated, encoding='utf-8')
    dest = output / (MODULE + '.pyc')
    subprocess.run([str(PY27), '-B', '-c',
                    'import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],sys.argv[3],True)',
                    str(source.resolve()), str(dest.resolve()), 'scripts/client/gui/mods/' + MODULE + '.py'], check=True)
    if dest.read_bytes()[:4] != PY2_MAGIC:
        raise ValueError('Expected Python 2.7 airbrake runtime bytecode')
    return dest


def stage_runtime(scene, resources, generated_dir, profile=None, *, nation='china', name='Ch_J5Ground'):
    """Stage the opt-in runtime before packing; legacy scenes produce no files."""
    if animation_config(scene) is None:
        return None
    profile = build_profile(scene) if profile is None else profile
    compiled = compile_runtime(generated_dir, profile)
    rel = 'scripts/client/gui/mods/' + MODULE + '.pyc'
    dest = Path(resources) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(compiled.read_bytes())
    profile_path = Path(generated_dir) / 'airbrake_profile.json'
    profile_path.write_text(json.dumps(profile, indent=2, allow_nan=False), encoding='utf-8')
    return dict(version=2, state='_j5AirBrake', normal_fraction=0., brake_fraction=1.,
                open_seconds=profile['open_seconds'], close_seconds=profile['close_seconds'],
                sample_count=profile['sample_count'], runtime_module=MODULE, private_paths=[rel],
                max_midpoint_matrix_error=profile['max_midpoint_matrix_error'],
                max_midpoint_rigidity_error=profile['max_midpoint_rigidity_error'],
                animated_groups=[{key: value for key, value in track.items() if key != 'samples'}
                                 for track in profile['tracks']],
                provider='native_named_joints', evaluator='airbrake_preview.preview_worlds',
                scope='china:Ch_J5Ground', exported_vehicle=nation + ':' + name)


def _hull_uids(plan):
    result = list(plan['objects']['hull'])
    for barrel in plan['barrels']:
        if barrel['turret'] != plan['main_turret']:
            result += plan['objects']['turret'][barrel['turret']]
            result += plan['objects']['gun'][barrel['gun']]
    return list(dict.fromkeys(result))


def build_overlay(source_project, package, output, sample_hz=480., compile_runtime=True):
    """Create a mergeable res overlay, preserving all existing gear/other groups.

    source_project may also be an in-memory Scene. Input Hull streams must match
    this saved closed scene's primitiveGroup order and world-space geometry.
    """
    from .assembly_export import component_plan
    from .native import read_sections, decode_static
    scene = source_project if isinstance(source_project, Scene) else Scene.load(source_project)
    if animation_config(scene) is None:
        raise ValueError('Airbrake overlay requires the saved animation opt-in')
    output = Path(output)
    if output.exists():
        raise ValueError('Output must be a new directory: %s' % output)
    plan = component_plan(scene)
    hull_uids = _hull_uids(plan)
    origin = plan['origins'][plan['roots']['hull']]
    with zipfile.ZipFile(package) as archive:
        raw_visual = archive.read('res/' + BASE + 'Hull.visual_processed')
        raw_primitives = archive.read('res/' + BASE + 'Hull.primitives_processed')
    visual = ET.fromstring(raw_visual)
    sections = read_sections(raw_primitives)
    positions, _, _, _, groups = decode_static(sections['vertices'], sections['indices'])
    if len(groups) != len(hull_uids):
        raise ValueError('Input Hull primitiveGroup ordering differs from the scene')
    for index, uid in enumerate(hull_uids):
        mesh = scene.meshes[scene.nodes[uid].mesh_id]
        world = scene.world_matrix(uid)
        expected = mesh.positions @ world[:3, :3].T + world[:3, 3] - origin
        _, triangles, first, count = groups[index]
        if (triangles != len(mesh.indices) or count != len(expected) or
                not np.allclose(positions[first:first + count], expected, atol=3.e-6, rtol=0.)):
            raise ValueError('Input Hull primitiveGroup pose mismatch: %d' % index)
    profile = bind_airbrake(scene, plan, visual, hull_uids, sample_hz)
    res = output / 'res'
    model_dir = res / BASE
    model_dir.mkdir(parents=True)
    (model_dir / 'Hull.visual_processed').write_bytes(serialize_xml(visual))
    (output / 'airbrake_profile.json').write_text(json.dumps(profile, indent=2), encoding='utf-8')
    runtime_report = None
    if compile_runtime:
        runtime_report = stage_runtime(scene, res, output / 'generated', profile)
    inventory = [dict(path=p.relative_to(res).as_posix(), size=p.stat().st_size,
                      sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                 for p in sorted(res.rglob('*')) if p.is_file()]
    report = dict(source_project=str(source_project), input_package=str(package), overlay_root=str(res.resolve()),
                  state='_j5AirBrake', sample_count=profile['sample_count'],
                  max_midpoint_matrix_error=profile['max_midpoint_matrix_error'],
                  max_midpoint_rigidity_error=profile['max_midpoint_rigidity_error'],
                  open_seconds=profile['open_seconds'], close_seconds=profile['close_seconds'],
                  hull_animated_groups=[{key: value for key, value in track.items() if key != 'samples'}
                                        for track in profile['tracks']],
                  hull_group_count=len(groups), runtime=runtime_report, resources=inventory,
                  primitive_streams_unchanged={'Hull.primitives_processed': hashlib.sha256(raw_primitives).hexdigest()},
                  game_verified=False)
    (output / 'airbrake_build_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report
