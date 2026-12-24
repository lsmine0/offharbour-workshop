"""Component-local mesh inputs and the observed compressed-mesh/SIMD codec."""
from __future__ import annotations
import json
import math
import struct
import numpy as np
from .tagfile import fail, sha


def mesh_arrays(positions, indices):
    try:
        p = np.asarray(positions, dtype=np.float64)
        source = np.asarray(indices)
        if source.dtype.kind not in 'iu' or source.dtype.kind == 'b':
            fail('MESH_INDICES', 'Triangle indices must be integers')
        t = np.asarray(indices, dtype=np.int64)
    except (TypeError, OverflowError, ValueError) as exc:
        fail('MESH_INPUT', 'Expected finite Nx3 positions and integer Mx3 indices', error=str(exc))
    if p.ndim != 2 or p.shape[1:] != (3,) or not len(p) or not np.isfinite(p).all():
        fail('MESH_POSITIONS', 'Expected nonempty finite Nx3 positions')
    if t.ndim != 2 or t.shape[1:] != (3,) or not len(t) or t.min() < 0 or t.max() >= len(p):
        fail('MESH_INDICES', 'Expected nonempty in-range Mx3 triangle indices')
    if not np.isfinite(p.astype(np.float32)).all():
        fail('MESH_RANGE', 'Positions exceed float32 serialization range')
    triangles = p[t]
    cross = np.cross(triangles[:,1]-triangles[:,0], triangles[:,2]-triangles[:,0])
    if np.any(np.sum(cross*cross, axis=1) <= 1e-14):
        fail('MESH_DEGENERATE', 'Source triangles include zero/reader-degenerate area')
    return np.array(p,copy=True),np.array(t,copy=True)


def geometry_digest(positions, indices):
    """SHA256 of canonical little-endian float64 positions and int64 indices.

    Vertex/face order is intentional: changing either invalidates the prepared
    compound binding, even when the represented geometric surface is equivalent.
    """
    p,t = mesh_arrays(positions,indices)
    header = json.dumps({'schema':'component-local-mesh-v1','positions':list(p.shape),'indices':list(t.shape)},
                        sort_keys=True,separators=(',',':')).encode('ascii')
    return sha(header+b'\0'+np.asarray(p,dtype='<f8').tobytes()+np.asarray(t,dtype='<i8').tobytes())


def face_rows(face_intents, count):
    if not isinstance(face_intents,(list,tuple)) or len(face_intents)!=count:
        fail('FACE_COVERAGE','Exactly one face intent is required per source triangle')
    rows=[]
    for ordinal,source in enumerate(face_intents):
        if not isinstance(source,dict):
            fail('FACE_INTENT','Face intent must be a plain dictionary',face=ordinal+1)
        row=dict(source)
        if 'face_1based' in row and row['face_1based']!=ordinal+1:
            fail('FACE_COVERAGE','Face intent order must match indices; face_1based disagrees',face=ordinal+1)
        try:
            mm=float(row['thickness_mm'])
        except (KeyError,TypeError,ValueError,OverflowError):
            fail('FACE_THICKNESS','Each face needs finite nonnegative thickness_mm',face=ordinal+1)
        if not math.isfinite(mm) or mm<0:
            fail('FACE_THICKNESS','Each face needs finite nonnegative thickness_mm',face=ordinal+1)
        kind=row.get('armor_type','armor')
        if kind not in ('armor','spaced','spaced_armor','special_module'):
            fail('FACE_KIND','Supported armor_type values: armor/spaced_armor/special_module',face=ordinal+1,kind=kind)
        native=row.get('native_key')
        if native is not None and (not isinstance(native,str) or not native or not native.replace('_','').isalnum()):
            fail('NATIVE_KEY','native_key must be a material/body key',face=ordinal+1)
        if kind=='special_module' and not native:
            fail('NATIVE_KEY','special_module requires an explicitly resolved native_key',face=ordinal+1)
        row.update(face_1based=ordinal+1,thickness_mm=mm,armor_type=kind,module_kind=row.get('module_kind'),native_key=native)
        rows.append(row)
    return rows


