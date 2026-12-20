"""Detached object-level mirror transforms and world-space preview deltas."""
from copy import deepcopy

import numpy as np

from .core import Scene, compose, set_matrix

__all__ = ['build_mirror_candidate', 'mirror_preview_transforms']


def _worlds(scene):
    result = {}
    try:
        for uid in scene.nodes:
            matrix = np.asarray(scene.world_matrix(uid), dtype=float)
            if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
                raise ValueError('Mirror object transform contains non-finite values.')
            result[uid] = matrix
    except (KeyError, RecursionError) as exc:
        raise ValueError('Mirror object parent-child hierarchy is invalid.') from exc
    return result


def _axes(axes):
    try:
        values = list(axes)
    except TypeError as exc:
        raise ValueError('Mirror axis must be a subset of X, Y, Z.') from exc
    if any(not isinstance(axis, str) or axis.upper() not in ('X', 'Y', 'Z')
           for axis in values):
        raise ValueError('Mirror axis must be a subset of X, Y, Z.')
    return {axis.upper() for axis in values}


def _different(left, right):
    return not np.allclose(left, right, atol=1e-10, rtol=1e-10)


def _strip_native(candidate, affected):
    """Keep source provenance while opting into transformed-mesh export."""
    for settings in [candidate.settings] + [candidate.nodes[uid].settings for uid in affected]:
        keys = [key for key in ('native_reference', 'native_parts') if key in settings]
        if keys:
            backup = settings.setdefault('mirror_native_origin', {})
            for key in keys:
                backup.setdefault(key, deepcopy(settings[key]))
                del settings[key]


def build_mirror_candidate(scene, node_ids, axes, *, pivot='median', active_id=None,
                           space='world') -> Scene:
    """Return an independent scene with selected root subtrees mirrored once.

    axes: case-insensitive X/Y/Z iterable; 'XY' also works. pivot: median of
    selected root origins, active object's original world origin, or world.
    Local space requires active_id and an orthogonal normalized world basis.
    Unrepresentable local TRS/shear raises ValueError atomically. Empty axes or
    selection returns a detached unchanged scene. UUIDs and hierarchy survive.
    """
    axes = _axes(axes)
    if pivot not in ('median', 'active', 'world'):
        raise ValueError('Mirror pivot must be median, active or world.')
    if space not in ('world', 'local'):
        raise ValueError('Mirror coordinate space must be world or local.')
    try:
        selected = set(node_ids)
    except TypeError as exc:
        raise ValueError('Mirror object list is invalid.') from exc
    if any(uid not in scene.nodes for uid in selected):
        raise ValueError('Mirror object does not exist.')
    if active_id is not None and active_id not in scene.nodes:
        raise ValueError('Mirror active object does not exist.')
    worlds = _worlds(scene)
    candidate = deepcopy(scene)
    if not axes or not selected:
        return candidate
    if (pivot == 'active' or space == 'local') and active_id is None:
        raise ValueError('Active pivot or local-coordinate mirror requires an active object.')
    roots = []
    affected = set()
    for uid in scene.nodes:
        parent = scene.nodes[uid].parent
        if uid in selected:
            while parent is not None and parent not in selected:
                parent = scene.nodes[parent].parent
            if parent is None:
                roots.append(uid)
        ancestor = uid
        while ancestor is not None and ancestor not in selected:
            ancestor = scene.nodes[ancestor].parent
        if ancestor is not None:
            affected.add(uid)
    origin = (np.zeros(3) if pivot == 'world' else
              worlds[active_id][:3, 3] if pivot == 'active' else
              np.mean([worlds[uid][:3, 3] for uid in roots], axis=0))
    basis = np.eye(3)
    if space == 'local':
        basis = worlds[active_id][:3, :3].copy()
        lengths = np.linalg.norm(basis, axis=0)
        if np.any(lengths < 1e-10):
            raise ValueError('Local mirror coordinate axis contains zero scale.')
        basis /= lengths
        if not np.allclose(basis.T @ basis, np.eye(3), atol=1e-6, rtol=0):
            raise ValueError('Active object world coordinate axis has shear; please unify parent scale first.')
    linear = basis @ np.diag([-1. if axis in axes else 1. for axis in 'XYZ']) @ basis.T
    reflection = np.eye(4)
    reflection[:3, :3] = linear
    reflection[:3, 3] = origin - linear @ origin
    if not np.isfinite(reflection).all():
        raise ValueError('Mirror pivot or coordinate axis contains non-finite values.')
    try:
        for uid in roots:
            node = candidate.nodes[uid]
            world = reflection @ worlds[uid]
            local = np.linalg.solve(worlds[node.parent], world) if node.parent else world
            if _different(compose(node), local):
                set_matrix(node, local)
                if _different(compose(node), local):
                    raise ValueError('Mirror matrix decomposition has error.')
    except (ValueError, np.linalg.LinAlgError) as exc:
        raise ValueError('Mirror transform produces shear or zero scale; please unify parent scale first.' + str(exc)) from exc
    candidate_worlds = _worlds(candidate)
    if any(candidate.nodes[uid].mesh_id and _different(worlds[uid], candidate_worlds[uid])
           for uid in affected):
        _strip_native(candidate, affected)
    return candidate


def mirror_preview_transforms(scene, candidate):
    """Return changed-only UUID -> delta, including unselected descendants.

    delta @ original world equals candidate world. Both scenes need identical
    UUID sets. The returned matrices are independent of both scenes.
    """
    if scene.nodes.keys() != candidate.nodes.keys():
        raise ValueError('Mirror preview object set is inconsistent before and after.')
    original, mirrored = _worlds(scene), _worlds(candidate)
    result = {}
    for uid, before in original.items():
        if _different(before, mirrored[uid]):
            try:
                result[uid] = np.linalg.solve(before.T, mirrored[uid].T).T
            except np.linalg.LinAlgError as exc:
                raise ValueError('Mirror preview object contains zero scale.') from exc
    return result
