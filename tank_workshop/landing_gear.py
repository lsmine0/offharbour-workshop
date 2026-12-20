"""Detached binding of existing bilateral landing-gear meshes and local-Z preview.

No mesh arrays are copied or changed. All preview transforms are absolute world
matrices evaluated from the saved base pose, including at fraction zero.
"""
from copy import deepcopy
import math
import re

import numpy as np

from .core import Scene, compose, set_matrix, decompose

__all__ = ['prepare_landing_gear', 'calibrate_landing_gear', 'validate_landing_gear', 'preview_matrices']
_TOKEN = re.compile(r'(gear|wheel)_([lr])(\d*)(?:_|$)', re.I)
_H = np.diag([-1., 1., 1., 1.])


def _token(node):
    match = _TOKEN.search(node.name)
    return (match[2].lower(), ('' if match[1].lower() == 'gear' else 'wheel') + match[3]) if match else None


def _detached(scene):
    result = Scene()
    result.nodes = deepcopy(scene.nodes)
    result.materials = deepcopy(scene.materials)
    result.settings = deepcopy(scene.settings)
    result.meshes = dict(scene.meshes)
    result._temporary = list(scene._temporary)
    return result


def _matrix(value, label):
    try:
        result = np.asarray(value, dtype=float)
    except (ValueError, TypeError) as exc:
        raise ValueError(label + ': invalid matrix') from exc
    if (result.shape != (4, 4) or not np.isfinite(result).all()
            or not np.allclose(result[3], [0, 0, 0, 1], atol=1e-10, rtol=0)
            or abs(np.linalg.det(result[:3, :3])) < 1e-10):
        raise ValueError(label + ': expected finite invertible affine 4x4 matrix')
    return result


def _worlds(scene):
    try:
        return {uid: _matrix(scene.world_matrix(uid), uid) for uid in scene.nodes}
    except (KeyError, RecursionError) as exc:
        raise ValueError('Landing gear scene has missing parents or a cycle') from exc


def _descendants(scene, pivot):
    result = []
    for uid in scene.nodes:
        parent = scene.nodes[uid].parent
        seen = set()
        while parent is not None:
            if parent in seen or parent not in scene.nodes:
                raise ValueError('Invalid scene hierarchy')
            seen.add(parent)
            if parent == pivot:
                result.append(uid)
                break
            parent = scene.nodes[parent].parent
    return result


def _root(scene):
    config = scene.settings.get('fixed_wing', {})
    if not isinstance(config, dict) or config.get('root_id') not in scene.nodes:
        raise ValueError('Fixed-wing aircraft root is missing')
    return config['root_id']


def _rz(degrees):
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    result = np.eye(4)
    result[:2, :2] = [[c, -s], [s, c]]
    return result


def _write_world(scene, uid, world):
    node = scene.nodes[uid]
    local = np.linalg.solve(scene.world_matrix(node.parent), world) if node.parent else world
    set_matrix(node, local)
    if not np.allclose(compose(node), local, atol=1e-7, rtol=1e-7):
        raise ValueError('Mirrored pose is not representable as local TRS')


def _sign(scene, pivot, members, worlds, aircraft_inverse):
    # Vertex centroid, evaluated in the aircraft frame. This intentionally does
    # not use object origins (the imported meshes have baked-in coordinates).
    totals = {angle: 0. for angle in (0, 90, -90)}
    count = 0
    inverse = np.linalg.inv(worlds[pivot])
    for uid in members:
        positions = scene.meshes[scene.nodes[uid].mesh_id].positions
        if not len(positions):
            continue
        local = inverse @ worlds[uid]
        for angle in totals:
            world = aircraft_inverse @ worlds[pivot] @ _rz(angle) @ local
            totals[angle] += float(np.sum(positions @ world[1, :3] + world[1, 3]))
        count += len(positions)
    if not count:
        raise ValueError('Landing gear assembly has no geometry')
    angle = min((90, -90), key=totals.get)
    if totals[angle] >= totals[0] - 1e-8 * count:
        raise ValueError('Neither local-Z endpoint lowers the gear centroid')
    return float(angle)


