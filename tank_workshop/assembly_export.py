"""Scene component binding: main turret/gun models plus extra weapon stations in the hull visual.

Follows the archived T28MT route: the engine drives the main turret and gun; extra stations live
in the hull visual as named joints, listed in the turret-level <multiGun> block with one entry per
barrel and a matching <multiGunEffects> list. Rotating those extra joints needs the mechanism
module; the adapter is not wired yet and the manifest says so.
"""
from pathlib import Path
import copy,json
import numpy as np
import xml.etree.ElementTree as ET
from .core import Scene
from .exporter import export_scene_candidate,make_model,pack_wotmod,pack_primitives_sections
from .native import read_sections
from .vehicles import clone_host,serialize_xml,emit_icons,_set

NATION_DIR={'ussr':'russian','germany':'german','usa':'american','china':'chinese','france':'french','uk':'british','japan':'japanese','czech':'czech','sweden':'swedish','poland':'polish','italy':'italian'}
SHADER_KIND={'chassis':'tank_chassis_01','hull':'tank_hull_01','turret':'tank_turret_01','gun':'tank_guns_01'}

def joint_names(index):
    return ('HP_gunJoint' if index==0 else 'HP_gunJoint_%d'%(index+1),
            'HP_gunFire' if index==0 else 'HP_gunFire_%d'%(index+1))

def _ancestors(scene,uid):
    chain=[];seen=set()
    while uid:
        if uid in seen:raise ValueError('Parent-child hierarchy forms a cycle.')
        seen.add(uid);chain.append(uid);uid=scene.nodes[uid].parent
    return chain

def _nearest(scene,uid,role):
    for uid in _ancestors(scene,uid):
        if scene.nodes[uid].role==role:return uid
    return None

def component_plan(scene):
    from .pivots import mapping_report
    mapping=mapping_report(scene)
    if mapping['errors']:raise ValueError('\n'.join(mapping['errors']))
    chassis=[n.uuid for n in scene.nodes.values() if n.role=='chassis']
    hull=[n.uuid for n in scene.nodes.values() if n.role=='hull']
    turrets=[n.uuid for n in scene.nodes.values() if n.role=='turret']
    for label,ids in (('chassis',chassis),('hull',hull)):
        if len(ids)!=1:raise ValueError(f'Need exactly one{label}main component, currently{len(ids)} in total.')
    if not turrets:raise ValueError('At least one turret yaw component is required.')
    mains=[uid for uid in turrets if scene.nodes[uid].settings.get('weapon',{}).get('control','main')=='main']
    if len(mains)!=1:raise ValueError('Please explicitly set one main turret; other turrets use other control modes.')
    turrets=[mains[0]]+[uid for uid in turrets if uid!=mains[0]]
    guns={tid:[n.uuid for n in scene.nodes.values() if n.role=='gun' and _nearest(scene,n.uuid,'turret')==tid] for tid in turrets}
    for tid,gids in guns.items():
        if not gids:raise ValueError('Turret has no associated gun component: '+scene.nodes[tid].name)
    main_guns=[uid for uid in guns[turrets[0]] if scene.nodes[uid].settings.get('weapon',{}).get('control','main')=='main']
    if len(main_guns)!=1:raise ValueError('The main turret should have exactly one main gun set as main.')
    guns[turrets[0]]=[main_guns[0]]+[uid for uid in guns[turrets[0]] if uid!=main_guns[0]]
    owner={chassis[0]:('chassis',None),hull[0]:('hull',None)}
    from .j5_airbrake_build import export_hull_mesh_ids
    detached_hull=set(export_hull_mesh_ids(scene))
    for i,tid in enumerate(turrets):owner[tid]=('turret',tid)
    for gids in guns.values():
        for gid in gids:owner[gid]=('gun',gid)
    objects={'chassis':[],'hull':[],'turret':{t:[] for t in turrets},'gun':{g:[] for gs in guns.values() for g in gs}}
    for node in scene.nodes.values():
        if not node.mesh_id:continue
        chain=_ancestors(scene,node.uuid)
        if any(scene.nodes[u].role in ('collision','physics','trigger') for u in chain):continue
        requested_physical=any(scene.nodes[u].settings.get('track',{}).get('mode','static') not in ('static','uv_scroll') for u in chain)
        physical_chassis=bool((scene.settings.get('physical_chassis') or {}).get('enabled'))
        if requested_physical and not (physical_chassis and chassis[0] in chain):raise ValueError('Physical tracks require enabling native physical chassis export: '+node.name)
        found=next((owner[u] for u in chain if u in owner),None)
        if found is None and node.uuid in detached_hull:found=('hull',None)
        if found is None:raise ValueError('Visual part is not assigned to a main component: '+node.name)
        kind,key=found
        objects[kind].append(node.uuid) if key is None else objects[kind][key].append(node.uuid)
    if not objects['chassis']:raise ValueError('chassis component has no visual mesh.')
    if not objects['hull']:raise ValueError('hull component has no visual mesh.')
    for tid in turrets:
        if not objects['turret'][tid]:raise ValueError('Turret component has no visual mesh: '+scene.nodes[tid].name)
    for gid,ids in objects['gun'].items():
        if not ids:raise ValueError('Gun component has no visual mesh: '+scene.nodes[gid].name)
    origins={u:scene.world_matrix(u)[:3,3].copy() for u in scene.nodes}
    if np.linalg.norm(origins[chassis[0]])>1e-6:raise ValueError('Main chassis pivot should be at the world origin; move model child nodes to adjust whole-vehicle position.')
    stray=[n.uuid for n in scene.nodes.values() if n.role=='muzzle' and _nearest(scene,n.uuid,'gun') is None]
    if stray:raise ValueError('Muzzle not assigned to gun: '+scene.nodes[stray[0]].name)
    barrels=[]
    for tid in turrets:
        for gid in guns[tid]:
            muzzles=[n.uuid for n in scene.nodes.values() if n.role=='muzzle' and _nearest(scene,n.uuid,'gun')==gid]
            if len(muzzles)!=1:raise ValueError('Each gun needs one muzzle marker: '+scene.nodes[gid].name)
            index=len(barrels);joint,fire=joint_names(index)
            barrels.append({'turret':tid,'gun':gid,'muzzle':muzzles[0],'joint':joint,'fire':fire,'index':index,'main':index==0})
    return {'roots':{'chassis':chassis[0],'hull':hull[0],'turrets':turrets,'guns':guns},'objects':objects,'origins':origins,'barrels':barrels,'main_turret':turrets[0]}

