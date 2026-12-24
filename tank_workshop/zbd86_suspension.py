"""ZBD86 native Ground-node suspension over the user-accepted v1.2 skin.

Only the twelve road-wheel driver parents and track skin influences change.
Track controls do not inherit wheel rotation. Arms, end wheels and return
rollers stay in the accepted rigid baseline; no Python tick or lever IK.
"""
from pathlib import Path
import copy,struct
import xml.etree.ElementTree as ET
import numpy as np
from .native import parse_xml,read_sections
from .vehicles import serialize_xml
from .exporter import pack_primitives_sections
from .zbd86_chassis import MODELS,DEFINITION,canonical,_node

RANGE_M=.10

def _scan(root):
    nodes,parents,world={},{},{}
    def walk(e,parent,pw):
        name=e.findtext('identifier').strip()
        assert name not in nodes,name
        mat=np.eye(4)
        tr=e.find('transform')
        if tr is not None:
            if tr.find('row0') is not None:
                for k in range(4):mat[k,:3]=list(map(float,tr.findtext('row'+str(k)).split()))
            else:
                values=list(map(float,(tr.text or '').split()))
                assert len(values)==12,(name,len(values));mat[:,:3]=np.array(values).reshape(4,3)
        nodes[name]=e;parents[name]=parent;world[name]=mat@pw
        for child in e.findall('node'):walk(child,name,world[name])
    for e in root.findall('node'):walk(e,None,np.eye(4))
    return nodes,parents,world

def _translation(e,xyz):
    e.find('transform/row3').text=' '.join('%.12g'%v for v in xyz)

def _points(blob):
    n=struct.unpack_from('<I',blob,132)[0]
    assert blob[:64].rstrip(b'\0')==b'BPVTxyznuviiiwwtb' and len(blob)==136+n*40
    return np.ndarray((n,3),'<f4',buffer=blob,offset=136,strides=(40,4)).astype(float)

def _controls(points,side,stations,wheels):
    """Fit a closed twelve-control YZ polygon to this side's source geometry."""
    midx=float((points[:,0].min()+points[:,0].max())*.5)
    result=[]
    for s in sorted(stations,key=lambda s:s['center'][2]):
        result.append({'node':s['lower'],'bind':s['lower_bind'],'position':s['lower_position'],
                       'role':'lower_support','parent':s['joint'],'ground':s['ground'],'part':s['part']})
    front=next(w for w in wheels if w['part']=='front')
    rear=next(w for w in wheels if w['part']=='drive')
    result.append({'node':'ZBD86_TRACK_'+side+'_Front','position':[midx,front['center'][1],float(points[:,2].max()-.04)],'role':'fixed_end','parent':'ZBD86_BASE'})
    # Upper support guides follow the source's as-modelled sag. They are fixed,
    # not terrain samples; four is the accepted 99A closed-polygon layout.
    for k,z in enumerate(np.linspace(front['center'][2]-.35,rear['center'][2]+.35,4),1):
        upper=points[(abs(points[:,2]-z)<.35)&(points[:,1]>.80)]
        assert len(upper)
        y=float(np.median(upper[:,1]))
        result.append({'node':'ZBD86_TRACK_'+side+'_Upper%02d'%k,'position':[midx,y,float(z)],'role':'fixed_upper','parent':'ZBD86_BASE'})
    result.append({'node':'ZBD86_TRACK_'+side+'_Rear','position':[midx,rear['center'][1],float(points[:,2].min()+.04)],'role':'fixed_end','parent':'ZBD86_BASE'})
    assert len(result)==12
    for i,c in enumerate(result):
        c['bind']=c.get('bind',c['node']+'_Bind');c['slot']=i
    return result