def prepare_landing_gear(scene, include_unbound=True):
    """Return a detached Scene with three user pivots mirrored onto right meshes.

    Source world poses remain unchanged. Source Nodes are preserved except the
    explicitly included unbound helpers/wheel, which are reparented keep-world.
    Existing right Nodes are reused; exactly three Empty Nodes are added once.
    Existing configuration is validated, never silently rebuilt if stale.
    """
    root = _root(scene)
    existing = scene.settings['fixed_wing'].get('landing_gear')
    if existing is not None:
        validate_landing_gear(scene)
        return _detached(scene)
    worlds = _worlds(scene)
    inverse = np.linalg.inv(worlds[root])
    mirror = worlds[root] @ _H @ inverse
    tokens = {}
    for uid, node in scene.nodes.items():
        token = _token(node)
        if token and node.mesh_id:
            if token in tokens:
                raise ValueError('Ambiguous duplicate gear token: ' + str(token))
            tokens[token] = uid
    sources = []
    for uid, node in scene.nodes.items():
        if node.mesh_id or node.settings.get('rotation_pivot', {}).get('axes') != ['Z']:
            continue
        descendants = _descendants(scene, uid)
        meshes = [child for child in descendants if scene.nodes[child].mesh_id]
        left = [child for child in meshes if (_token(scene.nodes[child]) or ('', ''))[0] == 'l']
        if not left:
            continue
        if (inverse @ worlds[uid])[0, 3] <= 0:
            raise ValueError('Source gear pivot must be on positive aircraft-local X')
        if len(left) != len(meshes):
            raise ValueError('Source gear pivot includes non-left-gear mesh descendants')
        label_tokens = {_token(scene.nodes[child])[1] for child in left}
        label = ('Main strut' if '' in label_tokens else 'Door 2' if '2' in label_tokens
                 else 'Door 3' if '3' in label_tokens else None)
        if label is None:
            raise ValueError('Unexpected user-bound landing gear assembly')
        sources.append((uid, left, label))
    if len(sources) != 3 or len({item[2] for item in sources}) != 3:
        raise ValueError('Expected three distinct user-bound main/door2/door3 Z pivots')
    if any(set(_descendants(scene, a[0])) & {b[0] for b in sources} for a in sources):
        raise ValueError('Landing gear pivots must not be nested')
    sources.sort(key=lambda item: ('Main strut', 'Door 2', 'Door 3').index(item[2]))
    candidate = _detached(scene)
    added_members = {'l': [], 'r': []}
    if include_unbound:
        main = next(item for item in sources if item[2] == 'Main strut')
        already_bound = {uid for _, members, _ in sources for uid in members}
        for suffix in ('1', '6', 'wheel'):
            uid = tokens.get(('l', suffix))
            if uid is not None and uid not in already_bound:
                if tokens.get(('r', suffix)) is None:
                    raise ValueError('Missing existing right counterpart for ' + scene.nodes[uid].name)
                candidate.reparent(uid, main[0], keep_world=True)
                main[1].append(uid)
                added_members['l'].append(uid)
                added_members['r'].append(tokens[('r', suffix)])
    assemblies, pairs = [], []
    claimed = set()
    for source, members, label in sources:
        member_pairs = []
        for uid in members:
            token = _token(scene.nodes[uid])
            target = tokens.get(('r', token[1]))
            if target is None:
                raise ValueError('Missing existing right counterpart for ' + scene.nodes[uid].name)
            if target in claimed:
                raise ValueError('Gear mesh belongs to multiple assemblies')
            if _descendants(scene, target):
                raise ValueError('Right mesh counterpart has children; binding would move unrelated nodes')
            claimed.add(target)
            member_pairs.append([uid, target])
        angle = _sign(scene, source, members, worlds, inverse)
        target_pivot = candidate.add_empty('LandingGear_R_' + label, root)
        target_pivot.settings['rotation_pivot'] = {'axes': ['Z'], 'purpose': 'landing_gear', 'bound': True}
        _write_world(candidate, target_pivot.uuid, mirror @ worlds[source] @ _H)
        for left, right in member_pairs:
            # Set target world before reparenting; preserve that exact target
            # pose while changing parent, not the old right-world pose.
            _write_world(candidate, right, mirror @ worlds[left] @ _H)
            candidate.reparent(right, target_pivot.uuid, keep_world=True)
        for pivot, side, children, degrees in (
                (source, 'l', members, angle),
                (target_pivot.uuid, 'r', [pair[1] for pair in member_pairs], -angle)):
            assemblies.append({'pivot_id': pivot, 'side': side, 'members': list(children),
                               'axis': 'Z', 'base_local_matrix': compose(candidate.nodes[pivot]).tolist(),
                               'deploy_degrees': degrees, 'label': label, 'source_pivot_id': source})
        pairs.append({'source_pivot_id': source, 'target_pivot_id': target_pivot.uuid,
                      'member_pairs': member_pairs})
    bound = {uid for assembly in assemblies for uid in assembly['members']}
    unbound = {side: [uid for token, uid in tokens.items() if token[0] == side and uid not in bound]
               for side in ('l', 'r')}
    candidate.settings['fixed_wing']['landing_gear'] = {
        'version': 1, 'rotation_degrees': 90., 'source_side': 'l',
        'mirror_plane': 'aircraft_local_x', 'assemblies': assemblies,
        'pairs': pairs, 'unbound_members': unbound, 'added_members': added_members}
    candidate.settings['fixed_wing']['stage'] = 'landing_gear_test'
    candidate.settings.setdefault('workflow', {})['step'] = 'landing_gear_test'
    validate_landing_gear(candidate)
    return candidate