def _nodes(visual,name,positions):
    node=ET.SubElement(visual,'node');ET.SubElement(node,'identifier').text='Scene Root'
    tr=ET.SubElement(node,'transform')
    for i,row in enumerate(((1,0,0),(0,1,0),(0,0,1),(0,0,0))):ET.SubElement(tr,'row'+str(i)).text=' '.join(str(v) for v in row)
    for label,position in positions:
        child=ET.SubElement(node,'node');ET.SubElement(child,'identifier').text=label;ch=ET.SubElement(child,'transform')
        for i,row in enumerate(((1,0,0),(0,1,0),(0,0,1),position)):ET.SubElement(ch,'row'+str(i)).text=' '.join(f'{float(v):.9g}' for v in row)
    return node

def _sections_for(scene,uids,origin,*,gun_uids=()):
    from .exporter import build_static_primitives,merge_static_primitives
    pairs=[];points=[]
    for uid in uids:
        mesh=scene.meshes[scene.nodes[uid].mesh_id];matrix=scene.world_matrix(uid)
        positions=mesh.positions@matrix[:3,:3].T+matrix[:3,3]-origin
        normals=mesh.normals@np.linalg.inv(matrix[:3,:3]);normals/=np.maximum(np.linalg.norm(normals,axis=1,keepdims=True),1e-12)
        indices=mesh.indices[:,::-1] if np.linalg.det(matrix[:3,:3])<0 else mesh.indices
        from .exporter import node_export_normal_sign
        data=read_sections(build_static_primitives(positions,indices,mesh.uvs,normals,normal_sign=node_export_normal_sign(scene.nodes[uid],scene,gun=uid in gun_uids)))
        pairs.append((data['vertices'],data['indices']));points.append(positions)
    vertices,indices,_=merge_static_primitives(pairs)
    return {'vertices':vertices,'indices':indices},points,len(pairs)

