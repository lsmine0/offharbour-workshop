"""GUI native-parts swap-gun acceptance: IS-7 + Object 261 180 mm."""
from pathlib import Path
from datetime import datetime
import json,traceback,hashlib
from unittest.mock import patch
from PySide6.QtCore import QTimer,Qt
from PySide6.QtWidgets import QApplication,QMessageBox
from PySide6.QtTest import QTest
from .app import Window,ROOT
from .startup_wizard import StartupWizard
from .component_library import ComponentLibraryDialog
from .viewport import configure_gl


def main():
    configure_gl();app=QApplication([]);app.setQuitOnLastWindowClosed(False)
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S');run=ROOT/'artifacts'/('IS7_180_gui_'+stamp);run.mkdir()
    name='Workshop_IS7_180_'+stamp;window=Window();wizard=StartupWizard(window,prepare_base=window.prepare_wizard_base);wizard._defaults['name']=name;wizard.show()
    result={'passed':False,'internal_name':name,'display_name':'IS-7 180','run':str(run)}
    def click(button):QTest.mouseClick(button,Qt.MouseButton.LeftButton);app.processEvents()
    def check_roles(library,roles):
        for index in range(library.tree.topLevelItemCount()):
            item=library.tree.topLevelItem(index);part=item.data(0,Qt.ItemDataRole.UserRole)
            item.setCheckState(0,Qt.CheckState.Checked if part['role'] in roles else Qt.CheckState.Unchecked)
    def run_gui():
        try:
            click(wizard.new_button);wizard.display_name_edit.setText('IS-7 180');wizard.level_spin.setValue(10);wizard.nation_combo.setText('ussr');wizard.class_combo.setText('heavyTank')
            wizard.grab().save(str(run/'01_vehicle_identity.png'));click(wizard.next_button);assert wizard.prepared_base
            click(wizard.source_combine_button);click(wizard.next_button);click(wizard.turret_single_button);click(wizard.next_button)
            payload=wizard.result_payload();payload['native_source']=True
            sources=window.wizard_sources();library=ComponentLibraryDialog(window,sources,initial_nation='ussr',initial_vehicle='R45_IS-7');library.show();app.processEvents()
            assert library.native_source.isChecked();check_roles(library,{'chassis','hull','turret'});click(library.add_button)
            library.vehicle_combo.setCurrentIndex(library.vehicle_combo.findText('R52_Object_261'));app.processEvents();check_roles(library,{'gun'});click(library.add_button)
            assert len(library.staged_parts)==4
            library.grab().save(str(run/'02_IS7_Object261_parts.png'));click(library.import_button)
            parts=library.selected_parts;assert {p['label'] for p in parts if p['role']=='gun'}=={'_180mm_B_1_P'}
            assert window.apply_startup_payload(payload,parts=parts)
            assert window.host_vehicle.currentText()=='R45_IS-7'
            assert window.scene.settings['native_parts']==parts
            window.show();app.processEvents();window.viewport.frame_all();window.viewport.grabFramebuffer();window.grab().save(str(run/'03_native_preview_editor.png'))
            assert not window.viewport.shader_error
            # Execute the GUI export handler itself; only automate filesystem-dialog
            # selection and the final informational acknowledgement.
            with patch('tank_workshop.app.QFileDialog.getExistingDirectory',return_value=str(run)),patch.object(QMessageBox,'information',return_value=QMessageBox.StandardButton.Ok):
                window.export_tap()
            record=window.scene.settings['last_export'];assert Path(record['wotmod']).is_file()
            project=run/(name+'.wotproj');window.scene.save(project)
            manifest=json.loads(Path(record['native_manifest']).read_text(encoding='utf-8'))
            tap=json.loads((run/name/'tap_manifest.json').read_text(encoding='utf-8'))
            from .native_assembly import _signature
            from .native import parse_xml
            import copy,zipfile
            prefix='scripts/item_defs/vehicles/ussr/'
            original=sources.xml(prefix+'R45_IS-7.xml');candidate=parse_xml((Path(record['resource'])/(prefix+name+'.xml')).read_bytes(),item_defs=True)
            assert candidate.findtext('hull/maxHealth')==original.findtext('hull/maxHealth')
            for tag in ('hull','engines','radios','fuelTanks'):assert _signature(candidate.find(tag))==_signature(original.find(tag)),tag
            orig_ch=list(original.find('chassis'));new_ch=list(candidate.find('chassis'));assert len(orig_ch)==len(new_ch)==1
            a=copy.deepcopy(orig_ch[0]);b=copy.deepcopy(new_ch[0]);a.tag=b.tag='chassis';assert _signature(a)==_signature(b)
            a=copy.deepcopy(original.find('turrets0')[0]);b=copy.deepcopy(candidate.find('turrets0')[0]);a.tag=b.tag='turret';a.remove(a.find('guns'));b.remove(b.find('guns'));assert _signature(a)==_signature(b)
            target_gun=candidate.find('turrets0')[0].find('guns')[0];assert target_gun.tag=='_180mm_B_1_P'
            assert _signature(target_gun.find('pitchLimits'))==_signature(original.find('turrets0')[0].find('guns')[0].find('pitchLimits'))
            listing=parse_xml((Path(record['resource'])/(prefix+'list.xml')).read_bytes(),item_defs=True);entry=listing.find(name);assert entry.findtext('level')=='10';assert entry.findtext('userString')=='IS-7 180';assert 'secret' in entry.findtext('tags').split()
            with zipfile.ZipFile(record['wotmod']) as archive:assert not any(p.endswith(('.model','.visual_processed','.primitives_processed','.dds')) for p in archive.namelist())
            result['only_gun_difference_verified']=True
            result.update(passed=True,project=str(project),values=window.vehicle_values(),vehicle_id=manifest['vehicle_id'],all_existing_registration_entries_unchanged=manifest['original_listing_stable'] and manifest['original_registries_stable'],wotmod=manifest['wotmod'],prerequisites=tap['prerequisites'],parts=parts,prepared_base=window.scene.settings['prepared_base'],export=record,preview_notes=window.scene.settings.get('native_preview_notes',[]),wotmod_sha256=hashlib.sha256(Path(record['wotmod']).read_bytes()).hexdigest())
        except Exception:result['error']=traceback.format_exc()
        (run/'gui_acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(result,ensure_ascii=False));window.force_close=True;wizard.close();window.close();app.exit(0 if result['passed'] else 1)
    QTimer.singleShot(250,run_gui);return app.exec()
if __name__=='__main__':raise SystemExit(main())