def _trs(matrix):
    """Extract proper rotation and signed scale; reject shear before interpolation."""
    position, _, scale = decompose(matrix)
    scale = np.asarray(scale, dtype=float)
    return np.asarray(position), matrix[:3, :3] / scale, scale


def _axis_angle(rotation):
    """Shortest proper-rotation axis/angle, stable at both zero and pi."""
    cosine = float(np.clip((np.trace(rotation) - 1.) / 2., -1., 1.))
    skew = np.array([rotation[2, 1] - rotation[1, 2],
                     rotation[0, 2] - rotation[2, 0],
                     rotation[1, 0] - rotation[0, 1]]) / 2.
    sine = float(np.linalg.norm(skew))
    angle = math.atan2(sine, cosine)
    if angle < 1e-12:
        return np.array([0., 0., 1.]), 0.
    if cosine < 0 and sine < 1e-7:
        # Symmetric eigensystem avoids division by sin(pi).
        _, vectors = np.linalg.eigh((rotation + rotation.T) / 2.)
        axis = vectors[:, -1]
        if sine > 1e-12 and np.dot(axis, skew) < 0:
            axis = -axis
        elif sine <= 1e-12 and axis[np.argmax(np.abs(axis))] < 0:
            axis = -axis
    else:
        axis = skew / sine
    return axis / np.linalg.norm(axis), angle


def _manual_local(base, deployed, fraction):
    if fraction == 0.:
        return base.copy()
    if fraction == 1.:
        return deployed.copy()
    position, rotation, scale = _trs(base)
    end_position, end_rotation, end_scale = _trs(deployed)
    axis, angle = _axis_angle(rotation.T @ end_rotation)
    x, y, z = axis
    cross = np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])
    theta = fraction * angle
    delta = np.eye(3) + math.sin(theta) * cross + (1. - math.cos(theta)) * cross @ cross
    result = np.eye(4)
    result[:3, :3] = rotation @ delta @ np.diag(scale + fraction * (end_scale - scale))
    result[:3, 3] = position + fraction * (end_position - position)
    return result


