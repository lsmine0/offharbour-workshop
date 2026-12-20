"""Transactional deployment for the already-reviewed IS7/TAP compatibility fix."""
from pathlib import Path
from datetime import datetime
import json,hashlib,shutil,zipfile,argparse
from .vehicles import ClientSources
from .id_inventory import scan_installed_ids
from .id_inventory_dialog import scan_package_paths

CLIENT=Path('H:/WOT_DEV').resolve()
RUN=Path(__file__).resolve().parent.parent/'artifacts'/'IS7_180_gui_20261113_214556'
ACTIVE=CLIENT/'mods'/'2.3.1.2'

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--rollback',action='store_true');args=parser.parse_args()
    manifest=RUN/'conflict_fix'/'compatibility_deployment.json'
    if args.rollback:
        report=json.loads(manifest.read_text(encoding='utf-8'));target=Path(report['target']).resolve()
        assert target.parent==ACTIVE.resolve() and target.name=='zzz_Workshop_IS7_180_TAP_compatible.wotmod'
        assert sha(target)==report['sha256']
        for old in report['old_packages']:
            original=Path(old['path']).resolve();backup=Path(old['backup']).resolve()
            assert original.parent==ACTIVE.resolve() and not original.exists() and sha(backup)==old['sha256']
        target.unlink()
        for old in report['old_packages']:shutil.copy2(old['backup'],old['path'])
        cache=(CLIENT/'data.wgpdc').resolve();assert cache==Path('H:/WOT_DEV/data.wgpdc').resolve()
        if cache.exists():
            saved=RUN/'conflict_fix'/'before_rollback_data.wgpdc';assert not saved.exists();shutil.copy2(cache,saved);assert sha(cache)==sha(saved);cache.unlink()
        report['rolled_back']=True;manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print('Compatibility archive removed; exact original two packages restored.');return
    assert not manifest.exists()
    delivery=json.loads((RUN/'conflict_fix'/'delivery_manifest.json').read_text(encoding='utf-8'));integration=delivery['compatibility']
    source=Path(integration['package']).resolve();assert sha(source)==integration['sha256']
    removed=[Path(p).resolve() for p in integration['installation']['disable']]
    assert {p.name for p in removed}=={'坦克扩展包_TankAddonPack_1.7.wotmod','zzz_Workshop_IS7_180_20261113_214556.wotmod'}
    assert all(p.parent==ACTIVE.resolve() and p.is_file() for p in removed)
    expected={Path(p['path']).resolve():p['sha256'] for p in integration['absorbed_packages']}
    expected[ACTIVE/'zzz_Workshop_IS7_180_20261113_214556.wotmod']=integration['candidate']['sha256']
    assert all(sha(p)==expected[p] for p in removed)
    target=ACTIVE/'zzz_Workshop_IS7_180_TAP_compatible.wotmod';assert not target.exists()
    # Review the proposed namespace and ID universe before changing the client.
    proposed=ClientSources(CLIENT);proposed.mods=[p for p in proposed.mods if p.resolve() not in removed]+[source]
    paths=scan_package_paths(proposed);ids=scan_installed_ids(proposed)
    assert not paths['conflicts'] and not paths['errors'],paths
    assert not ids['errors'] and not [c for c in ids['conflicts'] if c.get('severity')=='error']
    backup=RUN/'conflict_fix'/'before_compatibility_deploy';backup.mkdir()
    old=[]
    for p in removed:
        saved=backup/p.name;shutil.copy2(p,saved);assert sha(p)==sha(saved);old.append({'path':str(p),'backup':str(saved),'sha256':sha(saved)})
    cache=(CLIENT/'data.wgpdc').resolve();assert cache==Path('H:/WOT_DEV/data.wgpdc').resolve()
    for filename in ('python.log','offhangar2.log','data.wgpdc'):
        p=CLIENT/filename
        if p.is_file():saved=backup/filename;shutil.copy2(p,saved);assert sha(p)==sha(saved)
    report={'deployed':False,'started_at':datetime.now().isoformat(),'source':str(source),'target':str(target),'sha256':sha(source),'old_packages':old,'other_packages_unchanged':True,'preserved_TAP_payload_members':integration['preserved_members'],'vehicle_name':'Workshop_IS7_180_20261113_214556','vehicle_id':6224,'account_modified':False,'game_tested':False}
    manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    try:
        for p in removed:p.unlink()
        shutil.copy2(source,target);assert sha(target)==sha(source)
        if cache.exists():assert sha(cache)==sha(backup/'data.wgpdc');cache.unlink()
        actual=ClientSources(CLIENT);pathcheck=scan_package_paths(actual);assert not pathcheck['conflicts'] and not pathcheck['errors']
        actualids=scan_installed_ids(actual);assert not actualids['errors'] and not [c for c in actualids['conflicts'] if c.get('severity')=='error']
        report.update(deployed=True,id_inventory_counts=actualids['counts'],path_inventory=pathcheck)
        (RUN/'conflict_fix'/'installed_ids_after.json').write_text(json.dumps(actualids,ensure_ascii=False,indent=2),encoding='utf-8')
    except Exception:
        if target.exists():assert target.parent==ACTIVE.resolve();target.unlink()
        for item in old:
            p=Path(item['path'])
            if not p.exists():shutil.copy2(item['backup'],p)
        report['rolled_back_after_failure']=True;manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');raise
    manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(report,ensure_ascii=False))
if __name__=='__main__':main()
