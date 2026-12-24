'Read real WoT TAG0 compressed collision meshes, without a writer.\n\nLayout evidence: archived SDK Editor _decode_compressed_mesh.dis.txt and\nOriginal Havok structure research/gb68_bvh_types.py. TYPE sizes/field offsets are checked\nagainst the file; no appearance geometry is substituted for collision data.\n'
from pathlib import PurePosixPath
import hashlib
import re
import struct
import numpy as np
from .havok import sections, MAX_BYTES
from .hit_categories import CATEGORIES, migrate_hit_categories


class _Cursor:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def get(self):
        if self.pos >= len(self.data):
            raise ValueError('Havok TYPE packed integer truncated')
        f = self.data[self.pos]
        self.pos += 1
        if f < 128: n, mask = 0, 127
        elif f < 192: n, mask = 1, 63
        elif f < 224: n, mask = 2, 31
        elif f < 232: n, mask = 3, 7
        elif f < 240: n, mask = 4, 7
        elif f < 248: n, mask = 7, 7
        elif f == 248: n, mask = 5, 0
        elif f == 249: n, mask = 8, 0
        else: raise ValueError('Havok TYPE invalid integer prefix')
        if self.pos+n > len(self.data):
            raise ValueError('Havok TYPE packed integer truncated')
        value = f & mask
        for x in self.data[self.pos:self.pos+n]: value = (value << 8) | x
        self.pos += n
        return value