def calibrate_landing_gear(scene):
    """Capture the current manually deployed left main; return detached retracted scene.

    The registry bases are authoritative even when current pivots have been posed.
    Doors are reset and keep their original local-Z preview. Members stay local.
    """
    root = _root(scene)
    registry = scene.settings['fixed_wing'].get('landing_gear')
    if not isinstance(registry, dict):
        raise ValueError('Landing gear configuration is missing')
    assemblies = registry.get('assemblies', [])
    mains = [a for a in assemblies if isinstance(a, dict)
             and a.get('label') == 'Main strut' and a.get('side') == 'l']
    if len(mains) != 1 or mains[0].get('pivot_id') not in scene.nodes:
        raise ValueError('Expected one source main gear pivot')
    main = mains[0]
    source = main['pivot_id']
    base = _matrix(main.get('base_local_matrix'), 'Gear base')
    deployed = compose(scene.nodes[source]).copy()
    candidate = _detached(scene)
    config = candidate.settings['fixed_wing']['landing_gear']
    for assembly in config.get('assemblies', []):
        pivot = assembly.get('pivot_id')
        if pivot not in candidate.nodes:
            raise ValueError('Missing gear pivot')
        saved = _matrix(assembly.get('base_local_matrix'), 'Gear base')
        if not np.allclose(compose(candidate.nodes[pivot]), saved, atol=1e-12, rtol=0):
            set_matrix(candidate.nodes[pivot], saved)
    # Only now validate: incoming current poses intentionally disagree with bases.
    validate_landing_gear(candidate)
    if np.allclose(deployed, base, atol=1e-7, rtol=1e-7):
        if main.get('motion_kind') == 'manual_pose' and 'deployed_local_matrix' in main:
            return candidate
        raise ValueError('No hand-posed main gear endpoint: source is at registry base')
    _trs(deployed)
    pairs = [p for p in config['pairs'] if p['source_pivot_id'] == source]
    if len(pairs) != 1:
        raise ValueError('Missing source main bilateral pair')
    target = pairs[0]['target_pivot_id']
    worlds = _worlds(candidate)
    parent = candidate.nodes[source].parent
    source_world = (worlds[parent] if parent else np.eye(4)) @ deployed
    reflection = worlds[root] @ _H @ np.linalg.inv(worlds[root])
    target_parent = candidate.nodes[target].parent
    mirrored = np.linalg.solve(worlds[target_parent] if target_parent else np.eye(4),
                               reflection @ source_world @ _H)
    for assembly in config['assemblies']:
        if assembly['pivot_id'] in (source, target):
            assembly['motion_kind'] = 'manual_pose'
            assembly['deployed_local_matrix'] = (deployed if assembly['pivot_id'] == source else mirrored).tolist()
    config['version'] = 2
    validate_landing_gear(candidate)
    return candidate


