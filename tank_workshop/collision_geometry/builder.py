"""Memory-only compressed collision rebuild and explicit prepared-solid adapter.

Structure templates supply ABI/header/body prototypes, never target geometry.
Physics/trigger consume an explicit prepared compound, deep-clone its typed graph,
rebuild its bounds/SIMD/leaf caches, then delete all unreachable host allocations.
"""
from __future__ import annotations
import math
import re
import struct
import numpy as np
from .tagfile import Tagfile,Editor,BRANCHES,compact_tagfile,fail,sha,u32
from .codec import mesh_arrays,face_rows,geometry_digest,mesh_from_obj,build_zone,generate_simd,inspect_simd
from .native import (native_prototypes,choose_collision_prototype,check_body_dependencies,
                     compound_body_prototype,material_signature,verify_body_layout)
from .validation import validate_component,compound_geometry


def _compressed_prototype(tag,graph):
    bodies=tag.item(graph['body_item'])
    shapes=[u32(bodies,at) for at in range(0,len(bodies),160)]
    choices=[i for i in shapes if tag.r.items[i]['type']=='hknpCompressedMeshShape']
    if not choices:
        fail('MESH_PROTOTYPE','Structure template needs a direct compressed mesh prototype')
    si=choices[0];shape=tag.item(si,'hknpCompressedMeshShape',52,1)
    for name,off in (('data',28),('triangleIsInterior',32),('numTriangles',40),('numConvexShapes',44),('externShapes',48)):
        tag.field(si,name,off)
    di=u32(shape,28);sd=tag.item(di,'hknpCompressedMeshShapeData',128,1)
    sec,primitives,_,packed,_,runs=struct.unpack_from('<6I',sd,64)
    secraw=tag.item(sec,'hkcdStaticMeshTree::Section',96)[:96]
    tag.field(sec,'codecParms',48)
    refs={'shape':si,'data':di,'section':sec,'primitives':primitives,'packed':packed,'runs':runs,
          'tree':u32(secraw),'root':u32(sd),'simd':u32(sd,96),'interior':u32(shape,32)}
    for key,stride in (('primitives',4),('packed',4),('runs',4),('tree',4),('root',5),('simd',128),('interior',4)):
        tag.item(refs[key],stride=stride)
    # Every geometry-bearing reference is replaced below. Nonempty extra shape
    # properties/dependencies need a separate writer instead of retaining a host.
    for item,allowed in ((si,{28,32,48}),(di,{0,64,68,72,76,80,84,96}),(sec,{0})):
        payload=tag.item(item)
        for offset in tag.slots(tag.r.items[item]['type_id']):
            if offset not in allowed and u32(payload,offset):
                fail('MESH_DEPENDENCY','Unsupported nonempty compressed prototype dependency',item=item,offset=offset)
    return refs,shape,sd,secraw


def _groups(rows,triangles):
    groups={}
    for row,tri in zip(rows,triangles):
        key=(row['thickness_mm'],row['armor_type'],row['native_key'])
        groups.setdefault(key,[]).append((row,tri))
    output=[];module_groups={}
    for key,members in groups.items():
        chunk=[];used=set();chunks=[]
        for member in members:
            ids=set(map(int,member[1]))
            if chunk and (len(chunk)==127 or len(used|ids)>255):
                chunks.append(chunk);chunk=[];used=set()
            chunk.append(member);used|=ids
        if chunk:
            chunks.append(chunk)
        if key[2]:
            if key[2] in module_groups or len(chunks)!=1:
                fail('MODULE_CAPACITY','A native device key must fit one uniform compressed zone (127 faces/255 vertices)',key=key[2])
            module_groups[key[2]]=key
        output.extend((key,chunk) for chunk in chunks)
    return output


