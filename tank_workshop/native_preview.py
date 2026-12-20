"""Native resource preview; original resources remain the export authority."""
from copy import deepcopy
from pathlib import Path

import numpy as np

from .component_library import ROLES, _cache_parent, _read_reference, import_part
from .core import Material, Mesh, Node, Scene, uid
from .native import parse_xml

PROXY_NOTE = 'Native skinning preview placeholder; the game uses original resources.'


def _vector(text, description):
    values = np.asarray([float(v) for v in (text or '').split()], dtype=float)
    if values.shape != (3,) or not np.isfinite(values).all():
        raise ValueError(description + 'Should contain 3 finite coordinates.')
    return values


def _block(root, path, label):
    parent = root.find(path)
    matches = [] if parent is None else [c for c in parent if c.tag == label]
    if len(matches) != 1:
        raise ValueError('Selected part definition missing or duplicate: ' + path + '/' + label)
    return matches[0]


def _mounts(sources, parts):
    """Resolve exact selected labels, never the first chassis/turret variant."""
    selected = {}
    for part in parts:
        role = part['role']
        if role not in ROLES:
            raise ValueError('Part role invalid: ' + str(role))
        if role in selected:
            raise ValueError('Preview accepts only one selected part per role: ' + role)
        selected[role] = part
    roots = {}

    def definition(part):
        key = (part['nation'], part['vehicle'])
        if key not in roots:
            roots[key] = sources.xml('scripts/item_defs/vehicles/%s/%s.xml' % key)
        return roots[key]

    hull_offset = np.zeros(3)
    turret_offset = np.zeros(3)
    gun_offset = np.zeros(3)
    if 'chassis' in selected:
        part = selected['chassis']
        chassis = _block(definition(part), 'chassis', part['label'])
        hull_offset = _vector(chassis.findtext('hullPosition'), 'chassis/hullPosition')
    if 'hull' in selected:
        hull = definition(selected['hull']).find('hull')
        if hull is None:
            raise ValueError('Selected hull definition missing: hull')
        turret_offset = _vector(hull.findtext('turretPositions/turret'),
                                'hull/turretPositions/turret')
    if 'turret' in selected:
        part = selected['turret']
        turret = _block(definition(part), 'turrets0', part['label'])
        gun_offset = _vector(turret.findtext('gunPosition'), 'turret/gunPosition')
    return {'chassis': [0., 0., 0.], 'hull': hull_offset.tolist(),
            'turret': (hull_offset + turret_offset).tolist(),
            'gun': (hull_offset + turret_offset + gun_offset).tolist()}


def _unsupported_geometry(error):
    # Corrupt sections, bad indices and generic ValueErrors reach the caller.
    message = str(error)
    return (message == 'This renderSet uses world-space skinning; only static local meshes are supported.'
            or message.startswith('Current static reader does not support vertex type: BPVT')
            or (message.startswith('Unsupported processed vertex declaration: ')
                and 'skinned' in message.lower()))


def _bounds(sources, part):
    raw, _origin = sources.read(part['model'])
    model = parse_xml(raw)
    box = model.find('visibilityBox')
    source = 'model/visibilityBox'
    if box is None:
        reference = model.findtext('nodefullVisual') or model.findtext('nodelessVisual')
        if not reference or not reference.strip():
            raise ValueError('model has no visual reference.')
        _path, raw = _read_reference(sources, reference.strip(), part['model'], '.visual_processed')
        box = parse_xml(raw).find('boundingBox')
        source = 'visual/boundingBox'
    if box is None:
        return None, None
    low = _vector(box.findtext('min'), source + '/min')
    high = _vector(box.findtext('max'), source + '/max')
    if np.any(low > high):
        raise ValueError(source + 'Minimum exceeds maximum.')
    return (low, high), source


