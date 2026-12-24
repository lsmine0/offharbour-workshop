"""Rigid fixed-wing airbrake articulation shared by Workshop and native export."""
from copy import deepcopy
import math
import numpy as np
from .core import compose


def config(scene):
    return deepcopy(scene.settings.get('fixed_wing', {}).get('airbrake_animation', {}))


def interpolate_rigid(closed, opened, fraction):
    """Shortest-arc SO(3) interpolation; no matrix lerp or geometry scaling."""
    t = float(fraction)
    if not math.isfinite(t):
        raise ValueError('Expected finite animation fraction')
    t = max(0., min(1., t))
    a, b = np.asarray(closed, float), np.asarray(opened, float)
    for m in (a, b):
        if (m.shape != (4, 4) or not np.isfinite(m).all() or
                not np.allclose(m[3], (0, 0, 0, 1), atol=1e-7) or
                not np.allclose(m[:3, :3].T @ m[:3, :3], np.eye(3), atol=1e-6) or
                not np.isclose(np.linalg.det(m[:3, :3]), 1., atol=1e-6)):
            raise ValueError('Airbrake endpoint must be a rigid transform')
    if t == 0.: return a.copy()
    if t == 1.: return b.copy()
    delta = a[:3, :3].T @ b[:3, :3]
    angle = math.acos(float(np.clip((np.trace(delta)-1.)/2., -1., 1.)))
    rotation = np.eye(3)
    if angle > 1e-10:
        if math.pi-angle < 1e-6:
            eigenvalues, eigenvectors = np.linalg.eigh((delta+delta.T)/2.)
            axis = eigenvectors[:, int(np.argmax(eigenvalues))]
        else:
            axis = np.array((delta[2, 1]-delta[1, 2], delta[0, 2]-delta[2, 0], delta[1, 0]-delta[0, 1]))
        axis /= np.linalg.norm(axis)
        x, y, z = axis
        skew = np.array(((0., -z, y), (z, 0., -x), (-y, x, 0.)))
        rotation += math.sin(angle*t)*skew + (1.-math.cos(angle*t))*(skew@skew)
    result = np.eye(4)
    result[:3, :3] = a[:3, :3] @ rotation
    result[:3, 3] = a[:3, 3] + (b[:3, 3]-a[:3, 3])*t
    return result


def sequence_inner_start(sequence):
    """Convert an outer-lid deployment threshold into the master timeline."""
    if 'inner_start_outer_fraction' not in sequence:
        return float(sequence.get('inner_start_fraction', .55))
    threshold = float(sequence['inner_start_outer_fraction'])
    if not 0. <= threshold < 1.:
        raise ValueError('Outer-lid start threshold must be in [0, 1)')
    low, high = 0., 1.
    for _ in range(40):
        middle = (low+high)/2.
        if middle*middle*(3.-2.*middle) < threshold: low = middle
        else: high = middle
    return float(sequence.get('outer_end_fraction', .45))*(low+high)/2.


def track_fraction(data, track, fraction):
    """Internal links start at the captured outer-lid opening threshold."""
    t = float(fraction)
    if not math.isfinite(t): raise ValueError('Expected finite animation fraction')
    t = max(0., min(1., t))
    sequence = data.get('sequence')
    if not sequence: return t
    end = float(sequence.get('outer_end_fraction', .45))
    start = sequence_inner_start(sequence)
    if not 0. < end <= 1. or not 0. <= start < 1.:
        raise ValueError('Airbrake sequence requires outer end in (0, 1] and inner start in [0, 1)')
    group = track.get('group_id')
    if group == 'outer': value = max(0., min(1., t/end))
    elif group == 'inner': value = max(0., min(1., (t-start)/(1.-start)))
    else: raise ValueError('Sequenced airbrake track must be outer or inner')
    return value*value*(3.-2.*value)


def preview_worlds(scene, fraction):
    """Evaluate local hinge tracks recursively without mutating the scene."""
    data = config(scene)
    if not data: return {}
    tracks = {item['node_id']: item for item in data.get('tracks', [])}
    if not tracks:
        # Read older captures with rigid interpolation; current projects use hinges.
        result = {}
        names = {n.name: n for n in scene.nodes.values()}
        for group in data.get('groups', []):
            for name in group.get('left_nodes', []) + group.get('right_nodes', []):
                n = names.get(name)
                if n is None: raise ValueError('Missing airbrake member: ' + name)
                binding = n.settings.get('airbrake_binding', {})
                closed = binding.get('closed_world', scene.world_matrix(n.uuid))
                result[n.uuid] = interpolate_rigid(closed, binding.get('open_world', closed), fraction)
        return result
    affected, worlds, visiting = set(), {}, set()
    def evaluate(uid):
        if uid in worlds: return worlds[uid]
        if uid in visiting: raise ValueError('Airbrake hierarchy contains a cycle')
        visiting.add(uid)
        n = scene.nodes[uid]
        parent = evaluate(n.parent) if n.parent else np.eye(4)
        if uid in tracks:
            track = tracks[uid]
            if track.get('parent_id') != n.parent:
                raise ValueError('Airbrake hinge parent changed; recapture endpoints')
            local = interpolate_rigid(track['closed_local'], track['open_local'], track_fraction(data, track, fraction))
        else: local = compose(n)
        worlds[uid] = parent @ local
        if uid in tracks or n.parent in affected: affected.add(uid)
        visiting.remove(uid)
        return worlds[uid]
    for uid in scene.nodes: evaluate(uid)
    return {uid: worlds[uid] for uid in scene.nodes if uid in affected}


def preview_deltas(scene, base_world, fraction):
    return {uid: world @ np.linalg.inv(base_world[uid]) for uid, world in
            preview_worlds(scene, fraction).items() if uid in base_world}
