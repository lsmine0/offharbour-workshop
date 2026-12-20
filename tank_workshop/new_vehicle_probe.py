"""Create a completely new TAP vehicle from test_model.obj; never patch an existing vehicle."""
from pathlib import Path
from datetime import datetime
import copy,json,shutil,hashlib
import numpy as np
from PIL import Image,ImageDraw
from tank_workshop.core import Scene,Mesh,Node,Material,uid
from tank_workshop.vehicles import ClientSources
from tank_workshop.tap import export_tap
from tank_workshop.vehicle_setup import validate_vehicle_settings

ROOT=Path(__file__).resolve().parent.parent
SOURCE=Path(r'C:\Users\Asus\.dsh\attachments\v1\files\4e\4e0722a61e931569d5c66a08a63bc61f4598589c2d4cea2c4be72b59ada362fb\test_model.obj')
CLIENT=Path(r'H:\WOT_DEV')

def make_axis_texture(path):
    im=Image.new('RGBA',(512,512),(30,30,30,255));d=ImageDraw.Draw(im)
    for i in range(0,513,64):d.line((i,0,i,512),fill=(220,220,220,255),width=1);d.line((0,i,512,i),fill=(220,220,220,255),width=1)
    d.rectangle((2,2,509,509),outline=(255,215,0,255),width=5)
    d.rectangle((12,12,250,130),fill=(25,25,25,235),outline=(255,215,0,255),width=2)
    d.text((24,24),'X RIGHT',fill=(255,80,80,255));d.text((24,54),'Y UP',fill=(100,255,100,255));d.text((24,84),'Z FORWARD',fill=(100,160,255,255))
    im.save(path)

def main():
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S');name='Workshop_AxisProbe_'+stamp
    values={'name':name,'display_name':'Coordinate texture test vehicle','nation':'uk','class':'mediumTank','level':'5','price':'1000','health':'1000'}
    assert not validate_vehicle_settings(values)
    out=ROOT/'artifacts'/('new_vehicle_probe_'+stamp);out.mkdir(parents=True)
    source_copy=out/'source';source_copy.mkdir();shutil.copy2(SOURCE,source_copy/'test_model.obj')
    scene=Scene();imported=scene.import_obj(SOURCE)
    by={n.name.split(' [')[0]:n for n in imported};assert set(by)=={'body','turrent','gun'}
    tex=out/'axis_uv.png';make_axis_texture(tex)
    # Split body into bottom chassis and remaining hull while retaining source coordinates/UVs.
    body=by['body'];bm=scene.meshes[body.mesh_id];bottom=np.array([bm.normals[f].mean(0)[1]<-.9 for f in bm.indices])
    assert int(bottom.sum())==2
    def split_mesh(mask,label):
        m=copy.deepcopy(bm);m.id=uid();m.name=label;m.indices=bm.indices[mask].copy();scene.meshes[m.id]=m;return m
    chmesh=split_mesh(bottom,'ChassisGeometry');hmesh=split_mesh(~bottom,'HullGeometry')
    del scene.meshes[body.mesh_id];del scene.nodes[body.uuid]
    ch=Node('Chassis',role='chassis',mesh_id=chmesh.id);scene.nodes[ch.uuid]=ch
    hull=Node('Hull',role='hull',mesh_id=hmesh.id);scene.nodes[hull.uuid]=hull
    from .pivots import create_axis_empty,bind_rotation_pivot
    turret_mesh=by['turrent'];gun_mesh=by['gun']
    turret=create_axis_empty(scene,'Y',[0,1.014779,0]);bind_rotation_pivot(scene,[turret_mesh.uuid,turret.uuid],turret.uuid,'turret')
    gun=create_axis_empty(scene,'X',[0,1.2730935,.527593]);scene.reparent(gun.uuid,turret.uuid,True)
    bind_rotation_pivot(scene,[gun_mesh.uuid,gun.uuid],gun.uuid,'gun')
    muzzle=scene.add_empty('Muzzle');muzzle.role='muzzle';muzzle.position=[0,1.2730935,3.440374];scene.reparent(muzzle.uuid,gun.uuid,True)
    for node in (ch,hull,turret_mesh,gun_mesh):
        node.settings['preview_texture']=str(tex)
        node.settings['material_maps']={'am':str(tex)}
        node.settings['material_settings']={'roughness':.8,'metallic':0,'alpha_test':False}
    turret.settings['weapon']={'control':'main','yaw_min':-180,'yaw_max':180,'pitch_min':-10,'pitch_max':20,'rotation_speed':30,'reload':8,'recoil':.2,'volley_delay':.1,'fire_group':'main'}
    gun.settings['weapon']=copy.deepcopy(turret.settings['weapon'])
    scene.settings['vehicle']=values;scene.settings['client']={'root':str(CLIENT),'version':'2.3.1.2','host':'GB01_Medium_Mark_I'}
    scene.save(out/(name+'.wotproj'))
    source=ClientSources(CLIENT);host='GB01_Medium_Mark_I'
    report=export_tap(scene,source,'uk',host,name,out/'tap',version='2.3.1.2',display_name=values['display_name'],level=5,vehicle_class='mediumTank',price=1000,health=1000)
    audit={'values':values,'source_obj_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),'project':str(out/(name+'.wotproj')),'tap':report,'game_tested':False,'deployment':'not_deployed'}
    (out/'new_vehicle_audit.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'out':str(out),'name':name,'mode':report['mode'],'wotmod':report['wotmod']['path'],'vehicle_id':report['vehicle_manifest']},ensure_ascii=False))
if __name__=='__main__':main()
