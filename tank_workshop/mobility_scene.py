"""Low-poly 3D road scene for the mobility stage.

The assembled tank's real track and wheel meshes receive the same integrated
travel distance; this module supplies and scrolls roadside geometry (ground,
asphalt, lane dashes, trees, houses). Geometry is baked once per item and only
the item matrix moves, so scenery vertex buffers stay valid across frames. This
is a preview approximation, not a native Havok simulation.
"""
from __future__ import annotations

import math

import numpy as np

TRACK = 320.0                 # metres of looping road
SCROLL_SPAN = TRACK           # one scroll period for every scrolling prop
ROAD_HALF_WIDTH = 4.6
GROUND_SIZE = 260.0
DASH_LENGTH = 3.4
DASH_SPACING = 11.0
ITEM_PREFIX = 'mobility_scene_'

ASPHALT = (.150, .158, .166)
VERGE = (.245, .300, .190)
GRASS = (.205, .262, .165)
PAINT = (.880, .875, .820)
TRUNK = (.260, .195, .130)
FOLIAGE = (.176, .330, .180)
FOLIAGE_DARK = (.146, .278, .160)
WALL = (.560, .520, .450)
WALL_ALT = (.470, .450, .410)
ROOF = (.330, .205, .170)
POST = (.720, .700, .640)


def _tri_mesh(triangles):
    """Flat-shaded mesh from a triangle list: (positions, normals, uvs, indices)."""
    vertices = np.asarray(triangles, dtype=float).reshape(-1, 3)
    normals = np.zeros_like(vertices)
    for start in range(0, len(vertices), 3):
        a, b, c = vertices[start], vertices[start + 1], vertices[start + 2]
        normal = np.cross(b - a, c - a)
        length = float(np.linalg.norm(normal))
        normal = normal / length if length > 1e-12 else np.array([0.0, 1.0, 0.0])
        normals[start:start + 3] = normal
    uvs = np.zeros((len(vertices), 2), dtype=float)
    indices = np.arange(len(vertices), dtype=int).reshape(-1, 3)
    return vertices, normals, uvs, indices


def _box(width, height, depth, y=0.0):
    """Axis-aligned box centred in XZ, sitting on ``y``."""
    x, z = width / 2.0, depth / 2.0
    top, bottom = y + height, y
    corners = [(sx * x, top, sz * z) for sx in (-1, 1) for sz in (-1, 1)]
    top_quad = [corners[0], corners[1], corners[2], corners[0], corners[2], corners[3]]
    lower = [(cx, bottom, cz) for cx, _, cz in corners]
    bottom_quad = [lower[2], lower[1], lower[0], lower[3], lower[2], lower[0]]
    faces = [top_quad, bottom_quad]
    for a, b in ((0, 1), (1, 3), (3, 2), (2, 0)):
        faces.append([corners[a], lower[a], lower[b],
                      corners[a], lower[b], corners[b]])
    return [point for face in faces for point in face]


def _quad(width, depth, y=0.0):
    x, z = width / 2.0, depth / 2.0
    return [(-x, y, -z), (-x, y, z), (x, y, z),
            (-x, y, -z), (x, y, z), (x, y, -z)]


def _cone(radius, height, sides=7, y=0.0):
    triangles = []
    apex = (0.0, y + height, 0.0)
    ring = [(radius * math.cos(2 * math.pi * i / sides),
             y, radius * math.sin(2 * math.pi * i / sides)) for i in range(sides)]
    for index in range(sides):
        a, b = ring[index], ring[(index + 1) % sides]
        triangles.extend([a, b, apex])
    centre = (0.0, y, 0.0)
    for index in range(sides):
        a, b = ring[index], ring[(index + 1) % sides]
        triangles.extend([b, a, centre])
    return triangles


def _roof(width, depth, height, y=0.0):
    """Gable roof extruded along X."""
    x = width / 2.0
    z = depth / 2.0
    eave_l = (-x, y, -z), (-x, y, z)
    eave_r = (x, y, -z), (x, y, z)
    ridge_l = (-x, y + height, 0.0)
    ridge_r = (x, y + height, 0.0)
    return [
        eave_l[0], eave_l[1], ridge_l,
        eave_r[1], eave_r[0], ridge_r,
        eave_l[1], eave_r[1], ridge_r,
        eave_l[1], ridge_r, ridge_l,
        eave_l[0], ridge_l, ridge_r,
        eave_l[0], ridge_r, eave_r[0],
    ]


def _item(uid, triangles, color, anchor, span=0.0):
    positions, normals, uvs, indices = _tri_mesh(triangles)
    return {'id': ITEM_PREFIX + uid, 'positions': positions, 'normals': normals,
            'uvs': uvs, 'indices': indices, 'matrix': np.eye(4),
            'color': color, 'visible': True, 'scene_prop': True,
            'anchor': (float(anchor[0]), float(anchor[1]), float(anchor[2])),
            'span': float(span)}


