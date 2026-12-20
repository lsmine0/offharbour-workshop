"""J5-only Tesak autocannon overlay. Never installs or edits the input package.

build_overlay(package, sources, scene=None) -> (resource bytes mapping, audit)
build_package(package, output, sources, scene=None) -> audit
Scene.settings['j5_weapon'] optionally sets he_penetration/explosion_radius/max_distance.
Optional he_damage (>0, finite) overrides HE armor damage, including existing
blastWave/shellFragments/armorSpalls; omission preserves native donor damage.
Optional gun_yaw_limit_degrees (0..180), gun_pitch_limit_degrees (0..90),
and turret_rotation_speed_degrees (>0..360 degrees/second) default to None.
"""
import copy
import hashlib
from pathlib import Path
import re
import zipfile
import xml.etree.ElementTree as ET
from .native import parse_xml
from .native_assembly import _effective_gun, _signature
from .gun_performance import _number, _set
from .vehicles import _free, serialize_xml

PREFIX = 'scripts/item_defs/vehicles/china/'
DONOR_PREFIX = 'scripts/item_defs/vehicles/czech/'
DONOR = 'Cz34_Vz_71_Tesak'
DONOR_GUN = '_57_mm_automaticky_dvojkanon_535T'
NAME = 'Ch_J5Ground'
GUN = 'Gun_Ch_J5Ground_Tesak'
# Appearance/binding stays J5. All other donor fields, including future mechanism
# fields, are retained rather than enumerating a fragile performance allowlist.
APPEARANCE = ('models', 'hitTester', 'armor', 'camouflage', 'customization',
              'customizationSlots', 'prefabs', 'shotOffset', 'pitchLimits',
              'turretYawLimits', 'staticTurretYaw')


def _node_bytes(node):
    node = copy.deepcopy(node)
    node.tail = None
    return ET.tostring(node, encoding='utf-8')


def _append(raw, closing_tag, node):
    closing = ('</' + closing_tag + '>').encode()
    if raw.count(closing) != 1:
        raise ValueError('expected unique XML closing tag: ' + closing_tag)
    return raw.replace(closing, _node_bytes(node) + closing)


def _replace(raw, tag, replacement):
    # Scoped callers pass the isolated guns block or unique private vehicle name.
    pattern = rb'<' + tag.encode() + rb'(?:\s[^>]*)?>.*?</' + tag.encode() + rb'>'
    matches = list(re.finditer(pattern, raw, re.S))
    if len(matches) != 1:
        raise ValueError('expected one XML block: ' + tag)
    match = matches[0]
    return raw[:match.start()] + replacement + raw[match.end():]


def _allocate(registry, name, used, *, shell=False):
    existing = registry.find(name if shell else 'ids/' + name)
    if existing is not None:
        return int(existing.findtext('id') if shell else existing.text)
    return _free(used)


def _registry_raw(files, sources, rel):
    raw = files.get(rel)
    if raw is None:
        raw = serialize_xml(sources.xml(rel, True))
    # Byte-preserving insertion intentionally requires textual package XML.
    ET.fromstring(raw)
    return raw


def build_overlay(package, sources, scene=None, *, he_penetration=200, explosion_radius=3, max_distance=None):
    """Read only four package XML entries and return an in-memory overlay."""
    wanted = {PREFIX + NAME + '.xml', PREFIX + 'list.xml',
              PREFIX + 'components/guns.xml', PREFIX + 'components/shells.xml'}
    with zipfile.ZipFile(package) as archive:
        if len(archive.namelist()) != len(set(archive.namelist())):
            raise ValueError('duplicate package members')
        members = set(archive.namelist())
        files = {rel: archive.read('res/' + rel) for rel in wanted if 'res/' + rel in members}
    return build_resource_overlay(files, sources, scene, he_penetration=he_penetration,
                                  explosion_radius=explosion_radius, max_distance=max_distance)


def _optional_setting(settings, name, maximum, *, zero=True):
    value = settings.get(name)
    if value is None:
        return None
    value = _number(value, name, zero=zero)
    if value > maximum:
        raise ValueError(name + ' must be <= ' + str(maximum))
    return value


