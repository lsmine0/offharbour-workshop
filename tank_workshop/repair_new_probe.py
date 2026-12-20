"""Rebuild only the independent probe with correct short name and same-tier template."""
from pathlib import Path
from datetime import datetime
import json,hashlib,shutil,zipfile
from .core import Scene
from .vehicles import ClientSources
from .tap import export_tap
from .native import read_xml,import_static_model

ROOT=Path(__file__).resolve().parent.parent
RUN=ROOT/'artifacts'/'new_vehicle_gui_20261113_192430'
CLIENT=Path(r'H:\WOT_DEV')
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--light-gray',action='store_true');parser.add_argument('--invert-export-normals',action='store_true');args=parser.parse_args()
    prior=json.loads((RUN/'acceptance.json').read_text(encoding='utf-8'));deployment=json.loads((RUN/'deployment.json').read_text(encoding='utf-8'))
    live=Path(deployment['target']);assert sha(live)==deployment['package_sha256']
    name=prior['values']['name'];out=RUN/('repair_'+datetime.now().strftime('%Y%m%d_%H%M%S'));out.mkdir()
    scene=Scene.load(prior['project']);scene.settings['client']['host']='GB01_Medium_Mark_I'
    if args.invert_export_normals:
        scene.settings['export_normal_sign']=-1
        scene.settings['normal_conversion_rule']='wot_N_only_v1'
        scene.settings['normal_direction_trial']={'source':'99A FULL01 / TE02 and Axis UV Test user accepted','change':'Only flip exported vertex N; T/B/UV/indices/materials unchanged','runtime_accepted':True}
    if args.light_gray:
        from PIL import Image
        gray=out/'light_gray_AM.png';Image.new('RGBA',(512,512),(200,200,200,255)).save(gray)
        for node in scene.nodes.values():
            if not node.mesh_id:continue
            node.settings['preview_texture']=str(gray)
            node.settings.setdefault('material_maps',{})['am']=str(gray)
        scene.settings['test_material']={'albedo_srgb':[200,200,200],'hex':'#C8C8C8','purpose':'Unified light gray base to judge lighting shadow; other material parameters unchanged'}
    sources=ClientSources(CLIENT);sources.mods=[p for p in sources.mods if p.resolve()!=live.resolve()]
    prefix='scripts/item_defs/vehicles/uk/';base=sources.xml(prefix+'list.xml',True)
    assert base.find(name) is None
    template=base.find('GB50_Sherman_III');assert template.findtext('level')=='5' and 'mediumTank' in template.findtext('tags').split()
    report=export_tap(scene,sources,'uk','GB01_Medium_Mark_I',name,out/'tap',display_name='Axis UV Test',level=5,vehicle_class='mediumTank',price=1000,health=1000)
    assert report['mode']=='wotmod_only' and not report['pyc'];resource=out/'tap'/'work'/'data'/'staging'/'res'
    listing=read_xml(resource/(prefix+'list.xml'));entry=listing.find(name)
    assert entry.findtext('shortUserString')=='Axis UV Test' and entry.findtext('userString')=='Axis UV Test'
    assert entry.findtext('id')==str(prior['vehicle_id'])
    assert all(tag in entry.findtext('tags').split() for tag in template.findtext('tags').split() if tag!='collectorVehicle')
    assert 'collectorVehicle' not in entry.findtext('tags').split() and entry.find('notInShop') is None
    assert entry.findtext('price')=='1000' and not len(entry.find('price'))
    def sig(e):return (e.tag,(e.text or '').strip(),tuple(sorted(e.attrib.items())),tuple(sig(c) for c in e))
    listing.remove(entry);assert sig(listing)==sig(base)
    for kind in ('chassis','turrets','guns'):
        before=sources.xml(prefix+'components/'+kind+'.xml',True);after=read_xml(resource/(prefix+'components/'+kind+'.xml'))
        for e in list(after.find('ids')):
            if before.find('ids/'+e.tag) is None:after.find('ids').remove(e)
        assert sig(before)==sig(after),kind
    manifest=json.loads((resource.parents[1]/'bound_vehicle_manifest.json').read_text(encoding='utf-8'))
    counts={}
    for role,ref in manifest['models'].items():
        decoded=Scene();nodes=import_static_model(decoded,resource/ref);counts[role]=sum(len(decoded.meshes[n.mesh_id].indices) for n in nodes)
        assert not any(n.settings['missing_textures'] for n in nodes)
    assert sum(counts.values())==36
    definition=read_xml(resource/(prefix+name+'.xml'))
    original_resource=RUN/name/'data'/'staging'/'res'
    original_definition=read_xml(original_resource/(prefix+name+'.xml'))
    for holder in ('engines','radios','chassis','turrets0'):
        old=original_definition.find(holder);new=definition.find(holder)
        if old is not None:assert [e.tag for e in old]==[e.tag for e in new],holder+' module schema changed'
    old_guns=original_definition.find('turrets0')[0].find('guns');new_guns=definition.find('turrets0')[0].find('guns')
    assert [e.tag for e in old_guns]==[e.tag for e in new_guns]
    scene.settings['last_export']={'resource':str(resource),'vehicle_rel':prefix+name+'.xml','wotmod':report['wotmod']['path']}
    scene.settings['runtime_feedback']={'visible':True,'coordinates_correct':True,'material_shadow_issue':False,'note':'User has actually confirmed the light gray N-only fix lighting is normal; the current direct-buy registration fix is still pending purchase acceptance'}
    from .load_diagnostics import diagnose_export,report_json
    findings=diagnose_export(resource,prefix+name+'.xml',sources=sources,runtime_feedback=scene.settings['runtime_feedback'])
    (out/'load_diagnostics.json').write_text(report_json(findings),encoding='utf-8')
    assert not any(f.status=='fail' for f in findings),[(f.code,f.reason) for f in findings if f.status=='fail']
    scene.save(out/(name+'.wotproj'))
    evidence={'passed':True,'load_diagnostic_failures':0,'original_inventory_module_schema_preserved':True,'short_name_fixed':True,'same_tier_class_tags':'GB50_Sherman_III','module_template_preserved':'GB01_Medium_Mark_I',
              'old_entries_unchanged':True,'vehicle_id_unchanged':402,'counts':counts,'wotmod':report['wotmod'],'game_tested':False,'out':str(out)}
    (out/'repair_validation.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(evidence,ensure_ascii=False))
if __name__=='__main__':main()
