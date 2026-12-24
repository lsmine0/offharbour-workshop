"""Independent, geometry-preserving J-5 tail exhaust overlay builder."""
from pathlib import Path
import argparse
import copy
import hashlib
import json
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
from .core import Scene
from .assembly_export import component_plan
from .native import parse_xml, read_sections, decode_static
from .vehicles import serialize_xml

BASE = 'vehicles/chinese/Ch_J5Ground/normal/lod0/'
VISUAL = BASE + 'Hull.visual_processed'
VEHICLE = 'scripts/item_defs/vehicles/china/Ch_J5Ground.xml'
NODE = 'HP_j5_tail_exhaust'

def matrix(node):
    transform = node.find('transform')
    rows = ([np.array(transform.findtext('row%d' % i).split(), dtype=float) for i in range(4)]
            if transform.find('row0') is not None else np.array(transform.text.split(), dtype=float).reshape(4, 3))
    result = np.eye(4)
    result[:3, :3] = np.asarray(rows[:3]).T
    result[:3, 3] = rows[3]
    return result

def patch(visual_raw, vehicle_raw, center):
    visual, vehicle = parse_xml(visual_raw), parse_xml(vehicle_raw)
    before = copy.deepcopy(visual)
    if any(n.findtext('identifier') == NODE for n in visual.iter('node')):
        raise ValueError('Exhaust node already present')
    # Top-level root is identity in this export. Invert its transform so the
    # requested position and basis are expressed in Hull model coordinates.
    root = visual.find('node')
    desired = np.eye(4)
    desired[:3, :3] = np.diag([-1., 1., -1.])  # local +Z points vehicle rear -Z
    desired[:3, 3] = center
    local = np.linalg.inv(matrix(root)) @ desired
    node = ET.SubElement(root, 'node')
    ET.SubElement(node, 'identifier').text = NODE
    transform = ET.SubElement(node, 'transform')
    for i, row in enumerate(local.T[:, :3]):
        ET.SubElement(transform, 'row%d' % i).text = ' '.join('%.12g' % x for x in row)
    routing = vehicle.find('hull/exhaust/nodes')
    if routing is None:
        raise ValueError('Missing hull exhaust routing')
    old_routing = routing.text
    routing.text = NODE
    # Removing just our node must restore the entire original visual tree,
    # including all gear HPs, transforms, render sets and material properties.
    restored = copy.deepcopy(visual)
    restored.find('node').remove(restored.find('node').findall('node')[-1])
    assert ET.tostring(restored) == ET.tostring(before)
    np.testing.assert_allclose(matrix(root) @ matrix(node), desired, atol=1e-11)
    np.testing.assert_allclose(desired[:3, :3].T @ desired[:3, :3], np.eye(3))
    assert np.linalg.det(desired[:3, :3]) == 1.
    np.testing.assert_array_equal(desired[:3, :3] @ [0, 0, 1], [0, 0, -1])
    original_vehicle = parse_xml(vehicle_raw)
    restored_vehicle = copy.deepcopy(vehicle)
    restored_vehicle.find('hull/exhaust/nodes').text = old_routing
    assert ET.tostring(restored_vehicle) == ET.tostring(original_vehicle)
    return visual, vehicle, desired

def build_overlay(project, package, output):
    output = Path(output)
    if output.exists():
        raise ValueError('Output must be new: %s' % output)
    scene = Scene.load(project)
    candidates = [(k, n) for k, n in scene.nodes.items() if n.mesh_id and 'vehicle#fuse_10_0 ' in n.name]
    if len(candidates) != 1:
        raise ValueError('Expected exact J-5 fuselage mesh label')
    uid, node = candidates[0]
    mesh = scene.meshes[node.mesh_id]
    world = scene.world_matrix(uid)
    positions = np.unique(mesh.positions @ world[:3, :3].T + world[:3, 3], axis=0)
    # Two concentric 32-vertex circles at the physical rear lip. Tiny dorsal
    # fuselage projections extend farther aft and are not the nozzle opening.
    lip = positions[np.isclose(positions[:, 2], -4.11114, atol=1e-6, rtol=0)]
    assert len(lip) == 64, 'Nozzle geometry differs from verified source'
    low, high = lip.min(0), lip.max(0)
    center = (low + high) * .5
    np.testing.assert_allclose(high[:2] - low[:2], [.52264, .52240], atol=2e-6)
    origin = np.asarray(component_plan(scene)['origins'][scene.settings['j5_ground']['hull_node']])
    center -= origin
    with zipfile.ZipFile(package) as archive:
        visual_raw = archive.read('res/' + VISUAL)
        vehicle_raw = archive.read('res/' + VEHICLE)
        primitive_raw = archive.read('res/' + BASE + 'Hull.primitives_processed')
        primitive_hash = hashlib.sha256(primitive_raw).hexdigest()
        visual, vehicle, desired = patch(visual_raw, vehicle_raw, center)
        # Match the measured scene lip to the installed primitive stream.
        sections = read_sections(primitive_raw)
        points, _, _, _, _ = decode_static(sections['vertices'], sections['indices'])
        for point in lip - origin:
            assert np.min(np.linalg.norm(points - point, axis=1)) < 3e-6
        assert hashlib.sha256(archive.read('res/' + BASE + 'Hull.primitives_processed')).hexdigest() == primitive_hash
    for path, tree in [(VISUAL, visual), (VEHICLE, vehicle)]:
        target = output / 'res' / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(serialize_xml(tree))
        parse_xml(target.read_bytes())
    hull_position = np.array(vehicle.findtext('chassis/*/hullPosition').split(), dtype=float)
    report = {'source_project': str(project), 'source_package': str(package),
              'overlay_root': str((output/'res').resolve()), 'resources': [VISUAL, VEHICLE],
              'node': NODE, 'source_mesh': node.name, 'source_mesh_uid': uid,
              'scene_exhaust_markers': [n.name for n in scene.nodes.values() if any(t in n.name.lower() for t in ('nozzle','exhaust','Nozzle','Exhaust'))],
              'nozzle_lip_unique_vertices': len(lip), 'nozzle_bbox_scene': [low.tolist(),high.tolist()],
              'hull_component_origin': origin.tolist(), 'position_hull': center.tolist(),
              'hull_position_vehicle': hull_position.tolist(), 'position_vehicle': (center+hull_position).tolist(),
              'basis_rows': desired.T[:3,:3].tolist(), 'local_positive_z_vehicle_direction': [0,0,-1],
              'effect_retained': vehicle.findtext('hull/exhaust/pixie'),
              'old_routing': parse_xml(vehicle_raw).findtext('hull/exhaust/nodes'),
              'original_visual_restored_after_removing_new_node': True,
              'vehicle_xml_only_exhaust_nodes_changed': True,
              'primitive_sha256_unchanged': primitive_hash,
              'geometry_uv_materials_gear_unchanged': True, 'game_effect_direction_verified': False}
    (output/'exhaust_build_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('project'); parser.add_argument('package'); parser.add_argument('output')
    args = parser.parse_args()
    print(json.dumps(build_overlay(args.project, args.package, args.output), ensure_ascii=False, indent=2))