def _gun_arcs(gun, yaw, pitch):
    # Native item definitions use degrees, down-positive pitch, with curve
    # abscissae normalized to 0..1 for a full 0..360 degree revolution.
    if yaw is not None:
        _set(gun, 'turretYawLimits', format(-yaw, '.15g') + ' ' + format(yaw, '.15g'))
        for node in list(gun.findall('staticTurretYaw')):
            try:
                fixed = float(node.text)
            except (TypeError, ValueError):
                fixed = None
            if yaw > 0 or fixed != 0:
                gun.remove(node)
    if pitch is not None:
        for node in list(gun.findall('staticPitch')):
            if pitch > 0 or node.text not in ('0', '0.0', '-0'):
                gun.remove(node)
        for node in list(gun.findall('pitchLimits')):
            gun.remove(node)
        limits = ET.SubElement(gun, 'pitchLimits')
        for field, value in (('minPitch', -pitch), ('maxPitch', pitch)):
            ET.SubElement(limits, field).text = '0 {0} 1 {0}'.format(format(value, '.15g'))


def build_resource_overlay(files, sources, scene=None, *, he_penetration=200, explosion_radius=3, max_distance=None):
    """Build from res-relative XML bytes, without mutating files or Scene.

    New IDs are deterministic highest free IDs in the merged China registry.
    Rebuilding our output keeps its IDs. Existing definitions remain byte-identical.
    The caller controls output locations; this function performs no writes.
    """
    settings = getattr(scene, 'settings', {}).get('j5_weapon', {})
    damage = _number(settings['he_damage'], 'he_damage') if 'he_damage' in settings else None
    penetration = _number(settings.get('he_penetration', he_penetration), 'he_penetration')
    radius = _number(settings.get('explosion_radius', explosion_radius), 'explosion_radius', zero=True)
    distance = settings.get('max_distance', max_distance)
    distance = _number(distance, 'max_distance') if distance is not None else None
    yaw = _optional_setting(settings, 'gun_yaw_limit_degrees', 180)
    pitch = _optional_setting(settings, 'gun_pitch_limit_degrees', 90)
    turret_speed = _optional_setting(settings, 'turret_rotation_speed_degrees', 360, zero=False)
    path = PREFIX + NAME + '.xml'
    vehicle = parse_xml(files[path], item_defs=True)
    guns_path, shells_path = [PREFIX + 'components/' + kind + '.xml' for kind in ('guns', 'shells')]
    gun_raw = _registry_raw(files, sources, guns_path)
    shell_raw = _registry_raw(files, sources, shells_path)
    registry, shells = ET.fromstring(gun_raw), ET.fromstring(shell_raw)
    merged_guns = sources.xml(guns_path, True)
    merged_shells = sources.xml(shells_path, True)
    used_guns = {int(n.text) for root in (registry, merged_guns) for n in root.findall('ids/*')}
    used_shells = {int(n.findtext('id')) for root in (shells, merged_shells) for n in root if n.find('id') is not None}
    donor_vehicle = sources.xml(DONOR_PREFIX + DONOR + '.xml')
    blocks = donor_vehicle.findall('turrets0/*/guns/' + DONOR_GUN)
    if len(blocks) != 1:
        raise ValueError('Tesak gun must resolve exactly once')
    donor = _effective_gun(blocks[0], sources.xml(DONOR_PREFIX + 'components/guns.xml', True))
    donor_shells = sources.xml(DONOR_PREFIX + 'components/shells.xml', True)
    if donor.find('autoShoot') is None or donor.find('clip') is None:
        raise ValueError('expected native Tesak autoShoot + clip mechanism')
    turret = vehicle.find('turrets0/*')
    installed = turret.find('guns')
    if len(installed) != 1:
        raise ValueError('J5 must have one main gun')
    host = _effective_gun(installed[0], registry)
    gun = copy.deepcopy(donor)
    gun.tag, gun.text = GUN, None
    for field in APPEARANCE:
        for child in list(gun.findall(field)):
            gun.remove(child)
        for child in host.findall(field):
            gun.append(copy.deepcopy(child))
    _gun_arcs(gun, yaw, pitch)
    host_shots = host.findall('shots/*') if host.tag == GUN else []
    shell_report = []
    for index, shot in enumerate(gun.findall('shots/*')):
        source_name = shot.tag
        if distance is not None:
            _set(shot, 'maxDistance', distance)
        elif index < len(host_shots) and host_shots[index].find('maxDistance') is not None:
            _set(shot, 'maxDistance', host_shots[index].findtext('maxDistance'))
        template = donor_shells.find(source_name)
        if template is None:
            raise ValueError('missing donor shell: ' + source_name)
        shell = copy.deepcopy(template)
        shell.tag = shot.tag = 'Shell_' + NAME + '_Tesak_' + str(index + 1)
        ident = _allocate(shells, shell.tag, used_shells, shell=True)
        used_shells.add(ident)
        _set(shell, 'id', ident)
        is_he = shell.findtext('kind') == 'HIGH_EXPLOSIVE'
        if is_he:
            _set(shot, 'piercingPower', format(penetration, '.15g') + ' ' + format(penetration, '.15g'))
            _set(shell, 'explosionRadius', radius)
            if damage is not None:
                _set(shell.find('damage'), 'armor', damage)
                for impact in ('blastWave', 'shellFragments', 'armorSpalls'):
                    for armor in shell.findall(impact + '/damage/armor'):
                        armor.text = format(damage, '.15g')
        existing = shells.find(shell.tag)
        if existing is None:
            shell_raw = _append(shell_raw, shells.tag, shell)
        else:
            shell_raw = _replace(shell_raw, shell.tag, _node_bytes(shell))
        shell_report.append(dict(name=shell.tag, id=ident, source=source_name, he=is_he))
    if sum(row['he'] for row in shell_report) != 1:
        raise ValueError('expected exactly one native HE shell')
    gun_id = _allocate(registry, GUN, used_guns)
    if registry.find('ids/' + GUN) is None:
        node = ET.Element(GUN); node.text = str(gun_id)
        gun_raw = _append(gun_raw, 'ids', node)
        gun_raw = _append(gun_raw, 'shared', gun)
    else:
        previous = registry.find('shared/' + GUN)
        if previous is None:
            raise ValueError('private gun id exists without definition')
        # Two GUN nodes (id and shared definition), replace the definition only.
        shared_match = re.search(rb'<shared>.*?</shared>', gun_raw, re.S)
        if shared_match is None:
            raise ValueError('missing shared registry section')
        section = _replace(shared_match.group(), GUN, _node_bytes(gun))
        gun_raw = gun_raw[:shared_match.start()] + section + gun_raw[shared_match.end():]
    installed_gun = copy.deepcopy(gun); installed_gun.text = 'shared'
    guns_block = b'<guns>' + _node_bytes(installed_gun) + b'</guns>'
    updated_vehicle = _replace(files[path], 'guns', guns_block)
    if turret_speed is not None:
        # Replace only the selected turret; shared gun rotationSpeed is retained.
        turret = copy.deepcopy(turret)
        _set(turret, 'rotationSpeed', turret_speed)
        turret.find('guns').clear()
        turret.find('guns').append(copy.deepcopy(installed_gun))
        updated_vehicle = _replace(updated_vehicle, turret.tag, _node_bytes(turret))
    overlay = {path: updated_vehicle, guns_path: gun_raw, shells_path: shell_raw}
    list_path = PREFIX + 'list.xml'
    list_raw = _registry_raw(files, sources, list_path)
    listing = ET.fromstring(list_raw)
    entry = listing.find(NAME)
    if entry is None:
        raise ValueError('J5 not registered in China list')
    tags = entry.findtext('tags', '').split()
    if 'autocannon' not in tags:
        _set(entry, 'tags', ' '.join(tags + ['autocannon']))
        overlay[list_path] = _replace(list_raw, NAME, _node_bytes(entry))
    elif list_path not in files:
        overlay[list_path] = list_raw
    for raw in overlay.values():
        ET.fromstring(raw)
    # Runtime refs are global, not Czech-local. Verify these keys really exist.
    for field, resource in [('effects', 'gun_effects.xml'), ('reloadEffect', 'gun_reload_effects.xml')]:
        key = gun.findtext(field)
        if key:
            try:
                effect_registry = sources.xml('scripts/item_defs/vehicles/common/' + resource, True)
            except FileNotFoundError:
                if field == 'reloadEffect':
                    effect_registry = sources.xml('scripts/item_defs/vehicles/common/gun_effects.xml', True)
                else:
                    raise
            if effect_registry.find(key) is None:
                raise ValueError('missing ' + field + ' resource: ' + key)
    report = dict(donor=DONOR, donor_gun=DONOR_GUN, private_gun=GUN, gun_id=gun_id,
                  shells=shell_report, he_damage=damage, he_penetration=penetration, explosion_radius=radius,
                  max_distance=distance, gun_yaw_limit_degrees=yaw, gun_pitch_limit_degrees=pitch, turret_rotation_speed_degrees=turret_speed,
                  mechanism={k: donor.findtext(k) for k in ('clip/count', 'clip/rate', 'reloadTime', 'autoShoot/groupSize')},
                  changed_resources=list(overlay), game_tested=False,
                  appearance_preserved=list(APPEARANCE),
                  source_multigun=ET.tostring(donor_vehicle.find('turrets0/*/multiGun'), encoding='unicode'),
                  multigun_note='Donor turret left/right visual nodes are not transplanted into the J5 model; native autoShoot retained; dualGun absent in source.',
                  unverified=['native descriptor load and held-fire in game', 'J5 muzzle flash/recoil and sound playback', 'HE splash gameplay with local config'])
    return overlay, report


