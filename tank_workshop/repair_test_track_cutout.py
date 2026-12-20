"""Prepare a two-resource cutout comparison; physical tracks remain unresolved.
Never modifies the client or the original user export.
"""
from datetime import datetime
from pathlib import Path
import copy,hashlib,json,zipfile
from .retest_user_tap import ROOT,CLIENT,NAME,SOURCE,EXPECTED,sha
from .native import parse_xml
from .vehicles import ClientSources,serialize_xml
from .compatibility_check import verify_delivery_compatibility,summary_text
from .delivery import verify_installable_package

INSTALLED_SHA='ed2a08df421556f5488136448faf5af0888ef1acd57dda78a534fd974d8a79f1'
CACHE=ROOT/'artifacts/component_library/20261114_130128_984754/05_chassis-6/part_1brjl478/res'
SOURCE_ANM=CACHE/'vehicles/russian/tracks/KV-1S_split_track_ANM.dds'
RESOURCE='res/vehicles/russian/'+NAME
NORMAL=RESOURCE+'/textures/Material_12/NORMAL.dds'
VISUAL=RESOURCE+'/normal/lod0/Chassis.visual_processed'


def digest(raw):return hashlib.sha256(raw).hexdigest()


def repack(source,target,replacements):
    proof=[]
    with zipfile.ZipFile(source) as before,zipfile.ZipFile(target,'x',zipfile.ZIP_STORED) as after:
        names=set(before.namelist());assert set(replacements)<=names
        for info in before.infolist():
            entry=zipfile.ZipInfo(info.filename);entry.compress_type=zipfile.ZIP_STORED
            if info.filename in replacements:
                raw=replacements[info.filename];entry.file_size=len(raw);after.writestr(entry,raw)
            else:
                entry.file_size=info.file_size
                with before.open(info) as src,after.open(entry,'w',force_zip64=info.file_size>=zipfile.ZIP64_LIMIT) as dest:
                    h=hashlib.sha256()
                    for block in iter(lambda:src.read(1024*1024),b''):h.update(block);dest.write(block)
                if not info.is_dir() and info.filename!='meta.xml':proof.append({'source':str(Path(source).resolve()),'path':info.filename,'sha256':h.hexdigest()})
    return proof


def main():
    active=CLIENT/'mods/2.3.1.2'/(NAME+'.wotmod')
    assert sha(SOURCE)==EXPECTED and sha(active)==INSTALLED_SHA
    with zipfile.ZipFile(active) as installed,zipfile.ZipFile(SOURCE) as original:
        assert installed.read(NORMAL)==original.read(NORMAL)
        assert installed.read(VISUAL)==original.read(VISUAL)
        visual=parse_xml(original.read(VISUAL))
        corrected=0
        for mat in visual.findall('.//material'):
            props={str(p.text or '').strip():p for p in mat.findall('property')}
            normal=props.get('normalMap')
            if normal is None or normal.findtext('Texture')!=NORMAL.removeprefix('res/'):continue
            reference=props.get('alphaReference');assert reference is not None
            value=reference.find('Int');assert value is not None and value.text=='26'
            value.text='64';corrected+=1
        assert corrected==2,corrected
        replacements={NORMAL:SOURCE_ANM.read_bytes(),VISUAL:serialize_xml(visual)}
        assert replacements[NORMAL][:4]==b'DDS '
    run=ROOT/'artifacts'/('user_test_track_cutout_'+datetime.now().strftime('%Y%m%d_%H%M%S'));run.mkdir()
    standalone=run/'candidate.wotmod';final=run/(NAME+'.wotmod')
    repack(SOURCE,standalone,replacements)
    preserved=repack(active,final,replacements)
    report={'kind':'user_test_cutout_comparison','name':NAME,'nation':'ussr','vehicle_id':6224,
            'mode':'wotmod_only','wotmod':{'path':str(final),'sha256':sha(final)},
            'standalone_candidate':{'path':str(standalone),'sha256':sha(standalone)},
            'compatibility':{'required':True,'package':str(final),'path':str(final),'sha256':sha(final),
                'candidate':{'path':str(standalone),'sha256':sha(standalone)},
                'absorbed_packages':[{'path':str(active),'sha256':INSTALLED_SHA}],
                'installation':{'disable':[str(active)],'install':str(final)},
                'preserved_members':len(preserved),'preserved_member_hashes':preserved,'overwritten_paths':[]},
            'update_authority':'Only two exact user-owned vehicle resources replaced, original input and installed SHA asserted',
            'physical_tracks_restored':False,'game_visual_verified':False}
    check=verify_delivery_compatibility(report,ClientSources(CLIENT,'2.3.1.2'))
    report['compatibility_check']=check
    assert check['status']=='ready',summary_text(check)
    report['package_verification']=verify_installable_package(final)
    changed=[]
    with zipfile.ZipFile(active) as before,zipfile.ZipFile(final) as after:
        assert set(before.namelist())==set(after.namelist())
        for info in before.infolist():
            if info.is_dir():continue
            if before.read(info)!=after.read(info.filename):changed.append(info.filename)
        assert set(changed)==set(replacements),changed
        assert after.read(NORMAL)==SOURCE_ANM.read_bytes()
    report['changed_members']=changed
    report['track_groups_threshold_restored']=corrected
    report['geometry_all_byte_identical']=True
    report['client_files_modified']=False
    (run/'repair_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'run':str(run),'package':str(final),'sha256':report['wotmod']['sha256'],'changed_members':changed,'compatibility':check['status'],'physical_tracks_restored':False,'installed':False},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
