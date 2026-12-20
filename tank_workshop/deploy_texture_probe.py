"""Backed-up deployment of the independently registered texture comparison."""
from pathlib import Path
import hashlib,json,shutil,subprocess
from .vehicles import ClientSources
from .id_inventory import scan_installed_ids
from .id_inventory_dialog import scan_package_paths
from .native_assembly import diagnose_native_export

ROOT=Path(__file__).resolve().parent.parent
RUN=ROOT/'artifacts/IS7_texture_probe_20261113_233540'
EXPORT=RUN/'Workshop_IS7_Texture_20261113_233540'
ACTIVE=Path('H:/WOT_DEV/mods/2.3.1.2').resolve()

def sha(path):
 h=hashlib.sha256()
 with Path(path).open('rb') as f:
  for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
 return h.hexdigest()

def main():
 assert not subprocess.run(['tasklist','/FI','IMAGENAME eq WorldOfTanks.exe'],capture_output=True,text=True).stdout.count('WorldOfTanks.exe'),'Close game before deployment'
 report=json.loads((EXPORT/'tap_manifest.json').read_text(encoding='utf-8'));findings=diagnose_native_export(report,ClientSources('H:/WOT_DEV'));fail=[f for f in findings if f.status=='fail'];assert not fail,fail
 integration=report['compatibility'];candidate=Path(integration['package']).resolve();assert sha(candidate)==integration['sha256'];removed=[Path(p).resolve() for p in integration['installation']['disable']];assert removed==[ACTIVE/'zzz_Workshop_IS7_180_TAP_compatible.wotmod'];assert sha(removed[0])==integration['absorbed_packages'][0]['sha256']
 proposed=ClientSources('H:/WOT_DEV');proposed.mods=[p for p in proposed.mods if p.resolve() not in removed]+[candidate];paths=scan_package_paths(proposed);ids=scan_installed_ids(proposed);assert not paths['conflicts'] and not paths['errors'];assert not ids['errors'] and not [x for x in ids['conflicts'] if x.get('severity')=='error']
 backup=RUN/'before_deploy';backup.mkdir();old=removed[0];saved=backup/old.name;shutil.copy2(old,saved);assert sha(saved)==sha(old);others={str(p):sha(p) for p in ACTIVE.glob('*.wotmod') if p.resolve()!=old};target=old
 for filename in ('python.log','offhangar2.log','data.wgpdc'):
  p=Path('H:/WOT_DEV')/filename
  if p.is_file():shutil.copy2(p,backup/filename)
 cache=Path('H:/WOT_DEV/data.wgpdc').resolve();assert cache==Path('H:/WOT_DEV/data.wgpdc').resolve()
 result={'source':str(candidate),'target':str(target),'sha256':sha(candidate),'backup':str(saved),'backup_sha256':sha(saved),'vehicle_name':report['name'],'vehicle_id':report['vehicle_id'],'account_modified':False,'other_packages_unchanged':False,'game_visual_verified':False}
 (RUN/'deployment.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 try:
  shutil.copy2(candidate,target);assert sha(target)==sha(candidate)
  if cache.exists():assert sha(cache)==sha(backup/'data.wgpdc');cache.unlink()
  after=ClientSources('H:/WOT_DEV');pathcheck=scan_package_paths(after);idcheck=scan_installed_ids(after);assert not pathcheck['conflicts'] and not pathcheck['errors'];assert not idcheck['errors'] and not [x for x in idcheck['conflicts'] if x.get('severity')=='error'];assert all(sha(p)==digest for p,digest in others.items());result['other_packages_unchanged']=True;result['deployed']=True
 except Exception:
  shutil.copy2(saved,target);result['rolled_back']=True;raise
 finally:(RUN/'deployment.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