def _material_from_candidate(resource,base,uid,manifest,kind):
    """Copy the texture bindings the candidate export already produced for this node."""
    item=next((o for o in manifest['objects'] if o['node']==uid),None)
    mat=ET.Element('material')
    for key,value in [('identifier',SHADER_KIND[kind]),('fx','shaders/std_effects/PBS_tank.fx'),('collisionFlags','0'),('materialKind','0')]:ET.SubElement(mat,key).text=value
    if item is None:raise ValueError('Missing model material manifest: '+uid)
    if item.get('material_xml'):
        source=ET.fromstring(item['material_xml'])
    else:
        path=Path(resource)/(item['resource']+'.visual_processed')
        if not path.is_file():raise ValueError('Missing material source: '+uid)
        source=ET.parse(path).getroot().find('renderSet/geometry/primitiveGroup/material')
    if source is None:raise ValueError('Model has no material binding: '+uid)
    mat=copy.deepcopy(source)
    identifier=mat.find('identifier')
    if identifier is None:identifier=ET.SubElement(mat,'identifier')
    identifier.text=SHADER_KIND[kind]
    return mat

def _render_sets(visual,count,kind,materials=None,track=None,node='Scene Root',vertices='vertices',indices='indices'):
    # One renderSet/geometry with one vertices+indices pair; each material is a
    # primitiveGroup index, exactly like the stock vehicle visuals.
    rs=ET.SubElement(visual,'renderSet');ET.SubElement(rs,'node').text=node
    ET.SubElement(rs,'treatAsWorldSpaceObject').text='false'
    geometry=ET.SubElement(rs,'geometry')
    ET.SubElement(geometry,'vertices').text=vertices;ET.SubElement(geometry,'primitive').text=indices
    for index in range(count):
        group=ET.SubElement(geometry,'primitiveGroup');group.text=str(index)
        mat=materials[index] if materials and index<len(materials) else None
        if mat is None:
            mat=ET.Element('material')
            for key,value in [('identifier',SHADER_KIND[kind]),('fx','shaders/std_effects/PBS_tank.fx'),('collisionFlags','0'),('materialKind','0')]:ET.SubElement(mat,key).text=value
        group.append(mat)

def _write_model(resource,base,data_name,visual,sections,points):
    visual_out=ET.Element('root')
    for child in list(visual):visual_out.append(child)
    bounds=(np.concatenate(points).min(0),np.concatenate(points).max(0))
    box=ET.SubElement(visual_out,'boundingBox')
    for key,values in zip(('min','max'),bounds):ET.SubElement(box,key).text=' '.join(f'{v:.9g}' for v in values)
    import struct
    geometry_size=sum(len(raw)-136 if key.endswith('vertices') else len(raw)-72-16*struct.unpack_from('<I',raw,68)[0] for key,raw in sections.items())
    ET.SubElement(visual_out,'geometrySize').text=str(geometry_size)
    rel=base+'/normal/lod0/'+data_name;dest=Path(resource)/rel;dest.parent.mkdir(parents=True,exist_ok=True)
    dest.with_suffix('.model').write_bytes(make_model(rel,bounds))
    dest.with_suffix('.visual_processed').write_bytes(serialize_xml(visual_out))
    dest.with_suffix('.primitives_processed').write_bytes(pack_primitives_sections(sections))
    return rel+'.model'

def _track_role(scene,uid):
    for node_id in _ancestors(scene,uid):
        node=scene.nodes[node_id]
        if node.role in ('track_left','track_right'):return node.role
    return None

def _track_material(scene,uid,manifest,resource,base):
    role=_track_role(scene,uid)
    if role is None:return None,None
    material=_material_from_candidate(resource,base,uid,manifest,'chassis')
    from .tracks import LEFT,RIGHT,FX,ALPHA_REFERENCE
    identifier=LEFT if role=='track_left' else RIGHT
    for key,value in (('identifier',identifier),('fx',FX)):
        element=material.find(key)
        if element is None:element=ET.SubElement(material,key)
        element.text=value
    for key,value in (('alphaTestEnable','true'),('alphaReference',str(ALPHA_REFERENCE)),('doubleSided','true'),('g_useNormalPackDXT1','false')):
        for existing in material.findall(key):material.remove(existing)
        if key=='alphaReference':prop=ET.SubElement(material,'alphaReference');prop.text=value
        else:prop=ET.SubElement(material,'property');prop.text=key;ET.SubElement(prop,'Bool').text=value
    return role,material

