"""Composable native J-5 flight-surface overlay; geometry streams stay untouched.

Call build_overlay(project, post_airbrake_visual_path_or_bytes_or_package, output).
Only Hull.visual_processed and the Python 2.7 client module enter output/res.
"""
from pathlib import Path
import hashlib
import json
import math
import subprocess
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
from . import fixed_wing_surfaces
from .core import Scene
from .j5_airbrake_build import BASE, _translation, _matrix_rows, _identity_node, _group_inventory, _hull_uids
from .tap import PY27, PY2_MAGIC
from .vehicles import serialize_xml

MODULE = 'mod_zzzzzzzzz_j5_surfaces'
JOINT_PREFIX = 'HP_j5surface_'


def surface_config(scene):
    saved = scene.settings.get('fixed_wing', {}).get('control_surfaces')
    if not isinstance(saved, dict) or saved.get('version') != 1:
        raise ValueError('Flight surface overlay requires saved control_surfaces version 1')
    bindings = saved.get('bindings')
    discovered = fixed_wing_surfaces.bindings(scene)
    if not isinstance(bindings, list) or len(bindings) != 5:
        raise ValueError('Expected exactly five approved surface bindings')
    expected = {(b['kind'], b['side']) for b in discovered}
    if expected != {('aileron', 'left'), ('aileron', 'right'), ('elevator', 'left'),
                    ('elevator', 'right'), ('rudder', 'center')}:
        raise ValueError('Expected two ailerons, two elevators and one rudder')
    keys = ('node_id', 'pivot_id', 'channel', 'axis', 'kind', 'side', 'sign', 'max_degrees')
    live = {b['node_id']: b for b in discovered}
    if len({b.get('node_id') for b in bindings}) != 5:
        raise ValueError('Surface bindings must reference five unique meshes')
    for binding in bindings:
        uid = binding.get('node_id')
        if uid not in live or any(binding.get(key) != live[uid].get(key) for key in keys):
            raise ValueError('Saved surface binding differs from the approved evaluator: %s' % uid)
        if not scene.nodes[uid].mesh_id:
            raise ValueError('Surface binding must reference a mesh')
    return [dict(binding) for binding in bindings]


def _rigid(world, label):
    world = np.asarray(world, dtype=float)
    rotation = world[:3, :3]
    if (world.shape != (4, 4) or not np.isfinite(world).all() or
            not np.allclose(world[3], (0, 0, 0, 1), atol=1.e-7, rtol=0.) or
            not np.allclose(rotation.T @ rotation, np.eye(3), atol=1.e-6, rtol=0.) or
            not np.isclose(np.linalg.det(rotation), 1., atol=1.e-6, rtol=0.)):
        raise ValueError('Surface movement must be rigid: ' + label)
    return world


