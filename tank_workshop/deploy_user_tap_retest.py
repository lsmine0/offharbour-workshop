"""Install a verified compatibility repackage of the user's exact test tank."""
from pathlib import Path
import argparse,hashlib,json,shutil,subprocess
from datetime import datetime
from .vehicles import ClientSources
from .compatibility_check import verify_delivery_compatibility,summary_text
from .retest_user_tap import NAME,EXPECTED,CLIENT,sha


def main():
    parser=argparse.ArgumentParser();parser.add_argument('acceptance');args=parser.parse_args()
    accept_path=Path(args.acceptance).resolve();run=accept_path.parent
    acceptance=json.loads(accept_path.read_text(encoding='utf-8'))
    report=json.loads((Path(acceptance['output'])/'debug'/'tap_manifest.json').read_text(encoding='utf-8'))
    source=Path(acceptance['package']).resolve()
    assert acceptance['vehicle_name']==NAME and acceptance['vehicle_id']==6224
    assert sha(source)==acceptance['sha256']
    assert 'WorldOfTanks.exe' not in subprocess.run(['tasklist','/FI','IMAGENAME eq WorldOfTanks.exe'],capture_output=True,text=True).stdout,'Game must be exited'
    sources=ClientSources(CLIENT,'2.3.1.2');check=verify_delivery_compatibility(report,sources)
    assert check['status']=='ready',summary_text(check)
    active=(CLIENT/'mods'/'2.3.1.2').resolve()
    old_user=(active/(NAME+'.wotmod')).resolve()
    old_tap=(active/'坦克扩展包_TankAddonPack_1.7.wotmod').resolve()
    assert old_user.parent==active and old_tap.parent==active
    disabled={Path(p).resolve() for p in acceptance['disable_before_install']}
    assert disabled=={old_user,old_tap},disabled
    assert sha(old_user)==EXPECTED
    assert sha(old_tap)=='d8edfe2355c7d24f64add602a4f382e4f2f65f40d3258f4a4fbca08545313857'
    unchanged={str(p.resolve()):sha(p) for p in active.glob('*.wotmod') if p.resolve() not in disabled}
    backup=run/'before_deploy';backup.mkdir()
    old=[]
    for path in sorted(disabled):
        saved=backup/path.name;shutil.copy2(path,saved);assert sha(path)==sha(saved)
        old.append({'path':str(path),'backup':str(saved),'sha256':sha(saved)})
    for name in ('python.log','offhangar2.log','data.wgpdc'):
        path=CLIENT/name
        if path.is_file():shutil.copy2(path,backup/name);assert sha(path)==sha(backup/name)
    deployment={'started_at':datetime.now().isoformat(),'deployed':False,'target':str(old_user),'source':str(source),
                'sha256':sha(source),'old_packages':old,'other_packages_unchanged':False,
                'account_modified':False,'vehicle_name':NAME,'display_name':'test','vehicle_id':6224,
                'package_compatibility':check}
    manifest=run/'deployment.json';manifest.write_text(json.dumps(deployment,ensure_ascii=False,indent=2),encoding='utf-8')
    cache=(CLIENT/'data.wgpdc').resolve();assert cache==Path('H:/WOT_DEV/data.wgpdc').resolve()
    try:
        # Both exact absolute paths have been checked against the active directory.
        old_tap.unlink()
        shutil.copy2(source,old_user);assert sha(old_user)==sha(source)
        if cache.exists():assert sha(cache)==sha(backup/'data.wgpdc');cache.unlink()
        from .compatibility_check import scan_package_paths
        from .id_inventory import scan_installed_ids
        actual=ClientSources(CLIENT,'2.3.1.2')
        paths=scan_package_paths(actual);ids=scan_installed_ids(actual)
        assert not paths['errors'] and not paths['conflicts'],paths
        assert not ids['errors'] and not [c for c in ids['conflicts'] if c.get('severity')=='error'],ids['conflicts']
        assert all(sha(path)==digest for path,digest in unchanged.items())
        deployment.update(deployed=True,other_packages_unchanged=True,
                          installed_resource_conflicts=paths['conflicts'],
                          installed_id_conflicts=ids['conflicts'],cache_cleared=True)
    except Exception:
        for item in old:shutil.copy2(item['backup'],item['path']);assert sha(item['path'])==item['sha256']
        if (backup/'data.wgpdc').exists():shutil.copy2(backup/'data.wgpdc',cache)
        deployment['rolled_back']=True
        raise
    finally:manifest.write_text(json.dumps(deployment,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'run':str(run),'deployed':deployment['deployed'],'target':str(old_user),'sha256':deployment['sha256'],'vehicle_id':6224,'account_modified':False},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
