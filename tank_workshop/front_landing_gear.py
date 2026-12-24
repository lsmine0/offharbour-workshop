"""Capture hand-opened front gear, reusing the existing opposite door mesh.

Geometry stays shared and unchanged.  The imported OBJ rest world is the aircraft
root world; only pivot frames are restored when recording the manual endpoints.
"""
import math
import re

import numpy as np

from .core import compose, set_matrix

__all__ = ['prepare_front_gear', 'validate_front_gear', 'front_preview_matrices']
_H = np.diag([-1., 1., 1., 1.])
_TOKEN = re.compile(r'(gear|wheel)_c(\d*)(?:_|$)', re.I)


def _token(node):
    match = _TOKEN.search(node.name)
    return (match[1].lower(), match[2]) if match else None


def _helpers():
    # The rear validator imports this module, so all shared helpers are lazy.
    from . import landing_gear
    return landing_gear


def _relative(scene, pivot, member):
    """Member's exact local chain, independent of the current pivot endpoint."""
    result = np.eye(4)
    uid = member
    while uid != pivot:
        if uid is None:
            raise ValueError('Front member is not below its pivot')
        result = compose(scene.nodes[uid]) @ result
        uid = scene.nodes[uid].parent
    return result


def prepare_front_gear(scene):
    """Return a detached closed scene with exact captured manual front endpoints.

    With no front rotation bindings, return an unchanged detached scene. Partial
    or ambiguous bindings raise ValueError rather than silently skipping them.
    """
    lg = _helpers()
    root = lg._root(scene)
    registry = scene.settings['fixed_wing'].get('landing_gear')
    if isinstance(registry, dict) and 'front' in registry:
        validate_front_gear(scene, registry['front'])
        return lg._detached(scene)
    rear_pivots = {a.get('pivot_id') for a in (registry or {}).get('assemblies', [])}
    sources = []
    for uid, node in scene.nodes.items():
        if uid in rear_pivots or node.mesh_id or 'rotation_pivot' not in node.settings:
            continue
        members = [child for child in lg._descendants(scene, uid) if scene.nodes[child].mesh_id]
        if not any(_token(scene.nodes[child]) for child in members):
            continue
        tokens = [_token(scene.nodes[child]) for child in members]
        if (len(tokens) == 2 and set(tokens) == {('gear', ''), ('wheel', '')}
                and node.settings['rotation_pivot'].get('axes') == ['X']):
            role = 'main'
        elif tokens == [('gear', '1')] and node.settings['rotation_pivot'].get('axes') == ['Z']:
            role = 'door'
        else:
            raise ValueError('Unexpected or incomplete user-bound front gear assembly')
        sources.append((uid, members, role))
    candidate = lg._detached(scene)
    if not sources:
        return candidate
    if len(sources) != 2 or {s[2] for s in sources} != {'main', 'door'}:
        raise ValueError('Expected one front main and one source door binding')
    if not isinstance(registry, dict):
        raise ValueError('Front gear requires the rear landing gear registry')
    source_ids = {s[0] for s in sources}
    if any(source_ids & set(lg._descendants(scene, uid)) for uid in source_ids):
        raise ValueError('Front gear pivots must not be nested')
    targets = [uid for uid, node in scene.nodes.items() if node.mesh_id and _token(node) == ('gear', '2')]
    if len(targets) != 1:
        raise ValueError('Expected one existing opposite front door mesh')
    right = targets[0]
    if lg._descendants(scene, right) or any(right in lg._descendants(scene, uid) for uid in source_ids):
        raise ValueError('Opposite front door is already bound or has children')
    worlds = lg._worlds(scene)
    root_world = worlds[root]
    if not np.allclose(worlds[right], root_world, atol=1e-7, rtol=1e-7):
        raise ValueError('Opposite front door differs from imported rest pose')
    reflection = root_world @ _H @ np.linalg.inv(root_world)
    assemblies = []
    for pivot, members, role in sorted(sources, key=lambda s: s[2] != 'main'):
        primary = next((uid for uid in members if _token(scene.nodes[uid]) == ('gear', '')), members[0])
        parent = scene.nodes[pivot].parent
        parent_world = worlds[parent] if parent else np.eye(4)
        base = np.linalg.solve(parent_world, root_world @ np.linalg.inv(_relative(scene, pivot, primary)))
        deployed = compose(scene.nodes[pivot]).copy()
        _, rotation, _ = lg._trs(base)
        _, end_rotation, _ = lg._trs(deployed)
        _, angle = lg._axis_angle(rotation.T @ end_rotation)
        if angle < 1e-8:
            raise ValueError('Front manual endpoint has no rotation')
        assembly = {'pivot_id': pivot, 'side': 'c' if role == 'main' else 'l',
                    'label': 'Front main strut' if role == 'main' else 'Front cover',
                    'members': list(members), 'axis': 'X' if role == 'main' else 'Z',
                    'base_local_matrix': base.tolist(), 'deployed_local_matrix': deployed.tolist(),
                    'motion_kind': 'manual_pose', 'deploy_degrees': math.degrees(angle),
                    'source_pivot_id': pivot, 'timing_role': role}
        assemblies.append(assembly)
        set_matrix(candidate.nodes[pivot], base)
    door = next(a for a in assemblies if a['timing_role'] == 'door')
    left = door['pivot_id']
    target = candidate.add_empty('LandingGear_Front_R_cover', root)
    target.settings['rotation_pivot'] = {'axes': ['Z'], 'purpose': 'landing_gear', 'bound': True}
    left_parent = scene.nodes[left].parent
    parent_world = worlds[left_parent] if left_parent else np.eye(4)
    right_base = np.linalg.solve(root_world, reflection @ parent_world @ np.asarray(door['base_local_matrix']) @ _H)
    right_endpoint = np.linalg.solve(root_world, reflection @ worlds[left] @ _H)
    set_matrix(target, right_base)
    # Reparent the existing baked opposite mesh from its original rest world.
    # Mirroring the already-open left mesh here would apply the motion twice.
    candidate.reparent(right, target.uuid, keep_world=True)
    assemblies.append(dict(door, pivot_id=target.uuid, side='r', members=[right],
                           base_local_matrix=right_base.tolist(),
                           deployed_local_matrix=right_endpoint.tolist(),
                           deploy_degrees=-door['deploy_degrees']))
    front = {'version': 1, 'mirror_plane': 'aircraft_local_x', 'assemblies': assemblies,
             'pairs': [{'source_pivot_id': left, 'target_pivot_id': target.uuid,
                        'member_pairs': [[door['members'][0], right]]}], 'added_members': []}
    candidate.settings['fixed_wing']['landing_gear']['front'] = front
    validate_front_gear(candidate, front)
    return candidate


