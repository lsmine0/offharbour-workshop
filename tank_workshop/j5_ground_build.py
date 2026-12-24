"""Build J-5 as a ground-only, four-wheel Chinese tier-X tank destroyer."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import numpy as np
from . import assembly_export as ae
from .core import Scene,set_matrix
from .exporter import pack_wotmod,pack_primitives_sections
from .native import parse_xml,read_sections
from .pitch_limits import absolute_pitch_limits,apply_pitch_limits
from .vehicles import ClientSources,_set,serialize_xml
from .z10me_wheeled import chassis_xml,node,vector

NAME='Ch_J5Ground'
HOST='Ch38_WZ113G_FT'
CHINA='scripts/item_defs/vehicles/china/'
DONOR='scripts/item_defs/vehicles/france/F107_Hotchkiss_EBR.xml'


def wheel_specs(scene):
    result=[]
    for wheel in scene.settings['j5_ground']['wheels']:
        label='WD_'+('L' if wheel['side']=='left' else 'R')+('0' if wheel['axle']=='rear' else '1')
        result.append((label,[wheel['node']],np.asarray(wheel['hub'],dtype=float),wheel['radius'],wheel['width']))
    result.sort(key=lambda item:('WD_L0','WD_R0','WD_L1','WD_R1').index(item[0]))
    if [w[0] for w in result]!=['WD_L0','WD_R0','WD_L1','WD_R1']:
        raise ValueError('Expected four unique bilateral two-axle wheel slots')
    return result


def regenerate_chassis(scene,stage,base,manifest,wheels,offset):
    """Bind each unique wheel mesh to its own native scroll/steering node."""
    def local_sections(uids,origin):
        local=Scene();local.settings=scene.settings;local.meshes=scene.meshes
        for uid in uids:
            n=copy.deepcopy(scene.nodes[uid]);n.parent=None
            set_matrix(n,scene.world_matrix(uid));local.nodes[uid]=n
        return ae._sections_for(local,uids,origin)
    chassis=scene.settings['j5_ground']['chassis_node']
    wheel_uids={uid for _,uids,_,_,_ in wheels for uid in uids}
    fixed=[n.uuid for n in scene.nodes.values() if n.mesh_id and chassis in ae._ancestors(scene,n.uuid) and n.uuid not in wheel_uids]
    # A chassis containing only wheels still needs an empty root geometry stream.
    if fixed:
        sections,points,count=local_sections(fixed,-offset)
    else:
        sections,points,count={},[],0
    visual=ET.Element('root');root=ae._nodes(visual,'x',[('V',offset)])
    def mats(uids):return [ae._material_from_candidate(stage,base,uid,manifest,'chassis') for uid in uids]
    if fixed:ae._render_sets(visual,count,'chassis',mats(fixed))
    for label,uids,center,radius,width in wheels:
        node(root,'Contact_'+label,center+offset-[0.,radius,0.])
        holder=root.findall('node')[-1];node(holder,label,[0.,radius,0.])
        raw,verts,count=local_sections(uids,center)
        prefix=label+'.';sections.update((prefix+k,v) for k,v in raw.items())
        ae._render_sets(visual,count,'chassis',mats(uids),node=label,vertices=prefix+'vertices',indices=prefix+'indices')
        points.extend(p+center+offset for p in verts)
    ae._write_model(stage,base,'Chassis',visual,sections,points)


def flip_obj_uv(models):
    changed=0
    for path in models.glob('*.primitives_processed'):
        sections=read_sections(path.read_bytes())
        for name,data in list(sections.items()):
            if not name.endswith('vertices'):continue
            n=int.from_bytes(data[132:136],'little')
            if not data.startswith(b'BPVTxyznuvtb') or len(data)!=136+32*n:
                raise ValueError('Unexpected native OBJ vertex layout')
            raw=bytearray(data)
            # DDS top-left origin, OBJ bottom-left; retain the proven Z-10ME parity fix.
            uv=np.ndarray((n,),dtype='<f4',buffer=raw,offset=156,strides=(32,));uv[:]=-uv
            bitangent=np.ndarray((n,3),dtype='u1',buffer=raw,offset=164,strides=(32,1))
            bitangent[:]=np.where(bitangent==127,127,255-bitangent)
            sections[name]=bytes(raw);changed+=n
        path.write_bytes(pack_primitives_sections(sections))
    return changed


def verify_build(stage,scene,wheels):
    vehicle=ET.parse(stage/CHINA/(NAME+'.xml')).getroot()
    chassis=vehicle.find('chassis/*');turret=vehicle.find('turrets0/*');gun=turret.find('guns/*')
    actual=chassis.findall('wheels/wheel')
    assert len(actual)==4
    assert sorted(int(w.findtext('index')) for w in actual)==[0,1,2,3]
    assert {w.findtext('name') for w in actual}=={w[0] for w in wheels}
    assert len({tuple(np.array(w.findtext('wheelPos').split(), dtype=float)) for w in actual})==4
    assert len(chassis.findall('groundNodes/node'))==4
    assert absolute_pitch_limits(gun)['min_pitch']==absolute_pitch_limits(gun)['max_pitch']==0.
    assert [float(v) for v in gun.findtext('turretYawLimits').split()]==[0.,0.]
    expected_runtime={'mod_zzzzz_j5_throttle.pyc','mod_zzzzzz_j5_pitch.pyc','mod_zzzzzz_j5_aim_assist.pyc','mod_zzzzzzzzz_j5_render_pivot.pyc'}
    assert not list(stage.rglob('*.py'))
    assert all(path.name in expected_runtime for path in stage.rglob('*.pyc'))
    base=stage/'vehicles/chinese'/NAME/'normal/lod0'
    gunmodel=stage/gun.findtext('models/undamaged')
    visual=ET.parse(gunmodel.with_suffix('.visual_processed')).getroot()
    muzzle=next(n for n in visual.iter('node') if n.findtext('identifier')=='HP_gunFire')
    fire=np.array(muzzle.findtext('transform/row3').split(), dtype=float)
    gunpos=scene.world_matrix(scene.settings['j5_ground']['gun_node'])[:3,3]
    marker=scene.world_matrix(scene.settings['j5_ground']['muzzle_node'])[:3,3]
    np.testing.assert_allclose(fire+gunpos,marker,atol=1e-7)
    return {'wheels':4,'axles':2,'unique_contacts':4,'yaw_degrees':[0.,0.],
            'pitch_degrees':[0.,0.],'muzzle_world':marker.tolist(),
            'flight_runtime':False,'game_tested':False,'native_wheel_nodes':True}


def build(project,output,client='H:/WOT_DEV'):
    output=Path(output)
    if output.exists():raise ValueError('Build output must be a new directory')
    scene=Scene.load(project)
    if not scene.settings.get('j5_ground'):raise ValueError('Prepare J-5 ground scene first')
    wheels=wheel_specs(scene)
    offset=np.array([0.,max(float(r-p[1]) for _,_,p,r,_ in wheels),0.])
    sources=ClientSources(client)
    with sources.batch():
        report=ae.export_bound_vehicle(scene,sources,'china',HOST,NAME,output,
            display_name='J-5',level=10,vehicle_class='AT-SPG',price=6100000)
        stage=output/'staging/res';base='vehicles/chinese/'+NAME
        manifest=json.loads((output/'candidate_manifest.json').read_text(encoding='utf-8'))
        regenerate_chassis(scene,stage,base,manifest,wheels,offset)
        vertices=flip_obj_uv(stage/base/'normal/lod0')
        path=stage/CHINA/(NAME+'.xml');vehicle=ET.parse(path).getroot()
        chassis_xml(vehicle,sources.xml(DONOR),wheels,offset)
        chassis=vehicle.find('chassis/*');turret=vehicle.find('turrets0/*');gun=turret.find('guns/*')
        FORWARD_KMH, REVERSE_KMH = .85 * 340.294 * 3.6, 20.
        _set(vehicle.find('speedLimits'),'forward',FORWARD_KMH)
        _set(vehicle.find('speedLimits'),'backward',REVERSE_KMH)
        for engine in vehicle.findall('physics/detailed/engines/*'):
            _set(engine,'smplFwMaxSpeed',FORWARD_KMH / 3.6)
            _set(engine,'smplBkMaxSpeed',REVERSE_KMH / 3.6)
            _set(engine,'smplEnginePower',60000.)
        _set(gun,'turretYawLimits','0 0');apply_pitch_limits(gun,(0.,0.))
        # Donor TD's armor/engine/gun remain native; only chassis contacts become wheeled.
        _set(chassis,'drivingWheels','WD_L0 WD_L1')
        path.write_bytes(serialize_xml(vehicle))
        lp=stage/CHINA/'list.xml';listing=ET.parse(lp).getroot();entry=listing.find(NAME)
        for key in ('userString','shortUserString','description'):_set(entry,key,'J-5')
        tags=[tag for tag in entry.findtext('tags').split() if tag not in ('role_ATSPG_assault','role_ATSPG_sniper')]
        _set(entry,'tags',' '.join(dict.fromkeys(tags+['role_ATSPG_sniper','wheeledVehicle'])))
        lp.write_bytes(serialize_xml(listing))
        from .j5_canopy import patch_staging
        report['canopy']=patch_staging(scene,stage,NAME)
        from .j5_pitch_build import stage_runtime
        roll_runtime=stage_runtime(scene,vehicle,stage,output/'generated_roll',nation='china',host=HOST,name=NAME)
        if roll_runtime is not None:
            report['roll_runtime']=roll_runtime
        proof=verify_build(stage,scene,wheels)
    import subprocess
    from .tap import PY27
    runtime_dir=stage/'scripts/client/gui/mods'
    runtime_dir.mkdir(parents=True,exist_ok=True)
    runtime_path=runtime_dir/'mod_zzzzz_j5_throttle.pyc'
    subprocess.run([str(PY27),'-c','import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],"scripts/client/gui/mods/mod_zzzzz_j5_throttle.py",doraise=True)',str(Path(__file__).with_name('j5_throttle.py').resolve()),str(runtime_path.resolve())],check=True)
    report['throttle']={'minimum_percent':-10,'maximum_percent':100,'change_percentage_points_per_second':10,'flight_axes':False}
    package=pack_wotmod(output/'staging',output/(NAME+'_fourwheel.wotmod'),
        {'id':'tank_workshop.ch_j5_ground','name':'J-5 Ground TD','description':'Chinese tier X ground-only four-wheel TD; fixed yaw and pitch; no flight runtime'})
    report.update(verification=proof,package=package,flight=False,
        wheel_centers=[{'name':label,'center':(p+offset).tolist(),'radius':r,'width':width} for label,_,p,r,width in wheels],
        hull_offset=offset.tolist(),obj_uv_vertices_fixed=vertices,host=HOST,
        collision='inherited WZ-113G FT donor collision; native four-wheel contacts',
        deployment_ready=True,game_tested=False)
    (output/'j5_ground_build.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('project',type=Path);parser.add_argument('output',type=Path)
    parser.add_argument('--client',default='H:/WOT_DEV');args=parser.parse_args()
    result=build(args.project,args.output,args.client);print(json.dumps(result['package'],ensure_ascii=False))