def _weight_track(blob,controls):
    xyz=_points(blob);yz=xyz[:,1:];cp=np.array([c['position'][1:] for c in controls])
    dist,t_all=[],[]
    for a in range(len(cp)):
        b=(a+1)%len(cp);delta=cp[b]-cp[a]
        assert np.dot(delta,delta)>1e-6
        t=np.clip((yz-cp[a])@delta/np.dot(delta,delta),0,1)
        dist.append(((yz-(cp[a]+t[:,None]*delta))**2).sum(1));t_all.append(t)
    d=np.array(dist);edge=np.argmin(d,axis=0);t=np.array(t_all)[edge,np.arange(len(xyz))]
    a=edge;b=(edge+1)%len(cp)
    wb=np.rint(t*255).astype(np.uint8);wa=255-wb
    raw=np.frombuffer(blob,np.uint8,offset=136).reshape(-1,40).copy()
    raw[:,24:32]=0;raw[:,25]=3*b;raw[:,26]=3*a;raw[:,29]=wb;raw[:,30]=wa
    counts=[int(np.count_nonzero(((a==i)&(wa>0))|((b==i)&(wb>0)))) for i in range(len(cp))]
    assert min(counts)>0,counts
    # Same YZ position, including duplicated hard-edge vertices, must have
    # identical skin bytes regardless of the transverse X coordinate.
    seen={}
    for p,r in zip(xyz,raw):
        key=(float(p[1]),float(p[2]));skin=bytes(r[24:32])
        assert key not in seen or seen[key]==skin
        seen[key]=skin
    return blob[:136]+raw.tobytes(),{'vertex_influence_counts':counts,
        'max_yz_projection_distance_m':float(np.sqrt(d.min(0)).max()),
        'weight_quantization':'nearest byte; A+B=255; two adjacent polygon controls',
        'coincident_yz_influences_equal':True}

