"""Reference-only, same-nation native single-main assembly; no geometry writers."""
from pathlib import Path, PurePosixPath
import copy
import hashlib
import json
from .vehicles import clone_host, serialize_xml, emit_icons
from .exporter import pack_wotmod
from .native import parse_xml
from .component_library import list_vehicle_parts, _resource_path, _read_reference

ROLES = ('chassis', 'hull', 'turret', 'gun')


def _signature(element):
    return (element.tag, tuple(sorted(element.attrib.items())),
            (element.text or '').strip(), tuple(_signature(c) for c in element))


def _effective_gun(block, registry):
    shared = registry.find('shared/' + block.tag)
    if (block.text or '').strip() == 'shared':
        if shared is None:
            raise ValueError('Shared gun definition missing: ' + block.tag)
        effective = copy.deepcopy(shared)
        for child in block:
            for previous in list(effective.findall(child.tag)):
                effective.remove(previous)
            effective.append(copy.deepcopy(child))
        return effective
    return copy.deepcopy(block)


def _closure(sources, models):
    """Check model -> visual -> primitives/textures; never copy resources."""
    dependencies = {}
    edges = []

    def record(path):
        raw, origin = sources.read(path)
        dependencies[path] = {'path': path, 'origin': origin, 'exists': True,
                              'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        return raw

    def reference(value, near, suffix=''):
        path, raw = _read_reference(sources, value, near, suffix)
        record(path)
        edges.append({'from': near, 'to': path})
        return path, raw

    for model in sorted(set(models)):
        model = _resource_path(model)
        root = parse_xml(record(model))
        visual = (root.findtext('nodefullVisual') or root.findtext('nodelessVisual') or '').strip()
        if not visual:
            raise ValueError('model has no visual reference: ' + model)
        visual_path, raw = reference(visual, model, '.visual_processed')
        visual_root = parse_xml(raw)
        primitives = (visual_root.findtext('primitivesName') or '').strip()
        if primitives:
            if primitives.endswith('.primitives'):
                primitives = primitives[:-len('.primitives')]
            reference(primitives, visual_path, '.primitives_processed')
        else:
            path = str(PurePosixPath(visual_path).with_suffix('.primitives_processed'))
            record(path)
            edges.append({'from': visual_path, 'to': path})
        for texture in visual_root.iter('Texture'):
            if (texture.text or '').strip():
                reference(texture.text.strip(), visual_path)
    return list(dependencies.values()), edges


def export_native_vehicle(scene, sources, nation, host, name, output_dir, *,
                          display_name, level, vehicle_class, price=1000, health=None):
    """Export five clone XML files, merged shells, and host icons in one wotmod.

    native_parts contains exactly one catalog entry per role. Body roles must
    refer to host. native_pitch_policy='host' overrides only full pitchLimits;
    'donor' preserves the donor's angles. Client inputs always stay read-only.
    """
    from .armor_export import ensure_armor_exportable
    ensure_armor_exportable(scene)
    output = Path(output_dir)
    if output.exists():
        raise ValueError('Native vehicle output directory should be a new directory.')
    settings = scene.settings
    parts = settings.get('native_parts')
    if not isinstance(parts, list) or len(parts) != 4 or any(not isinstance(p, dict) for p in parts):
        raise ValueError('native_parts requires four single roles: chassis/hull/turret/gun.')
    selected = {}
    for part in parts:
        role = part.get('role')
        if role not in ROLES or role in selected:
            raise ValueError('native_parts requires four single roles.')
        if part.get('nation') != nation:
            raise ValueError('Native assembly only supports same-nation guns.')
        if role != 'gun' and part.get('vehicle') != host:
            raise ValueError('chassis/hull/turret must come from host; only gun swap is supported.')
        selected[role] = dict(part)
    for node in getattr(scene, 'nodes', {}).values():
        if getattr(node, 'role', None) in ('gun', 'turret'):
            if getattr(node, 'settings', {}).get('weapon', {}).get('control', 'main') != 'main':
                raise ValueError('Native assembly only supports single main.')
    for role in ('gun', 'turret'):
        if sum(getattr(n, 'role', None) == role for n in getattr(scene, 'nodes', {}).values()) > 1:
            raise ValueError('Native assembly only supports single main.')
    catalogs = {}
    for role, part in selected.items():
        vehicle = part.get('vehicle')
        if vehicle not in catalogs:
            catalogs[vehicle] = list_vehicle_parts(sources, nation, vehicle)
        if not any(all(part.get(k) == item.get(k) for k in
                       ('nation', 'vehicle', 'role', 'label', 'model', 'origin'))
                   for item in catalogs[vehicle]):
            raise ValueError('Native part inconsistent with source definition: ' + role)
    prefix = f'scripts/item_defs/vehicles/{nation}/'
    host_root = sources.xml(prefix + host + '.xml')
    donor_path = prefix + selected['gun']['vehicle'] + '.xml'
    donor_root = sources.xml(donor_path)
    host_turrets = host_root.find('turrets0')
    if host_turrets is None or len(host_turrets) != 1:
        raise ValueError('Native assembly requires a single main turret host.')
    if host_turrets[0].tag != selected['turret']['label']:
        raise ValueError('Selected turret is not the host main turret.')
    candidates = []
    donor_turrets = donor_root.find('turrets0')
    if donor_turrets is not None:
        for turret in donor_turrets:
            for gun in turret.findall('guns/' + selected['gun']['label']):
                candidates.append((turret.tag, gun))
    if len(candidates) != 1:
        raise ValueError('donor turrets0 requires a unique matching gun: ' + selected['gun']['label'])
    donor_turret, donor_gun = candidates[0]
    registry = sources.xml(prefix + 'components/guns.xml', True)
    if registry.find('ids/' + donor_gun.tag) is None:
        raise ValueError('Same-nation gun ID registration missing: ' + donor_gun.tag)
    donor_effective = _effective_gun(donor_gun, registry)
    if donor_effective.findtext('models/undamaged', '').strip() != selected['gun']['model']:
        raise ValueError('Gun model inconsistent with selection.')
    host_guns = host_turrets[0].find('guns')
    if host_guns is None or not len(host_guns):
        raise ValueError('Host main turret has no gun.')
    host_effective = _effective_gun(host_guns[0], registry)
    policy = settings.get('native_pitch_policy', 'host')
    if policy not in ('host', 'donor'):
        raise ValueError('native_pitch_policy only supports host or donor.')
    replacement = copy.deepcopy(donor_gun)
    if policy == 'host':
        pitch = host_effective.find('pitchLimits')
        if pitch is None:
            raise ValueError('Host gun is missing pitchLimits; donor policy can be explicitly chosen.')
        for old in list(replacement.findall('pitchLimits')):
            replacement.remove(old)
        replacement.append(copy.deepcopy(pitch))
    baseline_listing = sources.xml(prefix + 'list.xml', True)
    baseline_regs = {k: sources.xml(prefix + 'components/' + k + '.xml', True)
                     for k in ('chassis', 'turrets', 'guns')}
    result = clone_host(sources, nation, host, name, display_name=display_name,
                        level=level, vehicle_class=vehicle_class, price=price, health=health,
                        vehicle_health=settings.get('vehicle_health'))
    vehicle = result['vehicle_xml']
    target_turret = vehicle.find('turrets0')[0]
    target_guns = target_turret.find('guns')
    if target_guns is None:
        raise ValueError('Cloned main turret is missing guns.')
    for gun in list(target_guns):
        target_guns.remove(gun)
    target_guns.append(replacement)
    from .pitch_limits import resolve_pitch_limits, apply_pitch_limits, apply_pitch_limits_bytes
    main_gun_node = next((node for node in getattr(scene, 'nodes', {}).values()
                          if node.role == 'gun' and node.settings.get('weapon', {}).get('control', 'main') == 'main'), None)
    pitch_report = apply_pitch_limits(replacement, resolve_pitch_limits(scene, main_gun_node))
    if pitch_report:
        sidecar = prefix + name + '_siege_mode.xml'
        if sidecar in result['files']:
            updated, touched = apply_pitch_limits_bytes(
                result['files'][sidecar], (pitch_report['min_pitch'], pitch_report['max_pitch']))
            if touched:
                result['files'][sidecar] = updated
            pitch_report['siege_guns'] = touched
    from .native_mount_export import apply_native_mounts
    mount_edit = apply_native_mounts(scene, vehicle, host_root=host_root)
    for original in baseline_listing:
        current = result['listing'].find(original.tag)
        if current is None or _signature(current) != _signature(original):
            raise ValueError('Original vehicle manifest entry was changed: ' + original.tag)
    for kind, original in baseline_regs.items():
        current = result['registries'][kind]
        for section in original:
            for entry in section:
                found = current.find(section.tag + '/' + entry.tag)
                if found is None or _signature(found) != _signature(entry):
                    raise ValueError('Original component registration was changed: ' + kind + '/' + entry.tag)
    shell_path = prefix + 'components/shells.xml'
    shells = sources.xml(shell_path, True)
    shell_names = {entry.tag for entry in shells}
    # The full merged guns registry is emitted, so every shared gun must resolve,
    # including unrelated base guns restored beneath a higher-priority mod layer.
    shot_references = []
    shared_guns = result['registries']['guns'].find('shared')
    for gun in list(shared_guns) if shared_guns is not None else []:
        shot_references.extend((gun.tag, shot.tag) for shot in gun.findall('shots/*'))
    shot_references.extend((replacement.tag, shot.tag) for shot in replacement.findall('shots/*'))
    shot_references.extend((replacement.tag, shot.tag)
                           for shot in _effective_gun(replacement, registry).findall('shots/*'))
    missing = sorted({gun + '/shots/' + shell for gun, shell in shot_references
                      if shell not in shell_names})
    if missing:
        raise ValueError('Same-nation ammo definition missing: ' + ', '.join(missing))
    result['files'][shell_path] = serialize_xml(shells)
    models = [n.text.strip() for n in vehicle.findall('.//models/*') if (n.text or '').strip()]
    effective = _effective_gun(replacement, registry)
    models += [n.text.strip() for n in effective.findall('models/*') if (n.text or '').strip()]
    dependencies, edges = _closure(sources, models)
    from .battle_mount import apply_battle_turret_joint, battle_request_from_xml
    battle_settings = dict(scene.settings.get('battle_mount') or {})
    if battle_settings.get('separate'):
        battle_request = battle_settings
    else:
        # Default: battle follows the hangar, derived from the exported XML mounts.
        battle_request = battle_request_from_xml(vehicle)
        if battle_settings.get('force'):
            battle_request['force'] = True
    try:
        battle_mount = apply_battle_turret_joint(scene, vehicle, sources, name, nation=nation, host=host,
                                                 request=battle_request)
    except ValueError as error:
        if battle_settings.get('separate'):
            raise
        # Following the hangar is a convenience: a part whose visual carries no
        # joint must not abort the export. Keep the shared resources and say so.
        battle_mount = {'enabled': False, 'private_files': {}, 'private_paths': [],
                        'private_dir': None, 'changed_states': {}, 'joints': {},
                        'skipped_reason': str(error),
                        'note': 'Battle mount could not follow automatically (part visual has no mount node); this package battle uses the original shared visual resources.'}
    for rel, raw in battle_mount.get('private_files', {}).items():
        if rel in result['files']:
            raise ValueError('Battle mount resource conflicts with an existing file: ' + rel)
        result['files'][rel] = raw
    battle_mount.pop('private_files', None)
    source_definitions = []
    for path in dict.fromkeys([prefix + 'list.xml', prefix + host + '.xml', donor_path] +
                              [prefix + 'components/' + k + '.xml' for k in baseline_regs] +
                              [shell_path]):
        raw, origin = sources.read(path)
        source_definitions.append({'path': path, 'origin': origin, 'bytes': len(raw),
                                   'sha256': hashlib.sha256(raw).hexdigest()})
    from .armor_binding import apply_native_armor
    vehicle,armor_report=apply_native_armor(scene,sources,nation,name,vehicle,result['files'])
    result['vehicle_xml']=vehicle
    from .gun_performance import apply_gun_performance
    from .turret_performance import apply_turret_rotation_speed, apply_turret_yaw_limits
    from .chassis_performance import apply_chassis_performance
    chassis_performance_report = apply_chassis_performance(scene, vehicle)
    from .mobility_performance import apply_mobility_performance
    mobility_performance_report = apply_mobility_performance(
        scene, vehicle, sources=sources, nation=nation, host=host, registries=result['registries'])
    turret_performance_report = apply_turret_rotation_speed(scene, vehicle)
    from .internal_modules import apply_module_health
    module_health_report = apply_module_health(scene, sources, nation, vehicle, result['files'])
    yaw_report = apply_turret_yaw_limits(scene, vehicle, result['registries']['guns'])
    performance_report = apply_gun_performance(scene, sources, nation, name, vehicle, result['files'], result['registries'])
    from .j5_weapon_build import stage_runtime_weapon
    j5_weapon_report = stage_runtime_weapon(scene, sources, vehicle, result['files'], nation, name)
    if j5_weapon_report.get('applied'):
        result['registries']['guns'] = parse_xml(result['files'][prefix + 'components/guns.xml'], item_defs=True)
    result['files'][prefix + name + '.xml'] = serialize_xml(vehicle)
    output.mkdir(parents=True, exist_ok=False)
    resources = output / 'staging' / 'res'
    for rel, raw in result['files'].items():
        dest = resources / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as stream:
            stream.write(raw)
    icons = emit_icons(sources, nation, host, name, resources)
    from .j5_pitch_build import stage_runtime
    roll_runtime = stage_runtime(scene, vehicle, resources, output / 'generated_roll',
                                 nation=nation, host=host, name=name)
    package = pack_wotmod(output / 'staging', output / (name + '.wotmod'),
                          {'id': 'tank_workshop.' + name, 'name': name,
                           'description': 'Native assembly: host body, donor gun; not game validated'}, watermark=True)
    report = {'kind': 'native_assembly', 'provider': 'native_assembly', 'mode': 'wotmod_only',
              'pyc': [], 'res_mods': None, 'reasons': [], 'game_tested': False,
              'vehicle_definition_generated': True, 'nation': nation, 'host': host, 'name': name,
              'vehicle_id': result['vehicle_id'], 'component_ids': result['component_ids'],
              'native_parts': [selected[r] for r in ROLES], 'files': list(result['files']),
              'icons': icons, 'wotmod': package, 'package': package,
              'vehicle_manifest': 'data/native_manifest.json', 'dependencies': dependencies,
              'resource_edges': edges, 'source_definitions': source_definitions,
              'resource_policy': 'existence_only_no_copy' if not battle_mount.get('enabled') else 'existence_only_plus_declared_battle_mount_copy',
              'battle_mount': battle_mount, 'mount_edit': mount_edit,
              'shells': {'path': shell_path, 'count': len(shell_names),
                         'validated_shot_references': len(shot_references),
                         'merged_same_nation': True, 'existing_entries_preserved': True},
              'original_registries_stable': True, 'original_listing_stable': True,'id_inventory':result.get('id_inventory',{}),
              'gun': {'label': donor_gun.tag, 'vehicle_xml': donor_path,
                      'turret': donor_turret, 'origin': selected['gun']['origin'],
                      'shared': (donor_gun.text or '').strip() == 'shared',
                      'registry': prefix + 'components/guns.xml',
                      'registry_id': registry.findtext('ids/' + donor_gun.tag),
                      'model': selected['gun']['model'], 'pitch_policy': policy,
                      'gunPosition': target_turret.findtext('gunPosition')},
              'notes': ['Only the new vehicle replaces the complete donor gun block; shared definitions and original IDs remain unchanged.',
                        'Host policy only when the new vehicle gun block fully covers host pitchLimits; donor sounds and shots are kept.'
                        if policy == 'host' else 'Keep donor complete pitchLimits, sounds and shots.',
                        'Native model, visual, primitives and textures are only checked for existence, not copied or rewritten.']}
    if roll_runtime is not None:
        report['roll_runtime'] = roll_runtime
        report['pyc'] = roll_runtime['private_paths']
        report['files'].extend(roll_runtime['private_paths'])
    report['native_armor'] = armor_report
    report['pitch_limits'] = pitch_report
    report['turret_yaw_limits'] = yaw_report
    report['chassis_performance'] = chassis_performance_report
    report['mobility_performance'] = mobility_performance_report
    report['turret_performance'] = turret_performance_report
    report['j5_weapon'] = j5_weapon_report
    report['gun_performance'] = performance_report
    report['internal_module_health'] = module_health_report
    with (output / 'native_manifest.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    return report


def diagnose_native_export(report, sources):
    """Verify byte-identical native dependencies and data-only package contents."""
    import zipfile
    from .load_diagnostics import Finding
    findings=[]
    def add(code,status,path,reason):
        findings.append(Finding(code,status,str(path),reason,'Original resources are kept; verify the independent new vehicle in-game.'))
    package=Path(report['wotmod']['path'])
    expected=report['wotmod'].get('sha256')
    actual=hashlib.sha256(package.read_bytes()).hexdigest()
    add('native.package_hash','pass' if expected==actual else 'fail',package,'Single-package SHA256 and export record'+('consistent.' if expected==actual else 'inconsistent.'))
    from .package_integration import _members, _hash_stream
    suffixes = ('.model', '.visual_processed', '.primitives_processed', '.dds', '.pyc')
    standalone = report.get('standalone_candidate')
    compatible = bool(standalone or report['wotmod'].get('compatibility_integrated'))
    candidate = standalone or report['wotmod']
    battle = report.get('battle_mount') or {}
    declared = {('res/' + str(rel)).casefold() for rel in battle.get('private_paths', [])}
    declared.update(('res/'+str(rel)).casefold() for rel in (report.get('native_armor') or {}).get('private_paths',[]))
    declared.update(('res/'+str(rel)).casefold() for rel in (report.get('roll_runtime') or {}).get('private_paths',[]))
    errors = []
    if compatible and not standalone:
        errors.append('Compatibility report is missing standalone_candidate.')
    try:
        candidate_path = Path(candidate['path'])
        candidate_hash = hashlib.sha256(candidate_path.read_bytes()).hexdigest()
        if compatible:
            same = candidate_hash == candidate.get('sha256')
            add('native.candidate_hash', 'pass' if same else 'fail', candidate_path, 'Standalone candidate SHA256 checked against export record.')
            if not same:
                errors.append('Standalone candidate SHA256 inconsistent.')
        with zipfile.ZipFile(candidate_path) as candidate_archive:
            unexpected = [info.filename for key, info in _members(candidate_archive).items()
                          if info.filename.lower().endswith(suffixes) and key not in declared]
            if unexpected:
                errors.append('Standalone candidate unexpectedly rebuilt resources: ' + repr(unexpected))
    except (OSError, ValueError, zipfile.BadZipFile, KeyError) as error:
        errors.append('Standalone candidate check failed: ' + str(error))
    with zipfile.ZipFile(package) as archive:
        try:
            members = _members(archive)
            if compatible:
                integration = report.get('compatibility', {})
                preserved = integration.get('preserved_member_hashes')
                preservation_errors = []
                if (integration.get('sha256') != actual or
                        integration.get('candidate', {}).get('sha256') != candidate.get('sha256')):
                    preservation_errors.append('Compatibility manifest and package or standalone candidate SHA256 inconsistent.')
                if not isinstance(preserved, list):
                    preservation_errors.append('Compatibility manifest is missing preserved_member_hashes.')
                    preserved = []
                if integration.get('preserved_members') != len(preserved):
                    preservation_errors.append('Preserved member count inconsistent with manifest.')
                absorbed = {item['path'] for item in integration.get('absorbed_packages', [])}
                verified = set()
                for item in preserved:
                    key = item['path'].casefold()
                    info = members.get(key)
                    if item.get('source') not in absorbed or info is None:
                        preservation_errors.append('Preserved resource missing or source unregistered: ' + item['path'])
                        continue
                    with archive.open(info) as stream:
                        same = _hash_stream(stream) == item.get('sha256')
                    if same:
                        verified.add(key)
                    else:
                        preservation_errors.append('Preserved resource SHA256 inconsistent: ' + item['path'])
                unexpected = [info.filename for key, info in members.items()
                              if info.filename.lower().endswith(suffixes) and key not in verified
                              and key not in declared]
                if unexpected:
                    preservation_errors.append('New resources in the compatibility package are unverified: ' + repr(unexpected))
                add('native.preserved_member_hashes', 'fail' if preservation_errors else 'pass', package,
                    '；'.join(preservation_errors) if preservation_errors else 'Compatibility package original assets per-member SHA256 matches the preserved manifest.')
                errors.extend(preservation_errors)
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
            errors.append('Compatibility resource check failed: ' + str(error))
        reason = 'Standalone candidate did not rebuild models, materials or mechanic scripts; compatibility package original asset SHA256 verified.' if compatible else 'Package does not include rebuilt models, materials or mechanic scripts.'
        add('native.no_geometry_rewrite', 'fail' if errors else 'pass', candidate['path'], '；'.join(errors) if errors else reason)
        target='res/scripts/item_defs/vehicles/'+report['nation']+'/'+report['name']+'.xml'
        root=parse_xml(archive.read(target))
        from .gun_export_checks import check_vehicle_guns, loose_registry_path
        def read_effect_resource(rel):
            member='res/'+rel
            return archive.read(member) if member in archive.namelist() else sources.read(rel)
        findings.extend(check_vehicle_guns(read_effect_resource, target.removeprefix('res/'),
                         loose_registry=loose_registry_path(sources)))
        listing=parse_xml(archive.read('res/scripts/item_defs/vehicles/'+report['nation']+'/list.xml'))
        entry=listing.find(report['name'])
        valid=root.tag==report['name'] and entry is not None and entry.findtext('id')==str(report['vehicle_id'])
        add('native.new_registration','pass' if valid else 'fail',target,'New vehicle independent name and ID registration'+('consistent.' if valid else 'inconsistent.'))
    for dependency in report['dependencies']:
        try:
            raw,origin=sources.read(dependency['path'])
            same=hashlib.sha256(raw).hexdigest()==dependency['sha256']
            add('native.source_hash','pass' if same else 'fail',dependency['path'],'Native resources exist and are byte-for-byte hash consistent.' if same else 'Native source changed after export.')
        except (OSError,ValueError) as error:add('native.source_hash','fail',dependency['path'],str(error))
    stable=report.get('original_registries_stable') and report.get('original_listing_stable')
    add('native.original_definitions','pass' if stable else 'fail',package,'Original vehicle registration and component definitions are stable.' if stable else 'Original registration stability check is missing.')
    add('native.runtime','unverified',package,'Original model is read directly by the client; hangar and battle acceptance for this independent new vehicle is not yet complete.')
    return findings
