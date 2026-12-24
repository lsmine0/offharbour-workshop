"""Checks for the shared/local gun effects path verified on FV4201 183."""
from pathlib import Path, PurePosixPath
from .native import parse_xml

REGISTRY='scripts/item_defs/vehicles/common/gun_effects.xml'


def loose_registry_path(sources):
    root=getattr(sources,'root',None);version=getattr(sources,'version',None)
    if root is None or not version:return None
    path=Path(root)/'res_mods'/str(version)/REGISTRY
    return path if path.is_file() else None


def check_vehicle_guns(read,vehicle_rel,*,loose_registry=None):
    from .load_diagnostics import Finding
    from .native_assembly import _effective_gun
    findings=[]
    def add(code,status,path,reason,remedy,**details):
        findings.append(Finding('gun.'+code,status,str(path),reason,remedy,details))
    def raw(rel):
        value=read(rel)
        return value[0] if isinstance(value,tuple) else value
    def xml(rel):return parse_xml(raw(rel),item_defs=True)
    try:vehicle=xml(vehicle_rel)
    except (OSError,ValueError,KeyError):return findings  # Definition reader reports this.
    name=PurePosixPath(vehicle_rel).stem
    private=[g for turrets in vehicle if turrets.tag.startswith('turrets')
             for turret in turrets for holder in turret.findall('guns')
             for g in holder if g.tag.startswith('Gun_'+name+'_')]
    if not private:return findings
    nation=PurePosixPath(vehicle_rel).parent.name
    guns_path='scripts/item_defs/vehicles/'+nation+'/components/guns.xml'
    try:registry=xml(guns_path)
    except (OSError,ValueError,KeyError) as error:
        add('registry','fail',guns_path,'Private gun registry read failed: '+str(error),'Regenerate complete gun IDs and shared registration.');return findings
    try:effects=xml(REGISTRY)
    except (OSError,ValueError,KeyError) as error:
        add('effects_registry','fail',REGISTRY,'Muzzle effect registry read failed: '+str(error),'Export the referenced muzzle effect registry.');return findings
    for gun in private:
        path=vehicle_rel+' :: '+gun.tag
        shared=registry.find('shared/'+gun.tag)
        valid=(gun.text or '').strip()=='shared' and shared is not None and len(registry.findall('ids/'+gun.tag))==1
        add('shared_installation','pass' if valid else 'fail',path,
            'Private gun shared definition, unique ID and per-vehicle shared reference are paired.' if valid else 'Private gun does not use complete shared definition and per-vehicle shared reference; inline paths may silently get effects=None.',
            'Define the complete gun in guns.xml/shared, write shared in the vehicle install node text, and keep explicit effects override.')
        if not valid:continue
        effective=_effective_gun(gun,registry);key=(effective.findtext('effects') or '').strip()
        effect=effects.find(key) if key else None
        add('effect_resolution','pass' if effect is not None else 'fail',path,
            'Muzzle effect name parsed successfully: '+key if effect is not None else 'Muzzle effect missing or name not registered: '+key,
            'Ensure per-vehicle effects match the entries in common/gun_effects.xml.',effect=key)
        if effect is None:continue
        sound=effect.find('.//shotSound');pc=(sound.findtext('wwsoundPC') or '').strip() if sound is not None else ''
        npc=(sound.findtext('wwsoundNPC') or '').strip() if sound is not None else ''
        add('shot_sound','pass' if pc and npc else 'fail',path,
            'Player/NPC gun sound events: '+pc+' / '+npc if pc and npc else 'Muzzle effect is missing player or NPC gun sound events.',
            'Add shotSound/wwsoundPC and wwsoundNPC; MP3 preview files are not used for in-game playback.',player_event=pc,npc_event=npc)
        if loose_registry:
            try:
                loose=parse_xml(Path(loose_registry).read_bytes(),item_defs=True);actual=loose.find(key)
                from .package_integration import _signature
                matching=actual is not None and _signature(actual)==_signature(effect)
                add('loose_shadow','pass' if matching else 'warning',loose_registry,
                    'High-priority loose table is consistent with the exported effect.' if matching else 'High-priority loose table is missing or overrides this effect; installing the wotmod alone may still fail.',
                    'GUI direct install backs up and syncs missing registrations first; external exports must sync this table. Same-name content conflicts must be resolved first.',effect=key)
                if actual is not None and not matching:
                    add('loose_collision','fail',loose_registry,'Same-named muzzle effect content differs from the export: '+key,'Verify the same-name source; do not overwrite existing different content.')
            except (OSError,ValueError) as error:
                add('loose_shadow','fail',loose_registry,'High-priority muzzle table read failed: '+str(error),'Fix the actually-effective table and re-export.')
        for node in effect.iter('file'):
            ref=(node.text or '').strip()
            if not ref:continue
            resolved=None
            for candidate in (ref,ref+'bin') if ref.endswith('.eff') else (ref,):
                try:raw(candidate);resolved=candidate;break
                except (OSError,KeyError):pass
            add('particle_resource','pass' if resolved else 'fail',ref,
                'Particle resource exists: '+resolved if resolved else 'Muzzle particle resource is missing: '+ref,
                'Keep original particle dependencies or export custom particles; supports client .effbin compiled resources.')
        positions={n.text.strip() for n in effect.findall('effects/*/position') if n.text and n.text.strip()!='Scene Root'}
        if not positions:continue
        model=(effective.findtext('models/undamaged') or '').strip()
        try:
            model_xml=xml(model)
            visual=(model_xml.findtext('nodefullVisual') or model_xml.findtext('nodelessVisual') or '').strip()
            if not visual:raise ValueError('model does not reference visual')
            visual=visual if visual.endswith('.visual_processed') else visual+'.visual_processed'
            nodes={n.text.strip() for n in xml(visual).iter('identifier') if n.text}
            missing=sorted(positions-nodes)
            add('muzzle_nodes','fail' if missing else 'pass',model,
                'Muzzle mount is missing: '+', '.join(missing) if missing else 'Muzzle effect mount exists: '+', '.join(sorted(positions)),
                'Export real visual mounts and transforms per the effect position.',required_nodes=sorted(positions))
        except (OSError,ValueError,KeyError) as error:
            add('muzzle_nodes','fail',model or path,'Muzzle model/mount chain read failed: '+str(error),'Check gun models/undamaged → model → visual references.')
    return findings
