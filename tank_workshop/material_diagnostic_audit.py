"""Real GUI click acceptance for the vehicle-load diagnostics and material preview."""
import sys,json,traceback
from pathlib import Path
from PySide6.QtWidgets import QApplication,QPushButton
from PySide6.QtCore import QTimer,Qt
from PySide6.QtTest import QTest
from .viewport import configure_gl
from .app import Window,ROOT

def main():
    run=ROOT/'artifacts'/'new_vehicle_gui_20261113_192430'
    validation=sorted(run.glob('repair_*/repair_validation.json'))[-1]
    out=validation.parent;project=next(out.glob('*.wotproj'))
    configure_gl();app=QApplication([]);w=Window();w.resize(1600,1000);w.show()
    result={'passed':False,'project':str(project)}
    def finish():
        try:
            dialog=w._load_diagnostics_dialog
            assert not any(f.status=='fail' for f in dialog.findings)
            result.update(passed=True,button_clicked=True,failures=0,findings=len(dialog.findings),shader_error=w.viewport.shader_error)
            assert not w.viewport.shader_error
            dialog.grab().save(str(out/'gui_load_diagnostics.png'));dialog.close()
            w.tabs.setCurrentIndex(3);w.viewport.grabFramebuffer();w.grab().save(str(out/'gui_material_panel.png'))
        except Exception:result['passed']=False;result['error']=traceback.format_exc()
        (out/'gui_diagnostic_acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(result,ensure_ascii=False));w.force_close=True;w.close();app.exit(0 if result['passed'] else 1)
    def click():
        try:
            w.open_project(str(project));w.tabs.setCurrentIndex(5);w.viewport.frame_all();w.viewport.grabFramebuffer()
            assert w.export_normal_rule.currentData()==-1
            w.export_normal_rule.setCurrentIndex(w.export_normal_rule.findData(1));assert w.scene.settings['export_normal_sign']==1
            w.export_normal_rule.setCurrentIndex(w.export_normal_rule.findData(-1));assert w.scene.settings['export_normal_sign']==-1
            saved=out/'gui_rule_roundtrip.wotproj';w.scene.save(saved)
            from .core import Scene
            assert Scene.load(saved).settings['export_normal_sign']==-1
            result['normal_rule_toggle_and_save']=True
            w.tabs.widget(5).ensureWidgetVisible(w.export_normal_rule);app.processEvents();w.grab().save(str(out/'gui_export_normal_rule.png'))
            button=w.findChild(QPushButton,'load_diagnostics_button');assert button is not None
            w.tabs.widget(5).ensureWidgetVisible(button);app.processEvents()
            QTest.mouseClick(button,Qt.MouseButton.LeftButton)
            assert hasattr(w,'_load_diagnostics_dialog')
            QTimer.singleShot(250,finish)
        except Exception:
            result['error']=traceback.format_exc();(out/'gui_diagnostic_acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(result));w.force_close=True;w.close();app.exit(1)
    QTimer.singleShot(300,click);return app.exec()
if __name__=='__main__':sys.exit(main())
