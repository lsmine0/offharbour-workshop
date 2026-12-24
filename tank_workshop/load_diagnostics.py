"""Read-only load-chain diagnostics and an optional Chinese PySide6 panel.

Public entry points:
    diagnose_export(Path(resource), vehicle_rel=None, *, sources=None,
                    runtime_feedback=None) -> list[Finding]
    diagnose_template(sources, vehicle_rel, *, runtime_feedback=None)
    diagnose_scene(scene)
    show_diagnostics(parent=None, *, scene=None, sources=None, resource=None,
                     vehicle_rel=None, runtime_feedback=None)

Only declared references are required. No deployment, game launch, asset repair,
or assertion of full game compatibility is performed. Geometry is checked from
raw byte offsets and actual triangle/UV differentials, not exporter/readback
agreement. ClientSources can supply inherited resources behind an export overlay.
"""
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
import json
import struct
import xml.etree.ElementTree as ET

import numpy as np
from .native import parse_xml, read_sections
from .i18n import tr

STATUS_LABELS = {'pass': 'Pass', 'warning': 'Warning', 'fail': 'Fail', 'unverified': 'Not in-game verified'}
KNOWN_RUNTIME_FEEDBACK = 'User reported this new vehicle visible and coordinates correct, but materials/shadows abnormal; this feedback is not in-game certification of all exported files.'


@dataclass(frozen=True)
class Finding:
    code: str
    status: str
    path: str
    reason: str
    remedy: str
    details: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in STATUS_LABELS:
            raise ValueError('Unknown diagnostic status: ' + self.status)

    @property
    def severity(self):
        return self.status

    @property
    def message(self):
        return self.reason

    def to_dict(self):
        return asdict(self)


def report_json(findings):
    """JSON includes explicit scope; pass means offline structural checks only."""
    return json.dumps({'schema': 'tank_workshop.load_diagnostics.v1',
                       'scope': 'Offline structure check; passing does not mean the game fully passes',
                       'known_runtime_feedback': KNOWN_RUNTIME_FEEDBACK,
                       'findings': [f.to_dict() for f in findings]}, ensure_ascii=False, indent=2)


def report_text(findings):
    lines = ['New-vehicle load diagnostics (passing only means that offline check passed)', KNOWN_RUNTIME_FEEDBACK]
    for f in findings:
        lines.append(f'[{STATUS_LABELS[f.status]}] {f.code}\nPath: {f.path}\nReason: {f.reason}\nAction: {f.remedy}')
    return '\n\n'.join(lines)


def _runtime_findings(feedback, path):
    findings = [Finding('runtime.scope', 'unverified', str(path),
                        'This report checks the offline resource chain; it does not verify the file complete in-game loading, dynamic effects, materials or shadows.',
                        'Confirm display, coordinates, materials and shadows separately with the corresponding exported in-game screenshots/logs.',
                        {'known_user_feedback': KNOWN_RUNTIME_FEEDBACK})]
    if feedback:
        # These are caller-supplied observations, never inferred from a successful parse.
        for key, label in (('visible', 'Model visible'), ('coordinates_correct', 'Coordinates correct')):
            if key in feedback:
                value = feedback[key]
                findings.append(Finding('runtime.' + key, 'warning' if value is not True else 'pass',
                                        str(path), f'User feedback: {label}：' + ('Yes' if value is True else 'To confirm/abnormal'),
                                        'Keep the exported version and screenshots of this feedback; it does not prove other rendering items pass.',
                                        {'source': 'user_feedback', 'value': value}))
        if feedback.get('material_shadow_issue'):
            findings.append(Finding('runtime.material_shadow', 'warning', str(path),
                                    'User feedback: materials/shadows still abnormal; model visible and coordinates correct do not equal correct rendering.',
                                    'Check N/T/B, UV tangents, ANM channel, DDS/mipmap and shader, then retest under the same lighting.',
                                    {'source': 'user_feedback'}))
    return findings


class _Resources:
    def __init__(self, root=None, sources=None):
        self.root = Path(root).resolve() if root is not None else None
        self.sources = sources

    @staticmethod
    def relative(rel):
        p = PurePosixPath(str(rel).replace('\\', '/').strip())
        if not str(rel).strip() or p.is_absolute() or '..' in p.parts or ':' in str(p):
            raise ValueError('Resource references must be package-relative paths: ' + str(rel))
        return str(p)

    def display(self, rel):
        return str(self.root / rel) if self.root else 'Client resource: ' + rel

    def read(self, rel):
        rel = self.relative(rel)
        if self.root is not None:
            path = self.root / rel
            # Refuse to follow a resource symlink out of the selected diagnostic root.
            if not path.resolve().is_relative_to(self.root):
                raise ValueError('Resource resolution falls outside the selected directory: ' + str(path))
            if path.is_file():
                return path.read_bytes(), str(path)
        if self.sources is not None:
            result = self.sources.read(rel)
            if isinstance(result, tuple):
                return result[0], str(result[1]) + ' :: ' + rel
            return result, 'Client resource: ' + rel
        raise FileNotFoundError(self.display(rel))


def _text(element, key):
    return (element.findtext(key) or '').strip()


def _suffix(ref, suffix):
    return ref if ref.endswith(suffix) else ref + suffix


