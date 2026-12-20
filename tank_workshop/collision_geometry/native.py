"""Actual native body/flag prototypes and material-table compatibility checks."""
from __future__ import annotations
import struct
from .tagfile import BRANCHES, fail, sha, u32

BODY_FIELDS = {'shape':0,'materialId':16,'name':20,'position':48,'orientation':64,
               'massDistribution':116,'dragProperties':120,'localFrame':140,'attachedBody':152}
FLAG_FIELDS = {'name':0,'normalMatKind':12,'destroyedMatKind':16}


def verify_body_layout(tag, body_item):
    tag.item(body_item,'hknpPhysicsSystemData::ExtendedBodyCinfo',160)
    for name,offset in BODY_FIELDS.items():
        tag.field(body_item,name,offset)


def body_without_identity(raw):
    result=bytearray(raw)
    for start,length in ((0,4),(20,4),(48,32)):
        result[start:start+length]=bytes(length)
    return bytes(result)


def body_without_attachment(raw):
    result=bytearray(body_without_identity(raw))
    result[80:112]=bytes(32)
    result[152:156]=bytes(4)
    return bytes(result)


def check_body_dependencies(tag, body_item, raw):
    ti=tag.r.items[body_item]['type_id']
    for offset in tag.slots(ti):
        if offset not in (0,20) and u32(raw,offset):
            fail('BODY_DEPENDENCY','Native body has a nonempty dependency needing an explicit rebuilder',offset=offset)
    for offset in (116,120,140):
        if u32(raw,offset):
            fail('BODY_DEPENDENCY','Native body massDistribution/drag/localFrame must be empty',offset=offset)


def material_signature(tag, system_item):
    system=tag.item(system_item,'hknpPhysicsSystemData',56,1)
    tag.field(system_item,'materials',0)
    mi=u32(system)
    if not mi:
        return {'count':0,'type':None,'stride':0,'nonpointer_sha256':sha(b''),'strings':[]}
    entry=tag.r.items[mi]
    payload=bytearray(tag.item(mi))
    stride=tag.size(entry['type_id'])
    strings=[]
    for k in range(entry['count']):
        for p in tag.slots(entry['type_id']):
            at=k*stride+p
            target=u32(payload,at)
            if target:
                strings.append([at,tag.text(target)])
            struct.pack_into('<I',payload,at,0)
    return {'count':entry['count'],'type':entry['type'],'stride':stride,
            'nonpointer_sha256':sha(payload),'strings':strings}


def native_prototypes(tag, graph=None):
    graph=graph or tag.discover()
    bi=graph['body_item'];fi=graph['flags_rows']
    verify_body_layout(tag,bi)
    for name,offset in FLAG_FIELDS.items():
        tag.field(fi,name,offset)
    flags={}
    fb=tag.item(fi,'HKBodyFlagsData::Info',20)
    for at in range(0,len(fb),20):
        flag=fb[at:at+20]
        key=tag.text(u32(flag))
        if key.startswith('s_'):
            key=key[2:]
        if key in flags:
            fail('FLAGS_DUPLICATE','Native Info name is ambiguous',key=key)
        flags[key]=flag
    result={}
    bodies=tag.item(bi,'hknpPhysicsSystemData::ExtendedBodyCinfo',160)
    for ordinal,at in enumerate(range(0,len(bodies),160)):
        body=bodies[at:at+160]
        name=tag.text(u32(body,20))
        key=name[2:] if name.startswith('s_') else name
        if key not in flags:
            fail('NATIVE_FLAG_MISSING','Native collision body has no matching Info',key=key)
        if key in result:
            fail('NATIVE_BODY_DUPLICATE','Native body key is ambiguous',key=key)
        shape=u32(body)
        tag.item(shape)
        result[key]={'key':key,'name':name,'body':body,'flag':flags[key],
                     'body_ordinal':ordinal,'body_item':bi,'flag_item':fi,'shape_item':shape,
                     'shape_type':tag.r.items[shape]['type'],
                     'normalMatKind':u32(flags[key],12),'destroyedMatKind':u32(flags[key],16),
                     'material_id':struct.unpack_from('<H',body,16)[0]}
    if not result:
        fail('NATIVE_BODY_MISSING','Native collision prototypes are empty')
    return result


def choose_collision_prototype(prototypes,native_key=None):
    if native_key:
        if native_key not in prototypes:
            fail('NATIVE_KEY_MISSING','Resolved module has no actual native role prototype',key=native_key)
        row=prototypes[native_key]
    else:
        choices=[v for k,v in prototypes.items() if k.startswith('armor_') and v['shape_type']=='hknpCompressedMeshShape']
        if not choices:
            fail('NATIVE_ARMOR_MISSING','Native role has no direct compressed armor prototype')
        row=next((v for v in choices if v['key']=='armor_1'),choices[0])
    if row['shape_type']!='hknpCompressedMeshShape':
        fail('NATIVE_SHAPE_ABI','Collision body needs a direct compressed mesh prototype',key=row['key'])
    return row


def compound_body_prototype(tag,graph,branch):
    si=graph['named'][branch]
    tag.field(si,'constraintCinfos',12)
    constraints=u32(tag.item(si),12)
    if constraints and tag.r.items[constraints]['count']:
        fail('CONSTRAINT_REBUILD','Nonempty branch constraints need explicit reconstruction',branch=branch)
    bi=graph['body_arrays'][branch]
    verify_body_layout(tag,bi)
    bodies=tag.item(bi)
    choices=[]
    for ordinal,at in enumerate(range(0,len(bodies),160)):
        raw=bodies[at:at+160]
        shape=u32(raw)
        tag.item(shape)
        if tag.r.items[shape]['type']=='hknpCompoundShape':
            check_body_dependencies(tag,bi,raw)
            choices.append({'body':raw,'body_ordinal':ordinal,'body_item':bi,
                            'name':tag.text(u32(raw,20)),'source_sha256':sha(tag.raw)})
    if not choices:
        fail('COMPOUND_BODY_PROTOTYPE','Branch has no supported compound-body prototype',branch=branch)
    return choices[-1]