def mesh_from_obj(obj, face_map):
    """Parse explicit component-local OBJ text/bytes plus JSON/list face map.

    Only triangle faces are accepted. No triangulation, axis conversion, scene
    placement, file discovery, or filesystem reads are performed.
    """
    if isinstance(obj,bytes):
        obj=obj.decode('utf-8-sig')
    if not isinstance(obj,str):
        fail('OBJ_INPUT','OBJ input must be UTF-8 bytes or text')
    positions,triangles=[],[]
    for line_number,line in enumerate(obj.splitlines(),1):
        values=line.split('#',1)[0].split()
        if not values:
            continue
        if values[0]=='v':
            if len(values)!=4:
                fail('OBJ_VERTEX','Expected three coordinates per OBJ vertex',line=line_number)
            positions.append([float(x) for x in values[1:]])
        elif values[0]=='f':
            if len(values)!=4:
                fail('OBJ_FACE','Explicit triangulated OBJ is required',line=line_number)
            face=[]
            for value in values[1:]:
                index=int(value.split('/')[0])
                if index==0:
                    fail('OBJ_INDEX','OBJ vertex indices are one-based',line=line_number)
                face.append(index-1 if index>0 else len(positions)+index)
            triangles.append(face)
    p,t=mesh_arrays(positions,triangles)
    if isinstance(face_map,bytes):
        face_map=face_map.decode('utf-8-sig')
    if isinstance(face_map,str):
        face_map=json.loads(face_map)
    if isinstance(face_map,(list,tuple)) and any('face_1based' in row for row in face_map):
        by_id={row['face_1based']:row for row in face_map}
        if len(by_id)!=len(face_map) or set(by_id)!=set(range(1,len(t)+1)):
            fail('FACE_COVERAGE','Face map must cover each OBJ triangle exactly once')
        face_map=[by_id[i] for i in range(1,len(t)+1)]
    return {'positions':p,'indices':t,'face_intents':face_rows(face_map,len(t))}


def generate_simd(bounds, keys=None):
    """Conservative flagged Node[128] writer: sentinel 0, root 1."""
    bounds=list(bounds)
    keys=list(keys) if keys is not None else [2*i for i in range(len(bounds))]
    if not bounds or len(bounds)!=len(keys) or len(set(keys))!=len(keys):
        fail('SIMD_INPUT','SIMD requires a nonempty unique key per bound')
    if any(not np.isfinite(b).all() or np.any(np.asarray(b[0])>b[1]) for b in bounds):
        fail('SIMD_BOUNDS','SIMD bounds must be finite and ordered')
    lo=np.asarray([min(b[0][j] for b in bounds)-1e-5 for j in range(3)],dtype='<f4')
    hi=np.asarray([max(b[1][j] for b in bounds)+1e-5 for j in range(3)],dtype='<f4')
    lo=np.nextafter(lo,np.float32(-np.inf));hi=np.nextafter(hi,np.float32(np.inf))
    nodes=[(False,[]),None]
    def fill(index,ids):
        if len(ids)<=4:
            nodes[index]=(True,[keys[i] for i in ids]);return
        size=(len(ids)+3)//4
        groups=[ids[i:i+size] for i in range(0,len(ids),size)]
        children=[]
        for group in groups:
            children.append(len(nodes));nodes.append(None)
        nodes[index]=(False,children)
        for child,group in zip(children,groups):
            fill(child,group)
    fill(1,list(range(len(bounds))))
    empty=struct.unpack('<f',bytes.fromhex('eeff7f7f'))[0]
    output=bytearray()
    for leaf,values in nodes:
        record=bytearray(128)
        for lane in range(4):
            active=lane<len(values)
            for axis in range(3):
                struct.pack_into('<f',record,32*axis+4*lane,float(lo[axis]) if active else empty)
                struct.pack_into('<f',record,32*axis+16+4*lane,float(hi[axis]) if active else -empty)
            struct.pack_into('<I',record,96+4*lane,values[lane] if active else (0xffffffff if leaf else 0))
        record[112]=int(leaf)
        output.extend(record)
    return bytes(output),len(nodes)


def inspect_simd(raw, expected_keys=None, key_bounds=None):
    """Read SIMD links/lanes independently and validate key bounds/closure."""
    if len(raw)%128 or len(raw)<256:
        fail('SIMD_SIZE','Expected sentinel/root Node[128] array')
    count=len(raw)//128
    parents=[0]*count
    leaves={}
    boxes={}
    nodes=[]
    for i in range(count):
        record=raw[i*128:(i+1)*128]
        if record[112] not in (0,1):
            fail('SIMD_LEAF_FLAG','Invalid isLeaf byte',node=i)
        leaf=bool(record[112]);active=[]
        for lane,key in enumerate(struct.unpack_from('<4I',record,96)):
            lo=np.array([struct.unpack_from('<f',record,32*j+4*lane)[0] for j in range(3)])
            hi=np.array([struct.unpack_from('<f',record,32*j+16+4*lane)[0] for j in range(3)])
            empty=key==(0xffffffff if leaf else 0)
            if empty!=bool(np.all(lo>hi)):
                fail('SIMD_SENTINEL','SIMD empty-lane sentinel disagrees with bounds',node=i,lane=lane)
            if empty:
                continue
            if not np.isfinite([lo,hi]).all() or np.any(lo>hi):
                fail('SIMD_BOUNDS','Active SIMD lane has invalid bounds',node=i,lane=lane)
            if leaf:
                if key in leaves:
                    fail('SIMD_DUPLICATE','Duplicate leaf key',key=key)
                leaves[key]=(lo,hi)
                if key_bounds is not None:
                    if key not in key_bounds:
                        fail('SIMD_KEYS','Unexpected leaf key',key=key)
                    wantlo,wanthi=key_bounds[key]
                    if np.any(lo>np.asarray(wantlo)+1e-7) or np.any(hi<np.asarray(wanthi)-1e-7):
                        fail('SIMD_COVERAGE','SIMD leaf bounds omit geometry',key=key)
            else:
                if not i<key<count:
                    fail('SIMD_LINK','SIMD child link is not a forward in-range node',node=i,key=key)
                parents[key]+=1
            active.append((key,lo,hi))
        nodes.append((leaf,active))
        if active:
            boxes[i]=(np.min([a[1] for a in active],axis=0),np.max([a[2] for a in active],axis=0))
    if nodes[0][1] or parents[1] or any(value!=1 for value in parents[2:]):
        fail('SIMD_GRAPH','SIMD contains a nonempty sentinel/shared/unreachable node')
    for leaf,active in nodes:
        if leaf:
            continue
        for child,lo,hi in active:
            if child not in boxes or np.any(lo>boxes[child][0]+1e-7) or np.any(hi<boxes[child][1]-1e-7):
                fail('SIMD_COVERAGE','Parent SIMD lane omits child bounds')
    if expected_keys is not None and sorted(leaves)!=sorted(expected_keys):
        fail('SIMD_KEYS','SIMD exact key coverage differs',actual=sorted(leaves),expected=sorted(expected_keys))
    order=[]
    def traverse(index):
        leaf,active=nodes[index]
        for key,_,_ in active:
            if leaf:
                order.append(key)
            else:
                traverse(key)
    traverse(1)
    return {'node_count':count,'keys':sorted(leaves),'key_order':order,'leaf_bounds':leaves}


