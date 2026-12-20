"""Equal-length transforms of explicitly owned WoT collision mesh branches.

No filesystem or engine access. This is not a general Havok writer: physics and
trigger branches are retained, not scaled. Export callers must inspect the scope
and runtime_verified flags, not mistake collision coverage for engine acceptance.
"""
import hashlib
import math
import numbers
import struct

import numpy as np

from .havok import sections
from .havok_mesh import TagMeshReader


class HavokTransformError(ValueError):
    """Fail-closed transform error with a JSON-serializable diagnostic report."""
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def _arguments(raw, scale, translation):
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise ValueError('raw must be bytes-like')
    if isinstance(scale, (bool, np.bool_)) or not isinstance(scale, numbers.Real):
        raise ValueError('scale must be a positive finite uniform scalar')
    scale = float(scale)
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('scale must be a positive finite uniform scalar')
    try:
        values = tuple(translation)
    except TypeError as exc:
        raise ValueError('translation must contain exactly three finite numbers') from exc
    if len(values) != 3 or any(isinstance(v, (bool, np.bool_)) or
            not isinstance(v, numbers.Real) or not math.isfinite(float(v)) for v in values):
        raise ValueError('translation must contain exactly three finite numbers')
    return bytes(raw), scale, np.asarray(values, dtype=float)


