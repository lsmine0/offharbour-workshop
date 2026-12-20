"""Map native preview translations to new-vehicle XML mounts only.

Geometry remains an immutable client reference. All validation finishes before
any XML mutation, and untouched scenes preserve the original XML text exactly.
"""
import numpy as np

ROLES = ('chassis', 'hull', 'turret', 'gun')
TOLERANCE = 1e-6


def _vector(value, label):
    try:
        vector = np.asarray(value.split() if isinstance(value, str) else value, dtype=float)
    except (TypeError, ValueError) as error:
        raise ValueError(label + 'Requires three finite coordinates.') from error
    if vector.shape != (3,) or not np.isfinite(vector).all():
        raise ValueError(label + 'Requires three finite coordinates.')
    return vector


def _same(left, right):
    return bool(np.allclose(left, right, atol=TOLERANCE, rtol=0))


def _source_role(node):
    settings = node.settings
    role = settings.get('source_role')
    if role in ROLES:
        return role
    for key in ('native_part_ref', 'source_part'):
        part = settings.get(key)
        if isinstance(part, dict) and part.get('role') in ROLES:
            return part['role']
    return None


def apply_native_mounts(scene, vehicle, *, host_root=None):
    """Apply supported part translations, returning a JSON-compatible audit.

    native_mounts is the original preview's role -> world-origin dictionary.
    role groups provide hierarchy, while source-marked mesh origins are the
    exported component origins. Rotations, scales, separated submeshes and
    independent muzzle edits require resource changes and are rejected here.
    A shared whole-scene displacement is normalized to chassis origin zero.
    """
    baseline = scene.settings.get('native_mounts')
    if not baseline or not getattr(scene, 'nodes', {}):
        return {'status': 'skipped', 'reason': 'legacy_scene_without_native_mounts',
                'changed': False, 'changes': []}
    if not isinstance(baseline, dict):
        raise ValueError('native_mounts requires a role coordinate dict.')
    base = {role: _vector(baseline.get(role), 'native_mounts/' + role) for role in ROLES}
    nodes = scene.nodes
    matrices = {}

    def matrix(node):
        if node.uuid not in matrices:
            current = scene.world_matrix(node.uuid)
            if current.shape != (4, 4) or not np.isfinite(current).all():
                raise ValueError('Native mount contains non-finite transform: ' + node.name)
            if not _same(current[:3, :3], np.eye(3)):
                raise ValueError('Native mount only supports translation; rotation or scale not yet exported: ' + node.name)
            matrices[node.uuid] = current
        return matrices[node.uuid]

    def validate_chain(node):
        seen = set()
        current = node
        while current is not None:
            if current.uuid in seen:
                raise ValueError('Native mount hierarchy forms a cycle.')
            seen.add(current.uuid)
            matrix(current)
            current = nodes[current.parent] if current.parent else None

    marked = {role: [] for role in ROLES}
    for node in nodes.values():
        role = _source_role(node)
        if role:
            marked[role].append(node)
    origins = {}
    source_nodes = {}
    for role in ROLES:
        # Refreshed proxies retain their source metadata as empty parents. Their
        # children are authoritative; a mesh-less leaf proxy still has an origin.
        candidates = []
        for node in marked[role]:
            has_descendant = False
            for other in marked[role]:
                current = other.parent
                seen = set()
                while current and current not in seen:
                    seen.add(current)
                    if current == node.uuid:
                        has_descendant = True
                        break
                    current = nodes[current].parent
                if has_descendant:
                    break
            if node.mesh_id or not has_descendant:
                candidates.append(node)
        if not candidates:
            raise ValueError('Native mount is missing source preview component: ' + role)
        for node in candidates:
            validate_chain(node)
        reference = matrix(candidates[0])[:3, 3]
        if any(not _same(matrix(node)[:3, 3], reference) for node in candidates[1:]):
            raise ValueError('Same-role sub-meshes separated; native mount only supports whole-part translation: ' + role)
        origins[role] = reference.copy()
        source_nodes[role] = [node.uuid for node in candidates]

    gun_groups = [node for node in nodes.values() if node.role == 'gun' and _source_role(node) is None]
    muzzles = [node for node in nodes.values() if node.role == 'muzzle']
    if len(muzzles) > 1:
        raise ValueError('Native mount only supports one main muzzle marker.')
    if muzzles:
        if len(gun_groups) != 1:
            raise ValueError('Muzzle check requires one gun role group.')
        muzzle, group = muzzles[0], gun_groups[0]
        validate_chain(muzzle)
        validate_chain(group)
        muzzle_base = _vector(baseline.get('muzzle', baseline['gun']), 'native_mounts/muzzle')
        if not _same(matrix(muzzle)[:3, 3] - matrix(group)[:3, 3], muzzle_base - base['gun']):
            raise ValueError('Muzzle marker was independently modified; native model muzzle resource stays unchanged, please restore the muzzle marker.')

    chassis_holder = vehicle.find('chassis')
    turrets = vehicle.find('turrets0')
    if chassis_holder is None or not len(chassis_holder) or turrets is None or len(turrets) != 1:
        raise ValueError('Native mount requires chassis and single main turret definitions.')
    chassis_index = 0
    if host_root is not None:
        selected = [part for part in scene.settings.get('native_parts', []) if part.get('role') == 'chassis']
        if len(selected) == 1:
            original = host_root.find('chassis')
            indices = [] if original is None else [i for i, item in enumerate(original)
                                                   if item.tag == selected[0].get('label')]
            if len(indices) != 1 or indices[0] >= len(chassis_holder):
                raise ValueError('Selected chassis is inconsistent with the cloned definition.')
            chassis_index = indices[0]
    chassis = chassis_holder[chassis_index]
    hull = vehicle.find('hull')
    positions = None if hull is None else hull.find('turretPositions')
    turret_position = positions[0] if positions is not None and len(positions) else None
    fields = [
        ('chassis/hullPosition', chassis.find('hullPosition'), 'chassis', 'hull'),
        ('hull/turretPositions/' + (turret_position.tag if turret_position is not None else 'turret'),
         turret_position, 'hull', 'turret'),
        ('turret/gunPosition', turrets[0].find('gunPosition'), 'turret', 'gun'),
    ]
    changes = []
    pending = []
    before = {}
    after = {}
    for path, element, parent, child in fields:
        delta = (origins[child] - origins[parent]) - (base[child] - base[parent])
        if element is None:
            raise ValueError('Native mount field is missing: ' + path)
        old = _vector(element.text, path)
        before[path] = old.tolist()
        # A no-op must preserve formatting, precision and source XML verbatim.
        new = old if _same(delta, np.zeros(3)) else origins[child] - origins[parent]
        after[path] = new.tolist()
        if not _same(old, new):
            pending.append((element, ' '.join(format(float(v), '.12g') for v in new)))
            changes.append({'path': path, 'before': old.tolist(), 'after': new.tolist(),
                            'delta': (new - old).tolist()})
    for element, text in pending:
        element.text = text
    return {'status': 'applied' if changes else 'unchanged', 'changed': bool(changes),
            'changes': changes, 'before': before, 'after': after,
            'baseline_origins': {r: base[r].tolist() for r in ROLES},
            'scene_origins': {r: origins[r].tolist() for r in ROLES},
            'normalized_origins': {r: (origins[r] - origins['chassis']).tolist() for r in ROLES},
            'normalization_translation': origins['chassis'].tolist(),
            'normalization_note': 'Whole translation minus chassis world coordinates; chassis resource origin is fixed at zero.',
            'source_nodes': source_nodes, 'physics_policy': 'inherited_host_unchanged',
            'muzzle_policy': 'original_native_resource_unchanged'}