def validate_landing_gear(scene):
    """Return the scene registry, or raise ValueError for stale/invalid bindings."""
    root = _root(scene)
    registry = scene.settings['fixed_wing'].get('landing_gear')
    if not isinstance(registry, dict):
        raise ValueError('Landing gear configuration is missing')
    if (registry.get('version') not in (1, 2) or registry.get('rotation_degrees') != 90.
            or registry.get('source_side') != 'l'
            or registry.get('mirror_plane') != 'aircraft_local_x'):
        raise ValueError('Invalid landing gear configuration header')
    worlds = _worlds(scene)
    assemblies = registry.get('assemblies')
    pairs = registry.get('pairs')
    if not isinstance(assemblies, list) or len(assemblies) != 6 or not isinstance(pairs, list) or len(pairs) != 3:
        raise ValueError('Expected six assemblies and three bilateral pairs')
    by_pivot, members = {}, set()
    for assembly in assemblies:
        if not isinstance(assembly, dict):
            raise ValueError('Invalid gear assembly')
        pivot = assembly.get('pivot_id')
        if pivot not in scene.nodes or pivot in by_pivot:
            raise ValueError('Missing or duplicate gear pivot')
        node = scene.nodes[pivot]
        if (node.mesh_id or assembly.get('axis') != 'Z'
                or node.settings.get('rotation_pivot', {}).get('axes') != ['Z']
                or assembly.get('side') not in ('l', 'r')):
            raise ValueError('Invalid gear pivot axis or side')
        base = _matrix(assembly.get('base_local_matrix'), 'Gear base')
        if not np.allclose(compose(node), base, atol=1e-7, rtol=1e-7):
            raise ValueError('Stale gear base pose')
        if assembly.get('motion_kind') not in (None, 'manual_pose'):
            raise ValueError('Invalid gear motion kind')
        if assembly.get('motion_kind') == 'manual_pose':
            endpoint = _matrix(assembly.get('deployed_local_matrix'), 'Gear manual endpoint')
            _, _, base_scale = _trs(base)
            _, _, end_scale = _trs(endpoint)
            if np.any(base_scale * end_scale <= 0):
                raise ValueError('Gear manual scale interpolation crosses zero')
        elif 'deployed_local_matrix' in assembly:
            raise ValueError('Gear endpoint requires manual_pose motion')
        angle = assembly.get('deploy_degrees')
        if (isinstance(angle, bool) or not isinstance(angle, (int, float))
                or not math.isfinite(angle) or not 0. < abs(angle) <= 180.):
            raise ValueError('Gear deploy angle must be finite, nonzero and at most 180 degrees')
        children = assembly.get('members')
        if not isinstance(children, list) or not children:
            raise ValueError('Dangling gear pivot has no members')
        descendants = set(_descendants(scene, pivot))
        for uid in children:
            if uid not in scene.nodes or uid in members or uid not in descendants:
                raise ValueError('Missing, duplicate or detached gear member')
            child = scene.nodes[uid]
            if not child.mesh_id or child.mesh_id not in scene.meshes or (_token(child) or ('', ''))[0] != assembly['side']:
                raise ValueError('Invalid gear mesh member')
            members.add(uid)
        if {uid for uid in descendants if scene.nodes[uid].mesh_id} != set(children):
            raise ValueError('Gear subtree differs from registered members')
        by_pivot[pivot] = assembly
    mirror = worlds[root] @ _H @ np.linalg.inv(worlds[root])
    paired = set()
    for pair in pairs:
        if not isinstance(pair, dict):
            raise ValueError('Invalid bilateral pair')
        left, right = pair.get('source_pivot_id'), pair.get('target_pivot_id')
        if left not in by_pivot or right not in by_pivot or left in paired or right in paired:
            raise ValueError('Missing or duplicate paired pivot')
        l, r = by_pivot[left], by_pivot[right]
        if (l['side'] != 'l' or r['side'] != 'r' or l.get('source_pivot_id') != left
                or r.get('source_pivot_id') != left or l.get('label') != r.get('label')
                or l['deploy_degrees'] != -r['deploy_degrees'] or scene.nodes[right].parent != root):
            raise ValueError('Invalid paired assembly metadata')
        if not np.allclose(worlds[right], mirror @ worlds[left] @ _H, atol=1e-6, rtol=1e-7):
            raise ValueError('Stale mirrored pivot frame')
        if l.get('motion_kind') != r.get('motion_kind'):
            raise ValueError('Mismatched bilateral gear motion')
        if l.get('motion_kind') == 'manual_pose':
            lp, rp = scene.nodes[left].parent, scene.nodes[right].parent
            lw = (worlds[lp] if lp else np.eye(4)) @ np.asarray(l['deployed_local_matrix'])
            rw = (worlds[rp] if rp else np.eye(4)) @ np.asarray(r['deployed_local_matrix'])
            if not np.allclose(rw, mirror @ lw @ _H, atol=1e-6, rtol=1e-7):
                raise ValueError('Stale mirrored manual endpoint')
        member_pairs = pair.get('member_pairs')
        if not isinstance(member_pairs, list) or any(not isinstance(p, list) or len(p) != 2 for p in member_pairs):
            raise ValueError('Invalid gear member pairs')
        if (len(member_pairs) != len(l['members']) or len(member_pairs) != len(r['members'])
                or {p[0] for p in member_pairs} != set(l['members'])
                or {p[1] for p in member_pairs} != set(r['members'])):
            raise ValueError('Gear member pair coverage mismatch')
        for source, target in member_pairs:
            if _token(scene.nodes[source])[1] != _token(scene.nodes[target])[1]:
                raise ValueError('Gear counterpart token mismatch')
            if not np.allclose(worlds[target], mirror @ worlds[source] @ _H, atol=1e-6, rtol=1e-7):
                raise ValueError('Stale mirrored member frame')
        paired.update((left, right))
    unbound = registry.get('unbound_members')
    if not isinstance(unbound, dict) or set(unbound) != {'l', 'r'}:
        raise ValueError('Invalid unbound gear member lists')
    for side in ('l', 'r'):
        expected = {uid for uid, node in scene.nodes.items()
                    if node.mesh_id and (_token(node) or ('', ''))[0] == side and uid not in members}
        actual = unbound[side]
        if not isinstance(actual, list) or len(actual) != len(set(actual)) or set(actual) != expected:
            raise ValueError('Stale unbound gear member list')
    _sequence_timing(registry)
    if 'front' in registry:
        from .front_landing_gear import validate_front_gear
        validate_front_gear(scene, registry['front'])
    return registry