def validate_front_gear(scene, front):
    """Validate front-only registry without calling the rear validator."""
    lg = _helpers()
    root = lg._root(scene)
    if not isinstance(front, dict) or front.get('version') != 1 or front.get('mirror_plane') != 'aircraft_local_x':
        raise ValueError('Invalid front gear configuration header')
    assemblies, pairs = front.get('assemblies'), front.get('pairs')
    if not isinstance(assemblies, list) or len(assemblies) != 3 or not isinstance(pairs, list) or len(pairs) != 1:
        raise ValueError('Expected three front assemblies and one door pair')
    if front.get('added_members') != []:
        raise ValueError('Front gear must reuse existing mesh members')
    worlds = lg._worlds(scene)
    root_world = worlds[root]
    mirror = root_world @ _H @ np.linalg.inv(root_world)
    by_side, pivots, claimed = {}, set(), set()
    for a in assemblies:
        if not isinstance(a, dict):
            raise ValueError('Invalid front gear assembly')
        pivot, side = a.get('pivot_id'), a.get('side')
        if pivot not in scene.nodes or pivot in pivots or side not in ('c', 'l', 'r') or side in by_side:
            raise ValueError('Missing or duplicate front pivot or side')
        node = scene.nodes[pivot]
        main = side == 'c'
        axis, role, label = ('X', 'main', 'Front main strut') if main else ('Z', 'door', 'Front cover')
        if (node.mesh_id or a.get('axis') != axis or node.settings.get('rotation_pivot', {}).get('axes') != [axis]
                or a.get('timing_role') != role or a.get('label') != label or a.get('motion_kind') != 'manual_pose'):
            raise ValueError('Invalid front gear axis or metadata')
        base = lg._matrix(a.get('base_local_matrix'), 'Front base')
        endpoint = lg._matrix(a.get('deployed_local_matrix'), 'Front manual endpoint')
        if not np.allclose(compose(node), base, atol=1e-7, rtol=1e-7):
            raise ValueError('Stale front base pose')
        _, _, scale = lg._trs(base)
        _, _, end_scale = lg._trs(endpoint)
        if np.any(scale * end_scale <= 0):
            raise ValueError('Front manual scale interpolation crosses zero')
        angle = a.get('deploy_degrees')
        if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(angle) or not 0 < abs(angle) <= 180:
            raise ValueError('Invalid front deploy angle')
        members = a.get('members')
        if not isinstance(members, list) or len(members) != (2 if main else 1) or len(set(members)) != len(members):
            raise ValueError('Invalid front member list')
        descendants = set(lg._descendants(scene, pivot))
        if {uid for uid in descendants if scene.nodes[uid].mesh_id} != set(members):
            raise ValueError('Front subtree differs from registered members')
        tokens = []
        for uid in members:
            if uid not in scene.nodes or uid in claimed or uid not in descendants:
                raise ValueError('Missing, duplicate or detached front member')
            member = scene.nodes[uid]
            if not member.mesh_id or member.mesh_id not in scene.meshes:
                raise ValueError('Missing front member mesh')
            tokens.append(_token(member))
            if not np.allclose(worlds[uid], root_world, atol=1e-6, rtol=1e-7):
                raise ValueError('Front member differs from imported closed rest pose')
            claimed.add(uid)
        expected = {('gear', ''), ('wheel', '')} if main else {('gear', '1' if side == 'l' else '2')}
        if set(tokens) != expected:
            raise ValueError('Mismatched front member token')
        by_side[side] = a
        pivots.add(pivot)
    main, left, right = (by_side[s] for s in ('c', 'l', 'r'))
    pair = pairs[0]
    if (not isinstance(pair, dict) or pair.get('source_pivot_id') != left['pivot_id']
            or pair.get('target_pivot_id') != right['pivot_id']
            or pair.get('member_pairs') != [[left['members'][0], right['members'][0]]]
            or main.get('source_pivot_id') != main['pivot_id']
            or left.get('source_pivot_id') != left['pivot_id']
            or right.get('source_pivot_id') != left['pivot_id']
            or scene.nodes[right['pivot_id']].parent != root
            or right['deploy_degrees'] != -left['deploy_degrees']):
        raise ValueError('Invalid front door pair metadata')
    for key in ('base_local_matrix', 'deployed_local_matrix'):
        frames = []
        for a in (left, right):
            parent = scene.nodes[a['pivot_id']].parent
            frames.append((worlds[parent] if parent else np.eye(4)) @ np.asarray(a[key]))
        if not np.allclose(frames[1], mirror @ frames[0] @ _H, atol=1e-6, rtol=1e-7):
            raise ValueError('Stale mirrored front door frame')
    if any(pivots & set(lg._descendants(scene, pivot)) for pivot in pivots):
        raise ValueError('Front gear pivots must not be nested')
    return front