def _dds(raw, path):
    out = []
    if len(raw) < 128 or raw[:4] != b'DDS ' or struct.unpack_from('<I', raw, 4)[0] != 124 or struct.unpack_from('<I', raw, 76)[0] != 32:
        return [Finding('texture.dds_header', 'fail', path, 'DDS header missing, truncated, or size field invalid.', 'Re-export the complete DDS file.')]
    height, width = struct.unpack_from('<II', raw, 12)
    mip = struct.unpack_from('<I', raw, 28)[0]
    flags = struct.unpack_from('<I', raw, 80)[0]
    fourcc = raw[84:88]
    bits = struct.unpack_from('<I', raw, 88)[0]
    if not width or not height or width > 65536 or height > 65536:
        return [Finding('texture.dds_size', 'fail', path, f'DDS size anomaly: {width}×{height}。', 'Check the DDS width/height fields and re-export.')]
    max_mips = max(width, height).bit_length()
    if mip > max_mips:
        out.append(Finding('texture.dds_mip_count', 'fail', path, f'mipmap declaration {mip} exceeds the size-allowed {max_mips} layers.', 'Regenerate a consistent mipmap chain.'))
    offset = 128
    block = None
    description = ''
    if flags & 4:
        block = {b'DXT1': 8, b'ATI1': 8, b'BC4U': 8, b'DXT3': 16, b'DXT5': 16, b'ATI2': 16, b'BC5U': 16}.get(fourcc)
        description = fourcc.decode('ascii', errors='replace')
        if fourcc == b'DX10':
            if len(raw) < 148:
                return out + [Finding('texture.dds_header', 'fail', path, 'DX10 extension header truncated.', 'Re-export the DDS.')]
            dxgi, dimension, misc, array, misc2 = struct.unpack_from('<5I', raw, 128)
            offset = 148
            block = {71: 8, 72: 8, 74: 16, 75: 16, 77: 16, 78: 16, 80: 8, 81: 8, 83: 16, 84: 16, 95: 16, 96: 16, 98: 16, 99: 16}.get(dxgi)
            description = f'DX10/DXGI={dxgi}'
            out.append(Finding('texture.dds_dx10', 'warning', path, f'{description}, need to verify target client shader/texture format support.', 'Compare with the vehicle texture format shown correct in the same version; do not judge compatibility by file extension.'))
            if array != 1 or dimension != 3 or misc & 4:
                out.append(Finding('texture.dds_layout', 'warning', path, 'Array, cube, or non-2D DDS detected; only the basic header is checked.', 'Check the texture type actually expected by this material slot.'))
                return out
        if block is None:
            out.append(Finding('texture.dds_format', 'warning', path, 'Unverified DDS FourCC/format: ' + description, 'Compare with the texture format working on the target client.'))
    elif flags & 0x40 and bits in (24, 32):
        description = f'RGB{bits} (uncompressed)'
        out.append(Finding('texture.dds_uncompressed', 'warning', path, description + '; the file existing is not the same as ANM channel and shader matching.', 'Compare the AM/ANM/GMM/AO channel config; generate compressed textures in the target format when needed.'))
    else:
        out.append(Finding('texture.dds_format', 'warning', path, f'Uncovered DDS pixel format flags={flags:#x}, bits={bits}。', 'Re-export in a format the target client already supports, or verify manually.'))
    levels = min(max(mip, 1), max_mips)
    expected = 0
    if block is not None or (not flags & 4 and flags & 0x40 and bits in (24, 32)):
        for level in range(levels):
            w, h = max(1, width >> level), max(1, height >> level)
            expected += ((w + 3) // 4) * ((h + 3) // 4) * block if block else ((w * bits + 7) // 8) * h
        if len(raw) - offset < expected:
            out.append(Finding('texture.dds_length', 'fail', path, f'DDS pixel data truncated: at least {expected} bytes, actual {len(raw) - offset}。', 'Regenerate complete data and mipmap chain; do not only change the layer count in the header.'))
        else:
            out.append(Finding('texture.dds_length', 'pass', path, f'{width}×{height}，{description}, pixel data covers the declared layer count.', 'Continue checking material channels and in-game shadows.'))
    if max_mips > 1 and mip < max_mips:
        out.append(Finding('texture.dds_mipmaps', 'warning', path, f'mipmap layer count {mip or 1}/{max_mips}; distant textures/specular may flicker.', 'Filter and generate a complete mipmap chain correctly for the corresponding color/normal channels, keeping the ANM packing convention.'))
    return out


def _geometry(vertices, indices, path):
    """Independent byte-layout/triangle check. Never calls decode_static/writer."""
    out = []
    def add(code, status, reason, remedy, **details):
        out.append(Finding('geometry.' + code, status, path, reason, remedy, details))
    if len(vertices) < 136 or len(indices) < 72:
        add('header', 'fail', 'Vertex/index header truncated.', 'Re-export the processed geometry.')
        return out, None
    kind = vertices[:64].split(b'\0', 1)[0]
    decl = vertices[68:132].split(b'\0', 1)[0]
    if kind == b'BPVTxyznuvtb' and decl != b'set3/xyznuvtbpc':
        add('declaration', 'fail', f'BPVTxyznuvtb processed declaration mismatch: {decl!r}。', 'Use the verified set3/xyznuvtbpc declaration and the corresponding 32-byte layout.')
        return out, None
    if kind != b'BPVTxyznuvtb':
        add('declaration', 'warning', f'Uncovered static declaration: {kind!r} / {decl!r}。', 'Check against the real layout of that declaration; do not misjudge the native skinning format as a required static format here.')
        return out, None
    count = struct.unpack_from('<I', vertices, 132)[0]
    if not count or len(vertices) != 136 + count * 32:
        add('vertex_length', 'fail', f'BPVT declaration {count} vertices, segment length {len(vertices)}, expected {136 + count * 32}。', 'Check the 136-byte header and 32-byte vertex stride.')
        return out, None
    ikind = indices[:64].split(b'\0', 1)[0]
    if ikind not in (b'list', b'list32'):
        add('index_format', 'warning', f'Uncovered index format: {ikind!r}。', 'Check per the native declaration; static export should use list/list32.')
        return out, None
    icount, groups = struct.unpack_from('<II', indices, 64)
    stride = 2 if ikind == b'list' else 4
    expected = 72 + icount * stride + groups * 16
    if not icount or icount % 3 or len(indices) != expected:
        add('index_length', 'fail', f'Index count {icount}, group count {groups} and segment length {len(indices)} do not match (expected {expected}）。', 'Check the triangle index count, 16/32-bit stride, and 16-byte group table.')
        return out, None
    idx = np.frombuffer(indices, dtype='<u2' if stride == 2 else '<u4', count=icount, offset=72).astype(np.int64)
    if idx.max() >= count:
        add('index_range', 'fail', f'Index maximum {int(idx.max())} exceeds {count} vertices.', 'Recompute index remapping and re-export.')
        return out, None
    group_info = []
    for i in range(groups):
        first, triangles, first_v, n_v = struct.unpack_from('<4I', indices, 72 + icount * stride + i * 16)
        group_info.append((first, triangles, first_v, n_v))
        if first % 3 or first + triangles * 3 > icount or first_v + n_v > count:
            add('group_range', 'fail', f'Material group {i} start or range out of bounds: {group_info[-1]}。', 'Fix the primitiveGroup index and vertex ranges.')
        elif triangles and (idx[first:first + triangles * 3].min() < first_v or idx[first:first + triangles * 3].max() >= first_v + n_v):
            add('group_vertices', 'fail', f'Material group {i} actual indices fall outside the declared vertex range.', 'Recompute the group firstVertex/vertexCount.')
    # Explicit little-endian offsets: XYZ=0, N=12, UV=16, T=24, B=28.
    records = np.frombuffer(vertices, dtype=np.uint8, offset=136).reshape(count, 32)
    p = records[:, :12].copy().view('<f4').reshape(count, 3).astype(np.float64)
    uv = records[:, 16:24].copy().view('<f4').reshape(count, 2).astype(np.float64)
    if not np.isfinite(p).all() or not np.isfinite(uv).all():
        add('finite', 'fail', 'Position or UV contains NaN/Inf.', 'Clean up the non-finite numbers and re-export.')
        return out, None
    basis = []
    for name, offset in (('N', 12), ('T', 24), ('B', 28)):
        packed = records[:, offset:offset + 3].astype(np.float64)
        values = (packed - 127 - (packed > 127)) / 127
        lengths = np.linalg.norm(values, axis=1)
        bad = (np.abs(lengths - 1) > .12)
        if np.any(bad):
            add('basis_encoding', 'warning', f'{name} has {int(bad.sum())}/{count} vectors deviate from unit length; signed snorm may have been misused instead of engine-bias encoding.',
                'Check byte-by-byte encoding: -1→0, 0→127, +1→255; recompute N/T/B; do not substitute writer-reader agreement for the check.', vector=name, max_length_error=float(np.max(np.abs(lengths - 1))))
        basis.append(values / np.maximum(lengths[:, None], 1e-12))
    n, t, b = basis
    orth = np.maximum.reduce([np.abs(np.sum(n * t, axis=1)), np.abs(np.sum(n * b, axis=1)), np.abs(np.sum(t * b, axis=1))])
    if (orth > .12).any():
        add('basis_orthogonal', 'warning', f'{int((orth > .12).sum())}/{count} vertices have non-orthogonal N/T/B.', 'Rebuild the tangent basis from the real faces and UV; check negative scaling and normal channels.')
    # Export contract stores the reversed engine winding. Undo only that explicit
    # winding, then derive face normals and UV gradients directly from positions.
    tri = idx.reshape(-1, 3)[:, ::-1]
    a, c, d = p[tri[:, 0]], p[tri[:, 1]], p[tri[:, 2]]
    e1, e2 = c - a, d - a
    face = np.cross(e1, e2)
    area = np.linalg.norm(face, axis=1)
    valid = area > 1e-12
    if (~valid).any():
        add('degenerate', 'warning', f'{int((~valid).sum())} zero-area triangles.', 'Delete the degenerate faces and check vertex merging.')
    if valid.any():
        face_n = face[valid] / area[valid, None]
        avg_n = n[tri[valid]].sum(axis=1)
        avg_n /= np.maximum(np.linalg.norm(avg_n, axis=1, keepdims=True), 1e-12)
        alignment = np.sum(face_n * avg_n, axis=1)
        reversed_faces = alignment < -.25
        grazing = np.abs(alignment) < .15
        if reversed_faces.any() or grazing.any():
            add('face_normals', 'warning', f'Per-face check: {int(reversed_faces.sum())} face normal reversed, {int(grazing.sum())} face normal near-tangent.',
                'Check the winding order of the model faces, the export reverse-winding convention, negative scaling and vertex normals; smooth normals must be read together with the corner angle.', minimum_dot=float(alignment.min()), winding='BPVT static export reverse-winding convention')
        duv1 = uv[tri[:, 1]] - uv[tri[:, 0]]
        duv2 = uv[tri[:, 2]] - uv[tri[:, 0]]
        det = duv1[:, 0] * duv2[:, 1] - duv1[:, 1] * duv2[:, 0]
        good_uv = valid & (np.abs(det) > 1e-12)
        if (valid & ~good_uv).any():
            add('uv_degenerate', 'warning', f'{int((valid & ~good_uv).sum())} valid faces have degenerate UV; tangents cannot be checked independently.', 'Unfold the UV to non-zero area; constant textures should also keep a valid tangent basis.')
        if good_uv.any():
            gt = (e1[good_uv] * duv2[good_uv, 1, None] - e2[good_uv] * duv1[good_uv, 1, None]) / det[good_uv, None]
            gb = (e2[good_uv] * duv1[good_uv, 0, None] - e1[good_uv] * duv2[good_uv, 0, None]) / det[good_uv, None]
            avg_t = t[tri[good_uv]].sum(axis=1); avg_b = b[tri[good_uv]].sum(axis=1)
            for label, derived, actual in (('T', gt, avg_t), ('B', gb, avg_b)):
                derived /= np.maximum(np.linalg.norm(derived, axis=1, keepdims=True), 1e-12)
                actual /= np.maximum(np.linalg.norm(actual, axis=1, keepdims=True), 1e-12)
                agreement = np.sum(derived * actual, axis=1)
                bad = agreement < .25
                if bad.any():
                    add('uv_basis', 'warning', f'Independent UV differential check: {label} at {int(bad.sum())}/{len(bad)} face is inconsistent with the actual UV direction.',
                        'Rebuild tangents from UV differentials; check the handedness of mirrored UV and negative scaling; smooth/split vertex boundaries need manual review.', vector=label, minimum_dot=float(agreement.min()))
    if not any(f.status in ('fail', 'warning') for f in out):
        add('independent', 'pass', f'BPVT declaration/length, index/group ranges and {len(tri)} faces N/T/B, actual faces and UV differentials check passed.',
            'Only offline geometry is verified here; continue checking DDS channels, shader and in-game shadows.')
    return out, {'bytes': count * 32 + icount * stride, 'groups': groups, 'vertices': count, 'triangles': len(tri)}


class _Diagnostic:
    def __init__(self, resources):
        self.resources = resources
        self.findings = []
        self.visuals = {}
        self.textures = set()

    def add(self, code, status, path, reason, remedy, **details):
        self.findings.append(Finding(code, status, str(path), reason, remedy, details))

    def xml(self, rel):
        try:
            raw, origin = self.resources.read(rel)
            root = parse_xml(raw, item_defs=rel.startswith('scripts/item_defs/'))
            if rel.endswith('.visual_processed') and raw.startswith(b'\x45\x4e\xa1\x62'):
                # The packed XML reader prefixes textual BLOB values with ^ for display.
                for geometry in root.findall('.//renderSet/geometry'):
                    for tag in ('vertices', 'primitive'):
                        reference = geometry.find(tag)
                        if reference is not None and (reference.text or '').startswith('^'):
                            reference.text = reference.text[1:]
            self.add('resource.xml', 'pass', origin, 'The declared XML resource exists and is parseable.', 'Continue checking its downstream references.')
            return root, origin
        except (OSError, ValueError, ET.ParseError) as exc:
            self.add('resource.xml', 'fail', self.resources.display(str(rel)), str(exc), 'Add the resource or fix the reference; when inheriting the original vehicle resources, provide a client data source to resolve them.')
            return None, self.resources.display(str(rel))

    def model(self, rel):
        if rel in self.visuals:
            return self.visuals[rel]
        self.visuals[rel] = None
        model, model_path = self.xml(rel)
        if model is None:
            return None
        ref = _text(model, 'nodefullVisual') or _text(model, 'nodelessVisual')
        if not ref:
            self.add('model.visual_reference', 'fail', model_path, 'model does not declare nodefullVisual/nodelessVisual.', 'Write the resource relative path of the actual visual.')
            return None
        # Both explicit processed suffixes and unsuffixed engine paths are accepted.
        visual_rel = _suffix(ref, '.visual_processed')
        visual, visual_path = self.xml(visual_rel)
        if visual is None:
            return None
        nodes = {(_text(n, 'identifier')) for root in visual.findall('node') for n in root.iter('node') if _text(n, 'identifier')}
        identifiers = [_text(m, 'identifier') for m in visual.findall('.//primitiveGroup/material') if _text(m, 'identifier')]
        info = {'nodes': nodes, 'materials': set(identifiers), 'path': visual_path}
        self.visuals[rel] = info
        for render in visual.findall('renderSet'):
            for n in render.findall('node'):
                name = (n.text or '').strip()
                if name and name not in nodes:
                    self.add('visual.render_node', 'fail', visual_path, 'renderSet references a non-existent node: ' + name, 'Restore the real hierarchy node or fix renderSet/node.')
        for element in visual.findall('.//Texture'):
            texture = (element.text or '').strip()
            if not texture or texture in self.textures:
                continue
            self.textures.add(texture)
            try:
                raw, origin = self.resources.read(texture)
                self.add('resource.texture', 'pass', origin, 'The texture declared by the material exists.', 'Continue checking format, mipmap and channels.')
                if texture.lower().endswith('.dds'):
                    self.findings.extend(_dds(raw, origin))
                else:
                    self.add('texture.format', 'warning', origin, 'The texture exists, but the client compatibility of this non-DDS format was not checked.', 'Compare with the original vehicle material and processed texture format in the same version.')
            except (OSError, ValueError) as exc:
                self.add('resource.texture', 'fail', self.resources.display(texture), f'visual={visual_path} referenced texture missing or invalid path: {exc}', 'Add this texture, or modify material/property/Texture to point to the actual resource.')
        primitive_ref = _text(visual, 'primitivesName')
        primitive_rel = _suffix(primitive_ref, '.primitives_processed') if primitive_ref else visual_rel.removesuffix('.visual_processed') + '.primitives_processed'
        try:
            raw, primitive_path = self.resources.read(primitive_rel)
            sections = read_sections(raw)
            self.add('resource.primitives', 'pass', primitive_path, f'primitives container segment table complete, contains {len(sections)} segment(s).', 'Continue checking the processed declaration and actual geometry.')
        except (OSError, ValueError, UnicodeError, struct.error) as exc:
            self.add('resource.primitives', 'fail', self.resources.display(primitive_rel), str(exc), 'Add the primitives and fix the segment table/data length.')
            return info
        checked = {}; payloads = {}; all_supported = True
        for geometry in visual.findall('.//renderSet/geometry'):
            vref, iref = _text(geometry, 'vertices'), _text(geometry, 'primitive')
            key = (vref, iref)
            if vref not in sections or iref not in sections:
                self.add('visual.geometry_reference', 'fail', visual_path, f'Geometry segment missing: vertices={vref}, primitive={iref}; container={primitive_path}', 'Fix the visual segment name or add the corresponding primitives segment.')
                all_supported = False
                continue
            if key not in checked:
                rows, meta = _geometry(sections[vref], sections[iref], primitive_path + f' :: {vref} / {iref}')
                self.findings.extend(rows); checked[key] = meta
                if meta is not None:
                    payloads[('v', vref)] = meta['vertices'] * 32
                    ikind = sections[iref][:64].split(b'\0', 1)[0]
                    payloads[('i', iref)] = meta['triangles'] * 3 * (2 if ikind == b'list' else 4)
                else:
                    all_supported = False
            meta = checked[key]
            if meta is not None:
                for group in geometry.findall('primitiveGroup'):
                    try:
                        number = int((group.text or '').strip())
                        if not 0 <= number < meta['groups']:
                            raise ValueError('Group index out of bounds')
                    except ValueError:
                        self.add('visual.primitive_group', 'fail', visual_path, 'Invalid primitiveGroup index: ' + repr(group.text), 'Align to the material group actually present in the index segment.')
        if not checked:
            self.add('visual.geometry_empty', 'warning', visual_path, 'No independently checkable renderSet/geometry.', 'Confirm this is an intended empty node/native special format, not a missed mesh.')
        size = _text(visual, 'geometrySize')
        if size and all_supported and checked:
            try:
                actual = sum(payloads.values())
                if int(size) != actual:
                    self.add('visual.geometry_size', 'fail', visual_path, f'geometrySize={size}, actual vertex and index payload={actual} (excluding header/group table).', 'Recompute geometrySize from the referenced unique geometry segment.')
                else:
                    self.add('visual.geometry_size', 'pass', visual_path, f'geometrySize={actual} consistent with the real payload.', 'Continue checking shader and in-game rendering.')
            except ValueError:
                self.add('visual.geometry_size', 'fail', visual_path, 'geometrySize is not a valid integer: ' + size, 'Fill in the real payload byte count.')
        elif not size:
            self.add('visual.geometry_size', 'warning', visual_path, 'geometrySize not declared; this check does not assume all native visuals must include it.', 'New exports can write the actual payload byte count against this project export format.')
        return info

    def definition(self, vehicle_rel):
        root, path = self.xml(vehicle_rel)
        if root is None:
            return
        from .gun_export_checks import check_vehicle_guns, loose_registry_path
        self.findings.extend(check_vehicle_guns(self.resources.read, vehicle_rel,
                             loose_registry=loose_registry_path(self.resources.sources)))
        # Only components actually containing declared visual models are checked.
        # HitTester/collision models and unconfigured optional nodes are not guessed.
        components = [e for e in root.iter() if e.find('models') is not None]
        if not components:
            self.add('vehicle.models', 'warning', path, 'No inline models found in the vehicle definition; shared components may be reused.', 'Check against the client merged component definition; do not guess required fields.')
        for component in components:
            models = component.find('models')
            infos = []
            for state in models:
                ref = (state.text or '').strip()
                if ref.endswith('.model'):
                    info = self.model(ref)
                    # Wheel/exhaust animation references belong to the live visual.
                    # Destroyed/exploded assets are checked for existence/geometry,
                    # without inventing a requirement to animate their wheel bones.
                    if state.tag == 'undamaged' and info is not None and all(i['path'] != info['path'] for i in infos):
                        infos.append(info)
            node_refs = []
            for key in ('drivingWheels', 'wheels/drivingWheels', 'exhaust/nodes'):
                node_refs += [(key, name) for name in _text(component, key).split()]
            for key in ('wheels/wheel/name', './/wheelName', 'trackNodes/node/name'):
                if key.startswith('trackNodes') and _text(component, 'trackNodes/enable').lower() in ('false', '0'):
                    continue
                node_refs += [(key, (e.text or '').strip()) for e in component.findall(key) if (e.text or '').strip()]
            for key in ('wheels/group', 'groundNodes/group'):
                for group in component.findall(key):
                    template = _text(group, 'template')
                    if not template:
                        continue
                    try:
                        first, count = int(_text(group, 'startIndex')), int(_text(group, 'count'))
                        if first < 0 or not 0 <= count <= 4096:
                            raise ValueError('Expansion range out of bounds')
                        node_refs.extend((key, template + str(i)) for i in range(first, first + count))
                    except ValueError:
                        self.add('vehicle.node_group', 'fail', path + ' :: ' + component.tag + '/' + key, 'Invalid startIndex/count for the wheel/ground node group.', 'Fix the expansion indices; check against the real visual nodes.')
            material_refs = [(e.tag, (e.text or '').strip()) for key in ('tracks', 'physicalTracks') for holder in component.findall(key) for e in holder.iter() if e.tag in ('leftMaterial', 'rightMaterial', 'material', 'materialName') and not len(e) and (e.text or '').strip()]
            for info in infos:
                for key, name in sorted(set(node_refs)):
                    self.add('vehicle.node_reference', 'pass' if name in info['nodes'] else 'fail',
                             path + ' :: ' + component.tag + '/' + key,
                             f'referenced {name} ' + ('exists in ' if name in info['nodes'] else 'not found in the visual hierarchy nodes: ') + info['path'],
                             'Keep the real nodes and corresponding transforms of the proven host; do not just add a same-named renderSet reference.', target_visual=info['path'], node=name)
                for key, name in sorted(set(material_refs)):
                    self.add('vehicle.track_material', 'pass' if name in info['materials'] else 'fail',
                             path + ' :: ' + component.tag + '/' + key,
                             f'Track config references material {name} ' + ('exists in ' if name in info['materials'] else 'dangling in the visual: ') + info['path'],
                             'Static output without tracks should remove the unexported optional tracks/physicalTracks config; with tracks, export the real left/right materials.', target_visual=info['path'], material=name)


def diagnose_export(resource, vehicle_rel=None, *, sources=None, runtime_feedback=None):
    """Diagnose a resource root (Path accepted), optionally overlay ClientSources.

    vehicle_rel is relative to resource, e.g. scripts/item_defs/vehicles/uk/X.xml.
    If omitted, discover vehicle XMLs (excluding registries/list) and loose models.
    No files are modified. A report always contains runtime.scope=unverified.
    """
    resources = _Resources(resource, sources)
    diagnostic = _Diagnostic(resources)
    if not resources.root.is_dir():
        diagnostic.add('resource.root', 'fail', resources.root, 'Resource directory does not exist.', 'Select the exported staging/res or actual resource directory.')
    else:
        if vehicle_rel:
            diagnostic.definition(str(vehicle_rel))
        else:
            base = resources.root / 'scripts/item_defs/vehicles'
            for path in sorted(base.glob('*/*.xml')):
                if path.name not in ('list.xml', 'shells.xml'):
                    diagnostic.definition(path.relative_to(resources.root).as_posix())
            for path in sorted(resources.root.rglob('*.model')):
                diagnostic.model(path.relative_to(resources.root).as_posix())
        if not diagnostic.findings:
            diagnostic.add('resource.empty', 'warning', resources.root, 'No vehicle definition or model found in the directory.', 'Confirm the resource root is selected, not the parent of the wotmod/output directory.')
    return diagnostic.findings + _runtime_findings(runtime_feedback, resources.root)


def diagnose_template(sources, vehicle_rel, *, runtime_feedback=None):
    """Read-only template diagnostic using the existing ClientSources protocol."""
    diagnostic = _Diagnostic(_Resources(sources=sources))
    if not vehicle_rel:
        diagnostic.add('vehicle.selection', 'warning', 'Client template', 'No vehicle definition resource path specified.', 'Fill in scripts/item_defs/vehicles/country/internalName.xml.')
    else:
        diagnostic.definition(str(vehicle_rel))
    return diagnostic.findings + _runtime_findings(runtime_feedback, str(vehicle_rel or 'Client template'))


def diagnose_scene(scene):
    """Scene preflight; never mistakes preview success for processed/game success."""
    out = []
    if scene is None:
        return [Finding('scene.selection', 'warning', 'scene', 'No current scene provided.', 'Pass in scene from the main window.')]
    try:
        from .assembly_export import component_plan
        plan = component_plan(scene)
        out.append(Finding('scene.components', 'pass', 'scene', f"Component/muzzle assignment check passed, {len(plan['barrels'])} guns.", 'Continue checking the resource chain and in-game display after export.'))
    except (ValueError, KeyError, TypeError, np.linalg.LinAlgError) as exc:
        out.append(Finding('scene.components', 'fail', 'scene', str(exc), 'Fix the main components, pivots, hierarchy and muzzle assignment per the hints.'))
    for node in scene.nodes.values():
        if not node.mesh_id:
            continue
        mesh = scene.meshes.get(node.mesh_id)
        path = 'scene/' + node.name
        if mesh is None:
            out.append(Finding('scene.mesh', 'fail', path, 'The mesh referenced by the object does not exist: ' + str(node.mesh_id), 'Rebind a valid mesh.'))
            continue
        p, idx, uv, normals = map(np.asarray, (mesh.positions, mesh.indices, mesh.uvs, mesh.normals))
        valid = p.ndim == 2 and p.shape[1:] == (3,) and len(p) > 0 and idx.ndim == 2 and idx.shape[1:] == (3,) and len(idx) > 0
        valid = valid and np.issubdtype(idx.dtype, np.integer) and idx.min() >= 0 and idx.max() < len(p)
        valid = valid and uv.shape == (len(p), 2) and normals.shape == p.shape
        valid = valid and all(np.isfinite(a).all() for a in (p, uv, normals))
        out.append(Finding('scene.geometry', 'pass' if valid else 'fail', path, 'Mesh array/index/finiteness check' + ('Passed.' if valid else 'Failed.'), 'Post-export N/T/B encoding and per-face checks are done on the resource directory page.'))
        for slot, ref in node.settings.get('material_maps', {}).items():
            if ref:
                source = Path(ref)
                out.append(Finding('scene.texture', 'pass' if source.is_file() else 'fail', str(source), f'{node.name} material slot {slot} source texture' + ('Present.' if source.is_file() else 'Missing.'), 'Reassign the source texture, then re-export.'))
    return out + _runtime_findings(None, 'scene')


# Qt is optional for algorithm consumers and headless fixtures.
try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog,
        QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
        QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
except ImportError:
    QDialog = None


if QDialog is not None:
    class LoadDiagnosticsDialog(QDialog):
        def __init__(self, parent=None, *, scene=None, sources=None, resource=None,
                     vehicle_rel=None, runtime_feedback=None):
            super().__init__(parent)
            self.scene, self.sources = scene, sources
            self.runtime_feedback = runtime_feedback
            self.findings = []
            self.setWindowTitle(tr('NEW_VEHICLE_LOAD_DIAGNOSTICS_RESOURCE_CHAIN_AND_RENDERING_BR_2'))
            self.resize(1160, 780)
            layout = QVBoxLayout(self)
            note = QLabel(KNOWN_RUNTIME_FEEDBACK + '\nOffline structure passing does not mean the game fully passes; this panel only reads resources.')
            note.setWordWrap(True); layout.addWidget(note)
            form = QFormLayout()
            self.target = QComboBox()
            for label, key in (('Current scene', 'scene'), ('Client template (read-only)', 'template'), ('Last export / resource directory', 'export')):
                self.target.addItem(label, key)
            self.target.setCurrentIndex(2 if resource is not None else 1 if sources is not None else 0)
            form.addRow('Diagnostic object', self.target)
            row = QHBoxLayout(); self.resource_edit = QLineEdit(str(resource or ''))
            choose = QPushButton(tr('SELECT_RESOURCE_DIRECTORY')); choose.clicked.connect(self.choose_resource)
            row.addWidget(self.resource_edit); row.addWidget(choose); form.addRow('Resource root directory', row)
            self.vehicle_edit = QLineEdit(str(vehicle_rel or ''))
            self.vehicle_edit.setPlaceholderText(tr('SCRIPTS_ITEM_DEFS_VEHICLES_UK_INTERNALNAME_XML_EXPORT_DIR_CA_2'))
            form.addRow('Vehicle definition relative path', self.vehicle_edit)
            layout.addLayout(form)
            controls = QHBoxLayout(); self.filter = QComboBox()
            self.filter.addItem(tr('ALL_STATUSES'), '')
            for code, label in STATUS_LABELS.items():
                self.filter.addItem(label, code)
            self.search = QLineEdit(); self.search.setPlaceholderText(tr('FILTER_PATH_REASON_REMEDY_OR_CHECK_NUMBER'))
            run = QPushButton(tr('RE_DIAGNOSE')); run.clicked.connect(self.run_diagnostics)
            controls.addWidget(self.filter); controls.addWidget(self.search, 1); controls.addWidget(run)
            layout.addLayout(controls)
            self.summary = QLabel(); layout.addWidget(self.summary)
            split = QSplitter(Qt.Orientation.Vertical)
            self.tree = QTreeWidget(); self.tree.setColumnCount(4)
            self.tree.setHeaderLabels(['Status', 'Check #', 'Resource path / XML reference', 'Reason'])
            self.tree.setWordWrap(True); self.tree.setColumnWidth(0, 90); self.tree.setColumnWidth(1, 190); self.tree.setColumnWidth(2, 390)
            self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            split.addWidget(self.tree)
            self.details = QPlainTextEdit(); self.details.setReadOnly(True); split.addWidget(self.details)
            split.setSizes([420, 180]); layout.addWidget(split, 1)
            bottom = QHBoxLayout()
            copy = QPushButton(tr('COPY_FULL_REPORT')); copy.clicked.connect(self.copy_report)
            save = QPushButton(tr('SAVE_JSON')); save.clicked.connect(self.save_json)
            close = QPushButton(tr('CLOSE')); close.clicked.connect(self.accept)
            bottom.addWidget(copy); bottom.addWidget(save); bottom.addStretch(); bottom.addWidget(close); layout.addLayout(bottom)
            self.filter.currentIndexChanged.connect(self.apply_filter)
            self.search.textChanged.connect(self.apply_filter)
            self.tree.currentItemChanged.connect(self.show_detail)
            self.run_diagnostics()

        def choose_resource(self):
            path = QFileDialog.getExistingDirectory(self, tr('SELECT_STAGING_RES_OR_THE_ACTUAL_RESOURCE_DIRECTORY_2'), self.resource_edit.text())
            if path:
                self.resource_edit.setText(path); self.target.setCurrentIndex(2)

        def run_diagnostics(self):
            try:
                mode = self.target.currentData()
                vehicle = self.vehicle_edit.text().strip() or None
                if mode == 'scene':
                    self.findings = diagnose_scene(self.scene)
                elif mode == 'template':
                    if self.sources is None:
                        self.findings = [Finding('client.selection', 'warning', 'Client template', 'The main window has not provided ClientSources yet.', 'Pass in sources=ClientSources(root, version), read-only.')]
                    else:
                        self.findings = diagnose_template(self.sources, vehicle, runtime_feedback=self.runtime_feedback)
                elif not self.resource_edit.text().strip():
                    self.findings = [Finding('resource.selection', 'warning', 'resource', 'The exported resource directory is not selected yet.', 'Select the actual staging/res or pass in Path(resource).')]
                else:
                    self.findings = diagnose_export(Path(self.resource_edit.text().strip()), vehicle, sources=self.sources, runtime_feedback=self.runtime_feedback)
            except Exception as exc:
                # GUI remains usable if a malformed external resource/provider fails.
                self.findings = [Finding('diagnostic.error', 'fail', self.resource_edit.text() or 'scene', f'{type(exc).__name__}: {exc}', 'Check the input resource and client version; copying the report keeps the errors.')]
            counts = {key: sum(f.status == key for f in self.findings) for key in STATUS_LABELS}
            self.summary.setText('；'.join(STATUS_LABELS[k] + ' ' + str(n) for k, n in counts.items()) + '. Passing only means the corresponding offline item passed.')
            self.apply_filter()

        def apply_filter(self, *_):
            self.tree.clear()
            status, query = self.filter.currentData(), self.search.text().strip().casefold()
            for f in self.findings:
                if status and f.status != status:
                    continue
                if query and query not in ' '.join((f.path, f.reason, f.remedy, f.code)).casefold():
                    continue
                item = QTreeWidgetItem([STATUS_LABELS[f.status], f.code, f.path, f.reason])
                item.setData(0, Qt.ItemDataRole.UserRole, f)
                for column in range(4):
                    item.setToolTip(column, f'Path: {f.path}\nReason: {f.reason}\nAction: {f.remedy}')
                self.tree.addTopLevelItem(item)
            if self.tree.topLevelItemCount():
                self.tree.setCurrentItem(self.tree.topLevelItem(0))
            else:
                self.details.setPlainText('The current filter has no results.')

        def show_detail(self, item, _previous=None):
            if item is None:
                return
            f = item.data(0, Qt.ItemDataRole.UserRole)
            self.details.setPlainText(report_text([f]) + ('\n\nData:\n' + json.dumps(f.details, ensure_ascii=False, indent=2) if f.details else ''))

        def copy_report(self):
            QApplication.clipboard().setText(report_text(self.findings))

        def save_json(self):
            path, _ = QFileDialog.getSaveFileName(self, tr('SAVE_DIAGNOSTIC_JSON'), 'load_diagnostics.json', 'JSON (*.json)')
            if path:
                try:
                    Path(path).write_text(report_json(self.findings), encoding='utf-8')
                except OSError as exc:
                    QMessageBox.warning(self, tr('SAVE_FAILED_2'), str(exc))
else:
    class LoadDiagnosticsDialog:
        def __init__(self, *args, **kwargs):
            raise RuntimeError('The diagnostic algorithm works standalone; the GUI panel needs PySide6 installed.')


def show_diagnostics(parent=None, *, scene=None, sources=None, resource=None,
                     vehicle_rel=None, runtime_feedback=None):
    """Open a non-blocking dialog; retain ownership on parent and return the dialog.

    Example: show_diagnostics(self, scene=self.scene, sources=client_sources,
        resource=Path(last_resource), vehicle_rel='scripts/item_defs/vehicles/uk/X.xml',
        runtime_feedback={'visible': True, 'coordinates_correct': True,
                          'material_shadow_issue': True})
    """
    dialog = LoadDiagnosticsDialog(parent, scene=scene, sources=sources, resource=resource,
                                   vehicle_rel=vehicle_rel, runtime_feedback=runtime_feedback)
    if parent is not None:
        parent._load_diagnostics_dialog = dialog
    dialog.show()
    return dialog