def bind_scene(scene,plan,resource,base,manifest,*,animation_profiles=None):
    origins=plan['origins'];hull_o=origins[plan['roots']['hull']];turret_o=origins[plan['main_turret']]
    tracks_seen={}
    gun_uids={uid for meshes in plan['objects']['gun'].values() for uid in meshes}
    def build(uids,origin,kind,extra_nodes=(),data_name=None,pivot_barrels=()):
        sections,points,groups=_sections_for(scene,uids,origin,gun_uids=gun_uids)
        materials=[]
        for uid in uids:
            role,material=_track_material(scene,uid,manifest,resource,base)
            if role:tracks_seen[role]=material.find('identifier').text
            materials.append(material if material is not None else _material_from_candidate(resource,base,uid,manifest,kind))
        visual=ET.Element('root');root_node=_nodes(visual,'x',extra_nodes)
        if kind=='gun':
            temp=ET.Element('root');_nodes(temp,'x',[('Gun',(0,0,0))]);gun_node=temp.find('node/node')
            for child in list(root_node.findall('node')):root_node.remove(child);gun_node.append(child)
            root_node.append(gun_node)
        _render_sets(visual,len(uids),kind,materials,node='Gun' if kind=='gun' else 'Scene Root')
        for barrel in pivot_barrels:
            pivot=origins[barrel['gun']]
            temp=ET.Element('root')
            holder=_nodes(temp,'x',[(barrel['joint'],pivot-origin)]).find('node')
            root_node.append(holder)
            temp=ET.Element('root')
            holder.append(_nodes(temp,'x',[(barrel['fire'],origins[barrel['muzzle']]-pivot)]).find('node'))
            barrel_uids=plan['objects']['gun'][barrel['gun']]
            payload,barrel_points,count=_sections_for(scene,barrel_uids,pivot,gun_uids=gun_uids)
            prefix=f'barrel{barrel["index"]+1}.'
            sections.update((prefix+key,raw) for key,raw in payload.items())
            points.extend(p+(pivot-origin) for p in barrel_points)
            materials=[_material_from_candidate(resource,base,uid,manifest,'gun') for uid in barrel_uids]
            _render_sets(visual,count,'gun',materials,node=barrel['joint'],vertices=prefix+'vertices',indices=prefix+'indices')
        if kind=='hull':
            from .j5_airbrake_build import bind_airbrake
            profile=bind_airbrake(scene,plan,visual,uids)
            if profile is not None and animation_profiles is not None:
                animation_profiles['airbrake']=profile
        return _write_model(resource,base,data_name,visual,sections,points)
    models={}
    models['chassis']=build(plan['objects']['chassis'],origins[plan['roots']['chassis']],'chassis',[('V',hull_o)],data_name='Chassis')
    hull_uids=list(plan['objects']['hull']);extra_uids=[]
    shared=[barrel for barrel in plan['barrels'] if barrel['turret']==plan['main_turret']]
    separate=[barrel for barrel in plan['barrels'] if barrel['turret']!=plan['main_turret']]
    for barrel in separate:
        extra_uids+=plan['objects']['turret'][barrel['turret']]
        extra_uids+=plan['objects']['gun'][barrel['gun']]
    extra_uids=list(dict.fromkeys(extra_uids))
    joints=[('HP_turretJoint',turret_o-hull_o)]
    for barrel in separate:
        joints.append((barrel['joint'],origins[barrel['gun']]-hull_o))
        joints.append((barrel['fire'],origins[barrel['muzzle']]-hull_o))
    models['hull']=build(hull_uids+extra_uids,hull_o,'hull',joints,'Hull')
    # Explicit opt-in: side barrels inherit turret yaw, not the main gun's pitch.
    turret_barrels=shared[1:] if scene.settings.get('multibarrel_turret_pivots') is True else []
    models['turret']=build(plan['objects']['turret'][plan['main_turret']],turret_o,'turret',[('HP_gunJoint',origins[plan['barrels'][0]['gun']]-turret_o)],'Turret_01',pivot_barrels=turret_barrels)
    if turret_barrels:shared=shared[:1]
    gun_o=origins[shared[0]['gun']]
    if len(shared)==1:
        main=shared[0]
        models['gun']=build(plan['objects']['gun'][main['gun']],gun_o,'gun',
                            [(main['fire'],origins[main['muzzle']]-gun_o)],'Gun_01')
    else:
        visual=ET.Element('root')
        root=_nodes(visual,'x',[('Gun',(0,0,0))])
        gun_node=root.find('node')
        sections={};all_points=[]
        for index,barrel in enumerate(shared):
            pivot=origins[barrel['gun']]
            label='Gun' if index==0 else barrel['joint']
            holder=gun_node
            if index:
                temp=ET.Element('root')
                holder=_nodes(temp,'x',[(label,pivot-gun_o)]).find('node')
                gun_node.append(holder)
            temp=ET.Element('root')
            holder.append(_nodes(temp,'x',[(barrel['fire'],origins[barrel['muzzle']]-pivot)]).find('node'))
            uids=plan['objects']['gun'][barrel['gun']]
            payload,points,count=_sections_for(scene,uids,pivot,gun_uids=gun_uids)
            prefix='' if index==0 else f'barrel{index+1}.'
            sections.update((prefix+key,raw) for key,raw in payload.items())
            all_points.extend(p+(pivot-gun_o) for p in points)
            materials=[_material_from_candidate(resource,base,uid,manifest,'gun') for uid in uids]
            _render_sets(visual,count,'gun',materials,node=label,vertices=prefix+'vertices',indices=prefix+'indices')
        models['gun']=_write_model(resource,base,'Gun_01',visual,sections,all_points)
    return models,tracks_seen