def _fresh_compound(editor,source,source_shape):
    geometry=compound_geometry(source,source_shape)
    root,mapping=editor.import_closure(source,source_shape)
    ii=mapping[geometry['instances_item']];ni=mapping[geometry['simd_item']]
    source_instances=source.item(geometry['instances_item'])
    instances=bytearray(source_instances)
    bounds=[(child['points'].min(0),child['points'].max(0)) for child in geometry['children']]
    nodes,count=generate_simd(bounds,list(range(len(bounds))))
    simd=inspect_simd(nodes,range(len(bounds)),dict(enumerate(bounds)))
    leaf={key:ordinal for ordinal,key in enumerate(simd['key_order'])}
    for ordinal,at in enumerate(range(0,len(instances),64)):
        struct.pack_into('<H',instances,at+28,leaf[ordinal])
        struct.pack_into('<I',instances,at+48,mapping[u32(source_instances,at+48)])
    editor.replace(ii,instances,len(bounds));editor.replace(ni,nodes,count)
    sh=bytearray(source.item(source_shape))
    sg=source.graph()
    for offset in sg['positions'][source_shape]:
        struct.pack_into('<I',sh,offset,mapping[u32(sh,offset)])
    points=geometry['points']
    lo=np.nextafter(points.min(0).astype('<f4'),np.float32(-np.inf))
    hi=np.nextafter(points.max(0).astype('<f4'),np.float32(np.inf))
    radius=float(np.nextafter(np.float32(np.linalg.norm(points,axis=1).max()),np.float32(np.inf)))
    struct.pack_into('<4f',sh,48,*lo,0);struct.pack_into('<4f',sh,64,*hi,0);struct.pack_into('<f',sh,80,radius)
    editor.replace(root,sh,1)
    return root,{'source_sha256':sha(source.raw),'source_shape_item':source_shape,
                 'shape_item':root,'instances_item':ii,'simd_item':ni,
                 'child_shape_items':[mapping[i] for i in geometry['child_shape_items']],
                 'graph_deep_cloned':True,'bounds_recomputed':True,'simd_rebuilt':True,'leaf_indices_rebuilt':True,
                 'source_mass_properties_preserved_for_same_explicit_geometry':True,
                 'mass_runtime_semantics_verified':False}


