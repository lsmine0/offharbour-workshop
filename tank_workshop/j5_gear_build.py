"""Create a gear-only native overlay without changing the installed package.

The existing Hull primitive groups are rebound, never regenerated. Every texture,
UV, glass material and chassis wheel stream stays byte-identical to the input.
"""
from pathlib import Path
import argparse
import copy
import hashlib
import json
import math
import subprocess
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
from .core import Scene
from .assembly_export import component_plan
from .landing_gear import preview_matrices, sequence_duration
from .native import read_sections, decode_static
from .vehicles import serialize_xml
from .tap import PY27

BASE = 'vehicles/chinese/Ch_J5Ground/normal/lod0/'
MODULE = 'mod_zzzzzzz_j5_gear'


def _matrix_rows(matrix):
    return [float(v) for v in np.asarray(matrix).T[:, :3].ravel()]


def _identity_node(name):
    node = ET.Element('node')
    ET.SubElement(node, 'identifier').text = name
    transform = ET.SubElement(node, 'transform')
    for i, row in enumerate(np.eye(4).T[:, :3]):
        ET.SubElement(transform, 'row%d' % i).text = ' '.join('%.12g' % v for v in row)
    return node


def _translation(position):
    result = np.eye(4)
    result[:3, 3] = position
    return result


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def build_overlay(source_project, ground_project, package, output, sample_hz=120., compile_runtime=True):
    """Return inventory; output/res is the overlay resource root to merge into a wotmod."""
    output = Path(output)
    if output.exists():
        raise ValueError('Output must be a new directory: %s' % output)
    source = Scene.load(source_project)
    ground = Scene.load(ground_project)
    plan = component_plan(ground)
    registry = source.settings['fixed_wing']['landing_gear']
    duration = sequence_duration(registry)
    assemblies = registry['assemblies'] + registry['front']['assemblies']
    owner = {member: i for i, assembly in enumerate(assemblies) for member in assembly['members']}
    deployed = preview_matrices(source, 1.)
    origin = plan['origins'][plan['roots']['hull']]
    offset = np.array([0., max(w['radius']-w['hub'][1] for w in ground.settings['j5_ground']['wheels']), 0.])
    with zipfile.ZipFile(package) as archive:
        raw = {name: archive.read('res/' + BASE + name) for name in (
            'Hull.visual_processed', 'Hull.primitives_processed',
            'Chassis.visual_processed', 'Chassis.primitives_processed')}
    hull = ET.fromstring(raw['Hull.visual_processed'])
    chassis = ET.fromstring(raw['Chassis.visual_processed'])
    static = hull.find('renderSet')
    geometry = static.find('geometry')
    groups = geometry.findall('primitiveGroup')
    uids = plan['objects']['hull']
    if len(groups) != len(uids) or len(hull.findall('renderSet')) != 1:
        raise ValueError('Hull group ordering differs from ground component plan')
    sections = read_sections(raw['Hull.primitives_processed'])
    positions, _, _, _, group_info = decode_static(sections['vertices'], sections['indices'])
    for index, uid in enumerate(uids):
        mesh = ground.meshes[ground.nodes[uid].mesh_id]
        if group_info[index][1] != len(mesh.indices):
            raise ValueError('Hull primitiveGroup %d triangle count mismatch' % index)
        first, count = group_info[index][2:]
        expected = mesh.positions @ ground.world_matrix(uid)[:3,:3].T + ground.world_matrix(uid)[:3,3] - origin
        if count != len(expected) or not np.allclose(positions[first:first+count], expected, atol=3e-6):
            raise ValueError('Hull primitiveGroup %d vertex pose mismatch' % index)
    glass_before = {i: ET.tostring(groups[i]) for i in (10, 12)}
    specs = []
    hull_groups = []
    root = hull.find('node')
    for i, assembly in enumerate(assemblies):
        selected = [(j, uid) for j, uid in enumerate(uids) if owner.get(uid) == i]
        if not selected:
            continue
        name = 'HP_j5gear_h%d' % i
        root.append(_identity_node(name))
        render = ET.Element('renderSet')
        ET.SubElement(render, 'node').text = name
        ET.SubElement(render, 'treatAsWorldSpaceObject').text = 'false'
        geom = ET.SubElement(render, 'geometry')
        ET.SubElement(geom, 'vertices').text = geometry.findtext('vertices')
        ET.SubElement(geom, 'primitive').text = geometry.findtext('primitive')
        for index, uid in selected:
            geometry.remove(groups[index])
            geom.append(groups[index])
            hull_groups.append({'group': index, 'node': uid, 'joint': name})
        hull.append(render)
        specs.append((name, assembly['pivot_id'], _translation(-origin), _translation(origin)))
    if not hull_groups:
        raise ValueError('No Hull gear groups found')
    # Left/right front tire halves map back to the SAME original front source wheel.
    wheel_groups = []
    for wheel in ground.settings['j5_ground']['wheels']:
        label = wheel['label']
        source_uid = wheel['source_node']
        if source_uid not in owner:
            raise ValueError('Wheel not covered by source animation: %s' % source_uid)
        contact = next(n for n in chassis.iter('node') if n.findtext('identifier') == 'Contact_' + label)
        parent = next(n for n in chassis.iter() if contact in list(n))
        index = list(parent).index(contact)
        name = 'HP_j5gear_' + label
        holder = _identity_node(name)
        parent.remove(contact)
        holder.append(contact)
        parent.insert(index, holder)
        specs.append((name, source_uid, _translation(offset), _translation(-offset)))
        wheel_groups.append({'wheel': label, 'source': source_uid, 'joint': name})
    nframes = int(math.ceil(duration * float(sample_hz))) + 1
    inverse = {uid: np.linalg.inv(deployed[uid]) for _, uid, _, _ in specs}
    profile = {'version': 1, 'duration': duration, 'trigger_agl_m': 50., 'sample_count': nframes,
               'sequence': registry.get('sequence'), 'tracks': [{'node': name, 'samples': []} for name, _, _, _ in specs]}
    # Sample the source evaluator, including manual front/rear endpoint rotations,
    # all door delays and smoothstep; runtime only needs Math.Matrix and this data.
    max_midpoint_error = 0.
    previous = None
    for frame in range(nframes):
        fraction = frame / float(nframes-1)
        worlds = preview_matrices(source, fraction)
        matrices = []
        for track, (_, uid, left, right) in zip(profile['tracks'], specs):
            delta = left @ worlds[uid] @ inverse[uid] @ right
            if frame == nframes-1:
                delta = np.eye(4)  # deployed identity exactly, no pre-trigger jitter
            track['samples'].append(_matrix_rows(delta))
            matrices.append(delta)
        # Independent midpoint oracle at 16 evenly spaced intervals, plus endpoints.
        if previous is not None and (frame == 1 or frame == nframes-1 or frame % max(1, nframes//16) == 0):
            midpoint = preview_matrices(source, (frame-.5)/(nframes-1.))
            for old, current, (_, uid, left, right) in zip(previous, matrices, specs):
                exact = left @ midpoint[uid] @ inverse[uid] @ right
                max_midpoint_error = max(max_midpoint_error, float(np.max(np.abs((old+current)*.5-exact))))
        previous = matrices
    if max_midpoint_error > 2e-5:
        raise ValueError('Sample interpolation error too high: %r' % max_midpoint_error)
    # Group IDs remain global; no copy exists in the static renderSet.
    all_groups = [int(g.text) for g in hull.findall('renderSet/geometry/primitiveGroup')]
    if sorted(all_groups) != list(range(len(groups))):
        raise ValueError('A Hull primitive group is duplicated or missing')
    for i, material in glass_before.items():
        current = next(g for g in hull.findall('renderSet/geometry/primitiveGroup') if int(g.text) == i)
        if ET.tostring(current) != material:
            raise ValueError('Glass group changed: %d' % i)
    output.mkdir(parents=True)
    res = output / 'res'
    model_dir = res / BASE
    model_dir.mkdir(parents=True)
    for name, tree in [('Hull.visual_processed', hull), ('Chassis.visual_processed', chassis)]:
        (model_dir / name).write_bytes(serialize_xml(tree))
    profile_path = output / 'gear_profile.json'
    profile_text = json.dumps(profile, separators=(',', ':'), ensure_ascii=True)
    profile_path.write_text(profile_text, encoding='utf-8')
    template = Path(__file__).with_name('j5_gear_runtime.py').read_text(encoding='utf-8')
    generated = template.replace('PROFILE = None  # populated by the overlay builder',
                                 'import json\nPROFILE = json.loads(' + repr(profile_text) + ')')
    runtime_source = output / (MODULE + '.py')
    runtime_source.write_text(generated, encoding='utf-8')
    pyc = res / ('scripts/client/gui/mods/' + MODULE + '.pyc')
    if compile_runtime:
        pyc.parent.mkdir(parents=True)
        subprocess.run([str(PY27), '-B', '-c',
                        'import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],sys.argv[3],True)',
                        str(runtime_source.resolve()), str(pyc.resolve()), 'scripts/client/gui/mods/' + MODULE + '.py'], check=True)
    inventory = [{'path': p.relative_to(res).as_posix(), 'size': p.stat().st_size, 'sha256': _hash(p.read_bytes())}
                 for p in sorted(res.rglob('*')) if p.is_file()]
    report = {'source_project': str(source_project), 'ground_project': str(ground_project), 'input_package': str(package),
              'overlay_root': str(res.resolve()), 'duration': duration, 'sample_count': nframes,
              'max_checked_midpoint_matrix_error': max_midpoint_error, 'runtime_module': MODULE,
              'hull_animated_groups': hull_groups, 'wheel_animated_groups': wheel_groups,
              'hull_group_count': len(groups), 'glass_groups_unchanged': [10, 12],
              'primitive_streams_unchanged': {name: _hash(data) for name, data in raw.items() if 'primitives' in name},
              'contact_nodes_preserved': 4, 'native_wheel_nodes_preserved': 4,
              'resources': inventory, 'game_verified': False}
    (output / 'gear_build_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source_project')
    parser.add_argument('ground_project')
    parser.add_argument('package')
    parser.add_argument('output')
    args = parser.parse_args()
    print(json.dumps(build_overlay(args.source_project, args.ground_project, args.package, args.output), ensure_ascii=False, indent=2))