def _proxy(scene, sources, part):
    bounds, bounds_source = _bounds(sources, part)
    label = '%s / %s / %s' % (part['nation'], part['vehicle'], part['label'])
    node = Node(label + ' [' + PROXY_NOTE + ']', role=part['role'],
                settings={'native_preview_proxy': True, 'native_preview_note': PROXY_NOTE,
                          'native_preview_type': 'model_ref'})
    if bounds is not None:
        low, high = bounds
        corners = np.array([[x, y, z] for x in (low[0], high[0])
                            for y in (low[1], high[1]) for z in (low[2], high[2])])
        faces = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
                 (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
        positions = corners[np.asarray(faces)].reshape(-1, 3)
        normals = np.repeat([[-1, 0, 0], [1, 0, 0], [0, -1, 0],
                             [0, 1, 0], [0, 0, -1], [0, 0, 1]], 4, axis=0)
        triangles = np.array([[4*i, 4*i+1, 4*i+2] for i in range(6)]
                             + [[4*i, 4*i+2, 4*i+3] for i in range(6)], dtype=np.uint32)
        material = Material('Native preview bounds:' + uid(), diffuse=(.8, .5, .15))
        scene.materials[material.name] = material
        mesh = Mesh(uid(), label + ' bounding box', positions, normals,
                    np.zeros((24, 2)), triangles, material.name)
        scene.meshes[mesh.id] = mesh
        node.mesh_id = mesh.id
        node.settings.update(native_preview_type='bounding_box',
                             native_preview_bounds_source=bounds_source,
                             native_preview_bounds=[low.tolist(), high.tolist()])
    else:
        node.settings['native_preview_note'] += '; no geometry preview (XML has no bounding box).'
    scene.nodes[node.uuid] = node
    return [node]


def build_native_preview(scene, sources, parts, cache_root):
    """Populate scene atomically; return {'nodes', 'preview_notes', 'mounts'}.

    parts: exact component_library.list_vehicle_parts dicts, one per role.
    mounts: chassis/hull/turret/gun world-stage XYZ lists. Nodes are unparented,
    retaining role for later GUI grouping. Cache stays within the workspace.
    Caller separately owns scene.settings['native_parts'] for source export.
    """
    parts = deepcopy(list(parts))
    cache_root = _cache_parent(sources, cache_root)
    workspace = Path(__file__).resolve().parent.parent
    if not cache_root.is_relative_to(workspace):
        raise ValueError('Preview cache directory should be within the workspace.')
    mounts = _mounts(sources, parts)
    pending = Scene()
    result = []
    notes = []
    for part in parts:
        temporary = Scene()
        try:
            nodes = import_part(temporary, sources, part, cache_root)
        except ValueError as error:
            if not _unsupported_geometry(error):
                raise
            temporary = Scene()
            nodes = _proxy(temporary, sources, part)
            notes.append('%s / %s：%s（%s）' %
                         (part['vehicle'], part['label'], nodes[0].settings['native_preview_note'], error))
        for node in nodes:
            node.position = mounts[part['role']].copy()
            node.role = part['role']
            node.settings.update(native_part_ref=deepcopy(part), preserve_native_normals=True,
                                 source_part=deepcopy(part), source_nation=part['nation'],
                                 source_vehicle=part['vehicle'], source_role=part['role'],
                                 source_resource_model=part['model'])
        pending.nodes.update(temporary.nodes)
        pending.meshes.update(temporary.meshes)
        pending.materials.update(temporary.materials)
        result.extend(nodes)
    for origin, destination in ((pending.nodes, scene.nodes), (pending.meshes, scene.meshes),
                                (pending.materials, scene.materials)):
        if set(origin).intersection(destination):
            raise ValueError('Preview object identifier conflicts with the current project.')
    scene.nodes.update(pending.nodes)
    scene.meshes.update(pending.meshes)
    scene.materials.update(pending.materials)
    return {'nodes': result, 'preview_notes': notes, 'mounts': mounts}