def build_profile(scene, hull_origin=None, mesh_ids=None, sample_hz=480.):
    bindings = surface_config(scene)
    if hull_origin is None:
        hulls = [node.uuid for node in scene.nodes.values() if node.role == 'hull']
        if len(hulls) != 1:
            raise ValueError('Expected exactly one Hull origin')
        hull_origin = scene.world_matrix(hulls[0])[:3, 3]
    origin = np.asarray(hull_origin, dtype=float)
    if origin.shape != (3,) or not np.isfinite(origin).all():
        raise ValueError('Expected a finite three-coordinate Hull origin')
    sample_hz = float(sample_hz)
    if not math.isfinite(sample_hz) or sample_hz <= 0.:
        raise ValueError('Surface sample rate must be positive and finite')
    count = max(3, 2 * int(math.ceil(sample_hz * .5)) + 1)
    if mesh_ids is not None:
        if len(set(mesh_ids)) != len(mesh_ids) or any(b['node_id'] not in mesh_ids for b in bindings):
            raise ValueError('Every flight surface must occur once in full Hull mesh order')
        bindings.sort(key=lambda b: mesh_ids.index(b['node_id']))
    neutral = fixed_wing_surfaces.preview_worlds(scene)
    inverse, tracks = {}, []
    for binding in bindings:
        uid = binding['node_id']
        if uid not in neutral or not np.allclose(neutral[uid], scene.world_matrix(uid), atol=1.e-7, rtol=0.):
            raise ValueError('Save the neutral flight-surface pose before export: ' + uid)
        inverse[uid] = np.linalg.inv(neutral[uid])
        track = dict(binding, node=JOINT_PREFIX + binding['kind'] + '_' + binding['side'],
                     mesh_name=scene.nodes[uid].name, samples=[])
        if mesh_ids is not None:
            track['group'] = mesh_ids.index(uid)
        tracks.append(track)
    left, right = _translation(-origin), _translation(origin)
    for frame in range(count):
        command = frame * 2. / (count - 1) - 1.
        worlds = neutral if frame == count // 2 else fixed_wing_surfaces.preview_worlds(
            scene, roll=command, pitch=command, yaw=command)
        for track in tracks:
            uid = track['node_id']
            delta = _rigid(left @ worlds[uid] @ inverse[uid] @ right, uid)
            track['samples'].append(_matrix_rows(np.eye(4) if frame == count // 2 else delta))
    from .j5_surfaces_runtime import sample
    max_error, max_rigidity = 0., 0.
    for frame in range(1, count):
        command = (frame - .5) * 2. / (count - 1) - 1.
        worlds = fixed_wing_surfaces.preview_worlds(scene, roll=command, pitch=command, yaw=command)
        for track in tracks:
            actual = np.eye(4)
            actual[:3, :] = np.asarray(sample(track['samples'], command)).reshape(4, 3).T
            exact = left @ worlds[track['node_id']] @ inverse[track['node_id']] @ right
            max_error = max(max_error, float(np.max(np.abs(actual - exact))))
            max_rigidity = max(max_rigidity, float(np.max(np.abs(actual[:3, :3].T @ actual[:3, :3] - np.eye(3)))))
    return dict(version=1, command_min=-1., command_max=1., neutral_command=0.,
                sample_hz=sample_hz, sample_count=count, hull_origin=origin.tolist(), tracks=tracks,
                max_midpoint_matrix_error=max_error, max_midpoint_rigidity_error=max_rigidity,
                evaluator='fixed_wing_surfaces.preview_worlds')


def bind_surfaces(scene, plan, visual, hull_uids=None, sample_hz=480.):
    hull_uids = _hull_uids(plan) if hull_uids is None else hull_uids
    profile = build_profile(scene, plan['origins'][plan['roots']['hull']], hull_uids, sample_hz)
    root = visual.find('node')
    if root is None:
        raise ValueError('Hull visual has no native root node')
    names = {node.findtext('identifier') for node in root.iter('node')}
    before = _group_inventory(visual)
    if any(count != 1 for count in before.values()):
        raise ValueError('Input visual contains duplicate primitive render groups')
    main_groups = {key[2] for key in before if key[:2] == ('vertices', 'indices')}
    if main_groups != set(range(len(hull_uids))):
        raise ValueError('Input Hull group inventory differs from full component_plan mesh order')
    selected = []
    for track in profile['tracks']:
        if track['node'] in names:
            raise ValueError('Flight surface joint already exists: ' + track['node'])
        found = [(render, geometry, group) for render in visual.findall('renderSet')
                 for geometry in render.findall('geometry')
                 if geometry.findtext('vertices') == 'vertices' and geometry.findtext('primitive') == 'indices'
                 for group in geometry.findall('primitiveGroup') if int(group.text) == track['group']]
        if len(found) != 1:
            raise ValueError('Surface primitiveGroup must occur exactly once: %s' % track['group'])
        render, geometry, group = found[0]
        if render.findtext('node') != 'Scene Root':
            raise ValueError('Surface primitiveGroup already belongs to a moving joint: %s' % track['group'])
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
        raise ValueError('Surface binding duplicated or lost primitive groups')
    return profile


def compile_runtime(output, profile):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    text = json.dumps(profile, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    template = Path(__file__).with_name('j5_surfaces_runtime.py').read_text(encoding='utf-8')
    generated = template.replace('PROFILE = None  # populated by the surfaces builder',
                                 'import json\nPROFILE = json.loads(' + repr(text) + ')')
    source, dest = output / (MODULE + '.py'), output / (MODULE + '.pyc')
    source.write_text(generated, encoding='utf-8')
    subprocess.run([str(PY27), '-B', '-c',
                    'import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],sys.argv[3],True)',
                    str(source.resolve()), str(dest.resolve()), 'scripts/client/gui/mods/' + MODULE + '.py'], check=True)
    if dest.read_bytes()[:4] != PY2_MAGIC:
        raise ValueError('Expected Python 2.7 flight surface runtime bytecode')
    return dest


def _input_visual(source):
    if isinstance(source, bytes):
        return source, None
    if isinstance(source, ET.Element):
        return ET.tostring(source), None
    path = Path(source)
    if path.suffix.lower() in ('.wotmod', '.zip'):
        with zipfile.ZipFile(path) as archive:
            return (archive.read('res/' + BASE + 'Hull.visual_processed'),
                    archive.read('res/' + BASE + 'Hull.primitives_processed'))
    primitive = path.with_suffix('.primitives_processed')
    return path.read_bytes(), primitive.read_bytes() if primitive.is_file() else None


def build_overlay(source_project, input_package_or_visual, output, sample_hz=480., compile_runtime=True,
                  raw_primitives=None):
    """Add only the surface visual+pyc to a fresh overlay directory.

    Inputs: saved project path or Scene; post-airbrake visual path, raw visual
    bytes, Element, or package. Paths/bytes never load the base archive. A sibling
    primitive stream or optional raw_primitives additionally verifies saved pose.
    Existing airbrake/gear nodes and render sets are retained byte-for-byte as XML
    elements; this function never writes primitive streams, materials or flight controls.
    """
    from .assembly_export import component_plan
    scene = source_project if isinstance(source_project, Scene) else Scene.load(source_project)
    surface_config(scene)
    output = Path(output)
    if output.exists():
        raise ValueError('Output must be a new directory: %s' % output)
    plan = component_plan(scene)
    hull_uids = _hull_uids(plan)
    raw_visual, supplied_primitives = _input_visual(input_package_or_visual)
    raw_primitives = supplied_primitives if raw_primitives is None else raw_primitives
    visual = ET.fromstring(raw_visual)
    if raw_primitives is not None:
        from .native import read_sections, decode_static
        sections = read_sections(raw_primitives)
        positions, _, _, _, groups = decode_static(sections['vertices'], sections['indices'])
        if len(groups) != len(hull_uids):
            raise ValueError('Input Hull primitiveGroup order differs from the scene')
        origin = plan['origins'][plan['roots']['hull']]
        for index, uid in enumerate(hull_uids):
            mesh, world = scene.meshes[scene.nodes[uid].mesh_id], scene.world_matrix(uid)
            expected = mesh.positions @ world[:3, :3].T + world[:3, 3] - origin
            _, triangles, first, count = groups[index]
            if (triangles != len(mesh.indices) or count != len(expected) or
                    not np.allclose(positions[first:first+count], expected, atol=3.e-6, rtol=0.)):
                raise ValueError('Input Hull primitiveGroup neutral pose mismatch: %d' % index)
    existing = [node.findtext('identifier') for node in visual.iter('node')
                if node.find('identifier') is not None]
    profile = bind_surfaces(scene, plan, visual, hull_uids, sample_hz)
    res = output / 'res'
    visual_path = res / BASE / 'Hull.visual_processed'
    visual_path.parent.mkdir(parents=True)
    visual_path.write_bytes(serialize_xml(visual))
    (output / 'surfaces_profile.json').write_text(json.dumps(profile, indent=2, allow_nan=False), encoding='utf-8')
    runtime = None
    if compile_runtime:
        compiled = globals()['compile_runtime'](output / 'generated', profile)
        rel = 'scripts/client/gui/mods/' + MODULE + '.pyc'
        dest = res / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(compiled.read_bytes())
        runtime = dict(runtime_module=MODULE, private_paths=[rel], provider='native_named_joints',
                       startup_marker='native flight surfaces installed:')
    tracks = [{key: value for key, value in track.items() if key != 'samples'} for track in profile['tracks']]
    report = dict(source_project=str(source_project), input_package_or_visual=(str(input_package_or_visual)
                  if not isinstance(input_package_or_visual, (bytes, ET.Element)) else '<in-memory visual>'),
                  overlay_root=str(res.resolve()), sample_count=profile['sample_count'], runtime=runtime,
                  hull_group_count=len(hull_uids), hull_animated_groups=tracks,
                  preserved_existing_nodes=existing,
                  preserved_animation_nodes=[name for name in existing if name.startswith(('HP_j5gear_', 'HP_j5airbrake_'))],
                  max_midpoint_matrix_error=profile['max_midpoint_matrix_error'],
                  max_midpoint_rigidity_error=profile['max_midpoint_rigidity_error'],
                  primitive_pose_verified=raw_primitives is not None,
                  primitive_streams_unchanged=hashlib.sha256(raw_primitives).hexdigest() if raw_primitives is not None else True,
                  input_visual_sha256=hashlib.sha256(raw_visual).hexdigest(), game_verified=False,
                  channels=['_j5PitchFlight.pitch_input', '_j5PitchFlight.roll_input',
                            '_j5PitchFlight.yaw_input', '_j5GroundYawInput'],
                  resources=[dict(path=p.relative_to(res).as_posix(), size=p.stat().st_size,
                                  sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                             for p in sorted(res.rglob('*')) if p.is_file()])
    (output / 'surfaces_build_report.json').write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')
    return report
