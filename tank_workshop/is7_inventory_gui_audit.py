"""Exercise the installed-mod audit GUI after the IS7/TAP integration."""
from pathlib import Path
import json
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from .app import Window,ROOT
from .viewport import configure_gl
from .core import Scene
from .vehicles import ClientSources
from .id_inventory_dialog import IDInventoryDialog


def main():
    run=ROOT/'artifacts'/'IS7_180_gui_20261113_214556';fix=run/'conflict_fix'
    acceptance=json.loads((run/'gui_acceptance.json').read_text(encoding='utf-8'))
    delivery=json.loads((fix/'delivery_manifest.json').read_text(encoding='utf-8'))
    project=Scene.load(acceptance['project'])
    project.settings['last_export']['wotmod']=delivery['wotmod']['path']
    project.settings['last_export']['compatibility_manifest']=str(fix/'delivery_manifest.json')
    project.settings['last_export']['installed_package']='H:/WOT_DEV/mods/2.3.1.2/zzz_Workshop_IS7_180_TAP_compatible.wotmod'
    saved=fix/'IS-7 180 compatible.wotproj';project.save(saved)
    configure_gl();app=QApplication([]);app.setQuitOnLastWindowClosed(False)
    w=Window();w.open_project(str(saved));w.show();app.processEvents()
    dialog=IDInventoryDialog(w,ClientSources('H:/WOT_DEV'));dialog.show();app.processEvents()
    assert not dialog.report['errors'] and not dialog.report['conflicts']
    assert not dialog.package_report['conflicts'] and not dialog.package_report['errors']
    dialog.filter_edit.setText('Workshop_IS7');app.processEvents();dialog.grab().save(str(fix/'04_installed_ID_inventory.png'))
    dialog.tabs.setCurrentIndex(2);app.processEvents();dialog.grab().save(str(fix/'05_package_path_conflicts_clear.png'))
    record={'passed':True,'project':str(saved),'id_counts':dialog.report['counts'],'paths':dialog.package_report,'filter':'Workshop_IS7','package_id':6224}
    (fix/'inventory_gui_acceptance.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(record,ensure_ascii=False))
    w.force_close=True;dialog.accept();w.close();return 0
if __name__=='__main__':raise SystemExit(main())