class _Transform:
    def __init__(self, raw, scale, translation, report):
        self.raw, self.scale, self.translation, self.report = raw, scale, translation, report
        self.reader = TagMeshReader(raw)
        self.buffer = bytearray(raw)
        self.patches = {}
        tree = sections(raw, 0, len(raw))
        data_sections = [x for x in tree[0]['children'] if x['tag'] == 'DATA']
        if len(data_sections) != 1:
            raise ValueError('Expected exactly one DATA section')
        self.data_start = data_sections[0]['start'] + 8
        self.target_shapes, self.target_data = set(), set()
        self.body_rows, self.handles = [], []
        self.section_items, self.simd_items = set(), set()

    def lineage(self, ti):
        seen = set()
        while ti:
            if ti in seen or not 0 < ti < len(self.reader.types):
                raise ValueError('Invalid TYPE inheritance')
            seen.add(ti)
            yield ti, self.reader.types[ti]
            ti = self.reader.types[ti].get('parent', 0)

    def size(self, ti):
        for _, t in self.lineage(ti):
            if 'size' in t:
                return t['size']
        raise ValueError('Missing effective TYPE size')

    def member(self, ti, name, offset, size):
        for _, t in self.lineage(ti):
            for f in t.get('fields', []):
                if f['name'] == name:
                    if f['offset'] != offset or self.size(f['type']) != size:
                        raise ValueError('Unsupported TYPE field ABI: ' + name)
                    return f['type']
        raise ValueError('Missing TYPE field: ' + name)

    def item(self, index, name, size, count=None):
        if not 0 < index < len(self.reader.items):
            raise ValueError('Invalid ITEM reference')
        item = self.reader.items[index]
        names = (name,) if isinstance(name, str) else tuple(name)
        if item['type'] not in names or self.size(item['type_id']) != size:
            raise ValueError('Unsupported ITEM type/size: %s expected %s/%s' %
                             (item['type'], names, size))
        if count is not None and item['count'] != count:
            raise ValueError('Unexpected ITEM count: ' + str(index))
        return item, self.reader.item_bytes(index, size, set(names))

    def ref(self, data, offset=0):
        return struct.unpack_from('<I', data, offset)[0]

    def text(self, index):
        _, b = self.item(index, 'char', 1)
        if not b or b[-1] != 0 or b'\0' in b[:-1]:
            raise ValueError('Invalid name ITEM string')
        return b[:-1].decode('utf-8')

    def pointers(self, index):
        if not index:
            return []
        it, b = self.item(index, 'hkRefPtr', 4)
        self.member(it['type_id'], 'ptr', 0, 4)
        return list(struct.unpack('<%dI' % it['count'], b))

    def graph(self):
        roots = [i for i, x in enumerate(self.reader.items)
                 if x['count'] and x['type'] == 'hkRootLevelContainer']
        if len(roots) != 1:
            raise ValueError('Expected one root container')
        it, b = self.item(roots[0], 'hkRootLevelContainer', 4, 1)
        self.member(it['type_id'], 'namedVariants', 0, 4)
        variants, vb = self.item(self.ref(b), 'hkRootLevelContainer::NamedVariant', 12)
        for name, offset in [('name', 0), ('className', 4), ('variant', 8)]:
            self.member(variants['type_id'], name, offset, 4)
        pending = []
        for j in range(variants['count']):
            class_name = self.text(self.ref(vb, j*12+4))
            if class_name not in ('hkResourceContainer', 'hkMemoryResourceContainer'):
                raise ValueError('Unrecognized root resource container class')
            pending.append(self.ref(vb, j*12+8))
        seen = set()
        while pending:
            ci = pending.pop()
            if ci in seen:
                raise ValueError('Shared/cyclic resource container graph')
            seen.add(ci)
            it, b = self.item(ci, 'hkMemoryResourceContainer', 12, 1)
            for name, offset in [('name', 0), ('resourceHandles', 4), ('children', 8)]:
                self.member(it['type_id'], name, offset, 4)
            for hi in self.pointers(self.ref(b, 4)):
                hit, hb = self.item(hi, 'hkMemoryResourceHandle', 12, 1)
                for name, offset in [('variant', 0), ('name', 4), ('references', 8)]:
                    self.member(hit['type_id'], name, offset, 4)
                self.handles.append({'handle_item': hi, 'name': self.text(self.ref(hb, 4)),
                                     'variant_item': self.ref(hb)})
            pending.extend(self.pointers(self.ref(b, 8)))
        collision = [x for x in self.handles if x['name'] == 'Collision Physics Data']
        if len(collision) != 1:
            raise ValueError('Expected one explicitly named Collision Physics Data handle')
        system_id = collision[0]['variant_item']
        it, b = self.item(system_id, 'hknpPhysicsSystemData', 56, 1)
        self.member(it['type_id'], 'bodyCinfos', 8, 4)
        body_id = self.ref(b, 8)
        self.report['collision_system_item'] = system_id
        self.report['resource_handles'] = self.handles
        if not body_id:
            raise ValueError('Collision system has no bodyCinfos')
        bit, bb = self.item(body_id, 'hknpPhysicsSystemData::ExtendedBodyCinfo', 160)
        for name, offset, size in [('shape', 0, 4), ('materialId', 16, 2),
                ('name', 20, 4), ('position', 48, 16), ('orientation', 64, 16)]:
            self.member(bit['type_id'], name, offset, size)
        if not bit['count']:
            raise ValueError('Collision system has zero bodies')
        for j in range(bit['count']):
            at = j*160
            shape_id = self.ref(bb, at)
            row = {'body_item': body_id, 'body_ordinal': j, 'shape_item': shape_id,
                   'name': self.text(self.ref(bb, at+20)),
                   'position': list(struct.unpack_from('<3f', bb, at+48)),
                   'orientation': list(struct.unpack_from('<4f', bb, at+64))}
            self.body_rows.append(row)
            # Count every collision body before checking any supported shape.
        self.report['collision_bodies'] = self.body_rows
        self.report['collision_body_count'] = len(self.body_rows)
        unsupported = []
        for row in self.body_rows:
            si = row['shape_item']
            if not 0 < si < len(self.reader.items):
                unsupported.append({'body': row['name'], 'reason': 'invalid shape reference'})
                continue
            if self.reader.items[si]['type'] != 'hknpCompressedMeshShape':
                unsupported.append({'body': row['name'], 'shape_item': si,
                                    'reason': self.reader.items[si]['type']})
                continue
            sit, sb = self.item(si, 'hknpCompressedMeshShape', 52, 1)
            for name, offset, size in [('data', 28, 4), ('numTriangles', 40, 4),
                    ('numConvexShapes', 44, 4), ('externShapes', 48, 4),
                    ('convexRadius', 8, 4), ('properties', 20, 4)]:
                self.member(sit['type_id'], name, offset, size)
            if self.ref(sb, 44) or self.ref(sb, 48):
                unsupported.append({'body': row['name'], 'reason': 'embedded/external convex shapes'})
                continue
            if self.scale != 1 and self.ref(sb, 20):
                unsupported.append({'body': row['name'], 'reason': 'unhandled shape property lengths'})
                continue
            di = self.ref(sb, 28)
            self.item(di, 'hknpCompressedMeshShapeData', 128, 1)
            row['data_item'] = di
            self.target_shapes.add(si)
            self.target_data.add(di)
        self.report['unsupported_collision_bodies'] = unsupported
        if unsupported:
            raise ValueError('Collision coverage incomplete: unsupported body shapes')
        self.check_aliases(body_id)

    def check_aliases(self, collision_body_id):
        # The native physics and trigger branches are deliberately immutable.
        # Never mutate a collision shape also referenced by another body/instance.
        for ii, it in enumerate(self.reader.items):
            if not it['count']:
                continue
            if it['type'] == 'hknpPhysicsSystemData' and ii != self.report['collision_system_item']:
                _, b = self.item(ii, it['type'], 56, 1)
                self.member(it['type_id'], 'bodyCinfos', 8, 4)
                if self.ref(b, 8) == collision_body_id:
                    raise ValueError('Collision body array aliases a noncollision system')
            if it['type'] == 'hknpPhysicsSystemData::ExtendedBodyCinfo' and ii != collision_body_id:
                _, b = self.item(ii, it['type'], 160)
                self.member(it['type_id'], 'shape', 0, 4)
                if any(self.ref(b, j*160) in self.target_shapes for j in range(it['count'])):
                    raise ValueError('Collision shape aliases a noncollision body')
            if any(t.get('name') == 'hknpShapeInstance' for _, t in self.lineage(it['type_id'])):
                if self.size(it['type_id']) != 64:
                    raise ValueError('Unknown shape-instance ABI prevents ownership proof')
                self.member(it['type_id'], 'shape', 48, 4)
                b = self.reader.item_bytes(ii, 64)
                if any(self.ref(b, j*64+48) in self.target_shapes for j in range(it['count'])):
                    raise ValueError('Collision shape aliases a compound instance')
            if it['type'] == 'hknpCompressedMeshShape' and ii not in self.target_shapes:
                _, b = self.item(ii, it['type'], 52, 1)
                self.member(it['type_id'], 'data', 28, 4)
                if self.ref(b, 28) in self.target_data:
                    raise ValueError('Collision data aliases a noncollision shape')

    def write_float(self, relative, value, label):
        if not math.isfinite(value):
            raise ValueError('Nonfinite transformed field: ' + label)
        at = self.data_start + relative
        try:
            new = struct.pack('<f', value)
        except (OverflowError, struct.error) as exc:
            raise ValueError('float32 overflow: ' + label) from exc
        if not math.isfinite(struct.unpack('<f', new)[0]):
            raise ValueError('float32 overflow: ' + label)
        old = self.raw[at:at+4]
        if len(old) != 4:
            raise ValueError('Field outside DATA')
        previous = self.patches.get(at)
        if previous and previous['new_hex'] != new.hex():
            raise ValueError('Conflicting field alias: ' + label)
        self.patches[at] = {'offset': at, 'old_hex': old.hex(), 'new_hex': new.hex(),
                            'field': label}
        self.buffer[at:at+4] = new

    def xyz(self, relative, factor, delta, label):
        values = struct.unpack_from('<3f', self.reader.data, relative)
        if not np.isfinite(values).all():
            raise ValueError('Nonfinite active coordinate: ' + label)
        for k, value in enumerate(values):
            # Preserve original bytes, including signed zero, for exact no-op.
            if factor == 1 and delta[k] == 0:
                continue
            self.write_float(relative+k*4, factor*value+delta[k], label+'.'+str(k))

    def box(self, relative, factor, delta, label):
        lo = np.asarray(struct.unpack_from('<3f', self.reader.data, relative))
        hi = np.asarray(struct.unpack_from('<3f', self.reader.data, relative+16))
        if not np.isfinite([lo, hi]).all() or np.any(lo > hi):
            raise ValueError('Nonfinite/inverted active bounds: ' + label)
        self.xyz(relative, factor, delta, label+'.min')
        self.xyz(relative+16, factor, delta, label+'.max')

    def data_abi(self, di):
        it, b = self.item(di, 'hknpCompressedMeshShapeData', 128, 1)
        tree_ti = self.member(it['type_id'], 'meshTree', 0, 96)
        if self.reader.types[tree_ti].get('name') != 'hknpCompressedMeshShapeTree':
            raise ValueError('Unsupported concrete mesh tree')
        for name, offset, size in [('domain', 16, 32), ('sections', 64, 4),
                ('primitives', 68, 4), ('sharedVerticesIndex', 72, 4)]:
            self.member(tree_ti, name, offset, size)
        simd_ti = self.member(it['type_id'], 'simdTree', 96, 8)
        self.member(simd_ti, 'nodes', 0, 4)
        self.member(it['type_id'], 'hasSimdTree', 116, 1)
        sec_id = self.ref(b, 64)
        sec, sb = self.item(sec_id, 'hkcdStaticMeshTree::Section', 96)
        for name, offset, size in [('domain', 16, 32), ('codecParms', 48, 24),
                ('numPackedVertices', 88, 1), ('numPrimitives', 89, 1)]:
            self.member(sec['type_id'], name, offset, size)
        simd_id = self.ref(b, 96)
        if simd_id:
            si, _ = self.item(simd_id, 'hkcdSimdTree::Node', 128)
            for name, offset in [('lx', 0), ('hx', 16), ('ly', 32),
                                 ('hy', 48), ('lz', 64), ('hz', 80)]:
                self.member(si['type_id'], name, offset, 16)
            self.member(si['type_id'], 'data', 96, 16)
            self.member(si['type_id'], 'isLeaf', 112, 1)
        elif b[116]:
            raise ValueError('hasSimdTree set with null nodes')
        return it, sec_id, sec, sb, simd_id

    def prepare_geometry(self):
        metadata = {}
        self.original_meshes = {}
        for di in sorted(self.target_data):
            metadata[di] = self.data_abi(di)
            mesh = self.reader.mesh(di)
            if not len(mesh['indices']):
                raise ValueError('Empty collision mesh cannot establish coverage')
            self.original_meshes[di] = mesh
            self.section_items.add(metadata[di][1])
            if metadata[di][4]:
                self.simd_items.add(metadata[di][4])
        untouched = []
        for ii, it in enumerate(self.reader.items):
            if it['type'] != 'hknpCompressedMeshShapeData' or ii in self.target_data or not it['count']:
                continue
            _, b = self.item(ii, it['type'], 128, 1)
            self.member(it['type_id'], 'meshTree', 0, 96)
            self.member(it['type_id'], 'simdTree', 96, 8)
            if self.ref(b, 64) in self.section_items or self.ref(b, 96) in self.simd_items:
                raise ValueError('Collision sections/SIMD alias noncollision data')
            untouched.append({'data_item': ii, 'status': 'untouched', 'payload_byte_exact': True})
        self.report['untouched_noncollision_meshes'] = untouched
        sentinel_sections = 0
        active_lanes = skipped_lanes = 0
        for di, (it, sec_id, sec, sb, simd_id) in metadata.items():
            at = it['offset']
            self.box(at+16, self.scale, np.zeros(3), 'mesh[%d].domain' % di)
            for j in range(sec['count']):
                sa = sec['offset']+j*96
                nv, nt = sb[j*96+88], sb[j*96+89]
                if not nt:
                    sentinel_sections += 1
                    continue
                self.box(sa+16, self.scale, np.zeros(3), 'section[%d:%d].domain' % (sec_id, j))
                if nv:
                    self.xyz(sa+48, self.scale, np.zeros(3), 'section.codec.offset')
                    self.xyz(sa+60, self.scale, np.zeros(3), 'section.codec.scale')
                else:
                    sentinel_sections += 1
                # No-packed-vertex codec values can legitimately be FLT_MAX/-inf.
            if not simd_id:
                continue
            ni, nb = self.item(simd_id, 'hkcdSimdTree::Node', 128)
            for j in range(ni['count']):
                for lane in range(4):
                    lo = [struct.unpack_from('<f', nb, j*128+k*32+lane*4)[0] for k in range(3)]
                    hi = [struct.unpack_from('<f', nb, j*128+k*32+16+lane*4)[0] for k in range(3)]
                    valid = all(math.isfinite(a) and math.isfinite(b) and a <= b and
                                abs(a) < 1e30 and abs(b) < 1e30 for a, b in zip(lo, hi))
                    if not valid:
                        skipped_lanes += 1
                        continue
                    active_lanes += 1
                    if self.scale != 1:
                        for k in range(3):
                            self.write_float(ni['offset']+j*128+k*32+lane*4,
                                             lo[k]*self.scale, 'simd.bounds.lo')
                            self.write_float(ni['offset']+j*128+k*32+16+lane*4,
                                             hi[k]*self.scale, 'simd.bounds.hi')
        for si in self.target_shapes:
            it, b = self.item(si, 'hknpCompressedMeshShape', 52, 1)
            radius = struct.unpack_from('<f', b, 8)[0]
            if not math.isfinite(radius) or radius < 0:
                raise ValueError('Invalid shape convexRadius')
            if self.scale != 1:
                self.write_float(it['offset']+8, radius*self.scale, 'shape.convexRadius')
        for row in self.body_rows:
            q = np.asarray(row['orientation'])
            if not np.isfinite(q).all() or abs(np.linalg.norm(q)-1) > 1e-3:
                raise ValueError('Invalid collision body orientation')
            it = self.reader.items[row['body_item']]
            self.xyz(it['offset']+160*row['body_ordinal']+48, self.scale, self.translation,
                     'collision.body.position')
        self.report.update(preserved_sentinel_sections=sentinel_sections,
                           simd_active_lanes=active_lanes, simd_preserved_sentinel_lanes=skipped_lanes)

    def cached_bounds(self):
        flags = [x for x in self.handles if x['name'] == 'HKBodyFlagsData']
        if len(flags) != 1:
            raise ValueError('Expected one HKBodyFlagsData cached-bounds handle')
        fi = flags[0]['variant_item']
        it, _ = self.item(fi, 'HKBodyFlagsData', 48, 1)
        self.member(it['type_id'], 'minBounds_', 16, 16)
        self.member(it['type_id'], 'maxBounds_', 32, 16)
        self.box(it['offset']+16, self.scale, self.translation, 'body_flags.cached_bounds')
        self.report['cached_bounds_item'] = fi

    @staticmethod
    def rotation(q):
        x, y, z, w = np.asarray(q)/np.linalg.norm(q)
        return np.asarray([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])

    def verify(self):
        result = bytes(self.buffer)
        new = TagMeshReader(result)
        if new.items != self.reader.items or new.types != self.reader.types:
            raise ValueError('ITEM/TYPE metadata changed')
        if len(result) != len(self.raw):
            raise ValueError('Tagfile length changed')
        allowed = {i for p in self.patches for i in range(p, p+4)}
        changed = {i for i, (a, b) in enumerate(zip(self.raw, result)) if a != b}
        if not changed <= allowed:
            raise ValueError('Bytes outside field whitelist changed')
        restored = bytearray(result)
        for p, edit in self.patches.items():
            restored[p:p+4] = bytes.fromhex(edit['old_hex'])
        if bytes(restored) != self.raw:
            raise ValueError('Original-byte rollback failed')
        meshes = {di: new.mesh(di) for di in self.target_data}
        max_error = 0.
        for di, a in self.original_meshes.items():
            b = meshes[di]
            if not np.array_equal(a['indices'], b['indices']) or a['primitive_ids'] != b['primitive_ids'] or a['section_ids'] != b['section_ids']:
                raise ValueError('Collision topology/IDs changed')
        for row in self.body_rows:
            a = self.original_meshes[row['data_item']]['positions']
            b = meshes[row['data_item']]['positions']
            rotation = self.rotation(row['orientation'])
            it = new.items[row['body_item']]
            at = it['offset']+160*row['body_ordinal']+48
            position = np.asarray(struct.unpack_from('<3f', new.data, at))
            expected = (a@rotation.T+row['position'])*self.scale+self.translation
            actual = b@rotation.T+position
            error = float(np.max(np.abs(actual-expected)))
            max_error = max(max_error, error)
            if not math.isfinite(error) or error > 1e-5:
                raise ValueError('Reparsed collision world geometry exceeds 1e-5m tolerance')
        edits = [self.patches[p] for p in sorted(self.patches)
                 if self.patches[p]['old_hex'] != self.patches[p]['new_hex']]
        self.report.update(status='transformed', collision_coverage_complete=True,
            exportable=True, output_bytes=len(result), output_sha256=hashlib.sha256(result).hexdigest(),
            changed_bytes=len(changed), changed_fields=len(edits), changes=edits,
            byte_length_equal=True, item_table_equal=True, type_metadata_equal=True,
            indices_and_ids_equal=True, non_whitelist_bytes_equal=True,
            rollback_original_bytes_exact=True, numeric_inverse_byte_exact_guaranteed=False,
            numeric_inverse_roundtrip_tested=False, max_world_error_m=max_error,
            tolerance_m=1e-5, source_bytes_immutable=True)
        return result, self.report


