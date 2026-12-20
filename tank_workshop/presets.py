"""Name-rule rigging for the bundled Mark_V sample. Every decision is logged and editable."""
import re
import numpy as np

STATION=re.compile(r'bone_turret_(\d+)')
GUN=re.compile(r'bone_gun_(\d+)')
BARREL=re.compile(r'gun_barrel_(\d+)')
MG=re.compile(r'bone_mg_v_\d+|#mg_\d+')
TRACK=re.compile(r'track_(l|r)')
WHEEL=re.compile(r'wheel_')

def mesh_bounds(scene,uid):
    mesh=scene.meshes[scene.nodes[uid].mesh_id];matrix=scene.world_matrix(uid)
    points=mesh.positions@matrix[:3,:3].T+matrix[:3,3]
    return points.min(0),points.max(0)

def _group_bounds(scene,uids):
    lo=[];hi=[]
    for uid in uids:
        a,b=mesh_bounds(scene,uid);lo.append(a);hi.append(b)
    return np.vstack(lo).min(0),np.vstack(hi).max(0)

def rig(scene,*,yaw_limit=30.0,pitch_min=-8.0,pitch_max=20.0):
    if any(n.parent for n in scene.nodes.values()):raise ValueError('Quick assembly requires the source model to be a flat structure; the current one already has parent-child hierarchy, please create a new project and re-import.')
    names={uid:n.name for uid,n in scene.nodes.items()}
    stations={};guns={};barrels={};mg=[];chassis=[];hull=[]
    for uid,name in names.items():
        node=scene.nodes[uid]
        if not node.mesh_id:continue
        match=STATION.search(name)
        if match:
            stations.setdefault(int(match.group(1)),{})['turret']=uid;continue
        match=GUN.search(name)
        if match:guns[int(match.group(1))]=uid;continue
        match=BARREL.search(name)
        if match:barrels.setdefault(int(match.group(1)),[]).append(uid);continue
        if TRACK.search(name):
            node.role='track_left' if TRACK.search(name).group(1)=='l' else 'track_right'
            node.settings['track']={'mode':'uv_scroll','uv_speed':1.35}
            chassis.append(uid);continue
        if WHEEL.search(name):chassis.append(uid);continue
        if MG.search(name):mg.append(uid);continue
        hull.append(uid)
    if not stations:raise ValueError('No bone_turret_NN turret node found; cannot quick-assemble.')
    log=[]
    def empty(name,position,role):
        node=scene.add_empty(name);node.position=[float(v) for v in position];node.role=role
        log.append('%s @ %s'%(name,[round(float(v),3) for v in position]));return node
    chassis_node=empty('Chassis',[0,0,0],'chassis');hull_node=empty('Hull',[0,0,0],'hull')
    for uid in chassis:scene.reparent(uid,chassis_node.uuid,True)
    for uid in hull:scene.reparent(uid,hull_node.uuid,True)
    for uid in mg:
        scene.reparent(uid,hull_node.uuid,True);scene.nodes[uid].role='attachment'
    built=[];primary=min(stations)
    for index in sorted(stations):
        turret_uid=stations[index]['turret'];lo,hi=mesh_bounds(scene,turret_uid);pivot=(lo+hi)/2
        turret=empty('Turret_%02d'%index,pivot,'turret')
        scene.reparent(turret_uid,turret.uuid,True)
        gun_uid=guns.get(index)
        if gun_uid is None:raise ValueError('Turret %d is missing a bone_gun node.'%index)
        glo,ghi=mesh_bounds(scene,gun_uid);trunnion=(glo+ghi)/2
        gun=empty('Gun_%02d'%index,trunnion,'gun');scene.reparent(gun.uuid,turret.uuid,True);scene.reparent(gun_uid,gun.uuid,True)
        tips=[]
        for uid in barrels.get(index,[]):
            scene.reparent(uid,gun.uuid,True);tips.append(mesh_bounds(scene,uid)[1])
        if not tips:raise ValueError('Gun %d has no gun_barrel node; muzzle cannot be determined.'%index)
        tip=np.vstack(tips).max(0)
        muzzle=empty('Muzzle_%02d'%index,[trunnion[0],trunnion[1],tip[2]],'muzzle');scene.reparent(muzzle.uuid,gun.uuid,True)
        weapon={'control':'main' if index==primary else 'independent','yaw_min':-yaw_limit,'yaw_max':yaw_limit,'pitch_min':pitch_min,'pitch_max':pitch_max,'rotation_speed':30.0,'reload':8.0,'recoil':.2,'volley_delay':.5,'fire_group':'main' if index==primary else 'secondary'}
        turret.settings['weapon']=dict(weapon);gun.settings['weapon']=dict(weapon)
        built.append({'station':index,'turret':turret.uuid,'gun':gun.uuid,'muzzle':muzzle.uuid,'turret_pivot':pivot.tolist(),'trunnion':trunnion.tolist(),'muzzle_position':[float(trunnion[0]),float(trunnion[1]),float(tip[2])]})
    return {'preset':'Mark_V_name_rules','stations':built,'chassis_parts':len(chassis),'hull_parts':len(hull),'mg_parts':len(mg),'log':log,
            'notes':['MG and cover are assigned to the hull, not as movable weapon seats.','Muzzle takes the farthest end of the gun barrel along +Z; the main turret has the smallest index.','Weapon parameters are build defaults; please modify manually per actual combat configuration.']}
