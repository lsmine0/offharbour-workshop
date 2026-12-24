"""Wheeled Z-10ME revision of the already staged ground candidate."""
import argparse
import copy
import json
import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from . import assembly_export as ae
from .core import Scene, set_matrix
from .exporter import pack_primitives_sections, pack_wotmod
from .native import read_sections
from .vehicles import ClientSources, _set, serialize_xml
from .z10me_build import CHINA, NAME


def vector(values):
    return ' '.join('%.9g' % float(v) for v in values)


def split_wheels(scene):
    result = []
    for side, label in [('r', 'WD_L0'), ('l', 'WD_R0'), ('c', 'WD_L1')]:
        nodes = [n.uuid for n in scene.nodes.values() if n.mesh_id and n.name.startswith('vehicle#wheel_'+side+'_')]
        assert nodes, side
        p = []
        for uid in nodes:
            m = scene.world_matrix(uid)
            p.append(scene.meshes[scene.nodes[uid].mesh_id].positions @ m[:3,:3].T + m[:3,3])
        p = np.concatenate(p)
        lo, hi = p.min(0), p.max(0)
        result.append((label,nodes,(lo+hi)/2,(hi[1]-lo[1])/2,hi[0]-lo[0]))
    label,uids,center,radius,width=result[-1]
    result.append(('WD_R1',[],center.copy(),radius,width))
    return result


def node(parent, label, position):
    tmp = ET.Element('root')
    parent.append(ae._nodes(tmp, 'x', [(label,position)]).find('node'))


def chassis_xml(v, donor, wheels, offset):
    c = v.find('chassis/*')
    ec = donor.find('chassis/*')
    for field in ('wheels','groundNodes','traces','AODecals','leveredSuspension','drivingWheels','effects','wwsoundPC','wwsoundNPC'):
        for old in c.findall(field): c.remove(old)
    for field in ('traces','AODecals','effects','wwsoundPC','wwsoundNPC'):
        if ec.find(field) is not None: c.append(copy.deepcopy(ec.find(field)))
    _set(c,'hullPosition',vector(offset))
    w = ET.SubElement(c,'wheels'); _set(w,'lodDist','MEDIUM'); _set(w,'generalWheels','true')
    g = ET.SubElement(c,'groundNodes')
    # Native lateral index order: rear-left/rear-right, front-left/front-right.
    for index,(label,_,center,radius,width) in zip((2,3,0,1),wheels):
        cw = ET.SubElement(w,'wheel')
        for key,value in [('index',index),('isLeft',str('_L' in label).lower()),('name',label),('nonTrack','true'),('isLeading','true'),('proceduralCollisionBody','true'),('wheelPos',vector(center + offset))]: _set(cw,key,value)
        _set(ET.SubElement(cw,'scrollProcessor'),'connectedToEngine','true')
        geom=ET.SubElement(cw,'geometry'); _set(geom,'radius',radius); _set(geom,'width',width)
        gn=ET.SubElement(g,'node')
        for key,value in [('name','Contact_'+label),('affectedWheelName',label),('collisionSamplesCount',5),('isLeft',str('_L' in label).lower()),('minOffset',-.06),('maxOffset',.04)]: _set(gn,key,value)
    _set(c,'drivingWheels','WD_L0 WD_L1')
    physics = v.find('physics/detailed/chassis/'+c.tag)
    dp = donor.find('physics/detailed/chassis/*')
    _set(physics,'axleCount',2)
    _set(physics,'axleSteeringLockAngles','0 18')
    _set(physics,'axleSteeringAngles','0 7')
    if dp.find('wheelRiseSpeed') is not None: _set(physics,'wheelRiseSpeed',dp.findtext('wheelRiseSpeed'))


