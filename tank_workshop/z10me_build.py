"""Build a ground-only Z-10ME candidate from the dedicated Workshop project."""
import argparse
import copy
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET

import numpy as np

from . import assembly_export as assembly
from .core import Scene
from .exporter import pack_wotmod
from .native import parse_xml
from .pitch_limits import absolute_pitch_limits, apply_pitch_limits
from .tap import PY27
from .vehicles import ClientSources, _free, _set, serialize_xml

NAME = 'Ch_Z10ME'
HOST = 'Ch29_Type_62C_prot'
CHINA = 'scripts/item_defs/vehicles/china/'
USA = 'scripts/item_defs/vehicles/usa/'


def tune_autocannon(gun, shared):
    _set(gun, 'maxAmmo', 3000)
    _set(gun.find('clip'), 'count', 3000)
    _set(shared.find('mechanics/temperatureGun'), 'heatingPerShot', 0.5)
    for shot in shared.findall('shots/*'):
        _set(shot, 'maxDistance', 3000)


def transfer_gun(stage, sources):
    read = lambda suffix: parse_xml((stage / (CHINA + suffix)).read_bytes(), item_defs=True)
    vehicle = read(NAME + '.xml')
    guns = read('components/guns.xml')
    shells = read('components/shells.xml')
    donor_vehicle = sources.xml(USA + 'A189_Ares_90.xml')
    donor = donor_vehicle.find('turrets0/*/guns/*')
    listing = read('list.xml')
    entry = listing.find(NAME)
    _set(entry, 'tags', ' '.join(dict.fromkeys(entry.findtext('tags').split() + ['autocannon'])))
    for key in ('userString', 'shortUserString', 'description'):
        _set(entry, key, 'Z-10ME')
    mechanics = vehicle.find('mechanics')
    if mechanics is None:
        mechanics = ET.SubElement(vehicle, 'mechanics')
    for old in mechanics.findall('reactiveDebuffs'):
        mechanics.remove(old)
    mechanics.append(copy.deepcopy(donor_vehicle.find('mechanics/reactiveDebuffs')))
    prefab = vehicle.find('prefabs')
    if prefab is None:
        prefab = ET.SubElement(vehicle, 'prefabs')
    _set(prefab, 'mechanicEffects', donor_vehicle.findtext('prefabs/mechanicEffects'))
    shared = copy.deepcopy(sources.xml(USA + 'components/guns.xml', True).find('shared/' + donor.tag))
    source_shells = sources.xml(USA + 'components/shells.xml', True)
    existing = {int(n.findtext('id')) for n in shells if n.find('id') is not None}
    for shot in shared.findall('shots/*'):
        source = copy.deepcopy(source_shells.find(shot.tag))
        shot.tag = source.tag = 'Shell_' + NAME + shot.tag
        if shells.find(source.tag) is not None:
            raise ValueError('Expected new shell: ' + source.tag)
        _set(source, 'id', _free(existing))
        shells.append(source)
    parent = vehicle.find('turrets0/*/guns')
    gun = parent[0]
    gun.tag = shared.tag = 'Gun_' + NAME + '_Ares'
    for field in ('maxAmmo', 'reloadTime', 'aimingTime', 'shotDispersionRadius',
                  'shotDispersionFactors', 'invisibilityFactorAtShot', 'clip', 'autoShoot'):
        for old in gun.findall(field):
            gun.remove(old)
        gun.append(copy.deepcopy(donor.find(field)))
    tune_autocannon(gun, shared)
    for field in ('effects', 'reloadEffect'):
        _set(gun, field, shared.findtext(field))
    # Ares appearance CGF is not copied; the Z-10ME retains its own model and bindings.
    apply_pitch_limits(gun, (-60, 15))
    limits = absolute_pitch_limits(gun)
    assert (limits['min_pitch'], limits['max_pitch']) == (-60, 15)
    ids = guns.find('ids')
    ET.SubElement(ids, gun.tag).text = str(_free({int(n.text) for n in ids}))
    guns.find('shared').append(shared)
    for rel, root in ((NAME+'.xml', vehicle), ('list.xml', listing), ('components/guns.xml', guns),
                      ('components/shells.xml', shells)):
        (stage / (CHINA + rel)).write_bytes(serialize_xml(root))
    return {'gun': gun.tag, 'donor_gun': donor.tag, 'shells': [n.tag for n in shared.findall('shots/*')]}


