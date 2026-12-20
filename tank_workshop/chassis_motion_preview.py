"""Read-only CPU chassis motion descriptors; no simulation or export mutation.

Prepare once on stage entry, then pass the mesh-local overrides from ``advance``
or ``advance_distance`` to full-mesh render items. The original scene arrays
(including UV/tangents) are never assigned or modified. ``scale`` is the positive
uniform scene scale. Straight world travel is converted to native units, while
yaw-derived travel uses the native half gauge.
"""
from __future__ import annotations

from pathlib import Path
import math
import struct
import numpy as np

from .native import (parse_xml, read_xml, read_sections, resolve_resource,
                     decode_skinned_rest)


def _text(element, path, default=''):
    return (element.findtext(path) or default).strip().removeprefix('^')


def _worlds(visual):
    result = {}
    def walk(element, parent):
        matrix = np.eye(4)
        transform = element.find('transform')
        if transform is not None:
            if transform.find('row0') is None:
                values = [float(v) for v in (transform.text or '').strip().removeprefix('^').split()]
                if len(values) != 12:
                    raise ValueError('Visual transform requires 12 values')
                rows = np.asarray(values).reshape(4, 3)
            else:
                rows = np.asarray([[float(v) for v in _text(transform, 'row'+str(i)).split()] for i in range(4)])
                if rows.shape != (4, 3):
                    raise ValueError('Visual transform requires four 3-value rows')
            matrix[:3, :3], matrix[:3, 3] = rows[:3].T, rows[3]
        world = parent @ matrix
        if not np.isfinite(world).all():
            raise ValueError('Nonfinite visual hierarchy')
        name = _text(element, 'identifier')
        if name:
            if name in result:
                raise ValueError('Duplicate visual node: '+name)
            result[name] = world
        for child in element.findall('node'):
            walk(child, world)
    for root in visual.findall('node'):
        walk(root, np.eye(4))
    return result


def _wheel_definitions(chassis):
    result = {}
    for entry in chassis.findall('wheels/group') + chassis.findall('wheels/wheel'):
        side = _text(entry, 'isLeft').lower()
        if side not in ('true', 'false', '1', '0'):
            raise ValueError('Wheel definition lacks explicit isLeft')
        side = 'left' if side in ('true', '1') else 'right'
        radius_text = _text(entry, 'radius') or _text(entry, 'geometry/radius')
        radius = float(radius_text)
        if not math.isfinite(radius) or radius <= 0:
            raise ValueError('Wheel radius must be finite and positive')
        if entry.tag == 'group':
            template = _text(entry, 'template')
            start, count = int(_text(entry, 'startIndex')), int(_text(entry, 'count'))
            if not template or start < 0 or not 0 <= count <= 10000:
                raise ValueError('Invalid wheel group')
            names = [template+str(i) for i in range(start, start+count)]
        else:
            names = [_text(entry, 'name')]
        for name in names:
            if not name or name in result:
                raise ValueError('Missing or duplicate exact wheel name: '+name)
            result[name] = (side, radius)
    return result


