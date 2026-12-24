"""ZBD86 wheel rotation + simple UV tracks using the accepted 99A skin layout.

This is deliberately a vehicle-specific adapter over an already UV-corrected
static export. Non-skin vertex bytes, face order, body materials and host physics
are retained. No suspension deformation or new offhangar runtime is installed.
"""
from pathlib import Path
import copy
import json
import re
import struct
import xml.etree.ElementTree as ET
import numpy as np
from .core import Scene
from .native import parse_xml, read_sections, decode_static
from .exporter import pack_primitives_sections
from .vehicles import serialize_xml
from .tracks import LEFT, RIGHT, FX, ALPHA_REFERENCE
from .dds import write_dds
from PIL import Image

NAME = 'Ch_ZBD86A'
MODELS = 'vehicles/chinese/' + NAME + '/normal/lod0'
DEFINITION = 'scripts/item_defs/vehicles/china/' + NAME + '.xml'
TRACK_TEXTURES = 'vehicles/chinese/' + NAME + '/track_animation'
# Positive sign follows accepted 99A uv05 for the same negative upper-belt dV/dZ.
# Magnitude is ZBD86's measured |dV/dZ|, not copied 99A dimensions. Native speed
# calibration still needs a moving client; this is a measured first-pass value.
TEXTURE_SCALE = 1.73212


def canonical(e):
    return e.tag, (e.text or '').strip(), tuple(sorted(e.attrib.items())), tuple(canonical(c) for c in e)


def logical_name(name):
    return re.sub(r'_\d+$', '', name.split(' [')[0])


def _text(parent, tag, value):
    e = parent.find(tag)
    if e is None:
        e = ET.SubElement(parent, tag)
    e.text = str(value)
    return e


def _property(material, name, kind, value):
    for p in list(material.findall('property')):
        if (p.text or '').strip() == name:
            material.remove(p)
    for p in list(material.findall(name)):
        material.remove(p)
    p = ET.SubElement(material, 'property')
    p.text = name
    ET.SubElement(p, kind).text = str(value)


def _node(parent, name, position):
    child = ET.SubElement(parent, 'node')
    ET.SubElement(child, 'identifier').text = name
    tr = ET.SubElement(child, 'transform')
    for i, row in enumerate(((1, 0, 0), (0, 1, 0), (0, 0, 1), position)):
        ET.SubElement(tr, 'row' + str(i)).text = ' '.join('%.12g' % x for x in row)
    return child


def _skin(vertices):
    n = struct.unpack_from('<I', vertices, 132)[0]
    assert vertices[:64].rstrip(b'\0') == b'BPVTxyznuvtb' and len(vertices) == 136 + n * 32
    src = np.frombuffer(vertices, np.uint8, offset=136).reshape(n, 32)
    dst = np.empty((n, 40), np.uint8)
    dst[:, :24] = src[:, :24]
    dst[:, 24:32] = [0, 0, 0, 0, 0, 0, 255, 0]
    dst[:, 32:] = src[:, 24:]
    header = (b'BPVTxyznuviiiwwtb'.ljust(64, b'\0') + vertices[64:68]
              + b'set3/xyznuviiiwwtbpc'.ljust(64, b'\0') + struct.pack('<I', n))
    return header + dst.tobytes()


def _track_material(original, native_left, textures):
    mat = copy.deepcopy(original)
    _text(mat, 'identifier', LEFT if native_left else RIGHT)
    _text(mat, 'fx', FX)
    for key, slot in (('diffuseMap', 'am'), ('normalMap', 'anm'), ('metallicGlossMap', 'gmm'), ('excludeMaskAndAOMap', 'ao')):
        _property(mat, key, 'Texture', textures[slot])
    for key, value in (('alphaTestEnable', 'true'), ('doubleSided', 'true'), ('g_useNormalPackDXT1', 'false'), ('g_useNewWear', 'false')):
        _property(mat, key, 'Bool', value)
    _property(mat, 'alphaReference', 'Int', ALPHA_REFERENCE)
    # Accepted 99A uv05 does not hard-code time-driven u/vTransform parameters.
    for p in list(mat.findall('property')):
        if (p.text or '').strip() in ('uTransform_diffuse', 'vTransform_diffuse'):
            mat.remove(p)
    return mat


