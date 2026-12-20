"""Strict three-branch readback gate independent of the collision writer."""
from __future__ import annotations
import math
import struct
import numpy as np
from .tagfile import Tagfile, BRANCHES, closure, fail, sha, u32
from .codec import mesh_arrays, face_rows, inspect_simd
from .native import (verify_body_layout, native_prototypes, choose_collision_prototype,
                     body_without_identity, body_without_attachment, check_body_dependencies,
                     material_signature)

SHAPES={'hknpCompressedMeshShape','hknpCompressedMeshShapeData','hknpConvexShape','hknpCompoundShape','hknpShapeInstance'}
ARRAY_NAMES=('vertices','planes','faces','indices','faceLinks','vertexEdges')
ARRAY_TYPES=('hkFloat3','hkVector4','hknpConvexHull::Face','hkUint8','hknpConvexHull::Edge','hknpConvexHull::Edge')
STRIDES=(12,16,4,1,4,4)


def _identity(body, label):
    if struct.unpack_from('<4f',body,48)!=(0.,0.,0.,0.) or struct.unpack_from('<4f',body,64)!=(0.,0.,0.,1.):
        fail('BODY_POSE','Body pose must be component-local identity',body=label)


def _bounds(lo,hi,points,tolerance,label):
    lo,hi=np.asarray(lo),np.asarray(hi)
    wantlo,wanthi=points.min(0),points.max(0)
    if not np.isfinite([lo,hi]).all() or np.any(lo>hi):
        fail('BOUNDS_FINITE','Bounds must be finite and ordered',label=label)
    if np.any(lo>wantlo+1e-7) or np.any(hi<wanthi-1e-7):
        fail('BOUNDS_ENCLOSURE','Bounds omit decoded points',label=label)
    delta=float(max(np.abs(lo-wantlo).max(),np.abs(hi-wanthi).max()))
    if delta>tolerance:
        fail('BOUNDS_STALE','Bounds do not match rebuilt geometry',label=label,max_endpoint_error_m=delta)
    return {'min':lo.tolist(),'max':hi.tolist(),'max_endpoint_error_m':delta,'encloses_geometry':True}


def _compact_data(tag):
    cursor=0
    # Exactly the compactor's representation, including zero-count references.
    for i,entry in enumerate(tag.r.items[1:],1):
        aligned=(cursor+15)//16*16
        if entry['offset']!=aligned or any(tag.r.data[cursor:aligned]):
            fail('DATA_UNREACHABLE','DATA contains unindexed payload/gaps or nonzero alignment bytes',item=i)
        cursor=aligned+len(tag.item(i))
    if cursor!=len(tag.r.data):
        fail('DATA_UNREACHABLE','DATA has a trailing unindexed allocation',indexed_end=cursor,data_bytes=len(tag.r.data))