def export_bound_vehicle(scene,sources,nation,host,name,output_dir,**options):
    from .physical_chassis_export import resolve_physical_chassis,apply_physical_chassis
    from .gun_performance import validate_performance,apply_gun_performance
    from .turret_performance import turret_rotation_speed,apply_turret_rotation_speed
    turret_rotation_speed(scene)
    if 'gun_performance' in scene.settings:validate_performance(scene.settings['gun_performance'])
    physical_request=resolve_physical_chassis(scene)
    if 'chassis_performance' in scene.settings:
        from .chassis_performance import validate_chassis_performance
        validate_chassis_performance(scene.settings['chassis_performance'])
    if 'vehicle_health' in scene.settings:
        options['vehicle_health']=scene.settings['vehicle_health']
    plan=component_plan(scene);result=clone_host(sources,nation,host,name,**options);out=Path(output_dir)
    if out.exists():raise ValueError('Vehicle output directory should be a new directory.')
    manifest=export_scene_candidate(scene,out,name,pack=False,resource_nation=NATION_DIR[nation],geometry=False)
    resource=out/'staging'/'res';base='vehicles/'+NATION_DIR[nation]+'/'+name
    animation_profiles={}
    models,track_materials=bind_scene(scene,plan,resource,base,manifest,animation_profiles=animation_profiles)
    vehicle=result['vehicle_xml'];chassis=vehicle.find('chassis');turrets=vehicle.find('turrets0')
    ch=copy.deepcopy(chassis[0]);tu=copy.deepcopy(turrets[0]);guns=tu.find('guns');gun=copy.deepcopy(guns[0])
    for holder,keep in [(chassis,ch),(turrets,tu),(guns,gun)]:
        for child in list(holder):holder.remove(child)
        holder.append(keep)
    blocks={'chassis':ch,'hull':vehicle.find('hull'),'turret':tu,'gun':gun}
    from .animation_binding import bind_template_animation
    animation_report=bind_template_animation(sources,blocks,resource,models,{'hull':plan['origins'][plan['roots']['hull']],'turret':plan['origins'][plan['main_turret']]},bool(track_materials))
    for role,block in blocks.items():
        if block is None:raise ValueError('Host is missing '+role)
        holder=block.find('models')
        if holder is None:holder=ET.SubElement(block,'models')
        for state in ('undamaged','destroyed','exploded'):_set(holder,state,models[role])
    origins=plan['origins'];hull_o=origins[plan['roots']['hull']];turret_o=origins[plan['main_turret']]
    _set(ch,'hullPosition',' '.join(f'{v:.9g}' for v in hull_o))
    positions=blocks['hull'].find('turretPositions')
    if positions is None:positions=ET.SubElement(blocks['hull'],'turretPositions')
    for child in list(positions):positions.remove(child)
    _set(positions,'turret',' '.join(f'{v:.9g}' for v in (turret_o-hull_o)))
    _set(tu,'gunPosition',' '.join(f'{v:.9g}' for v in (origins[plan['barrels'][0]['gun']]-turret_o)))
    from .gun_performance import selected_gun_effect
    selected_effects={}
    for barrel in plan['barrels']:
        uid=barrel['gun']
        parts={tuple(part.get(k) for k in ('nation','vehicle','label','model')):part
               for node_id in (uid,*plan['objects']['gun'][uid])
               for part in [scene.nodes[node_id].settings.get('source_part') or
                            scene.nodes[node_id].settings.get('native_part_ref') or {}]
               if part.get('role')=='gun'}
        if len(parts)>1:
            raise ValueError('The same gun group contains multiple different source guns: '+scene.nodes[uid].name)
        if parts:
            selected_effects[uid]=selected_gun_effect(sources,next(iter(parts.values())))
    main_effect=selected_effects.get(plan['barrels'][0]['gun'])
    if main_effect:
        _set(gun,'effects',main_effect)
    from .pitch_limits import resolve_pitch_limits, apply_pitch_limits, apply_pitch_limits_bytes
    main_gun_node=scene.nodes[plan['barrels'][0]['gun']]
    pitch_report=apply_pitch_limits(gun,resolve_pitch_limits(scene,main_gun_node))
    if pitch_report:
        sidecar=f'scripts/item_defs/vehicles/{nation}/'+name+'_siege_mode.xml'
        if sidecar in result['files']:
            updated,touched=apply_pitch_limits_bytes(result['files'][sidecar],(pitch_report['min_pitch'],pitch_report['max_pitch']))
            if touched:
                result['files'][sidecar]=updated
            pitch_report['siege_guns']=touched
    # Archive format: <multiGun> in the turret, one <gun> per barrel, positions turret-local.
    for existing in tu.findall('multiGun'):tu.remove(existing)
    for existing in gun.findall('multiGunEffects'):gun.remove(existing)
    effects=[]
    if len(plan['barrels'])>1:
        multi=ET.SubElement(tu,'multiGun')
        for barrel in plan['barrels']:
            entry=ET.SubElement(multi,'gun');_set(entry,'gunNode',barrel['joint']);_set(entry,'gunFire',barrel['fire'])
            _set(entry,'position',' '.join(f'{v:.9g}' for v in (origins[barrel['muzzle']]-turret_o)))
        effects=[scene.nodes[b['gun']].settings.get('weapon',{}).get('effect') or selected_effects.get(b['gun']) or ('shot_medium' if b['main'] else 'shot_small_auto') for b in plan['barrels']]
        scripted_same_turret=all(b['turret']==plan['main_turret'] and
                                 scene.nodes[b['gun']].settings.get('barrel_settings') is not None
                                 for b in plan['barrels'])
        # The native single-shot extra expects one effects tuple, not a per-gun list.
        if not scripted_same_turret:
            _set(gun,'multiGunEffects',' '.join(effects))
        elif not (gun.findtext('effects') or '').strip():
            _set(gun,'effects',effects[0])
    for block in (ch,tu,gun):
        unlocks=block.find('unlocks')
        if unlocks is not None:block.remove(unlocks)
    # <tracks> per verified TAP/99A layout: left/right material identifiers plus textureScale.
    tracks_report=None
    if track_materials:
        from .tracks import LEFT,RIGHT,ALPHA_REFERENCE
        if set(track_materials)!={'track_left','track_right'}:raise ValueError('Tracks need both left and right sides to write a tracks section.')
        for existing in vehicle.findall('tracks'):vehicle.remove(existing)
        tracks=ET.SubElement(vehicle,'tracks');_set(tracks,'lodDist','MEDIUM_TRACK')
        pair=ET.SubElement(tracks,'trackPair');_set(pair,'trackPairIdx',0)
        _set(pair,'leftMaterial',LEFT);_set(pair,'rightMaterial',RIGHT)
        scale=next((n.settings.get('track',{}).get('uv_speed') for n in scene.nodes.values() if n.role=='track_left' and n.settings.get('track',{}).get('uv_speed') is not None),None)
        _set(pair,'textureScale','%.6g'%float(scale if scale is not None else 1.35))
        tracks_report={'leftMaterial':LEFT,'rightMaterial':RIGHT,'textureScale':float(scale if scale is not None else 1.35),'alphaReference':ALPHA_REFERENCE,'uv_scroll':'shader'}
    physical_report=None
    if physical_request is not None:
        physical_report=apply_physical_chassis(scene,vehicle,models,sources,name,resource,plan)
        if physical_report.get('physical'):
            tracks_report={'mode':'native_physical','source_preserved':True,'runtime_validated':False}
    from .armor_binding import apply_native_armor
    vehicle,armor_report=apply_native_armor(scene,sources,nation,name,vehicle,result['files'],plan)
    result['vehicle_xml']=vehicle
    from .chassis_performance import apply_chassis_performance
    chassis_performance_report=apply_chassis_performance(scene,vehicle)
    from .mobility_performance import apply_mobility_performance
    mobility_performance_report=apply_mobility_performance(
        scene,vehicle,sources=sources,nation=nation,host=host,registries=result['registries'])
    turret_performance_report=apply_turret_rotation_speed(scene,vehicle)
    from .internal_modules import apply_module_health
    module_health_report=apply_module_health(scene,sources,nation,vehicle,result['files'])
    from .turret_performance import apply_turret_yaw_limits
    yaw_report=apply_turret_yaw_limits(scene,vehicle,result['registries']['guns'],
                                       main_turret=scene.nodes[plan['main_turret']])
    performance_report=apply_gun_performance(scene,sources,nation,name,vehicle,result['files'],result['registries'])
    from .j5_weapon_build import stage_runtime_weapon
    j5_weapon_report=stage_runtime_weapon(scene,sources,vehicle,result['files'],nation,name)
    if j5_weapon_report.get('applied'):
        result['registries']['guns']=parse_xml(result['files'][f'scripts/item_defs/vehicles/{nation}/components/guns.xml'],item_defs=True)
    final_gun=vehicle.find('turrets0')[0].find('guns')[0]
    effects=(final_gun.findtext('multiGunEffects') or '').split()
    prefix=f'scripts/item_defs/vehicles/{nation}/';result['files'][prefix+name+'.xml']=serialize_xml(vehicle)
    barrel_config=None
    if len(plan['barrels'])>1 and all(b['turret']==plan['main_turret'] for b in plan['barrels']):
        records=[]
        for b in plan['barrels']:
            node=scene.nodes[b['gun']]
            settings=node.settings.get('barrel_settings')
            if settings is None:break
            records.append({'index':b['index'],'id':node.settings.get('instance_id',node.uuid),
                            'pivot_node':'Gun' if b['main'] else b['joint'],'muzzle_node':b['fire'],
                            'pivot_turret_local':(origins[b['gun']]-turret_o).tolist(),
                            'muzzle_pivot_local':(origins[b['muzzle']]-origins[b['gun']]).tolist(),
                            'min_pitch':settings['min_pitch'],'max_pitch':settings['max_pitch'],'damage':settings['damage']})
            if not b['main'] and scene.settings.get('multibarrel_turret_pivots') is True:
                records[-1]['pivot_parent']='turret'
        if len(records)==len(plan['barrels']):
            from .barrel_runtime import validate_config
            config={'schema':1,'nation':nation,'vehicle':name,'barrels':records}
            validate_config(config)
            barrel_config=f'tank_workshop/multibarrel/{nation}/{name}.json'
            result['files'][barrel_config]=json.dumps(config,allow_nan=False,indent=2).encode('utf-8')
    for rel,raw in result['files'].items():
        dest=resource/rel;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
    icons=emit_icons(sources,nation,host,name,resource)
    from .j5_pitch_build import stage_runtime
    roll_runtime=stage_runtime(scene,result['vehicle_xml'],resource,out/'generated_roll',nation=nation,host=host,name=name)
    from .j5_airbrake_build import stage_runtime as stage_airbrake_runtime
    airbrake_runtime=stage_airbrake_runtime(scene,resource,out/'generated_airbrake',
                                            animation_profiles.get('airbrake'),nation=nation,name=name)
    package=pack_wotmod(out/'staging',out/(name+'.wotmod'),{'id':'tank_workshop.'+name,'name':name,'description':'Scene bound candidate; inherited hitbox/physics; not game validated'},watermark=True)
    report={'kind':'scene_bound_vehicle_candidate','game_tested':False,'collision':'inherited_host','tracks':tracks_report or 'none','runtime_mechanisms_exported':False,'models':models,'barrels':[{'index':b['index'],'main':b['main'],'turret':b['turret'],'gun':b['gun'],'gunNode':b['joint'],'gunFire':b['fire'],'turret_local_position':(origins[b['muzzle']]-turret_o).tolist()} for b in plan['barrels']],'multiGunEffects':effects,'turret_origin':turret_o.tolist(),'hull_origin':hull_o.tolist(),'vehicle_id':result['vehicle_id'],'pitch_limits':pitch_report,'package':package,'icons':icons,'warnings':['Visual mounts and multiGun written; collision physics still use the host.','Only main turret/main gun is rotated by the engine; extra weapon seats are named joints, need a mechanic module to drive them, currently not wired.','Destroyed and explosion reuse complete visuals; chassis is static visual, without track bone driving.','Not yet passed game load acceptance.']}
    if airbrake_runtime is not None:
        report['airbrake_runtime']=airbrake_runtime
        report['runtime_mechanisms_exported']=True
    if roll_runtime is not None:
        report['roll_runtime']=roll_runtime
        report['runtime_mechanisms_exported']=True
    if physical_report is not None:
        report['physical_chassis']=physical_report
        if physical_report.get('physical'):
            report['warnings']=[w for w in report['warnings'] if 'Chassis is static visual' not in w]
            report['warnings'].append('Chassis retains native skinning, weights and physical track driving; runtime verification not yet done, superstructure height and offset pending mount audit.')
    for entry in report['barrels']:
        node=scene.nodes[entry['gun']]
        if 'barrel_settings' in node.settings:
            entry['settings']=dict(node.settings['barrel_settings'])
            entry['instance_id']=node.settings.get('instance_id',node.uuid)
    if len(plan['barrels'])>1 and all(b['turret']==plan['main_turret'] for b in plan['barrels']):
        report['barrel_runtime']={'visual_pitch':'shared','independent_pitch':False,'independent_damage':False,
                                  'config':barrel_config,'required_offhangar_version':'5.24' if barrel_config else None}
        report['warnings'][1]=('Data pack defaults to shared main gun pitch. Per-gun pitch and direct-hit damage need the matching Offhangar2 5.24 runtime, not yet verified in-game.'
                               if barrel_config else 'Guns on the same turret share main gun pitch; please complete per-gun parameters before wiring the runtime.')
        if scene.settings.get('multibarrel_turret_pivots') is True:
            report['barrel_runtime']['visual_pitch']='turret_pivots'
            report['warnings'][1]='Underslung gun mounts directly to the turret independent pivot; per-gun pitch and direct-hit damage need a runtime supporting pivot_parent=turret, not yet verified in-game.'
    report['turret_yaw_limits']=yaw_report
    from .pivots import mapping_report
    report['pivot_mapping']=mapping_report(scene)
    report['pivot_mapping']['main_turret']=plan['main_turret']
    report['pivot_mapping']['main_gun']=plan['barrels'][0]['gun']
    report['pivot_mapping']['visual_bindings']={'hull':'V','turret':'HP_turretJoint','gun_pivot':'HP_gunJoint','gun_render_node':'Gun','muzzle':'Gun/HP_gunFire'}
    report['animation_binding']=animation_report
    report['native_armor']=armor_report
    report['chassis_performance']=chassis_performance_report
    report['mobility_performance']=mobility_performance_report
    report['turret_performance']=turret_performance_report
    report['j5_weapon']=j5_weapon_report
    report['gun_performance']=performance_report
    report['internal_module_health']=module_health_report
    report['control_parameters_exported']=False
    if performance_report.get('applied'):
        report['warnings'].append('Main gun load mechanism and three private ammo parameters written to native XML; the rest of control parameters like elevation limits, traverse speed and recoil still need separate verification.')
    else:
        report['warnings'].append('Editor parameters like elevation limits, traverse speed, load and recoil are not fully written into the vehicle mechanism; candidate keeps host behavior.')
    (out/'bound_vehicle_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');return report