def front_preview_matrices(scene, fraction):
    """Return front subtree absolute-world overrides on the shared rear clock."""
    lg = _helpers()
    try:
        fraction = float(fraction)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError('Gear fraction must be finite in [0, 1]') from exc
    if not math.isfinite(fraction) or not 0 <= fraction <= 1:
        raise ValueError('Gear fraction must be finite in [0, 1]')
    registry = scene.settings.get('fixed_wing', {}).get('landing_gear', {})
    if 'front' not in registry:
        return {}
    front = validate_front_gear(scene, registry['front'])
    local = {uid: compose(node) for uid, node in scene.nodes.items()}
    selected = set()
    for assembly in front['assemblies']:
        pivot = assembly['pivot_id']
        timing = {'label': 'Main strut' if assembly['timing_role'] == 'main' else 'Front cover'}
        progress = lg.assembly_progress(registry, timing, fraction)
        local[pivot] = lg._manual_local(np.asarray(assembly['base_local_matrix']),
                                        np.asarray(assembly['deployed_local_matrix']), progress)
        selected.add(pivot)
        selected.update(lg._descendants(scene, pivot))
    worlds = {}
    def visit(uid):
        if uid not in worlds:
            parent = scene.nodes[uid].parent
            worlds[uid] = visit(parent) @ local[uid] if parent else local[uid].copy()
        return worlds[uid]
    return {uid: visit(uid) for uid in selected}
