"""Deploy just a new wotmod with transaction evidence; never write existing vehicle assets."""
import argparse,json,hashlib,shutil,zipfile
from pathlib import Path
from datetime import datetime
CLIENT=Path(r'H:\WOT_DEV')
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    parser=argparse.ArgumentParser();parser.add_argument('acceptance');parser.add_argument('--rollback',action='store_true');args=parser.parse_args();record=Path(args.acceptance).resolve();a=json.loads(record.read_text(encoding='utf-8'));assert a['passed'] and a['all_existing_registration_entries_unchanged']
    if args.rollback:
        manifest=record.parent/'deployment.json';r=json.loads(manifest.read_text(encoding='utf-8'))
        target=Path(r['target']).resolve();assert target.parent==(CLIENT/'mods'/'2.3.1.2').resolve() and target.name=='zzz_'+Path(r['source']).name
        assert sha(target)==r['package_sha256'],'Installed package changed; preserve subsequent changes'
        target.unlink()
        cache=(CLIENT/'data.wgpdc').resolve();assert cache==Path(r'H:\WOT_DEV\data.wgpdc')
        if cache.exists():
            saved=record.parent/'before_rollback_data.wgpdc';assert not saved.exists();shutil.copy2(cache,saved);assert sha(cache)==sha(saved);cache.unlink()
        r['deployed']=False;r['rolled_back_at']=datetime.now().isoformat();manifest.write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
        print('Removed only the independent probe package; next startup will rebuild the cache.');return
    out=record.parent;source=Path(a['wotmod']['path']);assert sha(source)==a['wotmod']['sha256']
    target=CLIENT/'mods'/'2.3.1.2'/('zzz_'+source.name);assert not target.exists()
    backup=out/'before_deploy';backup.mkdir()
    changes=[]
    with zipfile.ZipFile(source) as archive:
        assert archive.testzip() is None
        for rel in archive.namelist():
            if not rel.startswith('res/'):continue
            p=CLIENT/'res_mods'/'2.3.1.2'/rel[4:]
            assert not p.is_file(),'Loose override shadows new package: '+str(p)
    for dep in a['prerequisites']:
        assert dep['installed'] and sha(dep['path'])==dep['sha256']
    for file in ('python.log','offhangar2.log','data.wgpdc'):
        p=CLIENT/file
        if p.exists():
            saved=backup/file;shutil.copy2(p,saved);assert sha(p)==sha(saved)
            changes.append({'path':str(p),'backup':str(saved),'sha256':sha(p),'bytes':p.stat().st_size})
    cn=CLIENT/'res_mods'/'2.3.1.2'/'scripts/item_defs/vehicles/china/Cn99A.xml'
    report={'deployed':False,'start_time':datetime.now().isoformat(),'source':str(source),'target':str(target),'package_sha256':sha(source),'before_files':changes,'vehicle_name':a['values']['name'],'display_name':a['values']['display_name'],'nation':a['values']['nation'],'vehicle_id':a['vehicle_id'],'Cn99A_definition_sha256_before':sha(cn),'only_new_package_written':True,'game_tested':False}
    manifest=out/'deployment.json';manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    shutil.copy2(source,target);assert sha(target)==sha(source)
    cache=(CLIENT/'data.wgpdc').resolve();assert cache==Path(r'H:\WOT_DEV\data.wgpdc')
    if cache.exists():cache.unlink()
    assert sha(cn)==report['Cn99A_definition_sha256_before']
    report['deployed']=True;manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
if __name__=='__main__':main()
