"""Build a reversible visual-only client probe from the user's three-box OBJ.
No registration IDs, accounts, battle physics or original model assets are replaced.
"""
from pathlib import Path
from datetime import datetime
import argparse,copy,hashlib,json,shutil
import xml.etree.ElementTree as ET
import numpy as np
from PIL import Image,ImageDraw,ImageFont
from .core import Scene,Mesh,Node,uid
from .pivots import create_axis_empty,bind_rotation_pivot
from .assembly_export import component_plan,bind_scene
from .exporter import export_scene_candidate
from .vehicles import ClientSources,serialize_xml,_set
from .native import import_static_model

ROOT=Path(__file__).resolve().parent.parent
CLIENT=Path(r'H:\WOT_DEV');VERSION='2.3.1.2'
DEFINITION='scripts/item_defs/vehicles/china/Cn99A.xml'
SOURCE=Path(r'C:\Users\Asus\.dsh\attachments\v1\files\4e\4e0722a61e931569d5c66a08a63bc61f4598589c2d4cea2c4be72b59ada362fb\test_model.obj')
sha=lambda raw:hashlib.sha256(raw).hexdigest()

def texture(mesh,name,path):
    size=1024;image=Image.new('RGBA',(size,size),(24,24,24,255));draw=ImageDraw.Draw(image)
    font_path=Path(r'C:\Windows\Fonts\arialbd.ttf');font=ImageFont.truetype(str(font_path),30) if font_path.exists() else ImageFont.load_default()
    colors={(0,1):(215,65,65),(0,-1):(105,30,45),(1,1):(65,205,90),(1,-1):(35,85,45),(2,1):(65,125,240),(2,-1):(145,95,185)}
    groups={}
    for face in mesh.indices:
        normal=mesh.normals[face].mean(0);axis=int(np.argmax(np.abs(normal)));sign=1 if normal[axis]>0 else -1
        uv=mesh.uvs[face];points=[(float(u*(size-1)),float((1-v)*(size-1))) for u,v in uv]
        draw.polygon(points,fill=(*colors[(axis,sign)],255));groups.setdefault((axis,sign),[]).extend(points)
    for (axis,sign),points in groups.items():
        points=np.array(points);lo=points.min(0);hi=points.max(0);cx,cy=(lo+hi)/2
        label=name.upper()+' '+('+' if sign>0 else '-')+'XYZ'[axis]
        draw.text((cx,cy-22),label,font=font,anchor='mm',fill='white',stroke_width=1,stroke_fill='black')
        draw.text((cx,cy+18),'U RIGHT / V UP',font=ImageFont.truetype(str(font_path),18) if font_path.exists() else font,anchor='mm',fill='white')
    for i in range(0,size,64):draw.line((i,0,i,size-1),fill=(235,235,235,255),width=1);draw.line((0,i,size-1,i),fill=(235,235,235,255),width=1)
    draw.rectangle((2,2,size-3,size-3),outline='yellow',width=5)
    image.save(path)

