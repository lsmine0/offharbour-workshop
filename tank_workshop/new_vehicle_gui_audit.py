"""Actual GUI New -> import -> rig -> save -> TAP single-package acceptance."""
import sys,json,copy,traceback
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
import numpy as np
from PySide6.QtWidgets import QApplication,QDialog,QFileDialog,QMessageBox,QPushButton
from PySide6.QtTest import QTest
from PySide6.QtCore import QTimer,Qt
from .app import Window,ROOT
from .viewport import configure_gl
from .new_vehicle_probe import SOURCE,make_axis_texture
from .core import Scene,Node,uid
from .pivots import create_axis_empty
from .native import import_static_model,read_xml
from .vehicles import ClientSources

def main():
    configure_gl();app=QApplication([]);w=Window();w.resize(1500,950);w.show()
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S');out=ROOT/'artifacts'/('new_vehicle_gui_'+stamp);out.mkdir(parents=True)
    values={'name':'Workshop_AxisProbe_'+stamp,'display_name':'Axis UV Test','nation':'uk','class':'mediumTank','level':'5','price':'1000','health':'1000'}
    result={'passed':False,'out':str(out),'game_tested':False}
    def fill_dialog():
        d=app.activeModalWidget();assert isinstance(d,QDialog)
        for key,value in values.items():d.fields[key].setText(value)
        d.grab().save(str(out/'01_new_vehicle.png'))
        QTest.mouseClick(d.findChild(QPushButton,'vehicle_create'),Qt.MouseButton.LeftButton)
    def run():
        try:
            QTimer.singleShot(100,fill_dialog);w.new()
            assert w.scene.settings['vehicle']==values and not w.scene.nodes
            w.import_file(str(SOURCE));parts={n.name.split(' [')[0]:n for n in w.scene.nodes.values()};assert set(parts)=={'body','turrent','gun'}
            before={uid:w.scene.meshes[n.mesh_id].positions.copy() for uid,n in w.scene.nodes.items()}
            tex=out/'axis_uv.png';make_axis_texture(tex)
            for n in parts.values():n.settings.update(preview_texture=str(tex),material_maps={'am':str(tex)},material_settings={'roughness':.8,'metallic':0,'alpha_test':False})
            body=parts['body'];mesh=w.scene.meshes[body.mesh_id]
            bottom=np.array([mesh.normals[f].mean(0)[1]<-.9 for f in mesh.indices]);assert int(bottom.sum())==2
            lower=copy.deepcopy(mesh);lower.id=uid();lower.name='body_bottom';lower.indices=mesh.indices[bottom].copy();mesh.indices=mesh.indices[~bottom].copy();w.scene.meshes[lower.id]=lower
            ch=Node('Chassis',role='chassis',mesh_id=lower.id,settings=copy.deepcopy(body.settings));w.scene.nodes[ch.uuid]=ch
            body.role='hull'
            turret=create_axis_empty(w.scene,'Y',[0,1.014779,0]);w.refresh();w.pick(parts['turrent'].uuid);w.pick(turret.uuid,extend=True);w.set_rotation_pivot('turret')
            gun=create_axis_empty(w.scene,'X',[0,1.2730935,.527593]);w.scene.reparent(gun.uuid,turret.uuid,True)
            w.refresh();w.pick(parts['gun'].uuid);w.pick(gun.uuid,extend=True);w.set_rotation_pivot('gun')
            muzzle=w.scene.add_empty('Muzzle');muzzle.role='muzzle';muzzle.position=[0,1.2730935,3.440374];w.scene.reparent(muzzle.uuid,gun.uuid,True)
            for obj_uid,positions in before.items():
                node=w.scene.nodes[obj_uid];m=w.scene.world_matrix(obj_uid);actual=w.scene.meshes[node.mesh_id].positions@m[:3,:3].T+m[:3,3]
                np.testing.assert_allclose(actual,positions,atol=1e-7)
            w.host_vehicle.setEditText('GB01_Medium_Mark_I');w.refresh();w.viewport.frame_all();w.viewport.grabFramebuffer();w.grab().save(str(out/'02_assembled.png'))
            w.project=out/(values['name']+'.wotproj');w.save();loaded=Scene.load(w.project);assert loaded.settings['vehicle']==values
            with patch.object(QFileDialog,'getExistingDirectory',return_value=str(out)),patch.object(QMessageBox,'information',return_value=QMessageBox.StandardButton.Ok):w.export_tap()
            export=out/values['name'];tap=json.loads((export/'tap_manifest.json').read_text(encoding='utf-8'))
            assert tap['mode']=='wotmod_only' and not tap['pyc'] and tap['res_mods'] is None
            assert len(list(export.rglob('*.wotmod')))==1 and not list(export.rglob('*.pyc'))
            resource=export/'data'/'staging'/'res';prefix='scripts/item_defs/vehicles/uk/'
            source=ClientSources(r'H:\WOT_DEV');baseline=source.xml(prefix+'list.xml',True);listing=read_xml(resource/(prefix+'list.xml'))
            def signature(e):return (e.tag,(e.text or '').strip(),tuple(sorted(e.attrib.items())),tuple(signature(c) for c in e))
            added=listing.find(values['name']);assert added is not None and 'secret' in added.findtext('tags').split()
            new_id=int(added.findtext('id'));assert new_id not in {int(n.findtext('id')) for n in baseline if n.find('id') is not None}
            listing.remove(added);assert signature(listing)==signature(baseline),'Existing vehicle entries changed'
            for kind in ('chassis','turrets','guns'):
                a=source.xml(prefix+'components/'+kind+'.xml',True);b=read_xml(resource/(prefix+'components/'+kind+'.xml'))
                additions=[n for n in b.find('ids') if a.find('ids/'+n.tag) is None]
                for n in additions:b.find('ids').remove(n)
                assert signature(a)==signature(b),kind+' baseline modified'
            definition=read_xml(resource/(prefix+values['name']+'.xml'));assert definition.find('turrets0')[0].find('multiGun') is None
            manifest=json.loads((export/'data'/'bound_vehicle_manifest.json').read_text(encoding='utf-8'));total=0;parts_report={}
            for role,ref in manifest['models'].items():
                s=Scene();nodes=import_static_model(s,resource/ref);count=sum(len(s.meshes[n.mesh_id].indices) for n in nodes);total+=count
                assert not any(n.settings['missing_textures'] for n in nodes)
                parts_report[role]={'triangles':count,'missing_textures':0}
            assert total==36
            result.update(passed=True,values=values,vehicle_id=new_id,source_triangles=36,readback_triangles=total,
                          all_existing_registration_entries_unchanged=True,new_dialog_used=True,import_ui_used=True,
                          bind_ui_used=True,save_ui_used=True,tap_export_ui_used=True,mode=tap['mode'],prerequisites=tap['prerequisites'],
                          wotmod=tap['wotmod'],project=str(w.project),parts=parts_report)
        except Exception:result['error']=traceback.format_exc()
        (out/'acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(result,ensure_ascii=False));w.force_close=True;w.close();app.exit(0 if result['passed'] else 1)
    QTimer.singleShot(300,run);return app.exec()
if __name__=='__main__':sys.exit(main())
