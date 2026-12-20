"""Read-only client + source audit: import, pivot replacement, four-model export and readback."""
from pathlib import Path
from datetime import datetime
import json
import numpy as np
from .core import Scene
from .presets import rig
from .pivots import create_axis_empty,bind_rotation_pivot
from .assembly_export import component_plan,export_bound_vehicle
from .native import import_static_model
from .vehicles import ClientSources
from .app import SAMPLE,ROOT

def main():
    out=ROOT/'artifacts'/('pivot_audit_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
    s=Scene();s.import_zip(SAMPLE)
    originals={uid:s.world_matrix(uid).copy() for uid in s.nodes}
    rig(s)
    assert all(np.allclose(s.world_matrix(uid),world) for uid,world in originals.items())
    first=component_plan(s)['barrels'][0]
    turret=s.nodes[first['turret']];gun=s.nodes[first['gun']]
    turret_mesh=next(n.uuid for n in s.nodes.values() if n.parent==turret.uuid and n.mesh_id)
    p=create_axis_empty(s,'Y',s.world_matrix(turret.uuid)[:3,3]+[0,.05,.03])
    bind_rotation_pivot(s,[turret_mesh,p.uuid],p.uuid,'turret')
    gun_mesh=next(n.uuid for n in s.nodes.values() if n.parent==gun.uuid and n.mesh_id)
    g=create_axis_empty(s,'X',s.world_matrix(gun.uuid)[:3,3]+[0,.02,-.04])
    bind_rotation_pivot(s,[gun_mesh,g.uuid],g.uuid,'gun')
    assert all(np.allclose(s.world_matrix(uid),world) for uid,world in originals.items())
    out.mkdir(parents=True);s.save(out/'Mark_V_pivots.wotproj')
    result=export_bound_vehicle(s,ClientSources(r'H:\WOT_DEV'),'uk','GB01_Medium_Mark_I','MarkV_Pivots',out/'candidate')
    plan=component_plan(s);res=out/'candidate'/'staging'/'res';origin=plan['origins']
    uids={'chassis':plan['objects']['chassis'],'turret':plan['objects']['turret'][plan['main_turret']],
          'gun':plan['objects']['gun'][plan['barrels'][0]['gun']]}
    extra=[]
    for b in plan['barrels'][1:]:
        if b['turret']!=plan['main_turret']:extra+=plan['objects']['turret'][b['turret']]
        extra+=plan['objects']['gun'][b['gun']]
    uids['hull']=plan['objects']['hull']+list(dict.fromkeys(extra))
    centers={'chassis':origin[plan['roots']['chassis']],'hull':origin[plan['roots']['hull']],
             'turret':origin[plan['main_turret']],'gun':origin[plan['barrels'][0]['gun']]}
    parts={};total=0;maximum=0.
    for role,model in result['models'].items():
        q=Scene();nodes=import_static_model(q,res/model);assert len(nodes)==len(uids[role])
        count=0
        for node,uid in zip(nodes,uids[role]):
            actual=q.meshes[node.mesh_id].positions+centers[role]
            mesh=s.meshes[s.nodes[uid].mesh_id];matrix=s.world_matrix(uid)
            expected=mesh.positions@matrix[:3,:3].T+matrix[:3,3]
            error=float(np.max(np.abs(expected-actual)));maximum=max(maximum,error)
            assert np.allclose(actual,expected,atol=2e-6), (role,uid,error)
            assert not node.settings['missing_textures'],node.settings['missing_textures']
            count+=len(q.meshes[node.mesh_id].indices)
        parts[role]={'meshes':len(nodes),'triangles':count};total+=count
    assert total==247289
    audit={'passed':True,'game_tested':False,'source':str(SAMPLE),'project':str(out/'Mark_V_pivots.wotproj'),
           'original_meshes':len(originals),'source_world_transforms_preserved':True,'pivot_replacements':{'turret':p.uuid,'gun':g.uuid},
           'parts':parts,'triangles':total,'max_position_error_m':maximum,'missing_textures':0,
           'package':result['package'],'pivot_mapping':result['pivot_mapping'],
           'limitations':result['warnings']}
    (out/'audit.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':True,'directory':str(out),'triangles':total,'max_position_error_m':maximum,'game_tested':False},ensure_ascii=False))

if __name__=='__main__':main()