def revise(project, baseline, out, client):
    scene = Scene.load(project)
    wheels = split_wheels(scene)
    offset = np.array([0.,max(float(r-p[1]) for _,_,p,r,_ in wheels),0.])
    out.mkdir()
    shutil.copytree(baseline/'staging',out/'staging')
    stage=out/'staging'/'res'
    base='vehicles/chinese/'+NAME
    models=stage/base/'normal/lod0'
    candidate=json.loads((baseline/'candidate_manifest.json').read_text(encoding='utf-8'))
    def local_sections(uids, origin):
        local=Scene(); local.settings=scene.settings; local.meshes=scene.meshes
        for uid in uids:
            n=copy.deepcopy(scene.nodes[uid]); n.parent=None; set_matrix(n,scene.world_matrix(uid)); local.nodes[uid]=n
        return ae._sections_for(local,uids,origin)
    # Regenerate the complete chassis: wheels are no longer drawn as static struts.
    chassis,=[n.uuid for n in scene.nodes.values() if n.role=='chassis']
    wheel_uids={u for _,uids,_,_,_ in wheels for u in uids}
    struts=[n.uuid for n in scene.nodes.values() if n.mesh_id and chassis in ae._ancestors(scene,n.uuid) and n.uuid not in wheel_uids]
    sections,points,count=local_sections(struts,-offset)
    visual=ET.Element('root'); root=ae._nodes(visual,'x',[('V',offset)])
    def mats(uids): return [ae._material_from_candidate(stage,base,u,candidate,'chassis') for u in uids]
    ae._render_sets(visual,count,'chassis',mats(struts))
    for label,uids,p,r,w in wheels:
        contact=p + offset - [0.,r,0.]
        node(root,'Contact_'+label,contact)
        holder=root.findall('node')[-1]
        node(holder,label,[0.,r,0.])
        if not uids:
            continue
        raw,verts,count=local_sections(uids,p)
        pre=label+'.'; sections.update((pre+k,v) for k,v in raw.items())
        ae._render_sets(visual,count,'chassis',mats(uids),node=label,vertices=pre+'vertices',indices=pre+'indices')
        points.extend(a+p+offset for a in verts)
    ae._write_model(stage,base,'Chassis',visual,sections,points)
    # OBJ's UV origin is bottom-left. DDS uses top-left. Keep DDS bytes and
    # change just the exported OBJ vertex data (including bitangent parity).
    for f in models.glob('*.primitives_processed'):
        sections=read_sections(f.read_bytes()); count=0
        for name,data in sections.items():
            if not name.endswith('vertices'): continue
            n=int.from_bytes(data[132:136],'little')
            assert data.startswith(b'BPVTxyznuvtb') and len(data)==136+32*n
            raw=bytearray(data)
            v=np.ndarray((n,),dtype='<f4',buffer=raw,offset=136+20,strides=(32,)); v[:]=-v
            b=np.ndarray((n,3),dtype='u1',buffer=raw,offset=136+28,strides=(32,1)); b[:]=np.where(b==127,127,255-b)
            sections[name]=bytes(raw); count+=n
        assert count
        f.write_bytes(pack_primitives_sections(sections))
    vpath=stage/CHINA/(NAME+'.xml'); v=ET.parse(vpath).getroot()
    sources=ClientSources(client)
    donor=sources.xml('scripts/item_defs/vehicles/france/F107_Hotchkiss_EBR.xml')
    chassis_xml(v,donor,wheels,offset); vpath.write_bytes(serialize_xml(v))
    lp=stage/CHINA/'list.xml'; listing=ET.parse(lp).getroot(); entry=listing.find(NAME)
    for key in ('userString','shortUserString','description'): _set(entry,key,'Z-10ME')
    tags=entry.findtext('tags').split(); tags=[x for x in tags if x!='role_LT_universal']
    _set(entry,'tags',' '.join(dict.fromkeys(tags+['role_LT_wheeled','wheeledVehicle'])))
    lp.write_bytes(serialize_xml(listing))
    print(pack_wotmod(out/'staging',out/'Z-10ME_wheeled_test.wotmod',{'id':'tank_workshop.z10me_dev','name':'Z-10ME','description':'Z-10ME wheeled ground test'},watermark=True))
    print('Wheel centers, radii, widths:', [(n,list(p+offset),r,w) for n,_,p,r,w in wheels])


if __name__ == '__main__':
    p=argparse.ArgumentParser()
    for key in ('project','baseline','out'): p.add_argument(key,type=Path)
    p.add_argument('--client',default=None,help='WoT client root (or set WOT_CLIENT_ROOT)')
    a=p.parse_args()
    client=a.client or os.environ.get('WOT_CLIENT_ROOT')
    if not client:p.error('--client is required (or set WOT_CLIENT_ROOT)')
    revise(a.project,a.baseline,a.out,client)
