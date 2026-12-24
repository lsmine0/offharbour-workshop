"""Package a reviewed, isolated native-skin/physical-track runtime probe.
Only the user's chassis driver/model fields and its private resources change.
"""
from pathlib import Path
from datetime import datetime
import hashlib,json,zipfile
import xml.etree.ElementTree as ET
from .retest_user_tap import ROOT,CLIENT,NAME,sha
from .repair_test_track_cutout import repack,digest
from .chassis_fragment import merge_chassis_fragment
from .vehicles import serialize_xml,ClientSources
from .native import parse_xml
from .compatibility_check import verify_delivery_compatibility,summary_text
from .delivery import verify_installable_package

BASE=ROOT/'artifacts/scaled_physical_chassis_candidate_final3_native'
CUTOUT=ROOT/'artifacts/user_test_track_cutout_20261115_140650'
PREVIOUS_SHA='9529e5b4720014e82fd165ba694d3c9b157251738d376dea4817e9fcb18a16b3'
VEHICLE='res/scripts/item_defs/vehicles/ussr/'+NAME+'.xml'


def write_package(source,target,replacements,added):
    proof=repack(source,target,replacements)
    with zipfile.ZipFile(target,'a',zipfile.ZIP_STORED) as archive:
        names=set(archive.namelist())
        for name,path in added.items():
            assert name not in names,name
            entry=zipfile.ZipInfo(name);entry.file_size=path.stat().st_size;entry.compress_type=zipfile.ZIP_STORED
            with path.open('rb') as src,archive.open(entry,'w',force_zip64=entry.file_size>=zipfile.ZIP64_LIMIT) as dest:
                for block in iter(lambda:src.read(1024*1024),b''):dest.write(block)
            names.add(name)
    return proof


def main():
    plan=json.loads((BASE/'manifest.json').read_text(encoding='utf-8'))
    fit=json.loads((BASE/'host_fit_acceptance.json').read_text(encoding='utf-8'))
    assert not plan['block_reasons'] and plan['closure_verified']
    assert fit['candidate_assembly_directly_compared'] and fit['max_coordinate_error_m']<.001
    active=CLIENT/'mods/2.3.1.2'/(NAME+'.wotmod');assert sha(active)==PREVIOUS_SHA
    standalone_before=CUTOUT/'candidate.wotmod'
    assert sha(CUTOUT/(NAME+'.wotmod'))==PREVIOUS_SHA
    with zipfile.ZipFile(active) as archive:
        before_raw=archive.read(VEHICLE);before=parse_xml(before_raw,item_defs=True)
    after=merge_chassis_fragment(before,ET.parse(BASE/'scaled_chassis.xml').getroot())
    before_chassis=before.find('chassis')[0];after_chassis=after.find('chassis')[0]
    assert before_chassis.tag==after_chassis.tag
    assert before_chassis.findtext('hullPosition')==after_chassis.findtext('hullPosition')
    def sig(node):
        if node is None:return None
        return node.tag,(node.text or '').strip(),tuple(sorted(node.attrib.items())),tuple(sig(x) for x in node)
    for field in ('hull','turrets0','engines','radios','fuelTanks','crew'):
        assert sig(before.find(field))==sig(after.find(field)),field
    assert {x.tag:sig(x) for x in before_chassis if x.tag not in __import__('tank_workshop.scaled_chassis',fromlist=['MERGE_FIELDS']).MERGE_FIELDS}=={x.tag:sig(x) for x in after_chassis if x.tag not in __import__('tank_workshop.scaled_chassis',fromlist=['MERGE_FIELDS']).MERGE_FIELDS}
    added={'res/'+path.relative_to(BASE/'res').as_posix():path for path in (BASE/'res').rglob('*') if path.is_file()}
    assert len(added)==len(plan['private_paths'])==86
    replacements={VEHICLE:serialize_xml(after)}
    run=ROOT/'artifacts'/('user_test_physical_tracks_'+datetime.now().strftime('%Y%m%d_%H%M%S'));run.mkdir()
    standalone=run/'candidate.wotmod';final=run/(NAME+'.wotmod')
    write_package(standalone_before,standalone,replacements,added)
    preserved=write_package(active,final,replacements,added)
    report={'kind':'scaled_native_physical_track_probe','name':NAME,'nation':'ussr','vehicle_id':6224,
            'wotmod':{'path':str(final),'sha256':sha(final)},'standalone_candidate':{'path':str(standalone),'sha256':sha(standalone)},
            'compatibility':{'required':True,'package':str(final),'path':str(final),'sha256':sha(final),
                'candidate':{'path':str(standalone),'sha256':sha(standalone)},
                'absorbed_packages':[{'path':str(active),'sha256':PREVIOUS_SHA}],
                'installation':{'disable':[str(active)],'install':str(final)},
                'preserved_members':len(preserved),'preserved_member_hashes':preserved,'overwritten_paths':[]},
            'source_plan':str(BASE/'manifest.json'),'host_fit':fit,
            'changed_existing_members':[VEHICLE],'added_members':sorted(added),
            'preserved_hullPosition':before_chassis.findtext('hullPosition'),
            'hull_turret_gun_unchanged':True,'runtime_physical_acceptance':'not_run',
            'probe_authorization':'Parent review: exact candidate fit <0.001m, driver and private closure checks passed; isolated runtime probe only, not production acceptance',
            'pending':plan.get('pending',[]),'client_modified':False,'scale':plan['scale'],'scale_source':'approxfit, not directly read editor setting'}
    check=verify_delivery_compatibility(report,ClientSources(CLIENT,'2.3.1.2'));report['compatibility_check']=check
    assert check['status']=='ready',summary_text(check)
    report['package_verification']=verify_installable_package(final)
    with zipfile.ZipFile(active) as old,zipfile.ZipFile(final) as new:
        assert set(new.namelist())==set(old.namelist())|set(added)
        for info in old.infolist():
            if info.is_dir() or info.filename==VEHICLE:continue
            assert digest(old.read(info))==digest(new.read(info.filename)),info.filename
    (run/'probe_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'run':str(run),'package':str(final),'sha256':report['wotmod']['sha256'],'new_resources':len(added),'existing_changed':[VEHICLE],'hullPosition':report['preserved_hullPosition'],'compatibility':check['status'],'runtime_passed':False},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