def _build_track_textures(sources, out):
    """Accepted 99A channels, with each source resolution retained for AO."""
    out.mkdir(parents=True, exist_ok=False)
    with Image.open(sources['color']) as im:
        color = np.array(im.convert('RGB'))
    size = (color.shape[1], color.shape[0])
    with Image.open(sources['mask']) as im:
        mask = np.array(im.convert('L').resize(size, Image.Resampling.LANCZOS))
    with Image.open(sources['normal']) as im:
        normal = np.array(im.convert('RGB').resize(size, Image.Resampling.LANCZOS))
    with Image.open(sources['ao']) as im:
        ao = np.array(im.convert('L'))
    am = np.dstack((color, np.full(color.shape[:2], 255, np.uint8)))
    anm = np.dstack((mask, 255-normal[:, :, 1], np.zeros_like(mask), normal[:, :, 0]))
    gmm = np.empty_like(am); gmm[:] = [97, 0, 0, 255]
    ao4 = np.zeros((*ao.shape, 4), np.uint8); ao4[:, :, 1] = ao
    files, reports = {}, {}
    for slot, data in (('am', am), ('anm', anm), ('gmm', gmm), ('ao', ao4)):
        path = out / ('track_' + slot.upper() + '.dds')
        reports[slot] = write_dds(path, data, compression='DXT5',
                                 semantic='normal99a' if slot == 'anm' else 'color' if slot == 'am' else 'data')
        files[slot] = str(path)
    return {'files':files, 'dds':reports, 'channels':{'AM':'RGB=color,A=255',
            'ANM':'R=opacity,G=255-normalG,B=0,A=normalR',
            'GMM':'R=97,G=0,B=0,A=255 (v1.1 gloss/metal values)',
            'AO':'R=0,G=sourceAO,B=0,A=0,source resolution'},
            'mask_pixels_below64':int((mask<64).sum()), 'size':list(size)}


def _merge_skin_streams(visual, sections, mapping):
    """Use five compact streams (two wheel palettes, fixed arms, two tracks)."""
    all_rs = {rs.findtext('geometry/vertices'):rs for rs in visual.findall('renderSet')}
    merged = {}
    for family in ('W_L', 'W_R', 'Fixed', 'T_L', 'T_R'):
        items = [m for m in mapping if ('W_'+m['native_side'] if m['kind']=='wheel'
                    else 'T_'+m['native_side'] if m['kind']=='track' else 'Fixed') == family]
        palette = list(dict.fromkeys(m['bind'] for m in items))
        assert items and len(palette) <= 17
        records, triangles, group_rows, materials = [], [], [], []
        nv = ni = 0
        for gi, m in enumerate(items):
            prefix = m['stream']
            vd, ix = sections[prefix+'vertices'], sections[prefix+'indices']
            n = m['vertices']; nt = m['triangles']
            rec = np.frombuffer(vd, np.uint8, offset=136).reshape(n,40).copy()
            rec[:,26] = 3*palette.index(m['bind'])
            ii = np.frombuffer(ix, '<u4' if ix[:64].rstrip(b'\0')==b'list32' else '<u2', count=nt*3, offset=72)
            triangles.append(ii.astype(np.uint32)+nv)
            records.append(rec.tobytes())
            group_rows.append((ni,nt,nv,n))
            materials.append(copy.deepcopy(all_rs[prefix+'vertices'].find('geometry/primitiveGroup/material')))
            m.update(stream=family+'.', stream_group=gi, stream_vertex_start=nv)
            nv += n; ni += nt*3
        header = (b'BPVTxyznuviiiwwtb'.ljust(64,b'\0') + b'\0'*4
                  + b'set3/xyznuviiiwwtbpc'.ljust(64,b'\0') + struct.pack('<I',nv))
        merged[family+'.vertices'] = header+b''.join(records)
        kind, dtype = (b'list32','<u4') if nv>65535 else (b'list','<u2')
        merged[family+'.indices'] = (kind.ljust(64,b'\0')+struct.pack('<II',ni,len(items))
            +np.concatenate(triangles).astype(dtype).tobytes()
            +b''.join(struct.pack('<4I',*row) for row in group_rows))
        rs = ET.Element('renderSet')
        for leaf in palette: ET.SubElement(rs,'node').text=leaf
        ET.SubElement(rs,'treatAsWorldSpaceObject').text='true'
        geom = ET.SubElement(rs,'geometry')
        ET.SubElement(geom,'vertices').text=family+'.vertices'
        ET.SubElement(geom,'primitive').text=family+'.indices'
        for gi, mat in enumerate(materials):
            pg=ET.SubElement(geom,'primitiveGroup'); pg.text=str(gi); pg.append(mat)
        visual.append(rs)
    for rs in all_rs.values(): visual.remove(rs)
    return merged


