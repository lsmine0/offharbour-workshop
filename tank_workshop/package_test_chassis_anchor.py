"""Prepare an anchor-only A/B update of the user-accepted moving tracks."""
from datetime import datetime
from pathlib import Path
import json,zipfile
from .retest_user_tap import ROOT,CLIENT,NAME,sha
from .repair_test_track_cutout import repack,digest
from .compatibility_check import verify_delivery_compatibility,summary_text
from .delivery import verify_installable_package

EXPECTED='f38eeb573344dca1e5d0c2488b55c26b9113daeb52b1195bab6d48f4e6288d82'
ACCEPTED=ROOT/'artifacts/user_test_physical_tracks_20261115_153216'
ANCHORED=ROOT/'artifacts/anchored_physical_chassis_native'


def main():
    active=CLIENT/'mods/2.3.1.2'/(NAME+'.wotmod');assert sha(active)==EXPECTED
    audit=json.loads((ANCHORED/'anchor_acceptance.json').read_text(encoding='utf-8'))
    replacements={'res/'+p.relative_to(ANCHORED/'res').as_posix():p.read_bytes() for p in (ANCHORED/'res').rglob('Chassis.visual_processed')}
    assert len(replacements)==20
    with zipfile.ZipFile(active) as archive:
        for path,raw in replacements.items():
            assert len(raw)==len(archive.read(path)),path
    run=ROOT/'artifacts'/('user_test_anchor_'+datetime.now().strftime('%Y%m%d_%H%M%S'));run.mkdir()
    candidate=run/'candidate.wotmod';final=run/(NAME+'.wotmod')
    repack(ACCEPTED/'candidate.wotmod',candidate,replacements)
    preserved=repack(active,final,replacements)
    report={'kind':'physical_chassis_anchor_comparison','name':NAME,'vehicle_id':6224,'nation':'ussr',
        'wotmod':{'path':str(final),'sha256':sha(final)},'standalone_candidate':{'path':str(candidate),'sha256':sha(candidate)},
        'compatibility':{'required':True,'package':str(final),'path':str(final),'sha256':sha(final),
            'candidate':{'path':str(candidate),'sha256':sha(candidate)},'absorbed_packages':[{'path':str(active),'sha256':EXPECTED}],
            'installation':{'disable':[str(active)],'install':str(final)},'preserved_members':len(preserved),
            'preserved_member_hashes':preserved,'overwritten_paths':[]},
        'target_anchor':[0,.970778917,0],'before_anchor':[0,3.2226260900497437,0],
        'anchor_audit':audit,'game_height_verified':False,'physical_motion_previously_user_verified':True,'account_modified':False}
    check=verify_delivery_compatibility(report,__import__('tank_workshop.vehicles',fromlist=['ClientSources']).ClientSources(CLIENT,'2.3.1.2'));assert check['status']=='ready',summary_text(check)
    report['compatibility_check']=check;report['package_verification']=verify_installable_package(final)
    with zipfile.ZipFile(active) as before,zipfile.ZipFile(final) as after:
        assert set(before.namelist())==set(after.namelist())
        changed=[i.filename for i in before.infolist() if not i.is_dir() and digest(before.read(i))!=digest(after.read(i.filename))]
        assert set(changed)==set(replacements)
        report['changed_members']=changed
        report['all_nonvisual_resources_unchanged']=True
    (run/'probe_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'run':str(run),'package':str(final),'sha256':report['wotmod']['sha256'],'only_visuals_changed':len(replacements),'compatibility':check['status']},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