def build():
    now=datetime.now().strftime('%Y%m%d_%H%M%S');out=ROOT/'artifacts'/('test_model_ingame_'+now);out.mkdir(parents=True)
    copied=out/'source';copied.mkdir();shutil.copy2(SOURCE,copied/'test_model.obj')
    scene=Scene();nodes=scene.import_obj(copied/'test_model.obj');parts={n.name.split(' [')[0]:n for n in nodes}
    assert set(parts)=={'body','turrent','gun'},set(parts)
    original={n.uuid:scene.meshes[n.mesh_id].positions.copy() for n in nodes}
    for name,node in parts.items():
        path=copied/(name+'_axis_uv.png');texture(scene.meshes[node.mesh_id],name,path)
        node.settings['material_maps']={'am':str(path)}
        node.settings['material_settings']={'normal_encoding':'ga','roughness':.9,'metallic':0,'alpha_test':False}
    # Split two existing bottom-face triangles into Chassis; do not add, scale or duplicate source geometry.
    body=parts['body'];mesh=scene.meshes[body.mesh_id];bottom=np.array([mesh.normals[face].mean(0)[1]<-.9 for face in mesh.indices])
    assert int(bottom.sum())==2
    lower=copy.deepcopy(mesh);lower.id=uid();lower.name='body_bottom_chassis';lower.indices=mesh.indices[bottom].copy();mesh.indices=mesh.indices[~bottom].copy()
    scene.meshes[lower.id]=lower;lower_node=Node('body_bottom_chassis',mesh_id=lower.id,settings=copy.deepcopy(body.settings));scene.nodes[lower_node.uuid]=lower_node
    chassis=scene.add_empty('Chassis');chassis.role='chassis'
    hull=scene.add_empty('Hull');hull.role='hull';scene.reparent(body.uuid,hull.uuid,True);scene.reparent(lower_node.uuid,chassis.uuid,True)
    turret=create_axis_empty(scene,'Y',[0,1.014779,0]);bind_rotation_pivot(scene,[parts['turrent'].uuid,turret.uuid],turret.uuid,'turret')
    gun=create_axis_empty(scene,'X',[0,(1.181175+1.365012)/2,.527593]);scene.reparent(gun.uuid,turret.uuid,True)
    bind_rotation_pivot(scene,[parts['gun'].uuid,gun.uuid],gun.uuid,'gun')
    muzzle=scene.add_empty('Muzzle');muzzle.role='muzzle';muzzle.position=[0,(1.181175+1.365012)/2,3.440374];scene.reparent(muzzle.uuid,gun.uuid,True)
    scene.settings['vehicle']={'name':'Workshop_AxisProbe','nation':'china','display_name':'Workshop Axis UV Probe'}
    scene.save(out/'test_model.wotproj')
    name='Workshop_AxisProbe_'+now;candidate=export_scene_candidate(scene,out/'resources',name,pack=False,resource_nation='chinese',geometry=False)
    resource=out/'resources'/'staging'/'res';base='vehicles/chinese/'+name+'/normal/lod0'
    plan=component_plan(scene);models,_=bind_scene(scene,plan,resource,base,candidate)
    source=ClientSources(CLIENT);definition=source.xml(DEFINITION)
    sections={'chassis':definition.find('chassis')[0],'hull':definition.find('hull'),'turret':definition.find('turrets0')[0]}
    sections['gun']=sections['turret'].find('guns')[0]
    # Retain the known-working chassis skeleton/wheel nodes, only replace its drawing geometry.
    old_chassis_model=source.xml(sections['chassis'].findtext('models/undamaged'))
    visual_path=old_chassis_model.findtext('nodefullVisual') or old_chassis_model.findtext('nodelessVisual')
    assert visual_path
    visual_raw,_=source.read(visual_path+'.visual_processed')
    from .native import parse_xml
    old_visual=parse_xml(visual_raw)
    generated_path=resource/models['chassis'].replace('.model','.visual_processed');generated=ET.parse(generated_path).getroot()
    old_root=copy.deepcopy(old_visual.find('node'));assert old_root is not None
    for node in old_root.iter('node'):
        if node.findtext('identifier')=='V':
            transform=node.find('transform')
            if transform is None:transform=ET.SubElement(node,'transform')
            transform.clear()
            for index,row in enumerate(('1 0 0','0 1 0','0 0 1','0 0 0')):ET.SubElement(transform,'row'+str(index)).text=row
    generated.remove(generated.find('node'));generated.insert(0,old_root)
    generated_path.write_bytes(ET.tostring(generated,encoding='utf-8',xml_declaration=True))
    for role,section in sections.items():
        for state in ('undamaged','destroyed','exploded'):_set(section,'models/'+state,models[role])
    _set(sections['chassis'],'hullPosition','0 0 0')
    _set(sections['hull'],'turretPositions/turret','0 1.014779 0')
    _set(sections['turret'],'gunPosition','0 '+str(gun.position[1])+' '+str(gun.position[2]))
    # No multiGun protocol or effects-list mutation for this single-gun test.
    for tag in ('multiGun','secondaryGuns'):
        for element in list(sections['turret'].findall(tag)):sections['turret'].remove(element)
    for element in list(sections['gun'].findall('multiGunEffects')):sections['gun'].remove(element)
    # No new collision or gameplay settings: explicitly inherit this car slot's existing data.
    stage=out/'deploy';target=stage/DEFINITION;target.parent.mkdir(parents=True);target.write_bytes(serialize_xml(definition))
    shutil.copytree(resource/'vehicles',stage/'vehicles')
    readback={};total=0
    for role,model in models.items():
        s=Scene();imported=import_static_model(s,stage/model)
        triangles=sum(len(s.meshes[n.mesh_id].indices) for n in imported);total+=triangles
        assert not any(n.settings['missing_textures'] for n in imported)
        readback[role]={'meshes':len(imported),'triangles':triangles}
    assert total==36,total
    xml_raw=target.read_bytes();ET.fromstring(xml_raw)
    report={'schema':'tank_workshop.ingame_probe.v1','out':str(out),'client':str(CLIENT),'version':VERSION,
            'source':str(SOURCE),'source_sha256':sha(SOURCE.read_bytes()),'source_mtl_received':False,
            'resource_base':'vehicles/chinese/'+name,'vehicle_slot':'china:Cn99A','models':models,'readback':readback,'triangles':total,
            'coordinate_system':'source unchanged: X right, Y up, +Z barrel forward','scale':1,
            'turret_world_pivot':[0,1.014779,0],'gun_world_pivot':scene.world_matrix(gun.uuid)[:3,3].tolist(),
            'game_tested':False,'deployed':False,'collision':'existing Cn99A inherited; not aligned to this mesh',
            'files':[{'relative':p.relative_to(stage).as_posix(),'sha256':sha(p.read_bytes()),'bytes':p.stat().st_size} for p in stage.rglob('*') if p.is_file()]}
    (out/'probe.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'out':str(out),'triangles':total,'parts':readback,'game_tested':False},ensure_ascii=False))
    return out

def deploy(out):
    raise ValueError('This replacement-style probe is deprecated: testing must be deployed via a new vehicle project, independent name and new registration ID.')
    out=Path(out).resolve();manifest=out/'probe.json';report=json.loads(manifest.read_text(encoding='utf-8'))
    assert report['client']==str(CLIENT) and not report['deployed']
    stage=out/'deploy';live=CLIENT/'res_mods'/VERSION;backup=out/'backup';backup.mkdir()
    changes=[]
    for row in report['files']:
        src=stage/row['relative'];dest=live/row['relative']
        assert sha(src.read_bytes())==row['sha256']
        old=dest.read_bytes() if dest.exists() else None
        if old is not None:
            saved=backup/row['relative'];saved.parent.mkdir(parents=True,exist_ok=True);saved.write_bytes(old)
        changes.append({**row,'existed':old is not None,'before_sha256':sha(old) if old is not None else None})
    caches=[]
    for path in (CLIENT/'data.wgpdc',):
        if path.exists():
            saved=backup/'cache'/path.name;saved.parent.mkdir(exist_ok=True);saved.write_bytes(path.read_bytes())
            caches.append({'path':str(path),'backup':str(saved),'sha256':sha(path.read_bytes())})
    report.update(files=changes,caches=caches,deployed=False)
    manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    for row in changes:
        src=stage/row['relative'];dest=live/row['relative'];dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(src.read_bytes())
        assert sha(dest.read_bytes())==row['sha256']
    for cache in caches:
        path=Path(cache['path']).resolve();assert path==CLIENT/'data.wgpdc';path.unlink()
    report['deployed']=True;report['deployed_at']=datetime.now().isoformat();manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'deployed':True,'out':str(out),'vehicle_slot':'china:Cn99A','files':len(changes),'cache_invalidated':len(caches)},ensure_ascii=False))

