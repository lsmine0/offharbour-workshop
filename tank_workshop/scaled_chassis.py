"""Offline, lossless native chassis scaling. No client or host vehicle mutation.

``sources`` is a resource->bytes mapping, a callable, or ResourceSources. Vehicle
XML lives at scripts/item_defs/vehicles/{nation}/{vehicle}.xml. The returned XML
is a *merge fragment*, containing only models and native track driver blocks;
it must never replace a host chassis wholesale. Units are explicit whitelists.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import base64
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import struct
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
from .native import parse_xml, read_sections

MAGIC = b'\x45\x4e\xa1\x62'
PHYSICS_ROOTS = ('tracks', 'wheels', 'groundNodes', 'trackNodes', 'splineDesc',
                 'physicalTracks', 'trackThickness')
MERGE_FIELDS = ('models', *PHYSICS_ROOTS, 'drivingWheels')
LENGTH_TAGS = set('point radius minOffset maxOffset maxAmplitude offset trackThickness '
    'segmentLength segmentOffset segment2Offset segmentsOuterThickness '
    'segmentsInnerThickness segmentsPlaneOffset length segmentSyncPivotOffset '
    'basePos shiftVec xStart xStep ySamples renderModelOffset lengthwiseSpringLength '
    'widthwiseSpringLength groupRadius groupInnerOffset groupOuterOffset '
    'maxCollisionDistance width height thickness suspensionMin suspensionMax '
    # Real chassis suspension/travel points and tyre geometry are metres.
    'front back top bottom wheelPos wheelRadius rimRadius sideShift maxYShift '
    'explodedRadius peakShift pivotXOffset'.split())
KEEP_TAGS = set('startAngle teethCount syncWithMainModel leftMaterial rightMaterial '
    'destructionEffect trackPairIdx segmentsCount jointIdx UTiles VTiles isLeft '
    'enable linkBones name wheelName wheel bottomWheels template startIndex count '
    'lodDist isLeading syncAngle forwardElastK backwardElastK textureScale '
    'hingeJointStiffness torsionStiffnessStep interpolationsCount gravity elasticity damping '
    # Native node graph links, indices, flags and angles: never scaled.
    'leftSibling rightSibling affectedWheelName index nonTrack deflatable '
    'steeringProcessor connectedToEngine proceduralCollisionBody generalWheels '
    'activePostmortem collisionSamplesCount maxLodDistance maxPriority '
    'maxDamageAngle nodeOverride'.split())
# Found by scanning every stock vehicle chassis: all name-, flag- and
# coefficient-shaped physics leaves. None of them is a metre value, so none may
# be multiplied with the chassis scale.
PRESERVE_NAME_TAGS = set('modelsSet secSegmentModel from to affectedWheelsTemplate '
    'backmostGroundWheelName frontmostGroundWheelName wheelGroupsStyle'.split())
PRESERVE_FLAG_TAGS = set('isGroudGroup'.split())          # sic: engine spells it this way
PRESERVE_COEFFICIENT_TAGS = set('torsionStiffness stretchToBreakPerSegment '
    'leadingWheelSyncAngle'.split())
PRESERVE_EMPTY_TAGS = set('hullCollider'.split())
KEEP_TAGS |= PRESERVE_NAME_TAGS | PRESERVE_FLAG_TAGS | PRESERVE_COEFFICIENT_TAGS | PRESERVE_EMPTY_TAGS


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _path(ref):
    ref = str(ref).replace('\\', '/')
    p = PurePosixPath(ref)
    if not ref or p.is_absolute() or '..' in p.parts or ':' in ref or ref != str(p):
        raise ValueError('Resource must be a normalized relative path: ' + ref)
    return ref


def _scale(scale):
    if isinstance(scale, (str, bytes, bool)) or not np.isscalar(scale):
        raise ValueError('Only a positive finite uniform scalar is supported')
    scale = float(scale)
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('Only a positive finite uniform scalar is supported')
    return scale


class ResourceSources:
    """Read-only roots/packages, in explicit precedence order; never active exports.

    ``native_only=True`` rejects roots/XML overrides and reads packages only;
    use it for runtime candidates. Optional roots/vehicle_xml are explicit
    synthetic-test inputs; packed model/visual payloads remain mandatory.
    ``origins`` records which immutable input actually won precedence.
    """
    def __init__(self, roots=(), packages=(), vehicle_xml=None, native_only=False):
        self.native_only = bool(native_only)
        if self.native_only and (roots or vehicle_xml):
            raise ValueError('native_only forbids cache roots and XML overrides')
        self.roots = [Path(p).resolve() for p in roots]
        self.packages = [Path(p).resolve() for p in packages]
        self.vehicle_xml = dict(vehicle_xml or {})
        self.origins = {}
        self._index = None

    def read(self, ref):
        ref = _path(ref)
        if ref in self.vehicle_xml:
            p = Path(self.vehicle_xml[ref]).resolve()
            self.origins[ref] = str(p)
            return p.read_bytes()
        for root in self.roots:
            p = root / ref
            if p.is_file():
                self.origins[ref] = str(p)
                return p.read_bytes()
        if self._index is None:
            self._index = {}
            for p in self.packages:
                with zipfile.ZipFile(p) as z:
                    for n in z.namelist():
                        if not n.endswith('/'):
                            self._index.setdefault(n, p)
        p = self._index.get(ref)
        if p is None:
            raise FileNotFoundError(ref)
        self.origins[ref] = str(p) + '!/' + ref
        with zipfile.ZipFile(p) as z:
            return z.read(ref)


@dataclass
class _Value:
    kind: int
    payload: bytes
    text: str
    name_index: int = -1
    section: bool = False


class LosslessXML:
    """Packed sections decoded by descriptor offsets, retaining every raw payload.

    Unchanged leaves are copied byte-for-byte (including negative zero and float
    mantissas). Dictionary order, own descriptors, and integer widths survive.
    Edits recompute ancestor end offsets; no search/match of matrix bytes occurs.
    """
    def __init__(self, raw):
        self.raw = raw
        self.packed = raw.startswith(MAGIC)
        self.values = {}
        if not self.packed:
            self.root = ET.fromstring(raw)
            return
        if len(raw) < 6:
            raise ValueError('Truncated packed XML')
        pos = 5
        self.names = []
        while True:
            end = raw.index(b'\0', pos)
            name = raw[pos:end]
            pos = end + 1
            if not name:
                break
            self.names.append(name.decode('utf-8'))
        self.prefix = raw[:pos]
        self.root, end = self._section(pos, len(raw), 'root')
        if end != len(raw) or self.serialize() != raw:
            raise ValueError('Packed XML exact structural roundtrip failed')

    def _decode(self, kind, data):
        if kind == 1:
            return data.decode('utf-8')
        if kind == 2:
            if len(data) not in (0, 1, 2, 4, 8):
                raise ValueError('Invalid integer width')
            return str(int.from_bytes(data, 'little', signed=True))
        if kind == 3:
            if len(data) % 4:
                raise ValueError('Invalid float width')
            return ' '.join(format(v, '.9g') for v in struct.unpack('<' + 'f' * (len(data)//4), data))
        if kind == 4:
            return '1' if data and data[0] == 1 else '0'
        if kind == 5:
            return '^' + base64.b64encode(data).decode('ascii')
        raise ValueError('Unsupported packed kind: ' + str(kind))

    def _section(self, pos, limit, tag):
        if pos + 6 > limit:
            raise ValueError('Truncated section')
        count, own = struct.unpack_from('<HI', self.raw, pos)
        start = pos + 6 + count * 6
        if start > limit:
            raise ValueError('Section header exceeds descriptor')
        kind, own_end = own >> 28, own & 0xfffffff
        if kind == 0 or start + own_end > limit:
            raise ValueError('Invalid own descriptor')
        e = ET.Element(tag)
        payload = self.raw[start:start + own_end]
        e.text = self._decode(kind, payload)
        self.values[id(e)] = _Value(kind, payload, e.text, section=True)
        previous = own_end
        for i in range(count):
            ni, desc = struct.unpack_from('<HI', self.raw, pos + 6 + 6*i)
            ct, end = desc >> 28, desc & 0xfffffff
            if ni >= len(self.names) or end < previous or start + end > limit:
                raise ValueError('Invalid child descriptor')
            if ct == 0:
                c, consumed = self._section(start + previous, start + end, self.names[ni])
                if consumed != start + end:
                    raise ValueError('Nested section length mismatch')
                self.values[id(c)].name_index = ni
            else:
                data = self.raw[start+previous:start+end]
                c = ET.Element(self.names[ni])
                c.text = self._decode(ct, data)
                self.values[id(c)] = _Value(ct, data, c.text, ni)
            e.append(c)
            previous = end
        return e, start + previous

    def _payload(self, e):
        v = self.values[id(e)]
        text = e.text or ''
        if text == v.text:
            return v.kind, v.payload
        if v.kind in (0, 1):
            return 1, text.encode('utf-8')
        if v.kind == 3:
            numbers = _numbers(text)
            return 3, struct.pack('<' + 'f'*len(numbers), *numbers)
        if v.kind == 2:
            n = float(text)
            if not n.is_integer():
                return 3, struct.pack('<f', n)
            n = int(n)
            for width in (len(v.payload), 1, 2, 4, 8):
                if width == 0 and n == 0:
                    return 2, b''
                if width and -(1 << (8*width-1)) <= n < (1 << (8*width-1)):
                    return 2, n.to_bytes(width, 'little', signed=True)
            raise ValueError('Integer overflow')
        raise ValueError('Editing bool/blob requires an explicit implementation')

    def _encode(self, e):
        own_kind, own = self._payload(e)
        data = bytearray(own)
        header = bytearray(struct.pack('<HI', len(e), own_kind << 28 | len(own)))
        for c in e:
            v = self.values[id(c)]
            if v.section:
                kind, payload = 0, self._encode(c)
            else:
                kind, payload = self._payload(c)
            data.extend(payload)
            if len(data) >= 1 << 28:
                raise ValueError('Packed section size overflow')
            header.extend(struct.pack('<HI', v.name_index, kind << 28 | len(data)))
        return bytes(header + data)

    def serialize(self):
        if self.packed:
            return self.prefix + self._encode(self.root)
        return ET.tostring(self.root, encoding='utf-8', xml_declaration=True)


def _numbers(text):
    numbers = [float(v) for v in text.split()]
    if not numbers or not all(math.isfinite(v) for v in numbers):
        raise ValueError('Expected finite numeric field: ' + text)
    return numbers


def _fmt(values):
    return ' '.join(format(v, '.12g') for v in values)


def classify_physics_leaf(path, tag):
    """Decide how one native physics leaf is treated under chassis scaling.

    'scale' only for metre values; everything else is preserved and the report
    records which kind of preservation it was.
    """
    if (tag in LENGTH_TAGS or tag == 'boxCollider' or '/springsLength[' in path
            or ('/boxCollider[' in path and tag in ('row0', 'row1', 'row2', 'row3'))):
        return 'scale'
    if tag in PRESERVE_NAME_TAGS:
        return 'preserve_name'
    if tag in PRESERVE_FLAG_TAGS:
        return 'preserve_flag'
    if tag in PRESERVE_COEFFICIENT_TAGS:
        return 'preserve_coefficient'
    if tag in PRESERVE_EMPTY_TAGS:
        return 'preserve_empty'
    if tag in KEEP_TAGS:
        return 'preserve'
    return 'unknown'


def _leaves(e, path=''):
    if not len(e):
        yield path, e
    counts = {}
    for c in e:
        index = counts.get(c.tag, 0)
        counts[c.tag] = index + 1
        yield from _leaves(c, path + '/' + c.tag + '[' + str(index) + ']')


def _mul(e, scale, changes, path, indices=None):
    before = e.text or ''
    if not before.split():
        # Native collision hulls leave a bound empty to mean "unspecified".
        changes.append({'xpath': path, 'before': before, 'after': before,
                        'action': 'preserve_empty_length'})
        return
    a = _numbers(before)
    selected = range(len(a)) if indices is None else indices
    for i in selected:
        a[i] *= scale
    e.text = _fmt(a)
    changes.append({'xpath': path, 'before': before, 'after': e.text, 'action': 'length_times_scale'})


def scale_primitives(raw, scale):
    """Patch only verified vertex P0:12 at original section/container offsets."""
    scale = _scale(scale)
    sections = read_sections(raw)
    table_start = len(raw) - 4 - struct.unpack_from('<I', raw, len(raw)-4)[0]
    aligned = table_start == 4 + sum((len(b)+3)//4*4 for b in sections.values())
    out = bytearray(raw)
    offset = 4
    checks = []
    expected = {}
    for name, b in sections.items():
        edited = bytearray(b)
        if name.endswith('vertices'):
            if len(b) < 136:
                raise ValueError('Truncated vertices ' + name)
            kind = b[:64].split(b'\0')[0]
            declaration = b[68:132].split(b'\0')[0]
            formats = {b'BPVTxyznuviiiwwtb': (40, b'set3/xyznuviiiwwtbpc'),
                       b'BPVTxyznuvtb': (32, b'set3/xyznuvtbpc')}
            if kind not in formats:
                raise ValueError('Unverified vertex format: ' + repr(kind))
            stride, expected_decl = formats[kind]
            n = struct.unpack_from('<I', b, 132)[0]
            if declaration != expected_decl or len(b) != 136 + n*stride or not n:
                raise ValueError('Vertex stride/declaration/count mismatch')
            residual = 0.0
            for i in range(n):
                pos = 136+i*stride
                old = struct.unpack_from('<3f', b, pos)
                if not all(math.isfinite(v) for v in old):
                    raise ValueError('Nonfinite vertex')
                struct.pack_into('<3f', edited, pos, *(v*scale for v in old))
                actual = struct.unpack_from('<3f', edited, pos)
                if not all(math.isfinite(v) for v in actual):
                    raise ValueError('Scaled float overflow')
                residual = max(residual, *(abs(actual[j]-old[j]*scale) for j in range(3)))
                if edited[pos+12:pos+stride] != b[pos+12:pos+stride]:
                    raise AssertionError('Vertex preservation failed')
            checks.append({'section': name, 'count': n, 'stride': stride,
                           'bytes_12_to_stride_exact': True, 'header_exact': edited[:136] == b[:136],
                           'position_float32_max_residual': residual})
        out[offset:offset+len(b)] = edited
        expected[name] = bytes(edited)
        offset += len(b)
        if aligned:
            offset = (offset+3)//4*4
    out = bytes(out)
    if read_sections(out) != expected or out[table_start:] != raw[table_start:]:
        raise AssertionError('Container binary readback failed')
    checks.append({'other_sections_exact': all(expected[n] == b for n, b in sections.items()
                                               if not n.endswith('vertices')),
                   'container_table_exact': True, 'container_alignment_preserved': True})
    return out, checks


def scale_visual(document, scale, changes):
    scale = _scale(scale)
    for path, e in _leaves(document.root):
        if '/transform[' in path:
            if e.tag == 'row3':
                _mul(e, scale, changes, path)
            elif e.tag == 'transform':
                if len(_numbers(e.text or '')) != 12:
                    raise ValueError('Unverified visual transform layout: ' + path)
                _mul(e, scale, changes, path, (9, 10, 11))
        elif ('/boundingBox[' in path or '/visibilityBox[' in path) and e.tag in ('min', 'max'):
            _mul(e, scale, changes, path)


def _elements(e, path=''):
    # Packed COLLADA stores attributes (sid/id/name) as child sections, so a
    # numeric matrix may own both text AND children. Leaf-only traversal loses it.
    yield path,e
    counts = {}
    for c in e:
        index = counts.get(c.tag,0)
        counts[c.tag] = index+1
        yield from _elements(c,path+'/'+c.tag+'['+str(index)+']')


def scale_track(document, scale, changes):
    scale = _scale(scale)
    for path, e in _elements(document.root):
        tag = e.tag.split('}')[-1]
        if tag == 'matrix':
            if len(_numbers(e.text or '')) != 16:
                raise ValueError('Unverified track matrix layout')
            _mul(e, scale, changes, path, (3, 7, 11))
        elif tag == 'translate':
            _mul(e, scale, changes, path)
        # asset meter/name and every linear matrix coefficient remain exact.


def _track_checks(before, after, scale):
    def local(tag):
        return tag.split('}')[-1]
    def worlds(root):
        result = []
        def walk(e, parent):
            world = parent
            if local(e.tag) == 'node':
                matrix = next((c for c in e if local(c.tag) == 'matrix'), None)
                if matrix is not None:
                    world = parent @ np.asarray(_numbers(matrix.text or '')).reshape(4,4)
                    result.append((e.attrib.get('id') or e.attrib.get('name') or e.findtext('id') or e.findtext('name'), world))
            for child in e:
                walk(child, world)
        walk(root, np.eye(4))
        return result
    a,b = list(_elements(before)),list(_elements(after))
    if [p for p,_ in a] != [p for p,_ in b]:
        raise ValueError('Track XML structure changed')
    for (path,e),(_,f) in zip(a,b):
        if e.attrib != f.attrib:
            raise ValueError('Track unit/node metadata changed: '+path)
        tag = local(e.tag)
        if tag in ('matrix','translate'):
            av,bv = np.asarray(_numbers(e.text or '')),np.asarray(_numbers(f.text or ''))
            selected = [3,7,11] if tag=='matrix' else list(range(len(av)))
            target = av.copy()
            target[selected] *= scale
            if not np.allclose(target,bv,atol=1e-7,rtol=1e-7):
                raise ValueError('Track translation/linear validation failed')
        elif e.text != f.text:
            raise ValueError('Track count/angle/other content changed: '+path)
    wa,wb = worlds(before),worlds(after)
    if [n for n,_ in wa] != [n for n,_ in wb]:
        raise ValueError('Track world locator ordering changed')
    residual = max((float(np.max(np.abs(m[:3,3]*scale-n[:3,3])))
                    for (_,m),(_,n) in zip(wa,wb)),default=0.0)
    if residual > 1e-5:
        raise ValueError('Track world metric residual exceeds 1e-5 m')
    # The .01 root conversion is retained in the matrix product; no extra 100.
    unit = [dict(e.attrib) for e in before.iter() if local(e.tag)=='unit']
    points_a = np.asarray([m[:3,3] for name,m in wa if name not in ('L_loc','R_loc')])
    points_b = np.asarray([m[:3,3] for name,m in wb if name not in ('L_loc','R_loc')])
    perimeter = lambda p: float(np.linalg.norm(np.roll(p,-1,axis=0)-p,axis=1).sum()) if len(p) else 0.0
    return {'units_exact':unit,'matrix_node_count':len(wa),
        'all_linear_rotation_coefficients_preserved':True,
        'nontranslation_fields_and_attributes_exact':True,
        'world_locator_max_residual_m':residual,
        'locator_polyline_perimeter_before_m':perimeter(points_a),
        'locator_polyline_perimeter_after_m':perimeter(points_b),
        'root_conversion_not_multiplied':True}


def _reference(e):
    t = (e.text or '').strip()
    if t.startswith(('vehicles/', 'shaders/')):
        if e.tag in ('nodefullVisual', 'nodelessVisual'):
            return t.removesuffix('.visual_processed') + '.visual_processed', '.visual_processed'
        if e.tag == 'parent' and not t.endswith('.model'):
            return t + '.model', '.model'
        return t, ''
    return None


def _hierarchy(visual):
    nodes = {}
    parents = {}
    def walk(e, parent, world):
        name = (e.findtext('identifier') or '').strip()
        if not name or name in nodes:
            raise ValueError('Missing/duplicate skeleton node identifier')
        transform = e.find('transform')
        matrix = np.eye(4)
        if transform is not None:
            if transform.find('row0') is not None:
                rows = [_numbers(transform.findtext('row'+str(i))) for i in range(4)]
                if any(len(row) != 3 for row in rows):
                    raise ValueError('Invalid transform row')
                a = np.asarray(rows)
            else:
                a = np.asarray(_numbers(transform.text or '')).reshape(4, 3)
            matrix[:3,:3] = a[:3].T
            matrix[:3,3] = a[3]
        nodes[name] = world @ matrix
        parents[name] = parent
        for c in e.findall('node'):
            walk(c, name, nodes[name])
    for e in visual.findall('node'):
        walk(e, None, np.eye(4))
    return nodes, parents


def _skin_checks(before, after, primitive_before, primitive_after, scale):
    worlds, parents = _hierarchy(before)
    newworlds, newparents = _hierarchy(after)
    if parents != newparents:
        raise ValueError('Skeleton identifiers/parents changed')
    for name in worlds:
        if not np.allclose(worlds[name][:3,:3], newworlds[name][:3,:3], atol=0, rtol=0):
            raise ValueError('Skeleton linear matrix changed')
        if not np.allclose(worlds[name][:3,3]*scale, newworlds[name][:3,3], atol=1e-5, rtol=1e-7):
            raise ValueError('Skeleton translation scaling failed')
    sections, scaled = read_sections(primitive_before), read_sections(primitive_after)
    palettes = []
    max_residual = 0.0
    for r, rnew in zip(before.findall('renderSet'), after.findall('renderSet')):
        pal = [(n.text or '').strip() for n in r.findall('node')]
        if pal != [(n.text or '').strip() for n in rnew.findall('node')]:
            raise ValueError('Palette ordering changed')
        if set(pal) - set(worlds):
            raise ValueError('Palette names absent from skeleton')
        palettes.append(pal)
        for g in r.findall('geometry'):
            name = (g.findtext('vertices') or '').strip().removeprefix('^')
            b, new = sections[name], scaled[name]
            if b[:64].split(b'\0')[0] != b'BPVTxyznuviiiwwtb':
                continue
            n = struct.unpack_from('<I', b, 132)[0]
            rec = np.frombuffer(b, dtype=np.uint8, offset=136).reshape(n,40)
            bones = rec[:,[26,25,24]].astype(int)
            w2 = rec[:,[30,29]].astype(int)
            weights = np.column_stack((w2,255-w2.sum(1)))
            active = weights > 0
            if (weights < 0).any() or (bones[active] % 3).any() or (bones[active]//3 >= len(pal)).any():
                raise ValueError('Invalid active skin indices/weights')
            p = np.ndarray((n,3),dtype='<f4',buffer=b,offset=136,strides=(40,4)).astype(float)
            q = np.ndarray((n,3),dtype='<f4',buffer=new,offset=136,strides=(40,4)).astype(float)
            rest, result = np.zeros_like(p), np.zeros_like(p)
            for col in range(3):
                for index in np.unique((bones[:,col]//3)[active[:,col]]):
                    mask = (bones[:,col]//3 == index) & active[:,col]
                    m, nm = worlds[pal[index]], newworlds[pal[index]]
                    w = weights[mask,col,None]/255
                    rest[mask] += (p[mask] @ m[:3,:3].T + m[:3,3])*w
                    result[mask] += (q[mask] @ nm[:3,:3].T + nm[:3,3])*w
            max_residual = max(max_residual,float(np.abs(result-rest*scale).max()))
    if max_residual > 1e-5:
        raise ValueError('Skin rest residual exceeds 1e-5 m: '+str(max_residual))
    return {'hierarchy_count':len(worlds),'parents_identifiers_exact':True,
            'palettes':palettes,'active_bones_weights_valid':True,
            'skin_rest_max_residual_m':max_residual}


def _drivers(chassis, skeleton):
    groups = {}
    for root in ('groundNodes','wheels'):
        names = []
        for g in chassis.findall(root+'/group'):
            template = g.findtext('template') or ''
            start, count = int(g.findtext('startIndex')), int(g.findtext('count'))
            names.extend(template+str(i) for i in range(start,start+count))
        names.extend((e.text or '').strip() for e in chassis.findall(root+'/wheel/name'))
        groups[root] = names
    # Processor overrides name real skeleton nodes, not dimensions. Validate
    # references so preserving strings cannot silently create dead wheel drivers.
    groups['wheel_processor_overrides'] = [(e.text or '').strip()
        for e in chassis.findall('wheels/wheel//nodeOverride')]
    groups['trackNodes'] = [(e.text or '').strip() for e in chassis.findall('trackNodes/node/name')]
    more = []
    for path, e in _leaves(chassis):
        if path.startswith(('/physicalTracks[', '/tracks[')):
            if e.tag == 'wheelName' or (e.tag == 'name' and any(k in path for k in ('radiusOverrides','teethSyncs'))):
                more.append((e.text or '').strip())
            if e.tag == 'wheel' and '/bottomWheels[' in path:
                more.append((e.text or '').strip())
    groups['physical_wheel_references'] = more
    groups['drivingWheels'] = (chassis.findtext('drivingWheels') or '').split()
    missing = sorted(set(sum(groups.values(),[]))-set(skeleton))
    if missing:
        raise ValueError('Driver bones absent from lod0: '+repr(missing))
    return {'names':groups,'counts':{k:len(v) for k,v in groups.items()},'missing':missing}


def build_scaled_chassis(sources, nation, vehicle, chassis_label, scale, resource_prefix, output_dir,
                         *, allowed_output_root=None):
    """Build private native resources and an auditable merge fragment offline.

    Schema/closure failures yield status=blocked with concrete reasons and no
    resource outputs. A completed offline build remains deployment_blocked until
    UV travel, attachment fit, crash/skin rendering and runtime physics pass.
    """
    scale = _scale(scale)
    prefix = _path(resource_prefix.rstrip('/')) + '/'
    if not prefix.startswith('vehicles/'):
        raise ValueError('Private prefix must be under vehicles/')
    output = Path(output_dir).resolve()
    allowed_root = Path(allowed_output_root).resolve() if allowed_output_root is not None else Path.cwd().resolve()
    if output == allowed_root or not output.is_relative_to(allowed_root):
        raise ValueError('Output must be a subdirectory of the allowed export root: ' + str(allowed_root))
    if output.exists() and any(output.iterdir()):
        raise ValueError('Output must be empty to prevent overwriting resources')
    report = {'schema':'wot.scaled_physical_chassis.v1','status':'blocked',
        'scale':scale,'scale_evidence':{'kind':'caller_supplied_positive_uniform',
            'exact_user_editor_scale_claimed':False},
        'resource_prefix':prefix,'output_dir':str(output),'block_reasons':[],
        'deployment_blocked':True,'runtime_physical_acceptance':'not_run',
        'pending':['UV textureScale formula unverified; baseline retained',
                   'Host assembly geometry fit/anchor acceptance requires parent review',
                   'Runtime hangar/motion/terrain/LOD/crash/model-set acceptance not run'],
        'field_changes':[],'inputs':[],'resources':[],'external_references':[],
        'preservation_checks':{},'scaled_chassis_xml_bytes':None,
        'merge_contract':{'fields':list(MERGE_FIELDS),
            'method':'Replace only these children on the selected host chassis; never replace whole chassis',
            'preserve_host':['hullPosition','hull/turret/gun references','ammo','health','all unrelated chassis fields'],
            'actual_candidate_hullPosition_to_retain':'0 .970778917 0',
            'collision_models':'not in merge whitelist; host collision/armor remains parent responsibility'},
        'new_model_refs':{},'private_paths':[]}
    cache = {}
    def get(ref):
        ref = _path(ref)
        if ref not in cache:
            if isinstance(sources,Mapping):
                data = sources[ref]
            elif hasattr(sources,'read'):
                data = sources.read(ref)
            else:
                data = sources(ref)
            if not isinstance(data,bytes):
                raise ValueError('Source reader must return bytes: '+ref)
            cache[ref] = data
        return cache[ref]
    def mapped(ref):
        # Preserve full source relative path below private prefix: injective even
        # across nation/common/model-set directories.
        return prefix + ref
    try:
        xmlref = _path(f'scripts/item_defs/vehicles/{nation}/{vehicle}.xml')
        vehicle_bytes = get(xmlref)
        if getattr(sources,'native_only',False) and not vehicle_bytes.startswith(MAGIC):
            raise ValueError('Native-only vehicle XML must be packed')
        original = parse_xml(vehicle_bytes,item_defs=True)
        report['source_policy'] = {'native_packages_only':getattr(sources,'native_only',False),
            'vehicle_xml_packed':vehicle_bytes.startswith(MAGIC),
            'model_visual_packed_required':True,'cache_generation_sources_allowed':False}
        report['model_stem_closure_checks'] = []
        report['reference_normalizations'] = []
        choices = original.findall('chassis/'+chassis_label)
        if len(choices) != 1:
            raise ValueError('Exact chassis label not unique: '+chassis_label)
        native = choices[0]
        chassis = ET.Element(chassis_label)
        for tag in MERGE_FIELDS:
            e = native.find(tag)
            if e is not None:
                chassis.append(deepcopy(e))
        wheel_nodes = native.findall('wheels/wheel')
        wheeled = bool(wheel_nodes) and all(
            (wheel.findtext('nonTrack') or '').strip().lower() == 'true'
            for wheel in wheel_nodes)
        required_roots = ('models', 'wheels', 'groundNodes') if wheeled else ('models', *PHYSICS_ROOTS)
        for required in required_roots:
            if chassis.find(required) is None:
                raise ValueError('Native physical chassis block absent: '+required)
        report['chassis_kind'] = 'wheeled' if wheeled else 'tracked'
        report['native_physics_blocks'] = [tag for tag in PHYSICS_ROOTS if native.find(tag) is not None]
        wheel_collision_elements = set()
        wheel_originals, wheel_transformed = {}, {}
        if wheeled:
            from .havok_transform import transform_havok
            report['wheel_collisions'] = []
            for wheel in chassis.findall('wheels/wheel'):
                for field in ('collisionModelClient', 'collisionModelServer'):
                    element = wheel.find('hitTester/' + field)
                    if element is None or not (element.text or '').strip():
                        raise ValueError('Wheel collision reference absent: ' + field)
                    wheel_collision_elements.add(id(element))
                    logical = _path(element.text.strip())
                    ref = str(PurePosixPath(logical).with_suffix('.havok'))
                    try:
                        raw = get(ref)
                    except (FileNotFoundError, KeyError):
                        if field == 'collisionModelClient':
                            raise
                        report['wheel_collisions'].append(dict(wheel=wheel.findtext('name'),
                            field=field, source=logical, status='source_reference_retained',
                            reason='server_resource_not_shipped', synchronized=False))
                        if scale != 1:
                            report['pending'].append('Wheel server collision source retained without scaling: ' + logical)
                        continue
                    if ref not in wheel_transformed:
                        edited, proof = transform_havok(raw, scale=scale)
                        if not proof.get('exportable') or not proof.get('collision_coverage_complete'):
                            raise ValueError('Wheel Havok transform coverage incomplete: ' + ref)
                        wheel_originals[ref], wheel_transformed[ref] = raw, bytes(edited)
                        report['preservation_checks'][ref] = proof
                    element.text = mapped(logical)
                    report['wheel_collisions'].append(dict(wheel=wheel.findtext('name'), field=field,
                        source=ref, private_resource=mapped(ref), status='private_collision_scaled',
                        scale=scale, synchronized=True))
        queue = []
        for path, e in _leaves(chassis):
            if id(e) in wheel_collision_elements:
                continue
            refinfo = _reference(e)
            if refinfo:
                queue.append(refinfo[0])
            elif path.split('/')[1].split('[')[0] in PHYSICS_ROOTS:
                tag = e.tag
                action = classify_physics_leaf(path, tag)
                if action == 'scale':
                    _mul(e,scale,report['field_changes'],path)
                elif action == 'unknown':
                    raise ValueError('Unclassified native physical field: '+path)
                elif action == 'preserve_name' or action == 'preserve_empty':
                    report['field_changes'].append({'xpath':path,'before':e.text,'after':e.text,
                        'action':'preserve_style_or_node_name'})
                elif action == 'preserve_flag':
                    report['field_changes'].append({'xpath':path,'before':e.text,'after':e.text,
                        'action':'preserve_flag'})
                elif action == 'preserve_coefficient':
                    report['field_changes'].append({'xpath':path,'before':e.text,'after':e.text,
                        'action':'preserve_dimensionless_coefficient'})
                else:
                    report['field_changes'].append({'xpath':path,'before':e.text,'after':e.text,
                        'action':'preserve_uv_formula_pending' if tag=='textureScale' else 'preserve_count_angle_coefficient_or_name'})
        originals, transformed, documents, outbound = {}, {}, {}, {}
        external = set()
        while queue:
            ref = queue.pop(0)
            if ref in originals or ref in external:
                continue
            if ref.startswith('shaders/') and ref.endswith('.fx'):
                try:
                    raw = get(ref)
                    evidence = [{'resource':ref,'sha256':_sha(raw)}]
                except (FileNotFoundError,KeyError):
                    # WoT ships compiled DX11 effects, while material XML keeps
                    # the logical .fx name. Verify BOTH shipped feature levels;
                    # never fabricate source .fx bytes from an .fxo payload.
                    evidence = []
                    for level in ('10','11'):
                        compiled = ref.removesuffix('.fx')+'.'+level+'.dx11.fxo'
                        evidence.append({'resource':compiled,'sha256':_sha(get(compiled))})
                external.add(ref)
                report['external_references'].append({'resource':ref,'exists':True,
                    'resolution':'native logical effect / compiled feature-level variants',
                    'verified_payloads':evidence})
                continue
            raw = get(ref)
            if not ref.startswith('vehicles/') or (ref.endswith('.dds') and not any(ref.startswith((t.text or '').strip().split('/normal/')[0]+'/') for t in native.findall('models/undamaged'))):
                external.add(ref)
                report['external_references'].append({'resource':ref,'sha256':_sha(raw),'exists':True})
                continue
            originals[ref] = raw
            if ref.endswith(('.model','.visual_processed','.track')):
                doc = LosslessXML(raw)
                if ref.endswith(('.model','.visual_processed')) and not doc.packed:
                    raise ValueError('Native packed model/visual required; decoded cache rejected: '+ref)
                documents[ref] = doc
                refs = []
                for e in doc.root.iter():
                    rr = _reference(e)
                    if rr:
                        refs.append(rr[0])
                if ref.endswith('.visual_processed'):
                    refs.append(ref.removesuffix('.visual_processed')+'.primitives_processed')
                outbound[ref] = refs
                queue.extend(refs)
            elif ref.endswith(('.primitives_processed','.dds')):
                pass
            else:
                raise ValueError('Unverified private resource type: '+ref)
        for ref, raw in originals.items():
            changes = []
            if ref.endswith('.primitives_processed'):
                transformed[ref], checks = scale_primitives(raw,scale)
                report['preservation_checks'][ref] = checks
                continue
            if ref not in documents:
                transformed[ref] = raw
                continue
            doc = documents[ref]
            if ref.endswith('.visual_processed'):
                scale_visual(doc,scale,changes)
            elif ref.endswith('.track'):
                scale_track(doc,scale,changes)
            else:
                for path,e in _leaves(doc.root):
                    if ('/visibilityBox[' in path or '/boundingBox[' in path) and e.tag in ('min','max'):
                        _mul(e,scale,changes,path)
                    elif e.tag=='extent':
                        changes.append({'xpath':path,'before':e.text,'after':e.text,
                            'action':'preserve_native_LOD_extent_value_and_type'})
            for path,e in _leaves(doc.root):
                rr = _reference(e)
                if rr and rr[0] in originals:
                    before = e.text
                    e.text = mapped(rr[0])
                    if rr[1]:
                        e.text = e.text.removesuffix(rr[1])
                        if (before or '').strip().endswith(rr[1]):
                            report['reference_normalizations'].append({'resource':ref,'xpath':path,
                                'before':before,'after':e.text,'reason':'engine_model_reference_requires_stem'})
                    changes.append({'xpath':path,'before':before,'after':e.text,'action':'private_reference'})
            edited = doc.serialize()
            reread = LosslessXML(edited)
            if doc.packed:
                # Keep reader objects alive: type maps use element identities.
                original_doc=LosslessXML(raw)
                oldnodes=list(_elements(original_doc.root))
                newnodes=list(_elements(reread.root))
                editednodes=dict(_elements(doc.root))
                if [p for p,_ in oldnodes]!=[p for p,_ in newnodes]:
                    raise ValueError('Packed structure changed')
                for (path,a),(_,b) in zip(oldnodes,newnodes):
                    av,bv=original_doc.values[id(a)],reread.values[id(b)]
                    if av.kind!=bv.kind:
                        raise ValueError('Native packed type changed: '+ref+path)
                    if (editednodes[path].text or '')==(a.text or '') and av.payload!=bv.payload:
                        raise ValueError('Unchanged native packed payload changed: '+ref+path)
            if ET.tostring(reread.root) != ET.tostring(doc.root):
                # Decimal text is rounded to binary float32; validate values and
                # tags structurally rather than demand identical decimal glyphs.
                a,b = list(_leaves(doc.root)),list(_leaves(reread.root))
                if [p for p,_ in a] != [p for p,_ in b]:
                    raise ValueError('XML readback structure mismatch')
                for (path,e),(_,f) in zip(a,b):
                    if (e.text or '') == (f.text or ''):
                        continue
                    try:
                        av,bv = _numbers(e.text or ''),_numbers(f.text or '')
                        if len(av)!=len(bv) or not np.allclose(av,bv,rtol=1e-7,atol=1e-7):
                            raise ValueError('Numeric readback mismatch: '+path)
                    except ValueError as exc:
                        raise ValueError('XML readback mismatch '+ref+path) from exc
            transformed[ref] = edited
            report['field_changes'].extend(dict(c,resource=ref) for c in changes)
            report['preservation_checks'][ref] = {'format_preserved':True,
                'original_roundtrip':'exact_packed' if doc.packed else 'semantic_plaintext',
                'packed_exact_original_roundtrip':True if doc.packed else None,
                'structured_binary_readback':True}
            if ref.endswith('.track'):
                report['preservation_checks'][ref]['track_units_and_geometry'] = _track_checks(
                    LosslessXML(originals[ref]).root,reread.root,scale)
        skeleton = None
        for ref,doc in documents.items():
            if not ref.endswith('.visual_processed'):
                continue
            pp = ref.removesuffix('.visual_processed')+'.primitives_processed'
            before,after = LosslessXML(originals[ref]).root,LosslessXML(transformed[ref]).root
            check = _skin_checks(before,after,originals[pp],transformed[pp],scale)
            report['preservation_checks'][ref]['skin'] = check
            # Exact material trees (shader, alphaReference, ANM_R, UV settings),
            # except references intentionally mapped to private local textures.
            mats_a = before.findall('.//material')
            mats_b = after.findall('.//material')
            if len(mats_a)!=len(mats_b):
                raise ValueError('Material count changed')
            for a,b in zip(mats_a,mats_b):
                for e in a.iter():
                    rr = _reference(e)
                    if rr and rr[0] in originals:
                        e.text = mapped(rr[0])
                if ET.tostring(a)!=ET.tostring(b):
                    raise ValueError('Material shader/alpha/sourceDDS contract changed')
            report['preservation_checks'][ref]['material_contract_exact_except_private_refs'] = True
            if ref.endswith('/normal/lod0/Chassis.visual_processed') and '/_skins/' not in ref:
                skeleton,_ = _hierarchy(before)
        if skeleton is None:
            raise ValueError('No base lod0 Chassis skeleton for driver validation')
        report['driver_contract'] = _drivers(chassis,skeleton)
        originals.update(wheel_originals)
        transformed.update(wheel_transformed)
        for e in chassis.iter():
            rr = _reference(e)
            if rr and rr[0] in originals:
                e.text = mapped(rr[0])
        # Every rewritten path resolves in exactly this output set. Same-vehicle
        # state/model-set/parent refs must not escape through original paths.
        verified_refs = []
        for ref,doc in documents.items():
            root = LosslessXML(transformed[ref]).root
            for e in root.iter():
                rr = _reference(e)
                if rr:
                    expected = mapped(rr[0]) if rr[0] in originals else rr[0]
                    if expected.startswith(prefix):
                        src = expected[len(prefix):]
                        if src not in transformed:
                            raise ValueError('Private closure reference missing: '+expected)
                    elif expected not in external:
                        raise ValueError('Unverified external reference: '+expected)
                    verified_refs.append(expected)
            if ref.endswith('.model'):
                for e in root:
                    if e.tag in ('nodefullVisual','nodelessVisual'):
                        stem=(e.text or '').strip()
                        if stem.endswith(('.visual_processed','.primitives_processed','.visual')):
                            raise ValueError('Model visual reference must be extensionless stem: '+stem)
                        visual=stem+'.visual_processed'
                        primitive=stem+'.primitives_processed'
                        if not stem.startswith(prefix) or any(p[len(prefix):] not in transformed for p in (visual,primitive)):
                            raise ValueError('Engine stem visual/primitive closure incomplete: '+stem)
                        report['model_stem_closure_checks'].append({'model':mapped(ref),'field':e.tag,
                            'stem':stem,'visual':visual,'primitives':primitive,
                            'visual_exists':True,'primitives_exists':True})
            if ref.endswith('.visual_processed'):
                verified_refs.append(mapped(ref.removesuffix('.visual_processed')+'.primitives_processed'))
        for e in chassis.iter():
            rr = _reference(e)
            if rr and rr[0].startswith(prefix) and rr[0][len(prefix):] not in transformed:
                logical_havok = str(PurePosixPath(rr[0][len(prefix):]).with_suffix('.havok'))
                if id(e) not in wheel_collision_elements or logical_havok not in transformed:
                    raise ValueError('Chassis merge reference missing')
        report['closure_verified'] = True
        report['verified_reference_count'] = len(verified_refs)
        report['private_paths'] = sorted(mapped(ref) for ref in transformed)
        report['new_model_refs'] = {path:(e.text or '').strip() for path,e in _leaves(chassis.find('models'),'models')}
        fragment = ET.tostring(chassis,encoding='utf-8',xml_declaration=True)
        report['scaled_chassis_xml_bytes'] = fragment
        output.mkdir(parents=True,exist_ok=True)
        for ref,raw in transformed.items():
            dest = output/'res'/mapped(ref)
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(raw)
            if dest.read_bytes()!=raw:
                raise ValueError('Written resource readback failed')
            report['resources'].append({'source_resource':ref,'private_resource':mapped(ref),
                'source_sha256':_sha(originals[ref]),'sha256':_sha(raw),'bytes':len(raw)})
        (output/'scaled_chassis.xml').write_bytes(fragment)
        report['status'] = 'offline_candidate_built'
    except (ValueError,KeyError,FileNotFoundError,struct.error,ET.ParseError,OverflowError) as exc:
        report['block_reasons'].append(type(exc).__name__+': '+str(exc))
    # Re-read immutable inputs after build to detect source changes/races.
    for ref,raw in cache.items():
        try:
            if isinstance(sources,Mapping):
                reread = sources[ref]
            elif hasattr(sources,'read'):
                reread = sources.read(ref)
            else:
                reread = sources(ref)
            same = reread == raw
        except (OSError,KeyError):
            same = False
        report['inputs'].append({'resource':ref,'sha256':_sha(raw),'unchanged_after_build':same,
            'origin':getattr(sources,'origins',{}).get(ref,'explicit resource reader')})
        if not same:
            report['block_reasons'].append('Source changed during build: '+ref)
            report['status'] = 'blocked'
    output.mkdir(parents=True,exist_ok=True)
    serializable = dict(report)
    serializable.pop('scaled_chassis_xml_bytes')
    serializable['scaled_chassis_xml_path'] = str(output/'scaled_chassis.xml') if report['scaled_chassis_xml_bytes'] else None
    (output/'manifest.json').write_text(json.dumps(serializable,ensure_ascii=False,indent=2),encoding='utf-8')
    return report