def build_component(template,role,positions,indices,face_intents,*,native_template=None,
                    compound_input=None,max_error_m=.004):
    """Rebuild one component, returning ``raw/armor/primary_keys/manifest``.

    ``template``: SDK20200200 structure/TYPE and body prototypes only.
    ``native_template``: actual role-native bytes used for body/flags/materials.
    ``compound_input``: {'raw': bytes, 'shape_item': int}; must be a compact strict
    three-branch candidate whose collision matches the explicit local mesh. Its
    Physics/Trigger root must be the selected compound. TYPE tables must match
    template. This is an adapter for a prepared exact solid decomposition, not a
    general convex decomposition or arbitrary SDK writer. New collision topology
    is encoded from positions/indices, never copied from the template.

    Face intents require thickness_mm and armor_type (armor/spaced/special_module).
    special_module additionally requires a resolved native_key. Ordinary/spaced
    output XML overrides are vehicleDamageFactor=1/0 respectively; device keys
    preserve native kinds and inherit common XML module semantics without claims
    of 100% damage. All extra face intent provenance is retained verbatim.
    """
    if not isinstance(role,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',role):
        fail('ROLE','role must be a nonempty ASCII identifier')
    p,t=mesh_arrays(positions,indices);rows=face_rows(face_intents,len(t))
    if compound_input is None:
        fail('PREPARED_COMPOUND_REQUIRED','Full three-branch rebuild requires explicit prepared compound bytes and shape_item')
    if not isinstance(compound_input,dict) or 'raw' not in compound_input or 'shape_item' not in compound_input:
        fail('PREPARED_COMPOUND_INPUT','Expected compound_input={raw:bytes,shape_item:int}')
    source=Tagfile(compound_input['raw'])
    check=validate_component(source.raw,expected_positions=p,expected_indices=t,max_error_m=max_error_m)
    source_shape=compound_input['shape_item']
    if source_shape!=check['compound_shape_item']:
        fail('PREPARED_COMPOUND_ROOT','Selected compound is not the prepared physics/trigger root')
    tag=Tagfile(template);graph=tag.discover()
    native=Tagfile(native_template if native_template is not None else template);ng=native.discover()
    prototypes=native_prototypes(native,ng)
    if material_signature(tag,graph['system_item'])!=material_signature(native,ng['system_item']):
        fail('NATIVE_MATERIALS','Structure template materials do not match actual native role materials')
    verify_body_layout(tag,graph['body_item'])
    for name,off in (('name',0),('normalMatKind',12),('destroyedMatKind',16)):
        tag.field(graph['flags_rows'],name,off)
    refs,shape_proto,data_proto,section_proto=_compressed_prototype(tag,graph)
    editor=Editor(tag)
    char_proto=u32(tag.item(graph['body_item']),20)
    bodies=bytearray();flags=bytearray();zones=[];armor={};ordinal=0
    lo=np.full(3,np.inf);hi=np.full(3,-np.inf)
    for group,members in _groups(rows,t):
        mm,kind,native_key=group
        if native_key:
            key=native_key
        else:
            ordinal+=1;key=f'armor_{ordinal}'
        name='s_'+key
        prototype=choose_collision_prototype(prototypes,native_key)
        check_body_dependencies(native,prototype['body_item'],prototype['body'])
        for row,_ in members:
            for field in ('native_normalMatKind','normalMatKind'):
                if field in row and row[field]!=prototype['normalMatKind']:
                    fail('NATIVE_KIND','Face resolved kind disagrees with actual native prototype',key=key)
        z=build_zone([tri for _,tri in members],p)
        if z['max_quant_error_m']>max_error_m:
            fail('QUANTIZATION_ERROR','Collision quantization exceeds requested tolerance',error_m=z['max_quant_error_m'])
        zi={}
        for label,payload,count in (('packed',z['packed'],z['packed_count']),('primitives',z['primitives'],z['primitive_count']),
                                   ('tree',z['tree'],z['tree_count']),('runs',z['runs'],1),('interior',z['interior'],z['interior_count']),
                                   ('simd',z['simd'],z['simd_count'])):
            zi[label]=editor.add(payload,refs[label],count,name+'.'+label)
        sec=bytearray(section_proto);struct.pack_into('<I',sec,0,zi['tree'])
        struct.pack_into('<4f',sec,16,*z['lo'],0);struct.pack_into('<4f',sec,32,*z['hi'],0)
        struct.pack_into('<3f',sec,48,*z['codec_offset']);struct.pack_into('<3f',sec,60,*z['scale'])
        struct.pack_into('<4I',sec,72,0,0,0,0);sec[88:96]=bytes((z['packed_count'],z['primitive_count'],1,0,0,0,0,0))
        zi['section']=editor.add(sec,refs['section'],1,name+'.section')
        zi['root']=editor.add(bytes(5),refs['root'],1,name+'.root')
        sd=bytearray(data_proto);struct.pack_into('<I',sd,0,zi['root'])
        struct.pack_into('<4f',sd,16,*z['lo'],0);struct.pack_into('<4f',sd,32,*z['hi'],0)
        count=len(members)
        struct.pack_into('<3I',sd,48,count,1+max(0,(count-1).bit_length()),2*(count-1));sd[60]=0
        struct.pack_into('<6I',sd,64,zi['section'],zi['primitives'],0,zi['packed'],0,zi['runs'])
        struct.pack_into('<I',sd,96,zi['simd']);sd[116]=1
        zi['data']=editor.add(sd,refs['data'],1,name+'.data')
        sh=bytearray(shape_proto);struct.pack_into('<5I',sh,28,zi['data'],zi['interior'],2*count-1,count,0)
        struct.pack_into('<I',sh,48,0);zi['shape']=editor.add(sh,refs['shape'],1,name+'.shape')
        for label,value in (('name',name),('flag_name',key)):
            payload=value.encode('ascii')+b'\0';zi[label]=editor.add(payload,char_proto,len(payload),value)
        body=bytearray(prototype['body']);struct.pack_into('<I',body,0,zi['shape']);struct.pack_into('<I',body,20,zi['name'])
        struct.pack_into('<4f',body,48,0,0,0,0);struct.pack_into('<4f',body,64,0,0,0,1);bodies.extend(body)
        flag=bytearray(prototype['flag']);struct.pack_into('<I',flag,0,zi['flag_name']);flags.extend(flag)
        lo=np.minimum(lo,z['lo']);hi=np.maximum(hi,z['hi'])
        overrides={} if kind=='special_module' else {'vehicleDamageFactor':'0' if kind in ('spaced','spaced_armor') else '1'}
        module_kinds={row.get('module_kind') for row,_ in members}
        module_kind=next(iter(module_kinds)) if len(module_kinds)==1 else None
        armor[key]={'thickness_mm':mm,'armor_type':kind,'module_kind':module_kind,'native_key':native_key,
                    'overrides':overrides,'properties':dict(overrides)}
        zones.append({'name':name,'armor':key,'role':role,'thickness_mm':mm,'armor_type':kind,
                      'module_kind':module_kind,'native_key':native_key,'triangles':count,'vertices':z['packed_count'],
                      'max_quant_error_m':z['max_quant_error_m'],'body_ordinal':len(zones),'items':zi,
                      'native_prototype_key':prototype['key'],'native_body_ordinal':prototype['body_ordinal'],
                      'normalMatKind':prototype['normalMatKind'],'destroyedMatKind':prototype['destroyedMatKind'],
                      'native_body_hex':prototype['body'].hex(),'native_flag_hex':prototype['flag'].hex(),
                      'face_sources':[dict(row,candidate_body=name,candidate_primitive=i,candidate_triangle=i) for i,(row,_) in enumerate(members)]})
    editor.replace(graph['body_item'],bodies,len(zones));editor.replace(graph['flags_rows'],flags,len(zones))
    cached=bytearray(tag.item(graph['flags_item']))
    tag.field(graph['flags_item'],'minBounds_',16);tag.field(graph['flags_item'],'maxBounds_',32)
    struct.pack_into('<4f',cached,16,*lo,0);struct.pack_into('<4f',cached,32,*hi,0)
    editor.replace(graph['flags_item'],cached,1)
    compound,compound_report=_fresh_compound(editor,source,source_shape)
    attached=[]
    for branch,suffix in ((BRANCHES[1],'physics'),(BRANCHES[2],'trigger')):
        prototype=compound_body_prototype(tag,graph,branch)
        body=bytearray(prototype['body']);payload=f'{role}_{suffix}'.encode('ascii')+b'\0'
        ni=editor.add(payload,char_proto,len(payload),f'{role}.{suffix}.name')
        struct.pack_into('<I',body,0,compound);struct.pack_into('<I',body,20,ni)
        struct.pack_into('<4f',body,48,0,0,0,0);struct.pack_into('<4f',body,64,0,0,0,1)
        body[80:112]=bytes(32);struct.pack_into('<i',body,152,-1)
        editor.replace(graph['body_arrays'][branch],body,1)
        attached.append({'branch':branch,'source_sha256':sha(tag.raw),'prototype_body_hex':prototype['body'].hex(),
                         'prototype_body_ordinal':prototype['body_ordinal'],'prototype_body_name':prototype['name'],
                         'source_semantic_bytes_checked':True,'shape_item':compound})
    rebuilt,compact=compact_tagfile(editor.finish())
    mapping={int(k):v for k,v in compact['old_to_new'].items()}
    for zone in zones:
        zone['items']={key:mapping[i] for key,i in zone['items'].items()}
    for field in ('shape_item','instances_item','simd_item'):
        compound_report[field]=mapping[compound_report[field]]
    compound_report['child_shape_items']=[mapping[i] for i in compound_report['child_shape_items']]
    for record in attached:
        record['shape_item']=mapping[record['shape_item']]
    manifest={'schema':'workshop.collision_geometry.build.v1','status':'REBUILT_THREE_BRANCH_GEOMETRY',
              'role':role,'sdk':'20200200','sha256':sha(rebuilt),'bytes':len(rebuilt),
              'template_sha256':sha(tag.raw),'native_template_sha256':sha(native.raw),
              'input_geometry_sha256':geometry_digest(p,t),'input_triangles':len(t),'zones':zones,
              'armor':armor,'branch_attachment':attached,'compound':compound_report,'compaction':compact,
              'all_three_branches_geometry_present':True,'all_roles_rebuilt':False,
              'support':'new compressed collision topology plus explicit geometry-bound prepared compound adapter',
              'runtime_verified':False,'game_tested':False,'server_physics_synchronized':False,
              'full_runtime_semantics_validated':False,'runtime_evidence':{'source':'not_observed_by_builder','passed':False}}
    validation=validate_component(rebuilt,role=role,expected_positions=p,expected_indices=t,face_intents=rows,
                                  manifest=manifest,native_template=native.raw,max_error_m=max_error_m)
    manifest['validation']=validation
    return {'raw':rebuilt,'armor':armor,'primary_keys':[k for k,v in armor.items() if v['armor_type']=='armor'][:3],
            'manifest':manifest}


def build_components(templates,role_meshes,*,native_templates=None,compound_inputs=None,max_error_m=.004):
    """Batch adapter; role names/counts come entirely from the supplied mappings."""
    if not isinstance(templates,dict) or not isinstance(role_meshes,dict) or not role_meshes or set(templates)!=set(role_meshes):
        fail('COMPONENT_COVERAGE','templates and role_meshes must have the same nonempty role keys')
    native_templates=native_templates or {};compound_inputs=compound_inputs or {}
    if set(compound_inputs)!=set(role_meshes):
        fail('COMPONENT_COVERAGE','Each role requires an explicit prepared compound input')
    components={}
    for role,mesh in role_meshes.items():
        components[role]=build_component(templates[role],role,mesh['positions'],mesh['indices'],mesh['face_intents'],
                         native_template=native_templates.get(role),compound_input=compound_inputs[role],max_error_m=max_error_m)
    return {'components':components,'manifest':{'schema':'workshop.collision_geometry.components.v1',
            'roles':list(components),'all_roles_rebuilt':True,'all_three_branches_geometry_present':True,
            'components':{role:value['manifest'] for role,value in components.items()},
            'runtime_verified':False,'game_tested':False,'server_physics_synchronized':False}}


def build_component_from_obj(template,role,obj,face_map,*,native_template=None,compound_input=None,max_error_m=.004):
    """Explicit local OBJ bytes/text + face map adapter; performs no file reads."""
    mesh=mesh_from_obj(obj,face_map)
    return build_component(template,role,mesh['positions'],mesh['indices'],mesh['face_intents'],
                           native_template=native_template,compound_input=compound_input,max_error_m=max_error_m)