def enable_gear_sequence(scene):
    """Enable the workshop's door-first timing on an already detached scene."""
    registry = validate_landing_gear(scene)
    desired = {'door_open_before_main': .6, 'motion_seconds': 4., 'easing': 'smoothstep'}
    changed = registry.get('sequence') != desired
    registry['sequence'] = desired
    return changed


def _sequence_timing(registry):
    config = registry.get('sequence')
    if config is None:
        return None
    if not isinstance(config, dict):
        raise ValueError('Invalid landing gear sequence')
    threshold = config.get('door_open_before_main')
    seconds = config.get('motion_seconds')
    if (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
            or not math.isfinite(threshold) or not 0. < threshold < 1.
            or isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not math.isfinite(seconds) or seconds <= 0.
            or config.get('easing') != 'smoothstep'):
        raise ValueError('Invalid landing gear sequence timing')
    # Invert smoothstep: this is 60% actual door travel, not 60% clock time.
    low, high = 0., 1.
    for _ in range(55):
        middle = (low+high)/2.
        if middle*middle*(3.-2.*middle) < threshold:
            low = middle
        else:
            high = middle
    return (low+high)/2., float(seconds)


def sequence_duration(registry):
    timing = _sequence_timing(registry)
    return (1.+timing[0])*timing[1] if timing else 2.


def assembly_progress(registry, assembly, fraction):
    """Map one overall reversible clock to the actual assembly travel."""
    fraction = float(fraction)
    if not math.isfinite(fraction) or not 0. <= fraction <= 1.:
        raise ValueError('Gear fraction must be finite in [0, 1]')
    timing = _sequence_timing(registry)
    if timing is None:
        return fraction
    delay, _ = timing
    time = fraction*(1.+delay)
    local = time-delay if assembly.get('timing_role') == 'main' or assembly.get('label') == 'Main strut' else time
    local = min(1., max(0., local))
    return local*local*(3.-2.*local)


def preview_matrices(scene, fraction):
    """Return all absolute world matrices; leave Nodes and saved bases untouched."""
    try:
        fraction = float(fraction)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError('Gear fraction must be finite in [0, 1]') from exc
    if not math.isfinite(fraction) or not 0. <= fraction <= 1.:
        raise ValueError('Gear fraction must be finite in [0, 1]')
    registry = validate_landing_gear(scene)
    local = {uid: compose(node) for uid, node in scene.nodes.items()}
    for assembly in registry['assemblies']:
        base = np.asarray(assembly['base_local_matrix'], dtype=float)
        progress = assembly_progress(registry, assembly, fraction)
        local[assembly['pivot_id']] = (
            _manual_local(base, np.asarray(assembly['deployed_local_matrix'], dtype=float), progress)
            if assembly.get('motion_kind') == 'manual_pose'
            else base @ _rz(progress * assembly['deploy_degrees']))
    result = {}
    def visit(uid):
        if uid not in result:
            parent = scene.nodes[uid].parent
            result[uid] = visit(parent) @ local[uid] if parent else local[uid].copy()
        return result[uid]
    for uid in scene.nodes:
        visit(uid)
    if 'front' in registry:
        from .front_landing_gear import front_preview_matrices
        result.update(front_preview_matrices(scene, fraction))
    return result
