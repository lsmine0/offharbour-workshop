"""Export a separate native-resource texture comparison through the GUI handler."""
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
import json,zipfile
from PySide6.QtWidgets import QApplication
from .app import Window
from .viewport import configure_gl
from .core import Scene


def main():
    root=Path(__file__).resolve().parent.parent;source=root/'artifacts/native_skin_preview_update/IS-7 180 hit modules.wotproj';stamp=datetime.now().strftime('%Y%m%d_%H%M%S');output=root/'artifacts'/('IS7_texture_probe_'+stamp);output.mkdir()
    scene=Scene.load(source);original_design=scene.settings.get('armor_design',{});scene.settings['texture_probe_source_armor_design']=original_design;scene.settings['armor_design']={'schema':1,'overrides':{}}
    values=scene.settings['vehicle'];values.update(name='Workshop_IS7_Texture_'+stamp,display_name='IS-7 180 texture comparison');scene.settings['texture_probe_scope']='Original native collision retained; per-face armor edits saved separately, not applied in this texture-only probe.'
    configure_gl();app=QApplication([]);app.setQuitOnLastWindowClosed(False);w=Window();project=output/'texture_probe.wotproj';scene.save(project);w.open_project(str(project))
    with patch('tank_workshop.app.QFileDialog.getExistingDirectory',return_value=str(output)),patch('tank_workshop.app.QMessageBox.information'):
        w.export_tap()
    report=json.loads((output/values['name']/'tap_manifest.json').read_text(encoding='utf-8'));package=Path(report['wotmod']['path'])
    candidate=Path(report.get('standalone_candidate',report['wotmod'])['path'])
    with zipfile.ZipFile(candidate) as archive:
        rewritten=[n for n in archive.namelist() if n.lower().endswith(('.dds','.model','.visual_processed','.primitives_processed'))]
    assert not rewritten,rewritten
    result={'source_project':str(source),'project':str(project),'export_root':str(output),'name':values['name'],'display_name':values['display_name'],'package':str(package),'candidate':str(candidate),'rewritten_geometry_or_textures':rewritten,'original_armor_design_preserved':original_design,'compatibility':report['compatibility'],'vehicle_id':report['vehicle_id'],'scope':scene.settings['texture_probe_scope'],'game_visual_verified':False}
    (output/'probe_acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps({k:result[k] for k in ('export_root','package','name','vehicle_id','rewritten_geometry_or_textures')},ensure_ascii=False));w.force_close=True;w.close();return 0
if __name__=='__main__':raise SystemExit(main())