def rollback(out):
    out=Path(out).resolve();manifest=out/'probe.json';report=json.loads(manifest.read_text(encoding='utf-8'));live=CLIENT/'res_mods'/VERSION
    assert report['deployed']
    # Preflight all hashes before restoring anything. Refuse to overwrite subsequent user edits.
    for row in report['files']:
        path=(live/row['relative']).resolve();assert path.is_relative_to(live.resolve())
        assert path.is_file() and sha(path.read_bytes())==row['sha256'],str(path)+' changed since test deployment'
    for row in report['files']:
        path=(live/row['relative']).resolve()
        if row['existed']:
            raw=(out/'backup'/row['relative']).read_bytes();assert sha(raw)==row['before_sha256'];path.write_bytes(raw)
        else:
            assert path.is_relative_to(live.resolve()/report['resource_base']);path.unlink()
    cache=(CLIENT/'data.wgpdc').resolve()
    if cache.exists():assert cache==CLIENT/'data.wgpdc';cache.unlink()
    report['deployed']=False;report['rolled_back_at']=datetime.now().isoformat();manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('Restored original Cn99A definition; removed only test resource files; cache will rebuild.')

def main():
    ap=argparse.ArgumentParser();ap.add_argument('action',choices=('build','deploy','rollback'));ap.add_argument('--out');args=ap.parse_args()
    if args.action=='build':build()
    else:
        if not args.out:ap.error('--out required')
        (deploy if args.action=='deploy' else rollback)(args.out)

if __name__=='__main__':main()
