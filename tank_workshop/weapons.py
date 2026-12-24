"""Weapon rig inspection and non-destructive WoT-axis assembly preview."""
from pathlib import Path
import json,math
import numpy as np
from .core import compose,Node

def transform(position,rotation):
    return compose(Node('preview',position=position,rotation=rotation))

DEFAULTS={'yaw_min':-180,'yaw_max':180,'pitch_min':-10,'pitch_max':20,'rotation_speed':30,'reload':8,'recoil':.2,'volley_delay':.1,'control':'main','fire_group':'main'}
CONTROLS=('main','independent','follow','fixed','ai')

def weapon_settings(node):
    values={**DEFAULTS,**node.settings.get('weapon',{})}
    for key in DEFAULTS:
        if key in ('control','fire_group'):continue
        try:number=float(values[key])
        except (TypeError,ValueError):raise ValueError(node.name+': weapon parameter is not a number: '+key)
        if not math.isfinite(number):raise ValueError(node.name+': weapon parameter contains non-finite values: '+key)
        values[key]=number
    if not -180<=values['yaw_min']<=values['yaw_max']<=180:raise ValueError(node.name+': yaw elevation limits should be within -180 to 180 degrees.')
    if not -90<=values['pitch_min']<=values['pitch_max']<=90:raise ValueError(node.name+': pitch elevation limits should be within -90 to 90 degrees.')
    if values['rotation_speed']<=0 or values['reload']<=0 or values['recoil']<0 or values['volley_delay']<0:raise ValueError(node.name+': traverse speed and load should be positive; recoil and interval should be non-negative.')
    if values['control'] not in CONTROLS or not str(values['fire_group']).strip():raise ValueError(node.name+': control mode or fire group is invalid.')
    return values

def ancestor(scene,uid,role):
    seen=set()
    while uid:
        if uid in seen:raise ValueError('Weapon parent-child hierarchy forms a cycle.')
        seen.add(uid);node=scene.nodes[uid]
        if node.role==role:return uid
        uid=node.parent
    return None

def inspect_rig(scene):
    from .pivots import mapping_report
    mapping=mapping_report(scene)
    errors=list(mapping['errors']);warnings=list(mapping['warnings']);turrets=[];guns=[]
    for node in scene.nodes.values():
        if node.role not in ('turret','gun'):continue
        try:settings=weapon_settings(node)
        except ValueError as exc:errors.append(str(exc));continue
        if node.role=='turret':
            if ancestor(scene,node.parent,'turret'):errors.append(node.name+': turret is nested under another turret; please confirm the independent yaw hierarchy.')
            owned=[n.uuid for n in scene.nodes.values() if n.role=='gun' and ancestor(scene,n.parent,'turret')==node.uuid]
            if not owned:errors.append(node.name+': no associated gun component.')
            turrets.append({'id':node.uuid,'name':node.name,'guns':owned,'settings':settings,'world_matrix':scene.world_matrix(node.uuid).tolist()})
        else:
            owner=ancestor(scene,node.parent,'turret')
            if not owner:errors.append(node.name+': should be placed under a turret/weapon yaw component.')
            if ancestor(scene,node.parent,'gun'):errors.append(node.name+': nested gun components would apply pitch twice.')
            muzzles=[n for n in scene.nodes.values() if n.role=='muzzle' and ancestor(scene,n.parent,'gun')==node.uuid]
            if not muzzles:errors.append(node.name+': missing muzzle marker.')
            inverse=np.linalg.inv(scene.world_matrix(node.uuid))
            guns.append({'id':node.uuid,'name':node.name,'turret':owner,'settings':settings,'world_matrix':scene.world_matrix(node.uuid).tolist(),'muzzles':[{'id':m.uuid,'name':m.name,'gun_local_matrix':(inverse@scene.world_matrix(m.uuid)).tolist()} for m in muzzles]})
        if settings['control']=='ai':warnings.append(node.name+': AI only retains configuration in the editor; no target search simulation yet.')
    if not turrets:errors.append('No turret weapon yaw component.')
    if not guns:errors.append('No gun trunnion component.')
    main=[t for t in turrets if t['settings']['control']=='main']
    if len(main)!=1:errors.append('Exactly one main weapon yaw component should be specified; the rest use independent/follow/fixed/ai.')
    for node in scene.nodes.values():
        if node.role=='muzzle' and not ancestor(scene,node.parent,'gun'):errors.append(node.name+': muzzle not assigned to gun.')
    return {'schema':'tank_workshop.weapon_rig.v1','runtime_adapter':'pending','game_tested':False,'coordinate_system':'X right, Y up, Z forward; positive pitch elevates +Z','turrets':turrets,'guns':guns,'errors':errors,'warnings':warnings}

def preview_matrices(scene,poses):
    """Poses keyed by node UUID. Angles degrees, recoil normalized [0,1]."""
    result={};visiting=set()
    main=next((n.uuid for n in scene.nodes.values() if n.role=='turret' and n.settings.get('weapon',{}).get('control','main')=='main'),None)
    def pose_for(node):
        cfg=weapon_settings(node);pose=poses.get(node.uuid,{})
        if cfg['control']=='follow' and main:
            owner=ancestor(scene,node.parent,'turret') if node.role=='gun' else node.uuid
            if node.role=='turret':pose=poses.get(main,{})
            else:
                main_gun=next((n.uuid for n in scene.nodes.values() if n.role=='gun' and ancestor(scene,n.parent,'turret')==main),None)
                pose=poses.get(main_gun,{}) if main_gun else {}
        if cfg['control']=='fixed':pose={}
        yaw=float(pose.get('yaw',0));pitch=float(pose.get('pitch',0));recoil=float(pose.get('recoil',0))
        if not all(math.isfinite(x) for x in (yaw,pitch,recoil)):raise ValueError('Preview attitude contains non-finite numbers.')
        return cfg,np.clip(yaw,cfg['yaw_min'],cfg['yaw_max']),np.clip(pitch,cfg['pitch_min'],cfg['pitch_max']),np.clip(recoil,0,1)
    def world(uid):
        if uid in result:return result[uid]
        if uid in visiting:raise ValueError('Preview parent-child hierarchy forms a cycle.')
        visiting.add(uid);node=scene.nodes[uid];local=compose(node)
        if node.role in ('turret','gun'):
            cfg,yaw,pitch,recoil=pose_for(node)
            if node.role=='turret':local=local@transform([0,0,0],[0,yaw,0])
            else:local=local@transform([0,0,0],[-pitch,0,0])@transform([0,0,-recoil*cfg['recoil']],[0,0,0])
        matrix=world(node.parent)@local if node.parent else local;result[uid]=matrix;visiting.remove(uid);return matrix
    for uid in scene.nodes:world(uid)
    return result

def export_rig(scene,path):
    report=inspect_rig(scene)
    if report['errors']:raise ValueError('\n'.join(report['errors']))
    out=Path(path)
    if out.exists():raise ValueError('Weapon assembly config output file already exists.')
    out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');return report
