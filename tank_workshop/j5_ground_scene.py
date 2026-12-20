"""Detached, permanently deployed J-5 ground authoring scene.

All coordinates stay in the source scene's X-right/Y-up/Z-forward frame.  Only
front *tire* triangles are partitioned; the strut is neither mirrored nor copied.
The exporter owns any eventual chassis ride-height offset or native wheel joints.
"""
from copy import deepcopy
import re

import numpy as np

from .core import Material, Mesh, Node, Scene, set_matrix, uid
from .landing_gear import preview_matrices

__all__ = ['prepare_j5_ground_scene', 'j5_ground_report']
MUZZLE_NODE = '997cc196662440fd8440c7e1f7a33ef5'
_WHEEL = re.compile(r'wheel_([lrc])_', re.I)


def _positions(mesh, matrix):
    return mesh.positions @ matrix[:3, :3].T + matrix[:3, 3]


def _bounds(points):
    if not len(points) or not np.isfinite(points).all():
        raise ValueError('J-5 wheel needs finite, nonempty geometry')
    low, high = points.min(0), points.max(0)
    return (low + high) / 2., high - low


def _wheel_mesh(scene, node, source_mesh, triangles, frame, source_node, axle):
    """Compact an indexed subset, retaining corner attributes and world triangles."""
    triangles = np.asarray(triangles)
    used, inverse = np.unique(triangles.reshape(-1), return_inverse=True)
    points = _positions(source_mesh, frame)
    hub, size = _bounds(points[used])
    # Keep the authored linear frame, moving its origin to the geometric hub.
    # float64 recentering avoids introducing a second float32 rounding of vertices.
    local_hub = np.linalg.solve(frame[:3, :3], hub - frame[:3, 3])
    key = uid()
    mesh = Mesh(key, source_mesh.name + '_ground_' + axle,
                source_mesh.positions[used].astype(float) - local_hub,
                source_mesh.normals[used].copy(), source_mesh.uvs[used].copy(),
                inverse.reshape(-1, 3).astype(source_mesh.indices.dtype),
                source_mesh.material)
    scene.meshes[key] = mesh
    node.mesh_id = key
    world = frame.copy()
    world[:3, 3] = hub
    node.parent = None
    set_matrix(node, world)
    radius = float(max(size[1], size[2]) / 2.)
    width = float(size[0])
    node.role = 'wheel'
    # Native joints are written by the ground builder. Do not request the generic
    # track mechanism runtime (which has no landing-wheel adapter).
    node.settings.pop('rotation_pivot', None)
    node.settings['track'] = {'mode': 'static', 'radius': radius, 'reverse': False}
    side = 'left' if hub[0] < 0 else 'right'
    label = 'WD_' + ('L' if side == 'left' else 'R') + ('0' if axle == 'rear' else '1')
    node.settings['j5_wheel'] = {'axle': axle, 'side': side, 'label': label,
                                 'source_node': source_node}
    return {'node': node.uuid, 'source_node': source_node, 'axle': axle,
            'side': side, 'label': label, 'hub': hub.tolist(),
            'center': hub.tolist(), 'radius': radius, 'width': width,
            'triangle_count': len(triangles)}


def _weapon(scene, name, role, parent, material):
    node = scene.add_empty(name, parent)
    node.role = role
    node.settings['weapon'] = {'control': 'main', 'yaw_min': 0., 'yaw_max': 0.,
                              'pitch_min': 0., 'pitch_max': 0.,
                              'rotation_speed': 1., 'recoil': 0.}
    # Four-component binding requires geometry on both weapon roles. A tiny,
    # nondegenerate internal face meets that contract without duplicating the hull.
    # visible=False alone is not an exporter visibility filter.
    key = uid()
    scene.meshes[key] = Mesh(key, name + '_internal_face',
                            np.array([[0., 0., 0.], [1e-5, 0., 0.],
                                      [0., 0., 1e-5]], dtype=np.float32),
                            np.tile([0., -1., 0.], (3, 1)).astype(np.float32),
                            np.array([[0., 0.], [1., 0.], [0., 1.]], np.float32),
                            np.array([[0, 1, 2]], np.uint32), material)
    helper = Node(name + '_internal_face', parent=node.uuid, mesh_id=key,
                  visible=False, settings={'j5_internal_component_face': True})
    scene.nodes[helper.uuid] = helper
    node.visible = False
    return node


