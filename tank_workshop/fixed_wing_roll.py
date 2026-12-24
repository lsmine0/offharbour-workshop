"""World-metre roll pivot and non-destructive fixed-wing preview.

Center is the visible world-vertex AABB midpoint, not object origins.
Positive roll means right roll (-Rz). No runtime native-offset conversion here.
"""
import math
import numpy as np


def is_model_visible(scene, uid):
    """Respect hidden ancestors; omit internal component contract faces."""
    seen = set()
    while uid is not None:
        if uid in seen or uid not in scene.nodes:
            raise ValueError('Invalid scene hierarchy')
        seen.add(uid)
        node = scene.nodes[uid]
        if not node.visible or node.settings.get('j5_internal_component_face'):
            return False
        uid = node.parent
    return True


def deployed_preview_matrices(scene, gear_fraction=1.0):
    """Unrolled absolute worlds; baked ground scenes retain their current pose."""
    fixed = scene.settings.get('fixed_wing', {})
    if fixed.get('landing_gear') is not None and 'j5_ground' not in scene.settings:
        from .landing_gear import preview_matrices as gear_preview
        return gear_preview(scene, gear_fraction)
    return {uid: scene.world_matrix(uid).copy() for uid in scene.nodes}


def geometric_center(scene, *, gear_fraction=1.0):
    """Visible whole-model world AABB center; ignore empties and <=0.1mm faces.

    Bounds use transformed vertices, avoiding inflated transformed local AABBs.
    """
    worlds = deployed_preview_matrices(scene, gear_fraction)
    lows, highs = [], []
    for uid, node in scene.nodes.items():
        if not node.mesh_id or not is_model_visible(scene, uid):
            continue
        positions = np.asarray(scene.meshes[node.mesh_id].positions, dtype=float)
        if positions.size == 0:
            continue
        points = positions @ worlds[uid][:3, :3].T + worlds[uid][:3, 3]
        points = points[np.isfinite(points).all(axis=1)]
        if not len(points):
            continue
        lo, hi = points.min(axis=0), points.max(axis=0)
        if np.max(hi - lo) <= 1e-4:
            continue
        lows.append(lo); highs.append(hi)
    if not lows:
        raise ValueError('Roll pivot requires visible model geometry')
    return ((np.min(lows, axis=0) + np.max(highs, axis=0)) / 2.).tolist()


def default_config(scene):
    """Fresh JSON settings; pivot is world metres, never a native offset."""
    return {'version': 1, 'pivot': geometric_center(scene), 'roll_rate': 60.0}


def validate_config(config):
    """Normalize version-1 settings without retaining mutable aliases."""
    if not isinstance(config, dict) or config.get('version') != 1:
        raise ValueError('Expected roll pivot configuration version 1')
    pivot = np.asarray(config.get('pivot'), dtype=float)
    rate = float(config.get('roll_rate', 60.))
    if pivot.shape != (3,) or not np.isfinite(pivot).all():
        raise ValueError('Roll pivot must contain three finite world coordinates')
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError('Roll rate must be finite and positive')
    return {'version': 1, 'pivot': pivot.tolist(), 'roll_rate': rate}


def roll_matrix(pivot, degrees):
    """T(pivot) @ Rz(-degrees) @ T(-pivot), in column-vector world metres."""
    pivot = np.asarray(pivot, dtype=float)
    degrees = float(degrees)
    if pivot.shape != (3,) or not np.isfinite(pivot).all() or not math.isfinite(degrees):
        raise ValueError('Expected finite pivot and roll angle')
    angle = math.radians(-degrees)
    c, s = math.cos(angle), math.sin(angle)
    result = np.eye(4)
    result[:2, :2] = [[c, -s], [s, c]]
    result[:3, 3] = pivot - result[:3, :3] @ pivot
    return result


def preview_matrices(scene, pivot, degrees, *, gear_fraction=1.0):
    """Rolled absolute worlds; leave nodes, meshes, and gear settings untouched."""
    roll = roll_matrix(pivot, degrees)
    return {uid: roll @ world for uid, world in
            deployed_preview_matrices(scene, gear_fraction).items()}
