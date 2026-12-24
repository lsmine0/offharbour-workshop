"""Actual-click acceptance of startup -> base preparation -> OBJ -> 3D."""
import json,traceback
from datetime import datetime
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer,Qt
from PySide6.QtTest import QTest
from .app import Window,ROOT
from .viewport import configure_gl
from .startup_wizard import StartupWizard

def main():
    configure_gl();app=QApplication([]);app.setStyle('Fusion')
    out=ROOT/'artifacts'/('linear_startup_'+datetime.now().strftime('%Y%m%d_%H%M%S'));out.mkdir()
    window=Window();wizard=StartupWizard(window,prepare_base=window.prepare_wizard_base);wizard.show()
    result={'passed':False,'editor_hidden_before_finish':True}
    def click(button):QTest.mouseClick(button,Qt.MouseButton.LeftButton);app.processEvents()
    def run():
        try:
            assert not window.isVisible()
            assert wizard.stack.currentWidget() is wizard.start_page
            assert not wizard.navigation.isVisible()
            wizard.grab().save(str(out/'01_start_two_options.png'))
            click(wizard.new_button)
            wizard.display_name_edit.setText('Linear flow test tank');wizard.nation_combo.setText('uk');wizard.class_combo.setText('mediumTank');wizard.level_spin.setValue(5)
            wizard.grab().save(str(out/'02_vehicle_identity.png'));click(wizard.next_button)
            assert wizard.prepared_base['status']=='prepared',wizard.error_label.text()
            assert wizard.prepared_base['exact_match']
            wizard.grab().save(str(out/'03_model_source.png'));click(wizard.source_obj_button);click(wizard.next_button)
            wizard.grab().save(str(out/'04_turret_mode.png'));click(wizard.turret_single_button)
            assert not window.isVisible();click(wizard.next_button)
            payload=wizard.result_payload();assert payload['source']=='obj' and payload['turret_mode']=='single'
            obj=Path(r'C:\Users\Asus\.dsh\attachments\v1\files\4e\4e0722a61e931569d5c66a08a63bc61f4598589c2d4cea2c4be72b59ada362fb\test_model.obj')
            assert window.apply_startup_payload(payload,obj_path=str(obj))
            assert sum(len(m.indices) for m in window.scene.meshes.values())==36
            roles=[n.role for n in window.scene.nodes.values()]
            assert all(roles.count(r)==1 for r in ('chassis','hull','turret','gun','muzzle'))
            window.scene.save(out/'linear_flow.wotproj')
            window.show();window.viewport.frame_all();app.processEvents();window.viewport.grabFramebuffer()
            assert not window.viewport.shader_error
            window.grab().save(str(out/'05_editor_binding.png'))
            # Multi-turret is a genuine hierarchy choice, not a decorative toggle.
            from .core import Scene
            multi=Scene();window.create_workflow_structure(multi,'multi',[])
            assert sum(n.role=='turret' for n in multi.nodes.values())==2
            from .component_library import list_vehicle_parts,ComponentLibraryDialog
            sources=window.wizard_sources();vehicle='Workshop_AxisProbe_20261113_192430'
            parts=list_vehicle_parts(sources,'uk',vehicle);assert {p['role'] for p in parts}=={'chassis','hull','turret','gun'}
            library=ComponentLibraryDialog(window,sources,initial_nation='uk',initial_vehicle=vehicle,single_vehicle=False);library.show();app.processEvents();library.select_all.setChecked(True);library.stage_checked_parts();assert len(library.staged_parts)==4;library.grab().save(str(out/'06_component_library.png'));library.accept();assert library.selected_parts
            combine=dict(payload,source='combine');assert window.apply_startup_payload(combine,parts=library.selected_parts)
            assert sum(len(m.indices) for m in window.scene.meshes.values())==36
            assert all(n.settings.get('preserve_native_normals') for n in window.scene.nodes.values() if n.mesh_id)
            window.viewport.grabFramebuffer();window.grab().save(str(out/'07_combined_editor.png'))
            result.update(passed=True,prepared_base=payload['prepared_base'],source='obj',triangles=36,multi_turret_hierarchy=True,existing_vehicle_combination=True,shader_error=window.viewport.shader_error)
        except Exception:result['error']=traceback.format_exc()
        (out/'acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps({'out':str(out),**result},ensure_ascii=False))
        window.force_close=True;wizard.close();window.close();app.exit(0 if result['passed'] else 1)
    QTimer.singleShot(200,run);return app.exec()
if __name__=='__main__':raise SystemExit(main())