def stage_runtime_weapon(scene, sources, vehicle, files, nation, name):
    """Apply the opt-in Scene setting after performance export and before packing.

    Mutates files and the passed vehicle only after every XML/resource check passes.
    Parent exporters can store the return value in their report. For non-J5 scenes
    this is a no-op; registries must be refreshed from files if held separately.
    """
    if not getattr(scene, 'settings', {}).get('j5_weapon'):
        return dict(applied=False, reason='no j5_weapon setting')
    if nation != 'china' or name != NAME:
        raise ValueError('j5_weapon setting only supports china/Ch_J5Ground')
    prepared = dict(files)
    prepared[PREFIX + NAME + '.xml'] = serialize_xml(vehicle)
    overlay, report = build_resource_overlay(prepared, sources, scene)
    replacement = ET.fromstring(overlay[PREFIX + NAME + '.xml'])
    vehicle.clear()
    vehicle.tag = replacement.tag
    vehicle.attrib.update(replacement.attrib)
    vehicle.text, vehicle.tail = replacement.text, replacement.tail
    vehicle.extend(copy.deepcopy(list(replacement)))
    files.update(overlay)
    report['applied'] = True
    return report


def build_package(package, output, sources, scene=None, **parameters):
    """Write a new combined package, preserving every untouched member's bytes."""
    package, output = Path(package), Path(output)
    if package.resolve() == output.resolve() or output.exists():
        raise ValueError('output must be a new path distinct from input')
    overlay, report = build_overlay(package, sources, scene, **parameters)
    replacements = {'res/' + key: value for key, value in overlay.items()}
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(output, 'x') as dst:
        dst.comment = src.comment
        for member in src.infolist():
            dst.writestr(member, replacements.pop(member.filename, src.read(member.filename)))
        for name, raw in replacements.items():
            dst.writestr(name, raw, compress_type=zipfile.ZIP_STORED)
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(output) as dst:
        changed = {'res/' + key for key in overlay}
        untouched = [n for n in src.namelist() if n not in changed]
        if any(src.read(n) != dst.read(n) for n in untouched):
            raise AssertionError('untouched member changed')
        report['byte_identical_members'] = len(untouched)
    report.update(output=str(output), sha256=hashlib.sha256(output.read_bytes()).hexdigest())
    return report