def convex_geometry(tag,shape_item):
    shape=tag.item(shape_item,'hknpConvexShape',52,1)
    tag.field(shape_item,'hull',24);tag.field(shape_item,'properties',20)
    refs=list(struct.unpack_from('<6I',shape,24))
    payloads=[]
    for k,(name,kind,stride,ref) in enumerate(zip(ARRAY_NAMES,ARRAY_TYPES,STRIDES,refs)):
        tag.type_field('hknpConvexHull',name,4*k)
        raw=tag.item(ref,kind,stride)
        if not raw:
            fail('CONVEX_EMPTY','Convex array must be nonempty',shape=shape_item,array=name)
        payloads.append(raw)
    for type_name,fields in (('hknpConvexHull::Face',{'firstIndex':0,'numIndices':2,'minHalfAngle':3}),
                             ('hknpConvexHull::Edge',{'faceIndex':0,'edgeIndex':2})):
        for name,offset in fields.items():
            tag.type_field(type_name,name,offset)
    points=np.frombuffer(payloads[0],dtype='<f4').reshape(-1,3).astype(float)
    planes=np.frombuffer(payloads[1],dtype='<f4').reshape(-1,4).astype(float)
    faces=list(struct.iter_unpack('<HBB',payloads[2]))
    indices=list(payloads[3])
    links=list(struct.iter_unpack('<HBB',payloads[4]))
    vertex_edges=list(struct.iter_unpack('<HBB',payloads[5]))
    if len(points)<4 or len(points)>255 or not np.isfinite(points).all() or not np.isfinite(planes).all():
        fail('CONVEX_POINTS','Convex vertices/planes are invalid',shape=shape_item)
    if len(faces)!=len(planes) or len(links)!=len(indices) or len(vertex_edges)<len(points) or len(vertex_edges)>((len(points)+3)//4)*4:
        fail('CONVEX_COUNTS','Convex six-array counts disagree',shape=shape_item)
    tolerance=max(1.,float(np.ptp(points,axis=0).max()))*3e-6
    directed={};polygons=[];cursor=0
    for fi,(first,count,angle) in enumerate(faces):
        if first!=cursor or count<3 or angle>127 or first+count>len(indices):
            fail('CONVEX_FACE','Convex face range/angle byte is invalid',face=fi)
        poly=indices[first:first+count];cursor+=count
        if max(poly)>=len(points) or len(set(poly))!=len(poly):
            fail('CONVEX_INDICES','Convex polygon has invalid/repeated indices',face=fi)
        n,d=planes[fi,:3],planes[fi,3]
        if abs(np.linalg.norm(n)-1)>2e-5 or np.abs(points[poly]@n+d).max()>tolerance or (points@n+d).max()>tolerance:
            fail('CONVEX_PLANES','Convex face plane does not support its vertices/solid',face=fi)
        for edge,a in enumerate(poly):
            b=poly[(edge+1)%len(poly)]
            if (a,b) in directed:
                fail('CONVEX_EDGES','Duplicate directed convex edge')
            directed[(a,b)]=(fi,edge)
        polygons.append(poly)
    if cursor!=len(indices) or set(indices)!=set(range(len(points))):
        fail('CONVEX_INDICES','Convex index coverage is incomplete')
    for fi,poly in enumerate(polygons):
        for edge,a in enumerate(poly):
            b=poly[(edge+1)%len(poly)]
            expected=directed.get((b,a))
            actual=links[faces[fi][0]+edge]
            if expected is None or tuple(actual[:2])!=expected:
                fail('CONVEX_LINKS','Convex faceLinks are not reciprocal')
    for vi,(fi,edge,padding) in enumerate(vertex_edges[:len(points)]):
        if fi>=len(polygons) or edge>=len(polygons[fi]) or polygons[fi][edge]!=vi:
            fail('CONVEX_VERTEX_EDGE','Convex vertexEdge does not begin at its vertex',vertex=vi)
    prop=u32(shape,20)
    if not prop:
        fail('CONVEX_MASS','Prepared convex has no explicit mass-property cache')
    validate_mass_property(tag,prop)
    return {'shape_item':shape_item,'array_items':dict(zip(ARRAY_NAMES,refs)),'points':points,
            'polygon_count':len(polygons),'polygons':polygons,'properties_item':prop}


def validate_mass_property(tag,entry):
    raw=tag.item(entry,'hknpShapeProperties::Entry',4,1)
    mass=u32(raw)
    mb=tag.item(mass,'hknpShapeMassProperties',40,1)
    tag.field(mass,'compressedMassProperties',8)
    cache=mb[8:]
    mass_value,volume=struct.unpack_from('<2f',cache,24)
    if not math.isfinite(mass_value) or not math.isfinite(volume) or mass_value<=0 or volume<=0:
        fail('MASS_CACHE','Prepared mass/volume cache must be finite and positive')
    for start in (0,8):
        _,_,_,exponent=struct.unpack_from('<3hH',cache,start)
        scale=struct.unpack('<f',struct.pack('<I',exponent<<16))[0]*65536.
        if not math.isfinite(scale):
            fail('MASS_CACHE','Prepared packed-vector scale is nonfinite')
    q=(np.asarray(struct.unpack_from('<4H',cache,16),dtype=float)-32768.)/30000.
    if np.linalg.norm(q)<1e-9:
        fail('MASS_CACHE','Prepared packed quaternion is zero')
    return {'entry_item':entry,'mass_item':mass,'sha256':sha(mb),'mass':mass_value,'volume':volume,
            'runtime_mass_semantics_verified':False}


def compound_geometry(tag,shape_item,tolerance=.004):
    raw=tag.item(shape_item,'hknpCompoundShape',128,1)
    fields={'properties':20,'instances':28,'instanceVelocities':40,'aabb':48,'boundingRadius':80,
            'estimatedNumShapeKeys':88,'boundingVolumeData':92}
    for name,offset in fields.items():
        tag.field(shape_item,name,offset)
    if any(raw[92:112]) or u32(raw,40) or raw[120]!=2:
        fail('COMPOUND_ABI','Only empty inline AABB-tree/velocity and SIMD type2 are supported')
    ii=u32(raw,28)
    instances=tag.item(ii,stride=64)
    for name,offset in {'rotation':0,'translation':16,'leafIndex':28,'scale':32,'shape':48}.items():
        tag.field(ii,name,offset)
    count=len(instances)//64
    if not count or u32(raw,32)!=0xffffffff or u32(raw,36)!=count or u32(raw,88)!=count:
        fail('COMPOUND_FREELIST','Compound free-list/count metadata disagrees with instances')
    if raw[4]!=max(1,count.bit_length()):
        fail('COMPOUND_KEY_BITS','Compound key-bit count differs from observed ceil(log2(count+1)) convention')
    children=[];all_points=[];key_bounds={};leaf_indices=[]
    for ordinal,at in enumerate(range(0,len(instances),64)):
        inst=instances[at:at+64]
        if struct.unpack_from('<4f',inst)!=(0.,0.,0.,1.) or struct.unpack_from('<3f',inst,16)!=(0.,0.,0.) or struct.unpack_from('<3f',inst,32)!=(1.,1.,1.):
            fail('INSTANCE_POSE','Prepared compound instances must be component-local identity',instance=ordinal)
        child=u32(inst,48)
        geometry=convex_geometry(tag,child)
        children.append(geometry);all_points.append(geometry['points'])
        key_bounds[ordinal]=(geometry['points'].min(0),geometry['points'].max(0))
        leaf_indices.append(struct.unpack_from('<H',inst,28)[0])
    if len({x['shape_item'] for x in children})!=count:
        fail('COMPOUND_ALIAS','Prepared compound child shapes must have explicit separate identities')
    ni=u32(raw,112)
    nodes=tag.item(ni,'hkcdSimdTree::Node',128)
    simd=inspect_simd(nodes,range(count),key_bounds)
    expected_leaf={key:ordinal for ordinal,key in enumerate(simd['key_order'])}
    if leaf_indices!=[expected_leaf[i] for i in range(count)]:
        fail('COMPOUND_LEAF_INDEX','Instance leafIndex disagrees with actual SIMD traversal')
    points=np.concatenate(all_points)
    bounds=_bounds(struct.unpack_from('<3f',raw,48),struct.unpack_from('<3f',raw,64),points,tolerance,'compound')
    needed=float(np.linalg.norm(points,axis=1).max())
    radius=struct.unpack_from('<f',raw,80)[0]
    if not math.isfinite(radius) or not needed-1e-5<=radius<=needed+tolerance:
        fail('COMPOUND_RADIUS','Compound radius differs from rebuilt child geometry')
    mass=validate_mass_property(tag,u32(raw,20))
    return {'shape_item':shape_item,'instances_item':ii,'simd_item':ni,'child_shape_items':[x['shape_item'] for x in children],
            'children':children,'points':points,'bounds':bounds,'bounding_radius_m':radius,'mass':mass,
            'simd':{'node_count':simd['node_count'],'keys':simd['keys']},'instance_count':count}


def _match_triangles(expected,actual,tolerance):
    """One-to-one cyclic-winding-preserving face match, including duplicates."""
    if len(expected)!=len(actual):
        fail('FACE_COUNT','Decoded collision triangle count differs from source',expected=len(expected),actual=len(actual))
    rotated=np.concatenate([np.roll(expected,-k,axis=1) for k in range(3)]).reshape(-1,9)
    values=actual.reshape(-1,9)
    try:
        from scipy.spatial import cKDTree
        neighbors=cKDTree(rotated).query_ball_point(values,tolerance,p=np.inf)
    except ImportError:
        neighbors=[np.flatnonzero(np.max(np.abs(rotated-row),axis=1)<=tolerance).tolist() for row in values]
    options=[]
    count=len(expected)
    for row,ids in zip(values,neighbors):
        candidates={int(i)%count:float(np.max(np.abs(rotated[i]-row))) for i in ids}
        ordered=sorted(candidates,key=lambda i:(candidates[i],i))
        if not ordered:
            fail('FACE_GEOMETRY','A decoded collision face has no matching source face within tolerance')
        options.append((ordered,candidates))
    # Augmenting paths avoid greedy failure when two nearby/duplicate faces can
    # both match one source but only one can match another.
    source_owner={};assignments={}
    for start in sorted(range(count),key=lambda i:len(options[i][0])):
        queue=[start];seen_actual={start};previous={};free=None
        for actual_id in queue:
            for source in options[actual_id][0]:
                if source in previous:
                    continue
                previous[source]=actual_id
                if source not in source_owner:
                    free=source;break
                other=source_owner[source]
                if other not in seen_actual:
                    seen_actual.add(other);queue.append(other)
            if free is not None:
                break
        if free is None:
            fail('FACE_COVERAGE','Decoded/source faces lack one-to-one geometric correspondence')
        while free is not None:
            actual_id=previous[free]
            old=assignments.get(actual_id)
            assignments[actual_id]=free;source_owner[free]=actual_id
            free=old
    error=max(options[i][1][assignments[i]] for i in range(count))
    return [assignments[i] for i in range(count)],error


def validate_component(raw, *, role=None, expected_positions=None, expected_indices=None,
                       face_intents=None, manifest=None, native_template=None, max_error_m=.004):
    """Validate SDK20200200 three-branch bytes; return a JSON-serializable report.

    ``expected_*`` checks every collision triangle with a one-to-one geometric
    match. ``manifest`` plus face intents additionally proves original face IDs,
    thickness, category, module resolution, and exact native body/flags copying.
    Havok does not contain XML millimetres; a manifest is required to verify them.
    No return value certifies general SDK/runtime, server, or device damage rules.
    """
    if not math.isfinite(max_error_m) or max_error_m<=0:
        fail('VALIDATION_TOLERANCE','max_error_m must be finite and positive')
    if (expected_positions is None)!=(expected_indices is None):
        fail('EXPECTED_MESH','Pass expected_positions and expected_indices together')
    expected=None
    if expected_positions is not None:
        p,t=mesh_arrays(expected_positions,expected_indices);expected=p[t]
    intents=face_rows(face_intents,len(expected)) if face_intents is not None and expected is not None else None
    if face_intents is not None and expected is None:
        fail('FACE_EXPECTATIONS','Face intents require the expected source mesh')
    if manifest is not None:
        if manifest.get('sha256')!=sha(raw):
            fail('MANIFEST_HASH','Manifest does not bind these exact candidate bytes')
        if role is not None and manifest.get('role')!=role:
            fail('MANIFEST_ROLE','Manifest role differs from requested role')
    tag=Tagfile(raw);g=tag.discover();graph=tag.graph()
    if graph['live']!=set(range(1,len(tag.items))):
        fail('ITEM_UNREACHABLE','Every non-null ITEM must belong to the actual root closure',
             unreachable=sorted(set(range(1,len(tag.items)))-graph['live']))
    _compact_data(tag)
    native=None;native_rows=None
    if native_template is not None:
        native=Tagfile(native_template);ng=native.discover();native_rows=native_prototypes(native,ng)
        if material_signature(tag,g['system_item'])!=material_signature(native,ng['system_item']):
            fail('NATIVE_MATERIALS','Collision material table differs from actual native role prototypes')
    branches={};all_shape_ids=set();collision=[];physical=None
    for branch in BRANCHES:
        si=g['named'][branch];bi=g['body_arrays'][branch]
        verify_body_layout(tag,bi)
        bodies=tag.item(bi)
        if not bodies:
            fail('BRANCH_EMPTY','All three branches require nonempty rebuilt bodies',branch=branch)
        constraints=tag.reference(si,'constraintCinfos',12)
        if constraints and tag.r.items[constraints]['count']:
            fail('CONSTRAINT_REBUILD','Nonempty branch constraints have no rebuilder',branch=branch)
        shape_ids=[];names=[]
        for ordinal,at in enumerate(range(0,len(bodies),160)):
            body=bodies[at:at+160]
            name=tag.text(u32(body,20));shape=u32(body)
            _identity(body,name);check_body_dependencies(tag,bi,body)
            names.append(name);shape_ids.append(shape)
            if branch==BRANCHES[0]:
                sb=tag.item(shape,'hknpCompressedMeshShape',52,1)
                tag.field(shape,'data',28)
                data=u32(sb,28)
                geometry=tag.r.mesh(data)
                if len(geometry['indices'])==0:
                    fail('COLLISION_EMPTY','A collision body has no decoded faces',body=name)
                collision.append({'body_ordinal':ordinal,'body':body,'name':name,'shape_item':shape,'data_item':data,**geometry})
            else:
                tag.item(shape,'hknpCompoundShape',128,1)
                if len(bodies)!=160 or struct.unpack_from('<i',body,152)[0]!=-1 or any(body[80:112]):
                    fail('PHYSICAL_BODY','Physics/trigger need one unattached, zero-velocity body',branch=branch)
        if len(names)!=len(set(names)):
            fail('BODY_NAMES','Branch contains duplicate body names',branch=branch)
        ids=closure(graph['edges'],[si])
        geometry_ids={i for i in ids if tag.r.items[i]['type'] in SHAPES}
        all_shape_ids.update(geometry_ids)
        branches[branch]={'system_item':si,'body_array':bi,'body_count':len(shape_ids),'shape_items':shape_ids,
                          'body_names':names,'reachable_geometry_items':sorted(geometry_ids),'identity_body_poses':True}
    physics=branches[BRANCHES[1]]['shape_items'][0]
    if branches[BRANCHES[2]]['shape_items']!=[physics]:
        fail('BRANCH_COMPOUND','Physics and trigger must share exactly the new role compound')
    physical=compound_geometry(tag,physics,max_error_m)
    solid_check=None
    if expected is not None:
        from .solid import validate_solid_samples
        solid_check=validate_solid_samples(p,t,physical,tag)
    required_physical={physics,*physical['child_shape_items']}
    for branch in BRANCHES[1:]:
        reachable=set(branches[branch]['reachable_geometry_items'])
        # Some native free-list wrappers are themselves named hknpShapeInstance.
        if tag.r.items[physical['instances_item']]['type'] in SHAPES:
            required_physical.add(physical['instances_item'])
        if reachable!=required_physical:
            fail('BRANCH_OLD_GEOMETRY','Physical branch reaches unexpected/missing geometry',branch=branch)
    required_collision={item for row in collision for item in (row['shape_item'],row['data_item'])}
    if set(branches[BRANCHES[0]]['reachable_geometry_items'])!=required_collision:
        fail('BRANCH_OLD_GEOMETRY','Collision branch reaches unexpected geometry')
    actual_root_shapes={i for i in graph['live'] if tag.r.items[i]['type'] in SHAPES}
    if actual_root_shapes!=all_shape_ids:
        fail('ROOT_OLD_GEOMETRY','A different named resource keeps host geometry reachable')
    points=np.concatenate([row['positions'] for row in collision])
    flags=tag.item(g['flags_item'])
    for field,offset in (('minBounds_',16),('maxBounds_',32)):
        tag.field(g['flags_item'],field,offset)
    cache=_bounds(struct.unpack_from('<3f',flags,16),struct.unpack_from('<3f',flags,32),points,max_error_m,'HKBodyFlagsData')
    fb=tag.item(g['flags_rows'],'HKBodyFlagsData::Info',20)
    flagrows={}
    for at in range(0,len(fb),20):
        flag=fb[at:at+20];name=tag.text(u32(flag))
        if name in flagrows:
            fail('FLAGS_DUPLICATE','Rebuilt flag keys must be unique',key=name)
        flagrows[name]=flag
    keys=[row['name'][2:] if row['name'].startswith('s_') else row['name'] for row in collision]
    if set(keys)!=set(flagrows) or len(keys)!=len(flagrows):
        fail('FLAGS_COVERAGE','Collision bodies and Info flags must match one-to-one')
    actual=np.concatenate([row['positions'][row['indices']] for row in collision])
    matching=None;max_error=None
    if expected is not None:
        matching,max_error=_match_triangles(expected,actual,max_error_m)
    zones=manifest.get('zones') if manifest is not None else None
    if zones is not None:
        if len(zones)!=len(collision):
            fail('MANIFEST_BODIES','Manifest zones differ from collision bodies')
        seen=[]
        for zone,row in zip(zones,collision):
            if zone['name']!=row['name'] or zone['armor']!=keys[row['body_ordinal']]:
                fail('MANIFEST_NAMES','Manifest body/key mapping differs')
            refs=zone['items']
            if refs['shape']!=row['shape_item'] or refs['data']!=row['data_item']:
                fail('MANIFEST_ITEMS','Manifest points to a different collision shape/data')
            faces=zone['face_sources']
            if len(faces)!=len(row['indices']):
                fail('MANIFEST_FACES','Manifest source count differs from decoded zone')
            ids=[entry['face_1based'] for entry in faces];seen.extend(ids)
            if expected is not None:
                if any(not 1<=i<=len(expected) for i in ids):
                    fail('FACE_COVERAGE','Manifest references a source face out of range')
                error=float(np.abs(expected[np.asarray(ids)-1]-row['positions'][row['indices']]).max())
                if error>min(max_error_m,float(zone['max_quant_error_m'])+1e-7):
                    fail('FACE_GEOMETRY','Manifest individual face does not match its exact original source',error_m=error)
            for entry in faces:
                if any(entry.get(k)!=zone.get(k) for k in ('thickness_mm','armor_type','native_key')):
                    fail('FACE_INTENT','Zone mixed face thickness/category/native key')
                if intents is not None:
                    intent=intents[entry['face_1based']-1]
                    if any(entry.get(k)!=v for k,v in intent.items()):
                        fail('FACE_INTENT','Manifest changed an original face intent',face=entry['face_1based'])
            if native_rows is not None:
                proto=choose_collision_prototype(native_rows,zone.get('native_key'))
                if body_without_identity(row['body'])!=body_without_identity(proto['body']) or flagrows[zone['armor']][4:]!=proto['flag'][4:]:
                    fail('NATIVE_PROTOTYPE','Rebuilt body/flags differ from the actual native prototype',key=zone['armor'])
                if zone.get('normalMatKind')!=proto['normalMatKind'] or zone.get('destroyedMatKind')!=proto['destroyedMatKind']:
                    fail('NATIVE_KIND','Manifest kind values differ from actual native Info bytes')
            sd=tag.item(row['data_item'])
            if struct.unpack_from('<6I',sd,64)!=(refs['section'],refs['primitives'],0,refs['packed'],0,refs['runs']):
                fail('COLLISION_REFERENCES','Compressed tree arrays differ from manifest')
            if u32(sd,96)!=refs['simd'] or u32(sd)!=refs['root']:
                fail('COLLISION_REFERENCES','Compressed SIMD/root differs from manifest')
            inspect_simd(tag.item(refs['simd']),[2*i for i in range(len(faces))],
                         {2*i:(tri.min(0),tri.max(0)) for i,tri in enumerate(row['positions'][row['indices']])})
        if expected is not None and sorted(seen)!=list(range(1,len(expected)+1)):
            fail('FACE_COVERAGE','Manifest must map every original face exactly once')
        for attachment in manifest.get('branch_attachment',[]):
            bi=branches[attachment['branch']]['body_array']
            if body_without_attachment(tag.item(bi))!=body_without_attachment(bytes.fromhex(attachment['prototype_body_hex'])):
                fail('BRANCH_PROTOTYPE','Physical body semantic bytes differ from checked template prototype')
    elif intents is not None:
        fail('MANIFEST_REQUIRED','Havok has no XML thickness; per-face intent verification requires the build manifest')
    return {'schema':'workshop.collision_geometry.validation.v1','status':'PASS_THREE_BRANCH_GEOMETRY',
            'sdk':tag.r.sdk,'role':role,'sha256':sha(raw),'bytes':len(raw),'item_count':len(tag.items),
            'branches':branches,'compound_shape_item':physics,'compound_child_shape_items':physical['child_shape_items'],
            'compound_bounds':physical['bounds'],'compound_instance_count':physical['instance_count'],
            'cached_bounds':cache,'collision_triangles':len(actual),'all_three_branches_geometry_present':True,
            'all_items_root_reachable':True,'no_unreachable_data':True,'all_body_poses_identity':True,
            'physics_trigger_share_new_role_compound':True,'all_source_faces_exactly_once':expected is not None,
            'max_actual_quant_error_m':max_error,'face_intents_verified':intents is not None and zones is not None,
            'native_body_flags_verified':native_rows is not None and zones is not None,
            'solid_geometry_consistency':solid_check,'source_solid_equivalence_exact':False,
            'sampled_coverage':solid_check is not None,
            'full_runtime_semantics_validated':False,'runtime_verified':False,'game_tested':False,
            'server_physics_synchronized':False,'validation_scope':'observed SDK20200200 offline serialized geometry only'}
