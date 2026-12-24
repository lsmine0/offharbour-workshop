"""Replace only the already-deployed independent probe after validating before/after hashes."""
from pathlib import Path
from datetime import datetime
import json,shutil,hashlib
RUN=Path(__file__).resolve().parent.parent/'artifacts'/'new_vehicle_gui_20261113_192430'
CLIENT=Path(r'H:\WOT_DEV')
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    manifest=RUN/'deployment.json';before=json.loads(manifest.read_text(encoding='utf-8'))
    validation=sorted(RUN.glob('repair_*/repair_validation.json'))[-1];repair=json.loads(validation.read_text(encoding='utf-8'));assert repair['passed']
    source=Path(repair['wotmod']['path']);live=Path(before['target']).resolve()
    assert live.parent==(CLIENT/'mods'/'2.3.1.2').resolve() and live.name=='zzz_'+source.name
    assert sha(live)==before['package_sha256'] and sha(source)==repair['wotmod']['sha256']
    folder=validation.parent/'before_deploy';folder.mkdir()
    for p in (live,CLIENT/'data.wgpdc',CLIENT/'python.log',CLIENT/'offhangar2.log'):
        if p.exists():saved=folder/p.name;shutil.copy2(p,saved);assert sha(p)==sha(saved)
    cn=CLIENT/'res_mods'/'2.3.1.2'/'scripts/item_defs/vehicles/china/Cn99A.xml';assert sha(cn)==before['Cn99A_definition_sha256_before']
    shutil.copy2(source,live);assert sha(live)==repair['wotmod']['sha256']
    cache=(CLIENT/'data.wgpdc').resolve();assert cache==Path(r'H:\WOT_DEV\data.wgpdc')
    if cache.exists():cache.unlink()
    (validation.parent/'deployment_before.json').write_text(json.dumps(before,ensure_ascii=False,indent=2),encoding='utf-8')
    before.update(source=str(source),package_sha256=sha(live),repair_validation=str(validation),repaired_at=datetime.now().isoformat(),game_tested=False)
    manifest.write_text(json.dumps(before,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'repaired':True,'package':str(live),'sha256':sha(live),'vehicle_id':402,'original_vehicles_unchanged':True},ensure_ascii=False))
if __name__=='__main__':main()