def apply_chassis_animation(stage, obj):
    """Patch one fresh v1.1 staging directory. Repeated skinning is rejected."""
    stage, obj = Path(stage), Path(obj)
    scene = Scene()
    source_nodes = [n for n in scene.import_obj(obj)
                    if n.name.startswith(('vehicle#wheel_', 'vehicle#track_', 'vehicle#suspension_'))]
    assert len(source_nodes) == 40
    vispath = stage / MODELS / 'Chassis.visual_processed'
    primpath = stage / MODELS / 'Chassis.primitives_processed'
    visual = parse_xml(vispath.read_bytes())
    original_visual = copy.deepcopy(visual)
    sections = read_sections(primpath.read_bytes())
    render_sets = visual.findall('renderSet')
    assert len(render_sets) == 1
    rs = render_sets[0]
    vertices = sections[rs.findtext('geometry/vertices').strip()]
    indices = sections[rs.findtext('geometry/primitive').strip()]
    xyz, normals, uv, tri, groups = decode_static(vertices, indices)
    mats = rs.findall('geometry/primitiveGroup')
    assert len(mats) == len(groups) == len(source_nodes)
    # Every mesh belongs to exactly one contiguous primitive group in the prior
    # Workshop export; prove the association rather than relying on labels alone.
    for i, node in enumerate(source_nodes):
        first, nt, fv, nv = groups[i]
        mesh = scene.meshes[node.mesh_id]
        assert int((mats[i].text or '').strip()) == i
        assert nv == len(mesh.positions) and nt == len(mesh.indices), node.name
        assert np.array_equal(xyz[fv:fv+nv], mesh.positions), node.name
        assert np.allclose(uv[fv:fv+nv, 0], mesh.uvs[:, 0], atol=1e-7)
        assert np.allclose(uv[fv:fv+nv, 1], -mesh.uvs[:, 1], atol=1e-7), 'Expected v1.1 V correction'
        assert np.array_equal(tri[first//3:first//3+nt] - fv, mesh.indices)

    track_node = next(n for n in source_nodes if n.name.startswith('vehicle#track_'))
    tm = scene.materials[scene.meshes[track_node.mesh_id].material]
    props = tm.properties
    tex_source = {'color': tm.diffuse_map}
    # Scene Material field names are intentionally validated before writing.
    if not tex_source['color']:
        raise ValueError('Missing source track diffuse')
    for key, slot in (('map_normal', 'normal'), ('map_ao', 'ao'), ('map_d', 'mask')):
        tex_source[slot] = str((obj.parent / props[key].replace('\\', '/')).resolve())
    texture_report = _build_track_textures(tex_source, stage / TRACK_TEXTURES)
    textures = {slot: (Path(TRACK_TEXTURES) / Path(path).name).as_posix()
                for slot, path in texture_report['files'].items()}

    root = visual.find('node')
    assert root.findtext('identifier').strip() == 'Scene Root'
    assert not any((n.findtext('identifier') or '').startswith('ZBD86_') for n in root.iter('node'))
    base = _node(root, 'ZBD86_BASE', (0., 0., 0.))
    _node(base, 'ZBD86_FIXED_Bind', (0., 0., 0.))
    _node(base, 'ZBD86_TRACK_L_Bind', (0., 0., 0.))
    _node(base, 'ZBD86_TRACK_R_Bind', (0., 0., 0.))
    visual.remove(rs)
    result_sections = {}
    mapping, wheels = [], []
    wide = indices[:64].rstrip(b'\0') == b'list32'
    dtype = '<u4' if wide else '<u2'
    all_indices = np.frombuffer(indices, dtype=dtype, offset=72,
                               count=struct.unpack_from('<I', indices, 64)[0])
    for i, source in enumerate(source_nodes):
        first, nt, fv, nv = groups[i]
        name = logical_name(source.name)
        position = xyz[fv:fv+nv]
        center = (position.min(0).astype(float) + position.max(0).astype(float)) * .5
        native_left = bool(center[0] < 0.)
        side = 'L' if native_left else 'R'
        source_side = 'l' if '_l' in name else 'r'
        assert (source_side == 'r') == native_left
        kind = 'fixed'
        mat = copy.deepcopy(mats[i].find('material'))
        if name.startswith('vehicle#wheel_'):
            kind = 'wheel'
            suffix = name.split('vehicle#wheel_' + source_side + '_', 1)[1]
            driver = 'ZBD86_W_' + side + '_' + suffix
            leaf = driver + '_Bind'
            holder = _node(base, driver, center)
            _node(holder, leaf, -center)
            size = position.max(0).astype(float) - position.min(0).astype(float)
            radius = float((size[1] + size[2]) * .25)
            if suffix.isdigit():
                radius = .3000
            wheels.append({'node': driver, 'bind': leaf, 'native_side': side,
                           'source_side': source_side, 'isLeft': native_left,
                           'center': center.tolist(), 'radius': radius, 'part': suffix,
                           'source_name': source.name})
            _text(mat, 'fx', 'shaders/std_effects/PBS_tank_skinned.fx')
            _property(mat, 'doubleSided', 'Bool', 'true')
        elif name.startswith('vehicle#track_'):
            kind = 'track'
            leaf = 'ZBD86_TRACK_' + side + '_Bind'
            mat = _track_material(mat, native_left, textures)
        else:
            assert name.startswith('vehicle#suspension_')
            leaf = 'ZBD86_FIXED_Bind'
            _text(mat, 'fx', 'shaders/std_effects/PBS_tank_skinned.fx')
        prefix = 'gear%02d.' % i
        group_vertices = vertices[:132] + struct.pack('<I', nv) + vertices[136+fv*32:136+(fv+nv)*32]
        group_indices = (indices[:64] + struct.pack('<II', nt*3, 1)
                         + (all_indices[first:first+nt*3].astype(np.int64)-fv).astype(dtype).tobytes()
                         + struct.pack('<4I', 0, nt, 0, nv))
        result_sections[prefix+'vertices'] = _skin(group_vertices)
        result_sections[prefix+'indices'] = group_indices
        newrs = ET.SubElement(visual, 'renderSet')
        ET.SubElement(newrs, 'node').text = leaf
        ET.SubElement(newrs, 'treatAsWorldSpaceObject').text = 'true'
        geom = ET.SubElement(newrs, 'geometry')
        ET.SubElement(geom, 'vertices').text = prefix+'vertices'
        ET.SubElement(geom, 'primitive').text = prefix+'indices'
        pg = ET.SubElement(geom, 'primitiveGroup'); pg.text = '0'; pg.append(mat)
        mapping.append({'group': i, 'source': source.name, 'logical_name': name,
                        'kind': kind, 'native_side': side, 'source_side': source_side,
                        'bind': leaf, 'stream': prefix, 'vertices': nv, 'triangles': nt,
                        'old_vertex_start': fv, 'old_first_index': first})
    assert len(wheels) == 22
    assert sum(v['kind']=='track' for v in mapping) == 2
    for side in ('L', 'R'):
        assert sum(w['native_side']==side for w in wheels) == 11
    # Keep the original model descriptor and all inherited host/attachment nodes.
    # New animation leaves do not inherit the old host's ground/suspension nodes.
    assert all(canonical(a)==canonical(b) for a,b in zip(original_visual.findall('node')[0].findall('node'), root.findall('node')))
    result_sections = _merge_skin_streams(visual, result_sections, mapping)
    ET.indent(visual, space='\t')
    vispath.write_bytes(ET.tostring(visual, encoding='utf-8', xml_declaration=True))
    primpath.write_bytes(pack_primitives_sections(result_sections))

    xmlpath = stage / DEFINITION
    vehicle = parse_xml(xmlpath.read_bytes(), item_defs=True)
    original_vehicle = copy.deepcopy(vehicle)
    chassis_names = []
    for ch in vehicle.findall('chassis/*'):
        if ch.find('models') is None:
            continue
        oldw = ch.find('wheels')
        lod = oldw.findtext('lodDist', 'MEDIUM') if oldw is not None else 'MEDIUM'
        legacy = [copy.deepcopy(w) for w in oldw.findall('wheel')] if oldw is not None else []
        if oldw is not None:
            ch.remove(oldw)
        wroot = ET.SubElement(ch, 'wheels'); _text(wroot, 'lodDist', lod)
        # The host's drivingWheels names are descriptor dimensions, not the new
        # visible wheel meshes. Retain their original entries as in accepted99A.
        for w in legacy:
            wroot.append(w)
        for w in sorted(wheels, key=lambda r:r['node']):
            entry = ET.SubElement(wroot, 'wheel')
            for key,value in (('name',w['node']), ('isLeft',str(w['isLeft']).lower()),
                              ('radius','%.9g'%w['radius']), ('isLeading','false')):
                _text(entry, key, value)
        for old in ch.findall('tracks'):
            ch.remove(old)
        tracks = ET.SubElement(ch, 'tracks'); _text(tracks,'lodDist','MEDIUM_TRACK')
        pair = ET.SubElement(tracks,'trackPair')
        for key,value in (('trackPairIdx',0),('leftMaterial',LEFT),('rightMaterial',RIGHT),('textureScale',TEXTURE_SCALE)):
            _text(pair,key,value)
        chassis_names.append(ch.tag)
    assert chassis_names and not vehicle.findall('tracks')
    # Prove only wheel definitions and chassis-local tracks differ.
    clean_new, clean_old = copy.deepcopy(vehicle), copy.deepcopy(original_vehicle)
    for document in (clean_new, clean_old):
        for ch in document.findall('chassis/*'):
            for tag in ('wheels','tracks'):
                for child in ch.findall(tag): ch.remove(child)
    assert canonical(clean_new)==canonical(clean_old), 'Unexpected vehicle definition change'
    packed = serialize_xml(vehicle)
    assert canonical(parse_xml(packed, item_defs=True))==canonical(vehicle)
    xmlpath.write_bytes(packed)
    return {'schema':'tank_workshop.zbd86_chassis_animation.v1', 'wheels':wheels,
            'mapping':mapping, 'chassis_names':chassis_names, 'textureScale':TEXTURE_SCALE,
            'textureScale_status':'geometry-derived initial value; native speed requires client test',
            'source_upper_dV_dZ':[-1.732112595,-1.732130124], 'skin':'BPVT40 five streams; W_L/W_R palettes11 each, Fixed/T_L/T_R palettes1',
            'vertex_count':len(xyz), 'triangles':len(tri), 'material_groups':len(mapping),
            'texture_report':texture_report,
            'runtime':'existing native TankWheelsAnimator + VehicleTracks; water v1.1 unchanged',
            'source_obj':str(obj), 'suspension':'static; no terrain deformation added',
            'game_tested':False}