def transform_havok(raw, scale=1.0, translation=(0, 0, 0), *, allow_partial_inspection=False):
    """Transform complete direct collision coverage; retain all other branches.

    world_new = scale * world_old + translation. Mesh-local coordinates are
    scaled; body positions receive scale*p+translation; body orientations stay
    unchanged. No additional rotation, nonuniform scale or topology edits.

    Unsupported/ambiguous collision ownership fails with HavokTransformError.
    allow_partial_inspection returns the ORIGINAL bytes plus a diagnostic report
    on failure, never a partially transformed export. exportable means this
    collision-only structural contract passed, not whole-resource or runtime
    physics acceptance. Exact rollback uses original bytes, not inverse floats.
    """
    original, scale, translation = _arguments(raw, scale, translation)
    if not isinstance(allow_partial_inspection, bool):
        raise ValueError('allow_partial_inspection must be bool')
    report = {'schema': 'wot.havok_transform.v1', 'status': 'inspecting',
        'scale': scale, 'translation': translation.tolist(), 'supports_rotation': False,
        'scope': 'explicit_collision_system_only', 'physics_trigger_scaled': False,
        'full_resource_scaled': False, 'runtime_verified': False, 'game_tested': False,
        'collision_client_server_role_inferred': False, 'server_physics_synchronized': False,
        'exportable': False,
        'collision_coverage_complete': False, 'input_bytes': len(original),
        'input_sha256': hashlib.sha256(original).hexdigest(),
        'numeric_inverse_byte_exact_guaranteed': False, 'file_io_performed': False}
    try:
        worker = _Transform(original, scale, translation, report)
        report['sdk_version'] = worker.reader.sdk
        worker.graph()
        worker.prepare_geometry()
        worker.cached_bounds()
        return worker.verify()
    except (ValueError, KeyError, IndexError, StopIteration, struct.error, OverflowError) as exc:
        report.update(status='diagnostic_only' if allow_partial_inspection else 'blocked',
            exportable=False, collision_coverage_complete=False, error=str(exc),
            output_is_original=bool(allow_partial_inspection), partial_export_produced=False)
        if allow_partial_inspection:
            return original, report
        raise HavokTransformError(str(exc), report) from exc