class MobilityScene:
    """Procedural roadside geometry that scrolls under the assembled tank."""

    def __init__(self, seed_pitch=0.0):
        self.distance = 0.0
        # Road centre in world XZ and the ground height, set from the tank's own
        # bounding box so the model stands on the asphalt instead of floating.
        self.origin = (0.0, 0.0)
        self.floor = 0.0
        self.items = self._build()

    # ---- geometry ----------------------------------------------------------
    def _build(self):
        items = [
            _item('ground', _quad(GROUND_SIZE, GROUND_SIZE, y=-0.02), GRASS, (0.0, -0.02, 0.0)),
            _item('road', _quad(ROAD_HALF_WIDTH * 2.0, TRACK + 60.0, y=0.0), ASPHALT, (0.0, 0.004, 0.0)),
        ]
        for side in (-1, 1):
            items.append(_item('verge%d' % (side + 1),
                               _quad(1.1, TRACK + 60.0, y=0.0), VERGE,
                               (side * (ROAD_HALF_WIDTH + 0.55), 0.002, 0.0)))
            items.append(_item('edge%d' % (side + 1),
                               _quad(0.22, TRACK + 60.0, y=0.0), PAINT,
                               (side * (ROAD_HALF_WIDTH - 0.11), 0.006, 0.0)))
        dashes = int(TRACK // DASH_SPACING)
        for index in range(dashes):
            items.append(_item('dash%d' % index,
                               _quad(0.30, DASH_LENGTH, y=0.0), PAINT,
                               (0.0, 0.008, index * DASH_SPACING), span=SCROLL_SPAN))
        # Trees: two staggered rows per side, alternating scale.
        for index in range(14):
            for side in (-1, 1):
                z = -TRACK / 2.0 + index * (TRACK / 14.0) + (0.35 * TRACK / 14.0) * side
                offset = 11.0 + (index % 3) * 3.4
                x = side * offset
                scale = 0.85 + (index % 4) * 0.13
                trunk_h = 2.6 * scale
                items.append(_item('trunk%d_%d' % (index, side),
                                   _box(0.55 * scale, trunk_h, 0.55 * scale),
                                   TRUNK, (x, 0.0, z), span=SCROLL_SPAN))
                colour = FOLIAGE if index % 2 else FOLIAGE_DARK
                items.append(_item('crown%d_%d' % (index, side),
                                   _cone(2.0 * scale, 5.4 * scale, sides=7, y=trunk_h * 0.75),
                                   colour, (x, 0.0, z), span=SCROLL_SPAN))
        # Houses: alternating side, set well back from the road.
        layout = [(-1, 0.10, 1.15), (1, 0.32, 1.0), (-1, 0.56, 0.9), (1, 0.78, 1.25)]
        for index, (side, phase, scale) in enumerate(layout):
            x = side * (ROAD_HALF_WIDTH + 16.0 + index * 1.8)
            z = -TRACK / 2.0 + phase * TRACK
            width, depth, height = 8.0 * scale, 6.2 * scale, 3.4 * scale
            colour = WALL if index % 2 else WALL_ALT
            items.append(_item('house%d' % index, _box(width, height, depth), colour,
                               (x, 0.0, z), span=SCROLL_SPAN))
            items.append(_item('roof%d' % index, _roof(width, depth, 2.4 * scale, y=height),
                               ROOF, (x, 0.0, z), span=SCROLL_SPAN))
        # Fence posts give a nearer reference that reads speed quickly.
        for index in range(int(TRACK // 20.0)):
            for side in (-1, 1):
                z = -TRACK / 2.0 + index * 20.0
                items.append(_item('post%d_%d' % (index, side),
                                   _box(0.14, 1.5, 0.14), POST,
                                   (side * (ROAD_HALF_WIDTH + 1.9), 0.0, z), span=SCROLL_SPAN))
        return items

    # ---- motion -----------------------------------------------------------
    def apply(self):
        offset_x, offset_z = self.origin
        for item in self.items:
            matrix = np.eye(4)
            x, y, z = item['anchor']
            span = item['span']
            z = z + offset_z
            if span > 0.0:
                z = (z - self.distance) % span - span / 2.0
            matrix[:3, 3] = (x + offset_x, y + self.floor, z)
            item['matrix'] = matrix
        return self.items

    def advance_distance(self, distance_m):
        distance = float(distance_m)
        if not math.isfinite(distance):
            distance = 0.0
        self.distance = (self.distance + distance) % TRACK
        self.apply()
        return self.distance

    def advance(self, elapsed_seconds, speed_kmh):
        """Convenience wrapper for signed constant-speed movement."""
        metres = float(speed_kmh) / 3.6 * max(0.0, float(elapsed_seconds))
        return self.advance_distance(metres)

    def reset(self):
        self.distance = 0.0
        self.apply()
