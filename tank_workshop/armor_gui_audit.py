"""Real Qt/OpenGL acceptance for appearance -> intro -> Havok armor editing."""
from pathlib import Path
import json,traceback
from PySide6.QtCore import QTimer,QPoint,Qt
from PySide6.QtWidgets import QApplication,QDialog,QPushButton
from PySide6.QtTest import QTest
from .viewport import configure_gl
from .app import Window
from .armor_editor import ArmorEditorDialog,ray_pick
from .core import Scene
from .design_workflow import review_summary


def main():
    output=Path(__file__).resolve().parent.parent/'artifacts'/'native_skin_preview_update';configure_gl();app=QApplication([]);app.setQuitOnLastWindowClosed(False)
    w=Window();w.open_project(str(output/'IS-7 180 armor-ready.wotproj'));w.show();result={'passed':False};failure=[]
    def fail(exc):
        failure.append(str(exc));result['error']=traceback.format_exc();(output/'linear_armor_gui_acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');w.force_close=True;app.exit(1)
    def edit():
        try:
            dialog=app.activeModalWidget();assert isinstance(dialog,ArmorEditorDialog),type(dialog)
            assert len(dialog.surfaces)==35;assert sum(len(s['indices']) for s in dialog.surfaces)==1205
            dialog.grab().save(str(output/'03_real_havok_armor.png'))
            view=dialog.viewport;hit=None
            for y in range(40,view.height()-30,12):
                for x in range(40,view.width()-30,12):
                    origin,direction=view.screen_ray(x,y);candidate=ray_pick(dialog.surfaces,origin,direction)
                    if candidate and candidate[0].startswith('hull:'):
                        hit=(x,y,candidate);break
                if hit:break
            assert hit,'No visible hull face for actual pointer selection'
            x,y,candidate=hit;QTest.mouseClick(view,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,QPoint(x,y));assert dialog.selected_faces=={candidate[:2]}
            dialog.thickness_spin.setValue(500);dialog.armor_type_combo.setCurrentIndex(1);QTest.mouseClick(dialog.apply_button,Qt.MouseButton.LeftButton);app.processEvents();dialog.grab().save(str(output/'04_selected_face_500mm_spaced.png'))
            result.update(selected_surface=candidate[0],selected_face=candidate[1],pointer=[x,y],thickness=500,armor_type='spaced',surface_count=35,triangles=1205)
            dialog.accept()
        except Exception as exc:fail(exc)
    def intro():
        try:
            dialog=app.activeModalWidget();assert isinstance(dialog,QDialog) and dialog.objectName()=='armor_stage_intro'
            dialog.grab().save(str(output/'02_design_intro.png'));enter=dialog.findChild(QPushButton,'armor_intro_enter');assert enter is not None;QTimer.singleShot(1800,edit);QTest.mouseClick(enter,Qt.MouseButton.LeftButton)
        except Exception as exc:fail(exc)
    def start():
        try:
            w.viewport.frame_all();app.processEvents();w.grab().save(str(output/'01_real_appearance_meshes.png'));QTimer.singleShot(700,intro);assert w.next_design_step()
            assert not failure;assert w.scene.settings['workflow_stage']=='armor_done';saved=output/'GUI audit armor edit.wotproj';w.scene.save(saved);again=Scene.load(saved);assert again.settings['armor_design']['overrides'][result['selected_surface']][str(result['selected_face'])]=={'thickness':500.,'armor_type':'spaced'}
            report=review_summary(w);assert not report['can_export'];result.update(passed=True,saved_project=str(saved),export_with_unwritten_armor_blocked=True,workflow_stage=w.scene.settings['workflow_stage']);(output/'linear_armor_gui_acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(result,ensure_ascii=False));w.force_close=True;w.close();app.quit()
        except Exception as exc:fail(exc)
    QTimer.singleShot(1500,start);status=app.exec();return 1 if failure else status
if __name__=='__main__':raise SystemExit(main())