class TagMeshReader:
    """Bounded 2018/2020 tagfile mesh reader with file-local TYPE identifiers."""
    def __init__(self, raw, source=''):
        if not raw or len(raw) > MAX_BYTES:
            raise ValueError('Havok file empty or exceeds byte limit')
        self.raw, self.source = raw, source
        tree = sections(raw, 0, len(raw))
        if len(tree) != 1 or tree[0]['tag'] != 'TAG0':
            raise ValueError('Expected Havok TAG0')
        self.leaves = {}
        def walk(rows):
            for r in rows:
                if 'children' in r: walk(r['children'])
                else:
                    if r['tag'] in self.leaves: raise ValueError('Duplicate Havok section')
                    self.leaves[r['tag']] = raw[r['start']+8:r['start']+r['size']]
        walk(tree)
        self.sdk = self.leaves.get('SDKV', b'').rstrip(b'\0').decode('ascii')
        if self.sdk not in ('20180100', '20180200', '20200100', '20200200'):
            raise ValueError('Unsupported Havok SDK: '+self.sdk)
        self.data = self.leaves['DATA']
        strings = self.leaves.get('TST1', self.leaves.get('TSTR', b'')).split(b'\0')
        names = _Cursor(self.leaves.get('TNA1', self.leaves.get('TNAM', b'')))
        count = names.get()
        if not 1 < count < 100000: raise ValueError('Invalid Havok type count')
        self.types = [{} for _ in range(count)]
        for i in range(1, count):
            idx, nt = names.get(), names.get()
            if idx >= len(strings) or nt > 10000: raise ValueError('Invalid TYPE name')
            self.types[i] = {'name': strings[idx].decode('utf-8')}
            for _ in range(nt): names.get(); names.get()
        fields = self.leaves.get('FST1', self.leaves.get('FSTR', b'')).split(b'\0')
        body = _Cursor(self.leaves['TBDY'])
        seen = set()
        while body.pos < len(body.data):
            i = body.get()
            if not i: continue
            if i >= count or i in seen: raise ValueError('Invalid TYPE body index')
            seen.add(i)
            t = self.types[i]
            t['parent'], flags = body.get(), body.get()
            if t['parent'] >= count or flags & ~127: raise ValueError('Invalid TYPE body')
            for bit, key in ((1,'format'), (2,'subtype'), (4,'version')):
                if flags & bit: t[key] = body.get()
            if flags & 8: t['size'], t['alignment'] = body.get(), body.get()
            if flags & 16: t['type_flags'] = body.get()
            if flags & 32:
                nf = body.get() & 65535
                t['fields'] = []
                for _ in range(nf):
                    ni, ff, off, ti = (body.get() for _ in range(4))
                    if ni >= len(fields) or ti >= count: raise ValueError('Invalid TYPE member')
                    t['fields'].append({'name':fields[ni].decode(), 'offset':off, 'type':ti})
            if flags & 64:
                for _ in range(body.get()): body.get(); body.get()
        ib = self.leaves['ITEM']
        if len(ib) % 12: raise ValueError('Invalid ITEM length')
        self.items = []
        for f, off, n in struct.iter_unpack('<III', ib):
            ti = f & 0xffffff
            if ti >= count or (n and off >= len(self.data)): raise ValueError('ITEM out of range')
            self.items.append({'type_id':ti, 'offset':off, 'count':n,
                               'type':self.types[ti].get('name','')})

    def field(self, ti, name):
        visited = set()
        while ti:
            if ti in visited: raise ValueError('TYPE inheritance cycle')
            visited.add(ti)
            t = self.types[ti]
            for f in t.get('fields', []):
                if f['name'] == name: return f['offset']
            ti = t.get('parent', 0)
        raise ValueError('Missing Havok TYPE field: '+name)

    def item_bytes(self, index, stride=None, expected=None):
        if not 0 < index < len(self.items): raise ValueError('Invalid Havok ITEM reference')
        item = self.items[index]
        if expected and item['type'] not in expected: raise ValueError('Unexpected Havok ITEM type: '+item['type'])
        stride = stride or self.types[item['type_id']].get('size')
        if not stride: raise ValueError('Havok ITEM has no verified size')
        start, end = item['offset'], item['offset']+stride*item['count']
        if end > len(self.data): raise ValueError('Havok ITEM array exceeds DATA')
        # Catch references whose count intrudes into a distinct indexed allocation.
        if any(start < x['offset'] < end for x in self.items if x['count']):
            raise ValueError('Havok ITEM overlaps next allocation')
        return self.data[start:end]

    def mesh(self, index):
        item = self.items[index]
        raw = self.item_bytes(index, expected={'hknpCompressedMeshShapeData'})
        # These offsets are the compressed mesh tree ABI, confirmed by TYPE.
        tree_ti = next(ti for ti,t in enumerate(self.types) if t.get('name') == 'hkcdStaticMeshTree::Base')
        for name, offset in (('sections',64),('primitives',68),('sharedVerticesIndex',72)):
            if self.field(tree_ti,name) != offset: raise ValueError('Unsupported mesh tree ABI')
        if self.field(item['type_id'],'meshTree') != 0:
            raise ValueError('Unsupported shape data ABI')
        section_ti = next(ti for ti,t in enumerate(self.types) if t.get('name') == 'hkcdStaticMeshTree::Section')
        if self.types[section_ti].get('size') != 96 or self.field(section_ti,'codecParms') != 48:
            raise ValueError('Unsupported section ABI')
        domain_min, domain_max = np.array(struct.unpack_from('<3f',raw,16)), np.array(struct.unpack_from('<3f',raw,32))
        if not np.isfinite([domain_min,domain_max]).all() or np.any(domain_min > domain_max):
            raise ValueError('Invalid compressed mesh domain')
        refs = struct.unpack_from('<6I',raw,64)
        sec = self.item_bytes(refs[0],96,{'hkcdStaticMeshTree::Section'})
        primitives = self.item_bytes(refs[1],4,{'hkcdStaticMeshTree::Primitive'})
        def array(ref, fmt, accepted):
            if not ref: return np.array([],dtype=fmt)
            return np.frombuffer(self.item_bytes(ref,np.dtype(fmt).itemsize,accepted),dtype=fmt)
        shared_idx = array(refs[2],'<u2',{'hkUint16','unsigned short'})
        packed = array(refs[3],'<u4',{'hkUint32','unsigned int'})
        shared_q = array(refs[4],'<u8',{'hkUint64','unsigned long long'})
        shared = np.empty((len(shared_q),3),float)
        for j,(shift,mask) in enumerate(((0,2097151),(21,2097151),(42,4194303))):
            shared[:,j] = domain_min[j]+((shared_q >> shift)&mask)*((domain_max[j]-domain_min[j])/mask)
        verts, tris, primitive_ids, section_ids = [], [], [], []
        for si in range(len(sec)//96):
            r = sec[si*96:(si+1)*96]
            off, scale = np.array(struct.unpack_from('<3f',r,48)),np.array(struct.unpack_from('<3f',r,60))
            fp, fs, ft, fr = struct.unpack_from('<4I',r,72)
            nv, nt = r[88], r[89]
            if ft+nt > len(primitives)//4 or fp+nv > len(packed): raise ValueError('Compressed mesh section exceeds arrays')
            prim = np.frombuffer(primitives[ft*4:(ft+nt)*4],dtype='u1').reshape(-1,4)
            if not len(prim): continue
            ns = max(0,int(prim.max())-nv+1)
            if fs+ns > len(shared_idx): raise ValueError('Shared vertex index exceeds array')
            ids = shared_idx[fs:fs+ns]
            if len(ids) and ids.max() >= len(shared): raise ValueError('Shared vertex exceeds array')
            q = packed[fp:fp+nv]
            local = np.empty((nv+ns,3),float)
            for j,(shift,mask) in enumerate(((0,2047),(11,2047),(22,1023))):
                local[:nv,j] = off[j]+((q>>shift)&mask)*scale[j]
            local[nv:] = shared[ids]
            if not np.isfinite(local).all(): raise ValueError('Non-finite Havok vertex')
            base = len(verts); verts.extend(local.tolist())
            for pi,(a,b,c,d) in enumerate(prim.tolist()):
                faces = [(a,b,c)]
                if d not in (a,b,c): faces.append((a,c,d))
                for face in faces:
                    if max(face) >= len(local): raise ValueError('Havok primitive vertex out of range')
                    p = local[list(face)]; cross=np.cross(p[1]-p[0],p[2]-p[0])
                    if np.dot(cross,cross) <= 1e-14: continue
                    tris.append([base+x for x in face]);primitive_ids.append(ft+pi);section_ids.append(si)
        return {'positions':np.asarray(verts,dtype=float).reshape(-1,3),
                'indices':np.asarray(tris,dtype=np.uint32).reshape(-1,3),
                'primitive_ids':primitive_ids,'section_ids':section_ids,'data_item':index}

    def bodies(self):
        """Follow explicit body→shape→data and body→name ITEM references."""
        found = []
        for ii,item in enumerate(self.items):
            if item['type'] != 'hknpPhysicsSystemData::ExtendedBodyCinfo': continue
            ti = item['type_id']
            stride = self.types[ti].get('size')
            for key, expected in (('shape',0),('name',20),('materialId',16),('position',48),('orientation',64)):
                if self.field(ti,key) != expected: raise ValueError('Unsupported collision body ABI')
            if stride != 160: raise ValueError('Unsupported collision body size')
            data = self.item_bytes(ii,stride)
            for bi in range(item['count']):
                at = bi*stride
                shape, name = struct.unpack_from('<I',data,at)[0],struct.unpack_from('<I',data,at+20)[0]
                if not 0 < shape < len(self.items): raise ValueError('Invalid body shape reference')
                sh = self.items[shape]
                if sh['type'] != 'hknpCompressedMeshShape': continue
                if self.field(sh['type_id'],'data') != 28: raise ValueError('Unsupported compressed shape ABI')
                name_raw = self.item_bytes(name,1,{'char'})
                name_text = name_raw.rstrip(b'\0').decode('utf-8')
                raw = self.item_bytes(shape)
                mesh_id = struct.unpack_from('<I',raw,28)[0]
                pos = np.asarray(struct.unpack_from('<3f',data,at+48))
                q = np.asarray(struct.unpack_from('<4f',data,at+64))
                if not np.isfinite(pos).all() or not np.isfinite(q).all() or abs(np.linalg.norm(q)-1)>1e-3:
                    raise ValueError('Invalid collision body pose')
                x,y,z,w = q/np.linalg.norm(q)
                matrix = np.eye(4)
                matrix[:3,:3] = [[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                    [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                    [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]]
                matrix[:3,3] = pos
                found.append({'body_item':ii,'body_ordinal':bi,'shape_item':shape,
                    'data_item':mesh_id,'shape_name':name_text,'armor_key':name_text[2:] if name_text.startswith('s_') else None,
                    'body_material_id':struct.unpack_from('<H',data,at+16)[0],
                    'body_matrix':matrix.tolist()})
        return found

    def decode(self):
        meshes, errors, cache = [], [], {}
        for body in self.bodies():
            ii = body['data_item']
            try:
                if ii not in cache: cache[ii] = self.mesh(ii)
                meshes.append(dict(cache[ii],**body))
            except (ValueError,StopIteration,struct.error,IndexError) as exc:
                errors.append({'body_item':body['body_item'],'body_ordinal':body['body_ordinal'],
                               'data_item':ii,'shape_name':body['shape_name'],'error':str(exc)})
        return {'meshes':meshes,'errors':errors,'sdk_version':self.sdk,
                'source':self.source,'sha256':hashlib.sha256(self.raw).hexdigest(),
                'geometry_decoded':bool(meshes),'writer_available':False,
                'scope':'Direct ExtendedBodyCinfo compressed meshes only; compound and convex shapes are not decoded'}


def decode_havok_mesh(raw, source=''):
    return TagMeshReader(raw,source).decode()


def collision_reference(model):
    """Explicit WoT sibling convention, not a model-embedded Havok reference."""
    model = str(model).replace('\\','/')
    p = PurePosixPath(model)
    if p.is_absolute() or '..' in p.parts or ':' in model: raise ValueError('Invalid resource path')
    if p.suffix.lower() == '.havok': return model
    if p.suffix.lower() != '.model': raise ValueError('Expected model or havok reference')
    match = re.fullmatch(r'(.+)/(?:normal|crash)/lod\d+/([^/]+)\.model', model)
    if match: return match[1]+'/collision_client/'+match[2]+'.havok'
    if p.parent.name in ('collision','collision_client'): return str(p.with_suffix('.havok'))
    raise ValueError('Model path has no explicit collision sibling convention')


def read_collision_model(sources, model):
    reference = collision_reference(model)
    raw, origin = sources.read(reference)
    result = decode_havok_mesh(raw, reference)
    result.update(origin=origin,model=str(model),reference_method='WoT collision_client sibling convention')
    return result


def _part_armor(sources, part, xml_cache=None):
    def xml(path, optional=False):
        if xml_cache is None:
            return sources.xml(path, True) if optional else sources.xml(path)
        if path not in xml_cache:
            xml_cache[path] = sources.xml(path, True) if optional else sources.xml(path)
        return xml_cache[path]
    root = xml('scripts/item_defs/vehicles/%s/%s.xml' % (part['nation'],part['vehicle']))
    role = part.get('role')
    if role == 'hull': element = root.find('hull')
    elif role == 'chassis': element = root.find('chassis/'+part['label'])
    elif role == 'turret': element = root.find('turrets0/'+part['label'])
    else:
        candidates = [n for n in root.iter(part['label']) if n.find('armor') is not None]
        element = candidates[0] if len(candidates) == 1 else None
        if element is None:
            registry = xml('scripts/item_defs/vehicles/%s/components/guns.xml' % part['nation'],True)
            element = registry.find('shared/'+part['label'])
    result = {}
    if element is not None:
        armor = element.find('armor')
        if armor is not None:
            for a in armor:
                try: value = float((a.text or '').strip())
                except ValueError: continue
                if np.isfinite(value) and value >= 0:
                    result[a.tag] = {'thickness':value,'properties':{c.tag:c.text for c in a}}
    return result


def _part_identity(part):
    return tuple(str(part.get(k) or '') for k in ('nation', 'vehicle', 'role', 'label', 'model'))


def _collision_instances(scene):
    """Resolve collision placement from real nodes before stale assembly metadata."""
    from .core import Node, compose
    legacy = scene.settings.get('native_parts', [])
    legacy = list(legacy.values()) if isinstance(legacy, dict) else legacy
    assembly = scene.settings.get('assembly_instances', []) or []
    known = [p for p in legacy if isinstance(p, dict)]
    known += [i['part'] for i in assembly if isinstance(i, dict) and isinstance(i.get('part'), dict)]
    groups, rejected, mesh_parts, node_parts = {}, [], set(), set()
    candidates = []
    for node in scene.nodes.values():
        st = getattr(node, 'settings', {})
        part = st.get('source_part') or st.get('native_part_ref')
        if not isinstance(part, dict):
            matches = [p for p in known if p.get('model') == st.get('source_resource_model')]
            part = matches[0] if matches and all(_part_identity(p) == _part_identity(matches[0]) for p in matches) else None
        if not part or not part.get('model'):
            continue
        identity = _part_identity(part)
        proxy = bool(st.get('native_preview_type') or st.get('native_preview_note'))
        is_mesh = bool(getattr(node, 'mesh_id', None)) and not proxy
        # Semantic empties never contribute a pose. Exact source preview proxies
        # and old model-only nodes remain fallbacks when no real mesh exists.
        if getattr(node, 'role', '') == 'empty':
            continue
        if not is_mesh and not proxy and getattr(node, 'role', '') != 'mesh':
            continue
        if is_mesh:
            mesh_parts.add(identity)
        candidates.append((node, part, is_mesh))
    for node, part, is_mesh in candidates:
        identity = _part_identity(part)
        if not is_mesh and identity in mesh_parts:
            continue
        node_parts.add(identity)
        st = node.settings
        iid = str(st.get('instance_id') or '')
        # A component parent distinguishes copies; unparented material meshes
        # of one part share a component, and differing poses are ambiguous.
        root = getattr(node, 'parent', None)
        visited = set()
        while root in scene.nodes and root not in visited:
            visited.add(root)
            parent = scene.nodes[root]
            if getattr(parent, 'role', '') in ('hull', 'turret', 'chassis', 'gun'):
                break
            if not getattr(parent, 'parent', None):
                break
            root = parent.parent
        key = (identity, 'instance:' + iid if iid else 'component:' + str(root or part.get('role', '')))
        try:
            matrix = np.asarray(scene.world_matrix(node.uuid), dtype=float).copy()
            if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
                raise ValueError('Invalid instance world_matrix')
        except (ValueError, KeyError, TypeError) as exc:
            rejected.append({'model':part['model'], 'source_part':dict(part), 'instance_id':iid, 'error':str(exc), 'geometry_decoded':False, 'writer_available':False})
            continue
        group = groups.setdefault(key, {'part':dict(part), 'instance_id':iid or 'nodes:' + node.uuid,
                                       'matrix':matrix, 'nodes':[], 'transform_source':'scene.world_matrix'})
        group['nodes'].append(node.uuid)
        if not np.allclose(group['matrix'], matrix, rtol=1e-7, atol=1e-7):
            group['error'] = 'unsupported ambiguity: material submeshes in one component have different world matrices'
    instances = []
    for group in groups.values():
        if group.get('error'):
            rejected.append({'model':group['part']['model'], 'source_part':dict(group['part']), 'instance_id':group['instance_id'],
                             'nodes':group['nodes'], 'error':group['error'], 'geometry_decoded':False, 'writer_available':False})
        else:
            instances.append(group)
    for index, inst in enumerate(assembly):
        if not isinstance(inst, dict): continue
        part = inst.get('part') or inst.get('source_part') or inst.get('native_part_ref')
        if not isinstance(part, dict) or not part.get('model'): continue
        identity = _part_identity(part)
        if identity in node_parts: continue
        matrix = compose(Node('collision metadata', position=inst.get('world_position', inst.get('position', [0,0,0])),
                              rotation=inst.get('rotation_deg', [0,0,0]), scale=inst.get('scale', [1,1,1])))
        instances.append({'part':dict(part), 'instance_id':str(inst.get('instance_id') or 'assembly:' + str(index)),
                          'matrix':matrix, 'nodes':[], 'transform_source':'assembly_instances'})
    represented = node_parts | {_part_identity(i['part']) for i in instances}
    for index, part in enumerate(legacy):
        if not isinstance(part, dict) or not part.get('model') or _part_identity(part) in represented: continue
        matrix = np.eye(4)
        mount = scene.settings.get('native_mounts', {}).get(part.get('role'))
        if mount is not None: matrix[:3,3] = np.asarray(mount, dtype=float)
        instances.append({'part':dict(part), 'instance_id':'legacy:' + str(index), 'matrix':matrix,
                          'nodes':[], 'transform_source':'native_mounts'})
        represented.add(_part_identity(part))
    return instances, rejected


def _wheel_collision_refs(sources, part):
    """Wheeled tyres carry their own hitTester; those bodies are not in Chassis.havok."""
    if part.get('role') != 'chassis':
        return None
    root = sources.xml('scripts/item_defs/vehicles/%s/%s.xml' % (part['nation'], part['vehicle']))
    chassis = root.find('chassis/' + part['label'])
    if chassis is None:
        return None
    wheels = chassis.find('wheels')
    if wheels is None:
        return None
    refs = []
    for entry in wheels.findall('wheel') + wheels.findall('group'):
        reference = (entry.findtext('hitTester/collisionModelClient') or '').strip()
        if reference and reference not in refs:
            refs.append(reference)
    return refs


def load_vehicle_havok_surfaces(scene, sources):
    """Read native collision once per source and place it per assembly instance.

    Geometry follows instanceWorld @ bodyMatrix. XML resistance is millimetres,
    independent of visual scale; appearance meshes supply placement only.
    """
    surfaces, details = [], []
    instances, rejected = _collision_instances(scene)
    details.extend(rejected)
    collision_cache, armor_cache, xml_cache = {}, {}, {}
    collision_hits = armor_hits = 0
    for inst in instances:
        part = inst['part']; role = part.get('role', '')
        model = part['model']; identity = _part_identity(part)
        try:
            try: reference = collision_reference(model)
            except ValueError: reference = str(model).replace('\\', '/')
            if reference in collision_cache:
                collision_hits += 1
            else:
                try: collision_cache[reference] = read_collision_model(sources, model)
                except (ValueError, FileNotFoundError, KeyError, struct.error) as exc: collision_cache[reference] = exc
            result = collision_cache[reference]
            if isinstance(result, Exception): raise result
            armor_error = None
            if identity in armor_cache:
                armor_hits += 1
            else:
                try: armor_cache[identity] = (_part_armor(sources, part, xml_cache), None)
                except (KeyError, FileNotFoundError, ValueError) as exc: armor_cache[identity] = ({}, str(exc))
            armor, armor_error = armor_cache[identity]
            matrix = inst['matrix']
            for mesh in result['meshes']:
                n = len(mesh['indices']); key = mesh.get('armor_key'); entry = armor.get(key, {})
                surfaces.append(dict(mesh, id=role+':'+inst['instance_id']+':'+result['source']+':'+str(mesh['body_item'])+':'+str(mesh['body_ordinal']),
                    name=role+' / '+mesh['shape_name'], material_ids=[mesh['body_material_id']]*n,
                    thickness=[entry.get('thickness')]*n, armor_types=['armor']*n,
                    matrix=(matrix@np.asarray(mesh['body_matrix'])).tolist(), visible=True,
                    provenance='havok', role=role, source=result['source'], armor_key=key,
                    instance_id=inst['instance_id'], source_part=dict(part),
                    armor_properties=entry.get('properties', {}),
                    material_mapping='Actual body.materialId; not an armor ordinal',
                    thickness_mapping='explicit body.name s_KEY to selected component XML armor/KEY' if entry else 'unknown',
                    armor_type_mapping='hit_categories native body identity; XML properties retained'))
            detail = {k:v for k,v in result.items() if k != 'meshes'}
            detail.update(instance_id=inst['instance_id'], source_part=dict(part), nodes=inst['nodes'],
                          instance_world_matrix=matrix.tolist(), transform_source=inst['transform_source'],
                          thickness_scale_policy='independent_mm', writer_available=False)
            if armor_error is not None: detail['armor_error'] = armor_error
            details.append(detail)
        except (ValueError, FileNotFoundError, KeyError, struct.error) as exc:
            details.append({'model':model, 'instance_id':inst['instance_id'], 'source_part':dict(part),
                            'error':str(exc), 'geometry_decoded':False, 'writer_available':False})
    surfaces = migrate_hit_categories(surfaces)
    wheeled, wheel_refs = [], []
    for inst in instances:
        part = inst['part']
        if (part.get('role') != 'chassis') or _part_identity(part) in {_part_identity(p) for p in wheeled}:
            continue
        try:
            refs = _wheel_collision_refs(sources, part)
        except (KeyError, FileNotFoundError, ValueError):
            refs = None
        if refs:
            wheeled.append(part)
            wheel_refs.extend(ref for ref in refs if ref not in wheel_refs)
    category_counts = {kind:sum(s['category'] == kind for s in surfaces) for kind in CATEGORIES}
    face_category_counts = {kind:sum(s['armor_types'].count(kind) for s in surfaces) for kind in CATEGORIES}
    return surfaces, {'surfaces':len(surfaces), 'details':details,
                      'source_count':len({_part_identity(i['part']) for i in instances} |
                                         {_part_identity(d['source_part']) for d in rejected}),
                      'instance_count':len(instances), 'cache_hits':collision_hits,
                      'collision_cache_hits':collision_hits, 'armor_cache_hits':armor_hits,
                      'missing_parts':[d for d in details if d.get('error') or d.get('armor_error')],
                      'category_counts':category_counts, 'face_category_counts':face_category_counts,
                      'wheeled_chassis':bool(wheeled), 'wheel_collision_pending':wheel_refs,
                      'wheel_collision_note':'Wheeled vehicle tires have independent collision resources, not loaded as editable armor faces this round; their native references are listed above.' if wheel_refs else '',
                      'writer_available':False, 'thickness_mapping':'explicit body name to component armor key; unmatched stays None',
                      'note':'Actual Havok compressed geometry; no visual substitution. Categories describe editor hit semantics, not runtime damage simulation.'}

