"""Deterministic CPU procedural sail cloth for workshop previews (y-up, metres).

This is a geometric billow/flutter model, not an integrated physical cloth solver.
No renderer, Qt, model-file, or scene mutation is performed. See SailBinding.from_mesh
and SailCloth.sample. Binding triangles and optional UVs are retained unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import itertools
import math

import numpy as np


def _readonly(value, dtype=None):
    """Own immutable bytes, rather than only a reversibly disabled write flag."""
    array = np.ascontiguousarray(value, dtype=dtype)
    return np.frombuffer(array.tobytes(), dtype=array.dtype).reshape(array.shape)


def _weld(points, tolerance):
    # Spatial hash + adjacent cells, including seams straddling a cell boundary.
    origins = points.min(axis=0)
    cells = np.floor((points - origins) / tolerance)
    if np.max(cells) > 2 ** 52:
        raise ValueError('weld_tolerance is too small for this mesh extent')
    cells = cells.astype(np.int64)
    parents = list(range(len(points)))
    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index
    buckets = {}
    neighbors = tuple(itertools.product((-1, 0, 1), repeat=3))
    for index, cell in enumerate(cells):
        key = tuple(cell)
        for delta in neighbors:
            for other in buckets.get(tuple(cell + delta), ()):
                if np.linalg.norm(points[index] - points[other]) <= tolerance:
                    a, b = root(index), root(other)
                    if a != b:
                        parents[max(a, b)] = min(a, b)
        buckets.setdefault(key, []).append(index)
    roots = np.array([root(i) for i in range(len(points))])
    unique, inverse = np.unique(roots, return_inverse=True)
    return points[unique].copy(), inverse


def _upper_pins(points, triangles, coordinate, tolerance):
    counts = {}
    for tri in triangles:
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            if a != b:
                edge = tuple(sorted((int(a), int(b))))
                counts[edge] = counts.get(edge, 0) + 1
    edges = [edge for edge, count in counts.items() if count == 1]
    upper = np.full(len(points), -np.inf)
    for a, b in edges:
        left, right = coordinate[a], coordinate[b]
        if abs(right - left) <= tolerance:
            hit = np.abs(coordinate - left) <= tolerance
            upper[hit] = np.maximum(upper[hit], max(points[a, 1], points[b, 1]))
        else:
            t = (coordinate - left) / (right - left)
            hit = (t >= -1e-10) & (t <= 1 + 1e-10)
            height = points[a, 1] + np.clip(t, 0, 1) * (points[b, 1] - points[a, 1])
            upper[hit] = np.maximum(upper[hit], height[hit])
    if not edges:
        # Triangle-free point sets get a conservative horizontal upper yard.
        return points[:, 1] >= points[:, 1].max() - tolerance
    return points[:, 1] >= upper - tolerance


def _transverse_top_pins(points, triangles, tolerance):
    """Select only the upper yard boundary on transverse square sails.

    The old upper-envelope tolerance could include lower corner boundary
    vertices on wide, triangulated square sails. Those vertices then stayed
    fixed while the rest furled, producing stretched corners. Boundary edges
    are used here and the bottom boundary is excluded by a height-relative
    upper-yard band.
    """
    counts = {}
    for tri in triangles:
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            if a != b:
                edge = tuple(sorted((int(a), int(b))))
                counts[edge] = counts.get(edge, 0) + 1
    boundary = np.zeros(len(points), dtype=bool)
    for edge, count in counts.items():
        if count == 1:
            boundary[list(edge)] = True
    if not boundary.any():
        boundary[:] = True
    y = points[:, 1]
    height = float(y.max() - y.min())
    band = max(float(tolerance) * 4.0, height * 0.04)
    pins = boundary & (y >= y.max() - band)
    if pins.sum() < 2:
        pins = boundary & (y >= y.max() - max(float(tolerance) * 4.0, height * 0.08))
    if pins.sum() < 2:
        pins = boundary & (y >= y.max() - max(float(tolerance) * 4.0, height * 0.15))
    if not pins.any():
        raise ValueError('transverse sail has no upper yard boundary')
    return pins


def _normals(positions, triangles, weld_ids, group_count, fallback):
    area = np.zeros((group_count, 3), dtype=np.float64)
    if len(triangles):
        corners = positions[triangles]
        face = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        for corner in range(3):
            np.add.at(area, weld_ids[triangles[:, corner]], face)
    length = np.linalg.norm(area, axis=1)
    valid = length > 1e-14
    area[valid] /= length[valid, None]
    area[~valid] = fallback
    return area[weld_ids]


def _pressure_row_coordinate(coordinate, depth, triangles, tolerance):
    """Horizontal fraction inside the actual cloth cross-section at each depth.

    Intersect topology edges with depth rows so widening or skewed trapezoids
    use their own row centres instead of the whole mesh bounding box centre.
    Interior edges do not alter the outer min/max envelope.
    """
    lo = np.full(len(depth), np.inf)
    hi = np.full(len(depth), -np.inf)
    edges = set()
    for a, b, c in triangles:
        edges.update((tuple(sorted((int(a), int(b)))),
                      tuple(sorted((int(b), int(c)))),
                      tuple(sorted((int(c), int(a))))))
    for a, b in edges:
        da, db = depth[a], depth[b]
        if abs(db - da) <= tolerance:
            hit = np.abs(depth - da) <= tolerance
            lo[hit] = np.minimum(lo[hit], min(coordinate[a], coordinate[b]))
            hi[hit] = np.maximum(hi[hit], max(coordinate[a], coordinate[b]))
        else:
            t = (depth - da) / (db - da)
            hit = (t >= -1e-10) & (t <= 1. + 1e-10)
            x = coordinate[a] + np.clip(t[hit], 0., 1.) * (coordinate[b] - coordinate[a])
            lo[hit] = np.minimum(lo[hit], x)
            hi[hit] = np.maximum(hi[hit], x)
    valid = np.isfinite(lo) & np.isfinite(hi) & ((hi - lo) > tolerance)
    result = np.full(len(depth), .5)
    result[valid] = (coordinate[valid] - lo[valid]) / (hi[valid] - lo[valid])
    return np.clip(result, 0., 1.)


@dataclass(frozen=True, eq=False)
class SailBinding:
    """Immutable per-sail world-rest geometry; construct with ``from_mesh``.

    Explicit top_anchor_mask is preferred for authored yards, diagonal stays and
    non-manifold geometry. Auto pins follow the boundary upper envelope along
    the dominant horizontal sail axis, including a sloped triangular jib edge.
    Duplicated coincident vertices share displacement and smoothed normals;
    their original indices/UV splits remain intact.
    """
    sail_id: str
    rest_positions: np.ndarray
    triangles: np.ndarray
    top_anchor_mask: np.ndarray
    uvs: np.ndarray | None
    weld_ids: np.ndarray
    _points: np.ndarray
    _yard: np.ndarray
    _depth: np.ndarray
    _coordinate: np.ndarray
    _pressure_u: np.ndarray
    _horizontal: np.ndarray
    _normal: np.ndarray
    _height: float
    _phase: float

    @classmethod
    def from_mesh(cls, sail_id, rest_positions, triangles, top_anchor_mask=None,
                  uvs=None, *, weld_tolerance=1e-6, sail_kind=None):
        if not isinstance(sail_id, str) or not sail_id:
            raise ValueError('sail_id must be a nonempty stable string')
        if not math.isfinite(weld_tolerance) or weld_tolerance <= 0:
            raise ValueError('weld_tolerance must be finite and positive')
        positions = np.array(rest_positions, dtype=np.float64, copy=True)
        if positions.ndim != 2 or positions.shape[1:] != (3,) or len(positions) < 3:
            raise ValueError('rest_positions must be N x 3 with N >= 3')
        if not np.isfinite(positions).all():
            raise ValueError('rest_positions must be finite')
        raw = np.asarray(triangles)
        if raw.ndim != 2 or raw.shape[1:] != (3,):
            raise ValueError('triangles must be M x 3 (empty shape (0,3) is valid)')
        if not np.issubdtype(raw.dtype, np.integer) or np.issubdtype(raw.dtype, np.bool_):
            raise ValueError('triangle indices must be integers')
        if raw.size and (raw.min() < 0 or raw.max() >= len(positions)):
            raise ValueError('triangle index outside vertex array')
        indices = raw.astype(np.int64, copy=True)
        texture = None
        if uvs is not None:
            texture = np.array(uvs, dtype=np.float64, copy=True)
            if texture.shape != (len(positions), 2) or not np.isfinite(texture).all():
                raise ValueError('uvs must be finite N x 2')
        points, ids = _weld(positions, float(weld_tolerance))
        if len(points) < 3:
            raise ValueError('at least three distinct rest positions are required')
        horizontal_points = points[:, (0, 2)] - points[:, (0, 2)].mean(axis=0)
        _, vectors = np.linalg.eigh(horizontal_points.T @ horizontal_points)
        axis2 = vectors[:, -1]
        if axis2[np.argmax(np.abs(axis2))] < 0:
            axis2 = -axis2
        horizontal = np.array((axis2[0], 0.0, axis2[1]))
        coordinate = points @ horizontal
        tolerance = max(weld_tolerance * 2, np.ptp(points, axis=0).max() * 1e-8)
        is_transverse = sail_kind is not None and 'transverse' in str(sail_kind).lower()
        if is_transverse:
            if top_anchor_mask is None:
                pins = _transverse_top_pins(points, ids[indices], tolerance)
            else:
                mask = np.asarray(top_anchor_mask)
                if mask.shape != (len(positions),) or mask.dtype != np.bool_:
                    raise ValueError('top_anchor_mask must be a boolean N array')
                pins = np.zeros(len(points), dtype=bool)
                np.logical_or.at(pins, ids, mask)
                # Keep only the authored upper-yard band. This removes stale
                # lower-corner pins without inventing new rigging anchors.
                band = max(0.025, float(np.ptp(points, axis=0)[1]) * 0.01)
                pins &= points[:, 1] >= points[:, 1].max() - band
        elif top_anchor_mask is None:
            pins = _upper_pins(points, ids[indices], coordinate, tolerance)
        else:
            mask = np.asarray(top_anchor_mask)
            if mask.shape != (len(positions),) or mask.dtype != np.bool_:
                raise ValueError('top_anchor_mask must be a boolean N array')
            pins = np.zeros(len(points), dtype=bool)
            np.logical_or.at(pins, ids, mask)
        if not pins.any():
            raise ValueError('at least one top anchor is required')
        # Choose the uppermost anchor if multiple anchors share a column.
        anchor_indices = np.flatnonzero(pins)
        order = sorted(anchor_indices, key=lambda i: (coordinate[i], -points[i, 1]))
        columns, selected = [], []
        for i in order:
            if not columns or coordinate[i] - columns[-1] > tolerance:
                columns.append(coordinate[i]); selected.append(i)
        yard = np.column_stack([np.interp(coordinate, columns, points[selected, j]) for j in range(3)])
        depth = yard[:, 1] - points[:, 1]
        if np.any(depth < -tolerance):
            raise ValueError('top anchors must form an upper envelope above the sail')
        depth = np.maximum(depth, 0)
        height = float(depth.max())
        if height <= tolerance:
            raise ValueError('sail needs vertical hanging extent below its anchors')
        normal = np.cross(horizontal, (0., 1., 0.))
        if len(indices):
            corners = positions[indices]
            orientation = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]).sum(axis=0)
            if np.dot(normal, orientation) < 0:
                normal = -normal
        phase = int.from_bytes(hashlib.sha256(sail_id.encode('utf-8')).digest()[:8], 'big') / float(2 ** 64) * math.tau
        return cls(sail_id, _readonly(positions), _readonly(indices), _readonly(pins[ids]),
                   None if texture is None else _readonly(texture), _readonly(ids),
                   _readonly(points), _readonly(yard), _readonly(depth), _readonly(coordinate),
                   _readonly(_pressure_row_coordinate(coordinate, depth, ids[indices], tolerance)),
                   _readonly(horizontal), _readonly(normal), height, phase)


@dataclass(frozen=True, eq=False)
class SailComponent:
    """A connected sheet remap; unused input vertices are omitted."""
    vertex_indices: np.ndarray
    triangle_indices: np.ndarray
    triangles: np.ndarray


def split_connected_sails(positions, triangles, *, weld_tolerance=1e-6):
    """Return independent sheets connected through welded triangle vertices.

    Components are ordered by minimum original vertex index. UV-split duplicate
    vertices remain distinct in the output remap, but join the same component.
    Empty (0,3) triangles return (). Point-only/unused vertices are ignored.
    A mesh with several sail sheets must be split BEFORE creating bindings so
    each sheet has its own yard, deployment front and deterministic phase.
    """
    points = np.asarray(positions, dtype=np.float64)
    raw = np.asarray(triangles)
    if points.ndim != 2 or points.shape[1:] != (3,) or not np.isfinite(points).all():
        raise ValueError('positions must be finite N x 3')
    if (raw.ndim != 2 or raw.shape[1:] != (3,) or
            not np.issubdtype(raw.dtype, np.integer) or np.issubdtype(raw.dtype, np.bool_)):
        raise ValueError('triangles must be integer M x 3')
    if not math.isfinite(weld_tolerance) or weld_tolerance <= 0:
        raise ValueError('weld_tolerance must be finite and positive')
    if raw.size and (raw.min() < 0 or raw.max() >= len(points)):
        raise ValueError('triangle index outside vertex array')
    if not len(raw):
        return ()
    _, weld_ids = _weld(points, weld_tolerance)
    parents = np.arange(int(weld_ids.max()) + 1)
    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return int(i)
    for triangle in weld_ids[raw]:
        a = root(triangle[0])
        for i in triangle[1:]:
            b = root(i)
            if a != b:
                parents[max(a, b)] = min(a, b)
                a = min(a, b)
    groups = {}
    for index, triangle in enumerate(raw):
        groups.setdefault(root(weld_ids[triangle[0]]), []).append(index)
    output = []
    for rows in groups.values():
        selected = raw[rows]
        vertices, local = np.unique(selected, return_inverse=True)
        output.append(SailComponent(_readonly(vertices, np.int64), _readonly(rows, np.int64),
                                    _readonly(local.reshape(-1, 3), np.int64)))
    return tuple(sorted(output, key=lambda component: int(component.vertex_indices[0])))


@dataclass(frozen=True)
class SailClothConfig:
    """Metre/second defaults for ship-sized sails, not model centimetres.

    amplitudes are metres; frequency_hz is cycles/sec. Billow and flutter scale
    down automatically for sails shorter than 6m. Bundle radius is capped at 3%
    of sail height. All values are finite and nonnegative.
    """
    billow_m: float = 0.65
    billow_ratio: float = 0.65
    flutter_m: float = 0.12
    bundle_radius_m: float = 0.10
    frequency_hz: float = 0.7

    def __post_init__(self):
        for name in ('billow_m', 'billow_ratio', 'flutter_m', 'bundle_radius_m', 'frequency_hz'):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise ValueError(name + ' must be finite and nonnegative')


@dataclass(frozen=True, eq=False)
class SailFrame:
    positions: np.ndarray
    normals: np.ndarray
    progress: float


class SailCloth:
    """Stateless random-access procedural cloth; repeated inputs are identical.

    progress 0 = folded bundle on upper yard, 1 = completely deployed. The
    deployment front travels DOWN from the yard; remaining cloth gathers in
    nonflat folds at that front. Furl reverses the same path UP. No time stepping
    or previous-frame state is required. Wind is a finite world velocity vector.
    """
    def __init__(self, binding: SailBinding, config: SailClothConfig | None = None):
        if not isinstance(binding, SailBinding):
            raise TypeError('binding must be SailBinding')
        if config is not None and not isinstance(config, SailClothConfig):
            raise TypeError('config must be SailClothConfig')
        self.binding = binding
        self.config = config if config is not None else SailClothConfig()

    def sample(self, time_s, progress=1.0, wind=(0.0, 0.0, 6.0)):
        time_s, progress = float(time_s), float(progress)
        wind = np.asarray(wind, dtype=np.float64)
        if not math.isfinite(time_s) or not math.isfinite(progress) or not 0 <= progress <= 1:
            raise ValueError('time must be finite and progress must lie in [0,1]')
        if wind.shape != (3,) or not np.isfinite(wind).all():
            raise ValueError('wind must be a finite world vector of length 3')
        b, c = self.binding, self.config
        d, height = b._depth, b._height
        visible = np.minimum(d, progress * height)
        ratio = np.divide(visible, d, out=np.ones_like(d), where=d > 1e-14)
        positions = b._yard + ratio[:, None] * (b._points - b._yard)
        u = (b._coordinate - b._coordinate.min()) / max(float(np.ptp(b._coordinate)), 1e-12)
        v = d / height
        phase = b._phase
        # Remaining cloth is concertina folded in horizontal cross-sections,
        # leaving vertical positions monotone for every deployment progress.
        remaining = np.maximum(d - progress * height, 0) / height
        radius = min(c.bundle_radius_m, height * 0.03)
        folds = np.sin(remaining * math.tau * 7 + phase) - math.sin(phase)
        crossfolds = np.cos(remaining * math.tau * 5 + phase) - math.cos(phase)
        fold_weight = np.minimum(remaining * 12, 1) * np.minimum(v * 12, 1)
        positions += radius * fold_weight[:, None] * (folds[:, None] * b._normal + 0.45 * crossfolds[:, None] * b._horizontal)
        # A thin downward material stack gives the gathered bundle real 3D
        # thickness, including a perfectly horizontal yard. Its derivative
        # versus progress is +radius while front travel is -height, so every
        # vertex still moves monotonically down as the sail deploys.
        positions[:, 1] -= radius * remaining
        # Wind motion is horizontal: no upside-down rollout or upper-yard drift.
        speed = float(np.linalg.norm(wind))
        if not math.isfinite(speed):
            raise ValueError('wind magnitude is too large')
        wind_strength = speed / (speed + 5.)
        pressure = float(np.dot(wind, b._normal)) / (speed + 5.)
        scale = min(height / 6., 1.)
        free = v ** 0.85 * progress ** 1.4
        exposed = (d <= progress * height + 1e-12).astype(float)
        free *= 0.15 + 0.85 * exposed
        # Scale billow by sail span: a 20 m sail visibly bellies by metres,
        # while small test sails retain the legacy metre floor.
        span = max(float(np.ptp(b._coordinate)), height)
        billow_amplitude = max(c.billow_m, c.billow_ratio * span)
        # Bounded phases retain stability during long preview sessions.
        clock = math.remainder(time_s, 100000.) * math.tau * c.frequency_hz
        wave = (0.55 * np.sin(clock + phase + 8 * u + 5 * v)
                + 0.30 * np.sin(1.73 * clock + 1.9 * phase - 13 * u + 11 * v)
                + 0.15 * np.sin(2.47 * clock - phase + 23 * u + 7 * v))
        # Pressure and flutter have different supports: the pressure dome is
        # centred, while flutter remains stronger toward the loose lower edge.
        # Multiplying pressure by v**.85 displaced its peak into the lower body.
        pressure_v = np.clip(v / max(progress, 1e-12), 0., 1.)
        body_profile = np.sin(np.pi * pressure_v)
        along = 0.35 + 0.65 * np.sin(np.pi * b._pressure_u)
        # .72 preserves the previous strong profile's ~.715 peak amplitude.
        billow = (.72 * billow_amplitude * pressure * body_profile * along
                  * progress ** 1.4 * exposed)
        flutter = c.flutter_m * wind_strength * wave
        positions += (scale * (billow + free * flutter))[:, None] * b._normal
        positions += (scale * free * c.flutter_m * 0.25 * wind_strength * np.sin(1.31 * clock + phase + v * 17))[:, None] * b._horizontal
        # Preserve UV split rest offsets. Exact coincident seams stay exact;
        # near-coincident seams retain only their sub-tolerance authored offsets.
        result = positions[b.weld_ids] + ratio[b.weld_ids, None] * (b.rest_positions - b._points[b.weld_ids])
        result[b.top_anchor_mask] = b.rest_positions[b.top_anchor_mask]
        if progress == 1.0 and speed == 0.0:
            result = np.array(b.rest_positions, copy=True)
        normals = _normals(result, b.triangles, b.weld_ids, len(b._points), b._normal)
        if not np.isfinite(result).all() or not np.isfinite(normals).all():
            raise ValueError('deformation overflow; use metre-scale finite geometry/configuration')
        return SailFrame(_readonly(result), _readonly(normals), progress)