def apply_ground_suspension(stage,animation_manifest):
    stage=Path(stage)
    vispath=stage/(MODELS+'/Chassis.visual_processed')
    primpath=stage/(MODELS+'/Chassis.primitives_processed')
    xmlpath=stage/DEFINITION
    visual=parse_xml(vispath.read_bytes());old_visual=copy.deepcopy(visual)
    sections=read_sections(primpath.read_bytes());original_sections=dict(sections)
    nodes,parents,world=_scan(visual)
    assert not any(n.startswith('ZBD86_Ground_') for n in nodes)
    base=nodes['ZBD86_BASE'];assert np.max(abs(world['ZBD86_BASE']-np.eye(4)))<1e-9
    vehicle=parse_xml(xmlpath.read_bytes(),item_defs=True);original_vehicle=copy.deepcopy(vehicle)
    chassis=list(vehicle.find('chassis'));assert len(chassis)==1
    ch=chassis[0]
    for tag in ['groundNodes','leveredSuspension','trackNodes','splineDesc','physicalTracks']:
        assert ch.find(tag) is None,tag
    ground=ET.SubElement(ch,'groundNodes')
    stations=[];track_reports={}
    for side in ['L','R']:
        wheels=[w for w in animation_manifest['wheels'] if w['native_side']==side]
        road=sorted([w for w in wheels if w['part'].isdigit()],key=lambda w:w['part'])
        assert len(road)==6
        trackpoints=_points(sections['T_'+side+'.vertices'])
        contact_y=float(trackpoints[:,1].min())
        track_x=float((trackpoints[:,0].min()+trackpoints[:,0].max())*.5)
        side_stations=[]
        for w in road:
            part=w['part'];stem='ZBD86_'+side+'_'+part;center=np.array(w['center'])
            contact=[float(center[0]),contact_y,float(center[2])]
            joint=stem+'_Joint';gn='ZBD86_Ground_'+side+part
            lower='ZBD86_TRACK_'+side+'_Lower'+part
            lowpos=[track_x,float(center[1]-w['radius']),float(center[2])]
            assert parents[w['node']]=='ZBD86_BASE'
            g=_node(base,gn,contact);j=_node(g,joint,center-np.array(contact))
            base.remove(nodes[w['node']]);j.append(nodes[w['node']]);_translation(nodes[w['node']],(0,0,0))
            lowernode=_node(j,lower,np.array(lowpos)-center)
            _node(lowernode,lower+'_Bind',-np.array(lowpos))
            e=ET.SubElement(ground,'node')
            for tag,value in [('name',gn),('isLeft','true' if side=='L' else 'false'),
                              ('minOffset',str(-RANGE_M)),('maxOffset',str(RANGE_M)),
                              ('collisionSamplesCount','1'),('hasLiftMode','false'),('affectedWheelName','')]:
                ET.SubElement(e,tag).text=value
            s={'ground':gn,'joint':joint,'wheel':w['node'],'wheel_bind':w['bind'],
               'lower':lower,'lower_bind':lower+'_Bind','center':w['center'],
               'contact':contact,'lower_position':lowpos,'side':side,'part':part,'radius':w['radius']}
            stations.append(s);side_stations.append(s)
        controls=_controls(trackpoints,side,side_stations,wheels)
        for c in controls:
            if c['role']=='lower_support':continue
            p=np.array(c['position']);n=_node(base,c['node'],p);_node(n,c['bind'],-p)
        stream='T_'+side+'.vertices'
        sections[stream],stats=_weight_track(sections[stream],controls)
        rs=next(rs for rs in visual.findall('renderSet') if rs.findtext('geometry/vertices').strip()==stream)
        for n in list(rs.findall('node')):rs.remove(n)
        for slot,c in enumerate(controls):
            n=ET.Element('node');n.text=c['bind'];rs.insert(slot,n)
        track_reports[side]={'stream':stream,'palette':[c['bind'] for c in controls],'controls':controls,
          'weights_rule':'nearest YZ segment of closed ordered 12-control polygon; two adjacent weights; X ignored',**stats}
    newnodes,newparents,newworld=_scan(visual)
    error=max(float(np.max(abs(world[k]-newworld[k])))for k in nodes)
    assert error<1e-8,error
    for side in ['L','R']:
        for b in track_reports[side]['palette']:assert np.max(abs(newworld[b]-np.eye(4)))<1e-8
    # Restoring parents plus deleting only newly added nodes reproduces old XML.
    reversed_visual=copy.deepcopy(visual);rn,rp,rw=_scan(reversed_visual);rb=rn['ZBD86_BASE']
    for s in stations:
        rn[s['joint']].remove(rn[s['wheel']]);rb.append(rn[s['wheel']]);_translation(rn[s['wheel']],s['center'])
    # Reinsert old base children in exact order from the immutable original tree.
    on,_,_=_scan(old_visual)
    rb[:]=[rn[c.findtext('identifier').strip()] if c.tag=='node' else copy.deepcopy(c)for c in on['ZBD86_BASE']]
    for rs,oldrs in zip(reversed_visual.findall('renderSet'),old_visual.findall('renderSet')):
        for n in rs.findall('node'):rs.remove(n)
        for k,n in enumerate(oldrs.findall('node')):rs.insert(k,copy.deepcopy(n))
    assert canonical(reversed_visual)==canonical(old_visual),'Unexpected visual change'
    ch.remove(ground);assert canonical(vehicle)==canonical(original_vehicle);ch.append(ground)
    outvisual=serialize_xml(visual);outxml=serialize_xml(vehicle)
    assert canonical(parse_xml(outvisual))==canonical(visual)
    assert canonical(parse_xml(outxml,item_defs=True))==canonical(vehicle)
    vispath.write_bytes(outvisual);xmlpath.write_bytes(outxml)
    primpath.write_bytes(pack_primitives_sections(sections))
    assert read_sections(primpath.read_bytes())==sections
    changed=[k for k in sections if sections[k]!=original_sections[k]]
    assert changed==['T_L.vertices','T_R.vertices']
    return {'schema':'tank_workshop.zbd86_suspension.v1','ground_stations':stations,'tracks':track_reports,
       'ground_count':12,'range_m':[-RANGE_M,RANGE_M],'range_status':'visual deformation range following accepted99A; not a real mechanical travel measurement',
       'vertex_count':sum((len(v)-136)//40 for k,v in sections.items()if k.endswith('.vertices')),
       'original_world_max_error':error,'changed_primitive_sections':changed,
       'rig':'Ground -> Joint -> {Wheel -> WheelBind, Lower -> LowerBind}; Wheel rotates independently',
       'ground_sampling':'native Suspension; one explicit collision sample per road-wheel station',
       'fixed':'suspension arm meshes, drive wheels, idlers, return rollers, upper/end control nodes; transition vertices blend with lower supports',
       'no_tracknodes_or_lever':True,'water_runtime_unchanged':True,'game_tested':False}