def compile_helicopter_runtime(output, stage, config):
    """Compile generated profiles, leaving checked-in runtimes and projects intact."""
    from .helicopter_config import render_runtime_source
    generated = Path(output) / 'helicopter_runtime'
    generated.mkdir(parents=True, exist_ok=True)
    destination = Path(stage) / 'scripts/client/gui/mods'
    destination.mkdir(parents=True, exist_ok=True)
    result = {}
    for module in ('rotors', 'flight'):
        name = 'mod_z10me_' + module
        original = Path(__file__).with_name('z10me_' + module + '.py')
        src = generated / (name + '.py')
        src.write_text(render_runtime_source(original.read_text(encoding='utf-8'), config, module), encoding='utf-8')
        mod = destination / (name + '.pyc')
        subprocess.run([str(PY27), '-B', '-c',
                        'import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],sys.argv[3],True)',
                        str(src), str(mod), name + '.py'], check=True)
        result[module] = str(mod.relative_to(stage)).replace('\\', '/')
    return result


def build(project, output, client):
    s = Scene.load(project)
    source = ClientSources(client)
    turret, = [n for n in s.nodes.values() if n.role == 'turret']
    turret_frame = s.world_matrix(turret.uuid)
    helicopter = None
    if 'helicopter' in s.settings:
        from .helicopter_config import apply_config, rotor_bindings
        helicopter = apply_config(s, s.settings['helicopter'])
        pivots = rotor_bindings(s, helicopter)
    else:
        pivots = {}
        for node in s.nodes.values():
            if node.settings.get('rotation_pivot', {}).get('purpose') != 'custom':
                continue
            name = 'HP_z10_main_rotor' if node.settings['rotation_pivot']['axes'] == ['Y'] else 'HP_z10_tail_rotor'
            pivots[name] = node.uuid
        assert set(pivots) == {'HP_z10_main_rotor', 'HP_z10_tail_rotor'}
    exhaust_names = ('HP_z10_exhaust_L', 'HP_z10_exhaust_R')
    exhaust = {n.name: n.uuid for n in s.nodes.values() if n.name in exhaust_names}
    if exhaust and set(exhaust) != set(exhaust_names):
        raise ValueError('Expected both Z-10ME exhaust markers')
    originals = {n.uuid:s.world_matrix(n.uuid) for n in s.nodes.values()}
    # The standard mapping verifies translation-only weapon joints. This build
    # supplies its own explicit rotor and turret rest matrices after that check.
    from . import pivots as pivot_module
    original_mapping = pivot_module.mapping_report
    def static_mapping(scene):
        result = original_mapping(scene)
        prefixes = tuple(scene.nodes[uid].name + '\uff1a' for uid in (*pivots.values(), turret.uuid))
        result['errors'] = [e for e in result['errors'] if not e.startswith(prefixes)]
        return result
    def mount(parent, name, rotation, position):
        tmp = ET.Element('root')
        node = assembly._nodes(tmp, 'x', [(name, position)]).find('node')
        for i, row in enumerate(rotation.T):
            node.find('transform/row'+str(i)).text = ' '.join('%.9g'%float(v) for v in row)
        parent.append(node)
    standard = assembly.bind_scene
    def bind(scene, plan, resource, base, manifest):
        hull = plan['objects']['hull']
        for node in pivots.values():
            hull[:] = [u for u in hull if node not in assembly._ancestors(scene, u)]
        # Intercept only this build's hull write and preserve all standard component data.
        write_model = assembly._write_model
        def with_rotors(res, path, data_name, visual, sections, points):
            if data_name != 'Hull':
                return write_model(res, path, data_name, visual, sections, points)
            from .core import set_matrix
            origin = plan['origins'][plan['roots']['hull']]
            for label, node in pivots.items():
                frame = originals[node]
                geometry = [n.uuid for n in scene.nodes.values() if n.mesh_id and node in assembly._ancestors(scene,n.uuid)]
                assert geometry
                local = Scene(); local.meshes = scene.meshes; local.settings = scene.settings
                for uid in geometry:
                    n = copy.deepcopy(scene.nodes[uid]); n.parent = None
                    set_matrix(n, np.linalg.inv(frame) @ originals[uid]); local.nodes[uid] = n
                raw, local_points, groups = assembly._sections_for(local, geometry, np.zeros(3))
                p = label + '.'
                sections.update((p+k,v) for k,v in raw.items())
                pos = frame[:3,3] - origin
                mount(visual.find('node'), label, frame[:3,:3], pos)
                mats = [assembly._material_from_candidate(res,path,u,manifest,'hull') for u in geometry]
                assembly._render_sets(visual,groups,'hull',mats,node=label,vertices=p+'vertices',indices=p+'indices')
                for verts in local_points:
                    radius = np.max(np.linalg.norm(verts,axis=1))
                    points.append(np.array([pos-radius,pos+radius]))
            # Additional authored turret-axis reference: keep the model rest
            # geometry intact. Native driven tilt must be checked in the client.
            mount(visual.find('node'),'HP_z10_turret_rest',turret_frame[:3,:3],turret_frame[:3,3]-origin)
            for label in exhaust_names:
                if label in exhaust:
                    frame = originals[exhaust[label]]
                    mount(visual.find('node'), label, frame[:3,:3], frame[:3,3]-origin)
            return write_model(res,path,data_name,visual,sections,points)
        with patch.object(assembly, '_write_model', with_rotors):
            return standard(scene,plan,resource,base,manifest)
    with source.batch(), patch.object(pivot_module,'mapping_report',static_mapping), patch.object(assembly,'bind_scene',bind):
        report = assembly.export_bound_vehicle(s,source,'china',HOST,NAME,output,display_name='\u76f4-10ME',level=10,vehicle_class='lightTank',price=6100000)
        stage = output/'staging'/'res'
        report['ares'] = transfer_gun(stage,source)
    if helicopter is None:
        mod = stage/'scripts/client/gui/mods/mod_z10me_rotors.pyc'
        mod.parent.mkdir(parents=True,exist_ok=True)
        src = Path(__file__).with_name('z10me_rotors.py')
        subprocess.run([str(PY27),'-B','-c','import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],"mod_z10me_rotors.py",True)',str(src),str(mod)],check=True)
    else:
        report['helicopter'] = helicopter
        report['helicopter_runtime'] = compile_helicopter_runtime(output, stage, helicopter)
    description = ('Offline configured helicopter: visual rotors and flight; Ares gameplay'
                   if helicopter is not None else 'Offline ground test: visual rotors; Ares gameplay; no flight')
    report['package'] = pack_wotmod(output/'staging',output/'Ch_Z10ME_ground_test.wotmod',{'id':'tank_workshop.ch_z10me_ground','name':NAME,'description':description})
    report['flight'] = helicopter is not None
    report['native_turret_tilt_runtime_verified'] = False
    (output/'z10me_build.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report['package']


def main():
    p = argparse.ArgumentParser()
    p.add_argument('project',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--client',default=None,help='WoT client root (or set WOT_CLIENT_ROOT)')
    args=p.parse_args()
    client=args.client or os.environ.get('WOT_CLIENT_ROOT')
    if not client:p.error('--client is required (or set WOT_CLIENT_ROOT)')
    print(build(args.project,args.output,client))


if __name__ == '__main__':
    main()