def build_zone(triangles, positions):
    used=sorted({int(i) for tri in triangles for i in tri})
    remap={old:new for new,old in enumerate(used)}
    pts=np.asarray(positions)[used]
    n=len(triangles)
    if not 1<=n<=127 or len(used)>255:
        fail('ZONE_CAPACITY','Compressed zones support 127 triangles and 255 vertices')
    codec=np.asarray(pts.min(0)-1e-4,dtype='<f4')
    hi=np.asarray(pts.max(0)+1e-4,dtype='<f4')
    # nextafter also gives a domain on flat axes when large coordinate rounding
    # absorbs the original margin.
    codec=np.nextafter(codec,np.float32(-np.inf));hi=np.nextafter(hi,np.float32(np.inf))
    limits=np.array([2047,2047,1023])
    scale=np.asarray((hi.astype(float)-codec.astype(float))/limits,dtype='<f4')
    if np.any(scale<=0) or not np.isfinite(scale).all():
        fail('ZONE_RANGE','Compressed vertex codec has no finite positive scale')
    quant=np.rint((pts-codec)/scale).astype(np.int64)
    if np.any(quant<0) or np.any(quant>limits):
        fail('ZONE_RANGE','Compressed vertex quantization exceeds bit capacity')
    decoded=codec+quant*scale
    error=float(np.abs(pts-decoded).max())
    packed=(quant[:,0]|(quant[:,1]<<11)|(quant[:,2]<<22)).astype('<u4').tobytes()
    local=np.asarray([[remap[int(i)] for i in tri] for tri in triangles],dtype=np.uint8)
    primitives=b''.join(bytes((int(a),int(b),int(c),int(c))) for a,b,c in local)
    tree=[]
    def visit(ids):
        root=len(tree)
        if len(ids)==1:
            tree.append(bytes((0,0,0,ids[0]<<1)));return
        tree.append(None)
        mid=(len(ids)+1)//2
        visit(ids[:mid]);second=len(tree);visit(ids[mid:])
        delta=second-root
        if not 0<delta<=254 or delta%2:
            fail('TREE_CAPACITY','Compressed tree child delta exceeds byte encoding')
        tree[root]=bytes((0,0,0,delta|1))
    visit(list(range(n)))
    bounds=[(decoded[tri].min(0),decoded[tri].max(0)) for tri in local]
    simd,simd_count=generate_simd(bounds,[2*i for i in range(n)])
    inspect_simd(simd,[2*i for i in range(n)],{2*i:b for i,b in enumerate(bounds)})
    lo=np.nextafter(np.asarray(np.minimum(codec,decoded.min(0)),dtype='<f4'),np.float32(-np.inf))
    hi=np.nextafter(np.asarray(np.maximum(hi,decoded.max(0)),dtype='<f4'),np.float32(np.inf))
    words=(2*n-1+31)//32
    return {'packed':packed,'packed_count':len(used),'primitives':primitives,'primitive_count':n,
            'tree':b''.join(tree),'tree_count':len(tree),'simd':simd,'simd_count':simd_count,
            'interior':bytes(4*words),'interior_count':words,'runs':b'\xff\xff'+bytes((0,n)),
            'lo':lo.tolist(),'hi':hi.tolist(),'codec_offset':codec.tolist(),'scale':scale.tolist(),
            'max_quant_error_m':error}
