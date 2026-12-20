"""Re-test the user's exact exported 'test' tank with the installed TAP.
Build is read-only against the client; deployment is a separate reviewed step.
"""
from pathlib import Path
from datetime import datetime
import copy,hashlib,json,shutil,zipfile
from .vehicles import ClientSources
from .native import parse_xml
from .delivery import prepare_compatible_delivery,converge_delivery
from .compatibility_check import preflight_export,verify_delivery_compatibility,summary_text

NAME='Workshop_NewTank_20261114_125728_530512'
ROOT=Path(__file__).resolve().parent.parent
SOURCE=Path('C:/Users/Asus/Desktop')/NAME/'data'/(NAME+'.wotmod')
EXPECTED='f63b00e421e87c744bdc9829aec985ad56a4dd7ff04f1b9c292140206db13f35'
CLIENT=Path('H:/WOT_DEV')


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def main():
    sources=ClientSources(CLIENT,'2.3.1.2')
    installed=CLIENT/'mods'/sources.version/(NAME+'.wotmod')
    assert sha(SOURCE)==EXPECTED and sha(installed)==EXPECTED,'Exact original/installed candidate required'
    original_manifest=SOURCE.parent.parent/'tap_manifest.json'
    original=json.loads(original_manifest.read_text(encoding='utf-8'))
    try:preflight=preflight_export(sources,'ussr',NAME)
    except ValueError as exc:
        preflight=exc.report
        # This is a repackage of the exact already-installed payload, not a new
        # vehicle export or a request to overwrite an unrelated vehicle name.
        errors=preflight.get('errors',[])
        if not errors or any(e.get('kind')!='existing_vehicle' or e.get('name')!=NAME for e in errors):raise
        preflight=copy.deepcopy(preflight)
        preflight['existing_candidate_findings']=preflight.pop('errors')
        preflight['errors']=[];preflight['status']='checked_exact_existing_candidate'
        preflight['actions'].append('Retest installed the same candidate; original package and install package SHA256 are fully consistent, keeping original IDs and resources, no same-named new vehicle created')
    run=ROOT/'artifacts'/('user_test_tap_retest_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
    run.mkdir();out=run/NAME;(out/'data').mkdir(parents=True)
    candidate=out/'data'/(NAME+'.wotmod');shutil.copy2(SOURCE,candidate);assert sha(candidate)==EXPECTED
    report={'kind':'tap_retest','provider':original['provider'],'mode':original['mode'],'name':NAME,
            'nation':'ussr','display_name':'test','vehicle_id':6224,
            'source_manifest':str(original_manifest),'source_candidate':str(SOURCE),
            'source_sha256':EXPECTED,'pyc':[],'res_mods':None,'warnings':original.get('warnings',[]),
            'wotmod':{'path':str(candidate),'sha256':EXPECTED},'compatibility_preflight':preflight}
    report=prepare_compatible_delivery(report,sources,out,name=NAME)
    check=verify_delivery_compatibility(report,sources)
    if check['status']!='ready':raise ValueError(summary_text(check))
    report=converge_delivery(report,out,name=NAME,version=sources.version)
    check['install']=report['delivery']['install'];check['tap']['install']=check['install']
    report['compatibility_check']=check;report['delivery']['compatibility_checked']=True
    verification=[]
    changed=set(report['compatibility']['overwritten_paths'])
    with zipfile.ZipFile(SOURCE) as before,zipfile.ZipFile(report['wotmod']['path']) as after:
        for info in before.infolist():
            if info.is_dir() or info.filename=='meta.xml':continue
            old=before.read(info);new=after.read(info.filename)
            if info.filename in changed:continue
            assert old==new,('User payload changed',info.filename)
            verification.append({'path':info.filename,'sha256':hashlib.sha256(new).hexdigest()})
        vehicle_rel='res/scripts/item_defs/vehicles/ussr/'+NAME+'.xml'
        assert before.read(vehicle_rel)==after.read(vehicle_rel)
        listing=parse_xml(after.read('res/scripts/item_defs/vehicles/ussr/list.xml'),item_defs=True)
        assert listing.findtext(NAME+'/id')=='6224' and listing.findtext(NAME+'/userString')=='test'
    result={'run':str(run),'output':str(out),'package':report['wotmod']['path'],
            'sha256':report['wotmod']['sha256'],'vehicle_name':NAME,'display_name':'test','vehicle_id':6224,
            'source_sha256':EXPECTED,'vehicle_xml_byte_identical':True,'preserved_user_members':verification,
            'compatibility_status':check['status'],'tap':check['tap'],
            'disable_before_install':report['delivery']['disable_before_install'],
            'client_modified':False,'game_tested':False}
    (out/'debug'/'compatibility_check.json').write_text(json.dumps({'preflight':preflight,'proposed_installation':check},ensure_ascii=False,indent=2),encoding='utf-8')
    (out/'debug'/'tap_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (run/'acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('run','package','sha256','vehicle_name','vehicle_id','compatibility_status','disable_before_install')},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