def _skin(vertices, indices, names, worlds):
    # Validate the exact same declaration, rest-pose handedness and index buffer
    # as the importer before extracting private copies of the raw skin records.
    matrices = np.asarray([worlds[name] for name in names])
    rest, normal, _uv, _triangles, _groups = decode_skinned_rest(vertices, indices, matrices)
    count = struct.unpack_from('<I', vertices, 132)[0]
    records = np.frombuffer(vertices, dtype=np.uint8, offset=136).reshape(count, 40)
    raw_bones = records[:, [26, 25, 24]].astype(np.int32)
    w = records[:, [30, 29]].astype(np.int32)
    weights = np.column_stack((w, 255-w.sum(1))).astype(np.float64)/255.
    bones = np.where(weights > 0, raw_bones//3, 0)
    positions = np.ndarray((count, 3), dtype='<f4', buffer=vertices, offset=136, strides=(40, 4)).astype(np.float64)
    packed = records[:, 12:15].astype(np.float64)
    normals = (packed-127-(packed > 127))/127.
    return dict(names=tuple(names), matrices=matrices, bones=bones, weights=weights,
                raw_positions=positions, raw_normals=normals, rest=rest, normal=normal)


class ChassisMotionPreview:
    """One-time native metadata preparation and incremental CPU-only overrides.

    Unavailable inputs are recorded in ``report['reasons']`` without disrupting
    the GUI. A per-node neutral mismatch rejects that node rather than changing
    edited meshes. Both advance methods return the combined pose, and a zero
    delta samples it without moving. ``reset`` / ``restore`` clear both motion
    inputs and return exact neutral copies.
    """
    def __init__(self, scene, nodes, sources, part, scale=1.0):
        if isinstance(scale, (str, bytes, bool)) or not np.isscalar(scale) or not math.isfinite(float(scale)) or float(scale) <= 0:
            raise ValueError('scale must be a positive finite uniform scalar')
        self.scale = float(scale)
        self._yaw = 0.0
        self._distance_native = 0.0
        self._descriptors = {}
        self._wheels = {}
        self._half_gauge = 0.0
        self.report = {'wheel_animation': False, 'track_animation': 'unavailable',
                       'physical_simulation': False, 'reasons': [], 'scale': self.scale,
                       'uv_phase_certified': False,
                       'uv_phase_formula': 'approximate visual: v = native_travel / native_textureScale',
                       'travel_native': {'left': 0.0, 'right': 0.0},
                       'source_reads_per_tick': 0, 'prepared_sources': 0,
                       'wheel_names': [], 'animated_nodes': [], 'track_nodes': []}
        try:
            ref = 'scripts/item_defs/vehicles/%s/%s.xml' % (part['nation'], part['vehicle'])
            if hasattr(sources, 'xml'):
                root = sources.xml(ref)
            else:
                raw = sources.read(ref) if hasattr(sources, 'read') else sources(ref) if callable(sources) else sources[ref]
                root = parse_xml(raw[0] if isinstance(raw, tuple) else raw, item_defs=True)
            matches = root.findall('chassis/'+part['label'])
            if len(matches) != 1:
                raise ValueError('Exact selected vehicle chassis definition missing or ambiguous')
            chassis = matches[0]
            self._wheels = _wheel_definitions(chassis)
            pairs = []
            for pair in chassis.findall('tracks/trackPair'):
                texture_scale = float(_text(pair, 'textureScale', '0'))
                if not math.isfinite(texture_scale) or abs(texture_scale) < 1e-12:
                    continue
                for side, key in (('left', 'leftMaterial'), ('right', 'rightMaterial')):
                    identifier = _text(pair, key)
                    if identifier:
                        pairs.append((identifier, side, texture_scale))
            selected = [scene.nodes[n] if isinstance(n, str) else n for n in nodes]
            loaded = {}
            centers = {'left': {}, 'right': {}}
            for node in selected:
                if not node.mesh_id or node.mesh_id not in scene.meshes:
                    continue
                source = node.settings.get('source_model')
                if not source:
                    self.report['reasons'].append(node.uuid+': source_model missing')
                    continue
                try:
                    if source not in loaded:
                        self.report['prepared_sources'] += 1
                        try:
                            loaded[source] = self._load_source(source)
                        except (OSError, ValueError, KeyError, TypeError, struct.error) as error:
                            loaded[source] = error
                    if isinstance(loaded[source], Exception):
                        raise ValueError(str(loaded[source]))
                    subsets, worlds, parents = loaded[source]
                    index = node.settings.get('native_material_index')
                    if not isinstance(index, int) or not 0 <= index < len(subsets):
                        raise ValueError('native_material_index does not match imported subset')
                    skin, material_id, fx = subsets[index]
                    for name, (side, _radius) in self._wheels.items():
                        if name in worlds:
                            centers[side][(source, name)] = float(worlds[name][0, 3])
                    mesh = scene.meshes[node.mesh_id]
                    descriptor = {'positions': mesh.positions.copy(), 'normals': mesh.normals.copy(), 'skin': None, 'track': None}
                    track_matches = [(side, ts) for identifier, side, ts in pairs if material_id == identifier]
                    if len(track_matches) == 1:
                        descriptor['track'] = track_matches[0]
                    elif 'uvtransform' in fx.lower():
                        # fx establishes track shading, but does not establish its side.
                        self.report['reasons'].append(node.uuid+': uvtransform side/material has no exact XML match')
                    if skin is not None and descriptor['track'] is None:
                        active = skin['weights'] > 0
                        bindings = {}
                        for bone_index, name in enumerate(skin['names']):
                            if name in self._wheels:
                                bindings[bone_index] = (name, worlds[name], np.eye(4))
                            else:
                                parent = parents.get(name)
                                # Native BlendBone carries inverse bind offset. Only
                                # an exact wheel's explicitly named child qualifies.
                                if parent in self._wheels and name == parent+'_BlendBone':
                                    wheel_world = worlds[parent]
                                    bindings[bone_index] = (parent, wheel_world, np.linalg.inv(wheel_world) @ worlds[name])
                        skin['wheel_bindings'] = bindings
                        used = set(skin['bones'][active].tolist())
                        if used.intersection(bindings):
                            if mesh.positions.shape != skin['rest'].shape or not np.allclose(mesh.positions, skin['rest'], atol=1e-5, rtol=0):
                                raise ValueError('Imported fullmesh/rest mismatch exceeds 1e-5; edited or unsupported mesh')
                            descriptor['skin'] = skin
                    if descriptor['skin'] is not None or descriptor['track'] is not None:
                        self._descriptors[node.uuid] = descriptor
                except (OSError, ValueError, KeyError, TypeError, struct.error) as error:
                    self.report['reasons'].append(node.uuid+': '+str(error))
            if centers['left'] and centers['right']:
                self._half_gauge = abs(float(np.mean(list(centers['left'].values())))-float(np.mean(list(centers['right'].values()))))/2
            if self._half_gauge <= 1e-10:
                self._descriptors.clear()
                raise ValueError('Native left/right wheel center gauge unavailable')
            self.report['half_track_gauge_native'] = self._half_gauge
            self.report['half_track_gauge_scaled'] = self._half_gauge*self.scale
            self.report['wheel_names'] = sorted({binding[0] for descriptor in self._descriptors.values() if descriptor['skin'] is not None for binding in descriptor['skin']['wheel_bindings'].values()})
            self.report['animated_nodes'] = [key for key, d in self._descriptors.items() if d['skin'] is not None]
            self.report['track_nodes'] = [key for key, d in self._descriptors.items() if d['track'] is not None]
            self.report['wheel_animation'] = bool(self.report['animated_nodes'])
            if not self.report['wheel_animation']:
                self.report['reasons'].append('No supported active exact XML wheel palettes matched imported meshes')
            sides = {d['track'][0] for d in self._descriptors.values() if d['track']}
            if sides == {'left', 'right'}:
                self.report['track_animation'] = 'uv_scroll'
            elif sides:
                self.report['reasons'].append('Only one track side is available; track animation incomplete')
            elif not chassis.findall('tracks/trackPair'):
                # Wheeled chassis: real tyres only, no track belts to scroll.
                self.report['wheeled'] = True
                self.report['track_animation'] = 'none_wheeled'
                if not self.report['wheel_animation']:
                    self.report['reasons'].append('Wheeled chassis did not match wheel bones: wheel rolling preview unavailable')
        except (OSError, ValueError, KeyError, TypeError, struct.error) as error:
            self.report['reasons'].append(str(error))

    @staticmethod
    def _load_source(source):
        path = Path(source)
        model = read_xml(path)
        visual_ref = _text(model, 'nodefullVisual') or _text(model, 'nodelessVisual')
        if not visual_ref:
            raise ValueError('Model has no visual reference')
        visual_path = resolve_resource(visual_ref, path, suffix='.visual_processed')
        visual = read_xml(visual_path)
        sections = read_sections(visual_path.with_suffix('.primitives_processed').read_bytes())
        worlds = _worlds(visual)
        parents = {}
        def parent_names(element, parent=None):
            name = _text(element, 'identifier')
            if name:
                parents[name] = parent
            for child in element.findall('node'):
                parent_names(child, name or parent)
        for element in visual.findall('node'):
            parent_names(element)
        subsets = []
        for render in visual.findall('renderSet'):
            names = [(n.text or '').strip().removeprefix('^') for n in render.findall('node')]
            for geometry in render.findall('geometry'):
                vertices = sections[_text(geometry, 'vertices')]
                indices = sections[_text(geometry, 'primitive')]
                skin = None
                if vertices[:64].split(b'\0')[0] == b'BPVTxyznuviiiwwtb':
                    if _text(render, 'treatAsWorldSpaceObject').lower() not in ('true', '1'):
                        raise ValueError('Skinned local renderSet is unsupported')
                    skin = _skin(vertices, indices, names, worlds)
                for group in geometry.findall('primitiveGroup'):
                    material = group.find('material')
                    subsets.append((skin, _text(material, 'identifier') if material is not None else '',
                                    _text(material, 'fx') if material is not None else ''))
        return subsets, worlds, parents

    def advance(self, delta_yaw_degrees):
        """Accumulate signed yaw in degrees and return the combined pose."""
        delta = float(delta_yaw_degrees)
        if not math.isfinite(delta):
            raise ValueError('delta_yaw_degrees must be finite')
        self._yaw = math.fsum((self._yaw, math.radians(delta)))
        if abs(self._yaw) < 1e-14:
            self._yaw = 0.0
        return self._render_pose()

    def advance_distance(self, delta_metres):
        """Accumulate signed world metres and return the combined pose."""
        delta_native = float(delta_metres)/self.scale
        if not math.isfinite(delta_native):
            raise ValueError('delta_metres must convert to a finite native distance')
        self._distance_native = math.fsum((self._distance_native, delta_native))
        return self._render_pose()

    def _render_pose(self):
        turn = self._yaw*self._half_gauge
        travel = {'left': self._distance_native + turn, 'right': self._distance_native - turn}
        self.report['travel_native'] = travel
        moving = any(travel.values())
        result = {}
        for key, descriptor in self._descriptors.items():
            positions, normals = descriptor['positions'].copy(), descriptor['normals'].copy()
            skin = descriptor['skin']
            if skin is not None and moving:
                # source W * Rx rotates wheel axes, preserving source translation.
                matrices = skin['matrices'].copy()
                for index, (name, wheel_world, inverse_bind) in skin['wheel_bindings'].items():
                    side, radius = self._wheels[name]
                    angle = travel[side]/radius
                    c, s = math.cos(angle), math.sin(angle)
                    rx = np.array([[1., 0., 0.], [0., c, -s], [0., s, c]])
                    animated_wheel = wheel_world.copy()
                    animated_wheel[:3, :3] = wheel_world[:3, :3] @ rx
                    matrices[index] = animated_wheel @ inverse_bind
                positions = np.zeros_like(skin['raw_positions'])
                normals = np.zeros_like(skin['raw_normals'])
                for column in range(3):
                    active = skin['weights'][:, column] > 0
                    for bone in np.unique(skin['bones'][active, column]):
                        mask = active & (skin['bones'][:, column] == bone)
                        matrix = matrices[bone]
                        weight = skin['weights'][mask, column, None]
                        positions[mask] += (skin['raw_positions'][mask] @ matrix[:3, :3].T + matrix[:3, 3])*weight
                        normals[mask] += (skin['raw_normals'][mask] @ np.linalg.inv(matrix[:3, :3]))*weight
                normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
            uv = [0.0, 0.0]
            if descriptor['track']:
                side, texture_scale = descriptor['track']
                uv[1] = travel[side]/texture_scale
            result[key] = {'positions': positions, 'normals': normals, 'uv_offset': uv}
        return result

    def reset(self):
        self._yaw = 0.0
        self._distance_native = 0.0
        return self._render_pose()

    restore = reset