def prepare_j5_ground_scene(scene) -> Scene:
    """Bake preview_matrices(scene, 1.) exactly, then make an editable ground copy.

    The input and all its arrays remain untouched, including the stored closed
    landing-gear registry. Wheel hubs are geometry bounds centers, never pivots.
    Repeated preparation of an already prepared scene returns another detached copy.
    """
    if 'j5_ground' in scene.settings:
        result = deepcopy(scene)
        return result
    fixed = scene.settings.get('fixed_wing', {})
    root_id = fixed.get('root_id')
    if root_id not in scene.nodes:
        raise ValueError('J-5 aircraft root is missing')
    registry = fixed.get('landing_gear')
    if not isinstance(registry, dict) or 'front' not in registry:
        raise ValueError('J-5 requires the saved front and rear landing-gear registry')
    muzzle_id = MUZZLE_NODE
    if muzzle_id not in scene.nodes:
        markers = [n.uuid for n in scene.nodes.values() if n.role == 'muzzle']
        if len(markers) != 1:
            raise ValueError('J-5 muzzle marker is missing or ambiguous')
        muzzle_id = markers[0]
    if scene.nodes[muzzle_id].mesh_id:
        raise ValueError('J-5 muzzle marker must be an Empty')
    wheels = {}
    for node in scene.nodes.values():
        token = _WHEEL.search(node.name)
        if token and node.mesh_id:
            side = token[1].lower()
            if side in wheels:
                raise ValueError('J-5 wheel token is ambiguous: ' + side)
            wheels[side] = node.uuid
    if set(wheels) != {'l', 'r', 'c'}:
        raise ValueError('J-5 requires two rear wheels and one original front tire')

    # Evaluate on the unmodified source: manual endpoint TRS and sequenced doors
    # are authoritative, including the calibrated 92.35-degree front main pose.
    deployed = preview_matrices(scene, 1.)
    result = deepcopy(scene)
    # Flatten first from absolute evaluated matrices, never partially reparent a
    # live hierarchy. This preserves descendants even when source pivots nest.
    for key, node in result.nodes.items():
        node.parent = None
        set_matrix(node, deployed[key])
        node.settings.pop('rotation_pivot', None)
        if node.role in ('hull', 'chassis', 'turret', 'gun', 'muzzle', 'airframe'):
            node.role = 'mesh' if node.mesh_id else 'empty'

    hull = result.nodes[root_id]
    hull.role = 'hull'
    # Place every source part under the hull, preserving its evaluated world TRS.
    for key in tuple(result.nodes):
        if key != root_id:
            result.reparent(key, root_id, keep_world=True)
    chassis = result.add_empty('J5Ground_Chassis')
    chassis.role = 'chassis'
    wheel_reports = []
    for side in ('r', 'l'):
        key = wheels[side]
        node = result.nodes[key]
        report = _wheel_mesh(result, node, scene.meshes[scene.nodes[key].mesh_id],
                             scene.meshes[scene.nodes[key].mesh_id].indices,
                             deployed[key], key, 'rear')
        result.reparent(key, chassis.uuid, keep_world=True)
        wheel_reports.append(report)

    front_id = wheels['c']
    source_front = scene.meshes[scene.nodes[front_id].mesh_id]
    frame = deployed[front_id]
    points = _positions(source_front, frame)
    front_hub, _ = _bounds(points)
    centroids = points[source_front.indices].mean(axis=1)
    left = centroids[:, 0] < front_hub[0]
    if not left.any() or left.all():
        raise ValueError('J-5 front tire has no triangles on both sides of its hub')
    second = deepcopy(result.nodes[front_id])
    second.uuid = uid()
    second.name += '_right_half'
    result.nodes[second.uuid] = second
    result.nodes[front_id].name += '_left_half'
    for key, mask in ((front_id, left), (second.uuid, ~left)):
        report = _wheel_mesh(result, result.nodes[key], source_front,
                             source_front.indices[mask], frame, front_id, 'front')
        result.reparent(key, chassis.uuid, keep_world=True)
        wheel_reports.append(report)
    wheel_reports.sort(key=lambda w: (w['axle'] == 'front', w['side'] == 'right'))

    material = 'J5Ground_Internal'
    while material in result.materials:
        material += '_'
    result.materials[material] = Material(material, (0., 0., 0.))
    turret = _weapon(result, 'J5Ground_Turret', 'turret', None, material)
    # World-aligned weapon pivots are required by the standard model binder.
    result.reparent(turret.uuid, hull.uuid, keep_world=True)
    gun = _weapon(result, 'J5Ground_Gun', 'gun', turret.uuid, material)
    result.nodes[muzzle_id].role = 'muzzle'
    result.reparent(muzzle_id, gun.uuid, keep_world=True)

    result.settings['fixed_wing'].pop('landing_gear', None)
    result.settings['fixed_wing']['stage'] = 'ground_deployed'
    result.settings['vehicle'] = {**result.settings.get('vehicle', {}),
                                  'name': 'Ch_J5Ground', 'display_name': 'J-5',
                                  'level': 10, 'nation': 'china', 'class': 'AT-SPG'}
    result.settings.setdefault('workflow', {})['step'] = 'ground_deployed'
    result.settings['turret_limits'] = {'yaw_min': 0., 'yaw_max': 0.,
                                        'full_rotation': False, 'rotation_speed': 1.}
    result.settings['j5_ground'] = {
        'version': 1, 'stage': 'ground_deployed', 'flight': False,
        'gear_fraction': 1., 'landing_gear_animated': False,
        'hull_node': hull.uuid, 'chassis_node': chassis.uuid,
        'turret_node': turret.uuid, 'gun_node': gun.uuid, 'muzzle_node': muzzle_id,
        'muzzle_world': deployed[muzzle_id][:3, 3].tolist(),
        'wheel_nodes': [w['node'] for w in wheel_reports], 'wheels': wheel_reports,
        'front_split': {'source_node': front_id, 'axis': 'X',
                        'plane': float(front_hub[0]), 'method': 'triangle_centroid',
                        'original_triangles': len(source_front.indices),
                        'gap': 0., 'strut_duplicated': False},
        'axis': {'right': 'X', 'up': 'Y', 'forward': 'Z',
                 'native_to_export': np.eye(4).tolist()},
        'source': {'root_id': root_id, 'model_source': scene.settings.get('model_source'),
                   'vehicle': deepcopy(scene.settings.get('vehicle', {}))},
        'source_landing_gear': deepcopy(registry),
    }
    return result


def j5_ground_report(scene):
    """Return a detached, JSON-compatible preparation report (no file writes)."""
    if 'j5_ground' not in scene.settings:
        raise ValueError('Scene has not been prepared as a J-5 ground scene')
    return deepcopy(scene.settings['j5_ground'])
