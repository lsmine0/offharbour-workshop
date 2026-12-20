"""Scoped native main-gun performance export; source definitions remain immutable.

reload_times uses native order (near-full first; empty-magazine reload last).
"""
import copy
import hashlib
import math
import re
import xml.etree.ElementTree as ET

from .native import parse_xml
from .native_assembly import _effective_gun
from .vehicles import serialize_xml, _free

KINDS = {'AP': 'ARMOR_PIERCING', 'APCR': 'ARMOR_PIERCING_CR',
         'HE': 'HIGH_EXPLOSIVE', 'HEAT': 'HOLLOW_CHARGE'}
# These mechanisms need independent semantics and are deliberately not flattened.
_UNSUPPORTED = {'autoload', 'autoLoad', 'autoLoader', 'doubleGun', 'doubleGuns',
                'dualGun', 'dualGuns', 'burst', 'burstFire', 'beam', 'continuousFire',
                'autoShoot', 'autoReload', 'reloadingSystem', 'clipBurst'}


def _number(value, name, *, zero=False, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + ': expected finite number')
    if not math.isfinite(value) or value < 0 or (not zero and value == 0):
        raise ValueError(name + ': expected ' + ('nonnegative' if zero else 'positive') + ' finite number')
    if integer and int(value) != value:
        raise ValueError(name + ': expected integer')
    return int(value) if integer else float(value)


def validate_performance(values):
    """Validate a JSON panel payload, returning an independent normalized copy."""
    if not isinstance(values, dict):
        raise ValueError('gun_performance: expected dictionary')
    result = copy.deepcopy(values)
    if type(result.get('version')) is not int or result['version'] != 1:
        raise ValueError('gun_performance.version must be 1')
    mode = result.get('mode')
    if mode not in ('single', 'clip', 'autoreload'):
        raise ValueError('mode must be single, clip or autoreload')
    result.setdefault('sound_profile', 'source')
    profile = result['sound_profile']
    if profile not in ('source', 'auto', '150_plus', '128_149', '105_120') and not (
            isinstance(profile, str) and re.fullmatch(r'effect:[A-Za-z_][A-Za-z0-9_.-]*', profile)):
        raise ValueError('unknown sound_profile')
    for key in ('reload_time', 'burst_interval'):
        result[key] = _number(result.get(key), key)
    result['clip_size'] = _number(result.get('clip_size'), 'clip_size', integer=True)
    if 'max_ammo' in result:
        result['max_ammo'] = _number(result['max_ammo'], 'max_ammo', integer=True)
    if mode != 'single' and result['clip_size'] < 2:
        raise ValueError('clip/autoreload requires clip_size >= 2')
    times = result.get('reload_times')
    if not isinstance(times, list) or (mode == 'autoreload' and len(times) != result['clip_size']):
        raise ValueError('reload_times must be list with clip_size entries for autoreload')
    result['reload_times'] = [_number(v, 'reload_times') for v in times]
    shells = result.get('shells')
    if not isinstance(shells, list) or len(shells) != 3:
        raise ValueError('shells requires exactly three slots')
    for shell in shells:
        if not isinstance(shell, dict) or shell.get('type') not in KINDS:
            raise ValueError('shell.type must be AP/APCR/HE/HEAT')
        for key in ('damage', 'penetration', 'velocity', 'module_damage'):
            shell[key] = _number(shell.get(key), 'shell.' + key)
        shell['penetration_500m'] = _number(shell.get('penetration_500m', shell['penetration']), 'shell.penetration_500m')
        shell['price'] = _number(shell.get('price'), 'shell.price', zero=True, integer=True)
        if 'explosion_radius' in shell:
            shell['explosion_radius'] = _number(shell['explosion_radius'], 'shell.explosion_radius', zero=True)
    return result


def _set(root, path, value):
    current = root
    for key in path.split('/'):
        child = current.find(key)
        if child is None:
            child = ET.SubElement(current, key)
        current = child
    current.text = format(value, '.15g') if isinstance(value, float) else str(value)
    return current


def _pair(text, name):
    values = [float(v) for v in (text or '').split()]
    if not values or len(values) > 2 or any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError('invalid source ' + name)
    return values if len(values) == 2 else values * 2


def _supported(gun):
    bad = [c.tag for c in gun if c.tag in _UNSUPPORTED or
           any(term in c.tag.lower() for term in ('doublegun', 'beam', 'autoload'))]
    if bad:
        raise ValueError('unsupported inherited gun mechanism: ' + ', '.join(bad))


def _selected_guns(sources, gun_part):
    if not isinstance(gun_part, dict) or gun_part.get('role') != 'gun':
        raise ValueError('selected native gun part required')
    prefix = f"scripts/item_defs/vehicles/{gun_part['nation']}/"
    root = sources.xml(prefix + gun_part['vehicle'] + '.xml')
    registry = sources.xml(prefix + 'components/guns.xml', True)
    candidates = []
    for turret in root.findall('turrets0/*'):
        for block in turret.findall('guns/*'):
            if block.tag == gun_part.get('label'):
                gun = _effective_gun(block, registry)
                if gun.findtext('models/undamaged', '').strip() == gun_part.get('model'):
                    candidates.append(gun)
    return candidates


def selected_gun_effect(sources, gun_part):
    effects = {(gun.findtext('effects') or '').strip() for gun in _selected_guns(sources, gun_part)}
    if len(effects) != 1 or '' in effects:
        raise ValueError('Selected gun muzzle effect is missing or not unique: %s / %s' %
                         (gun_part.get('vehicle'), gun_part.get('label')))
    return effects.pop()


def defaults_from_source(sources, gun_part):
    """Read the exact catalog gun label AND model, with shared local overlays."""
    candidates = _selected_guns(sources, gun_part)
    nation, vehicle = gun_part['nation'], gun_part['vehicle']
    prefix = f'scripts/item_defs/vehicles/{nation}/'
    path = prefix + vehicle + '.xml'
    if len(candidates) != 1:
        raise ValueError('selected gun label/model must match exactly once')
    gun = candidates[0]
    _supported(gun)
    shells = sources.xml(prefix + 'components/shells.xml', True)
    shots = list(gun.findall('shots/*'))[:3]
    if not shots:
        raise ValueError('selected gun has no actual shots')
    notes = []
    if len(shots) < 3:
        notes.append('Source has fewer than three shots; final actual shot repeated to fill three slots.')
        shots += [shots[-1]] * (3 - len(shots))
    clip = gun.find('clip')
    count = int(gun.findtext('clip/count', '3'))
    auto = gun.find('autoreload')
    mode = 'autoreload' if auto is not None else 'clip' if clip is not None else 'single'
    reload_time = float(gun.findtext('reloadTime'))
    times = [float(v) for v in gun.findtext('autoreload/reloadTime', '').split()] if auto is not None else [reload_time] * count
    result = dict(version=1, mode=mode, reload_time=reload_time, clip_size=count,
                  max_ammo=int(gun.findtext('maxAmmo', '1')),
                  burst_interval=60 / float(gun.findtext('clip/rate', '30')), reload_times=times, shells=[])
    refs = []
    reverse = {v: k for k, v in KINDS.items()}
    for shot in shots:
        shell = shells.find(shot.tag)
        if shell is None or shell.findtext('kind') not in reverse:
            raise ValueError('missing or unsupported source shell: ' + shot.tag)
        piercing = _pair(shot.findtext('piercingPower'), 'piercingPower')
        item = dict(type=reverse[shell.findtext('kind')], damage=_pair(shell.findtext('damage/armor'), 'armor')[0],
                    module_damage=_pair(shell.findtext('damage/devices'), 'devices')[0],
                    penetration=piercing[0], penetration_500m=piercing[1], velocity=float(shot.findtext('speed')),
                    price=int(shell.findtext('price')))
        if shell.find('explosionRadius') is not None:
            item['explosion_radius'] = float(shell.findtext('explosionRadius'))
        result['shells'].append(item)
        refs.append(shot.tag)
    result['audit_notes'] = notes
    result['source_refs'] = dict(vehicle=path, gun=gun_part['label'], model=gun_part['model'], shots=refs,
                                 guns=prefix + 'components/guns.xml', shells=prefix + 'components/shells.xml')
    return validate_performance(result)


def _registry(sources, files, path):
    return parse_xml(files[path], item_defs=True) if path in files else copy.deepcopy(sources.xml(path, True))


_GUN_EFFECTS_PATH = 'scripts/item_defs/vehicles/common/gun_effects.xml'
_SOUND_EFFECTS = {'150_plus': 'shot_huge', '128_149': 'shot_large', '105_120': 'shot_main'}


def _sound_category(profile, gun):
    if profile == 'source':
        return None
    if profile != 'auto':
        return profile
    text = ' '.join([gun.tag] + [gun.findtext(key, '') for key in ('userString', 'shortUserString')])
    calibers = [float(value) for value in re.findall(r'(?<!\d)(\d{2,3}(?:\.\d+)?)\s*mm', text, re.IGNORECASE)]
    for caliber in calibers:
        if caliber >= 150:
            return '150_plus'
        if 128 <= caliber <= 149:
            return '128_149'
        if 105 <= caliber <= 120:
            return '105_120'
    return None


def _gun_effect_registry(sources):
    layers = getattr(sources, 'layers', None)
    if not callable(layers):
        return copy.deepcopy(sources.xml(_GUN_EFFECTS_PATH, True))
    raw_layers = layers(_GUN_EFFECTS_PATH)
    if not raw_layers:
        raise ValueError('client gun_effects.xml is missing')
    roots = [parse_xml(raw, item_defs=True) for raw, _source in raw_layers]
    result = copy.deepcopy(roots[0])
    have = {node.tag for node in result}
    for lower in roots[1:]:
        for node in lower:
            if node.tag not in have:
                result.append(copy.deepcopy(node))
                have.add(node.tag)
    return result


def _set_gun_sound(sources, gun, vehicle_name, profile):
    category = _sound_category(profile, gun)
    if category is None:
        return {'requested': profile, 'applied': False, 'reason': 'source_or_unmatched_caliber'}, None
    effects_key = (gun.findtext('effects') or '').strip()
    if not effects_key:
        raise ValueError('source gun has no effects key for sound profile')
    registry = _gun_effect_registry(sources)
    source_effect = registry.find(effects_key)
    sound_key = category[7:] if category.startswith('effect:') else _SOUND_EFFECTS[category]
    sound_effect = registry.find(sound_key)
    if source_effect is None or sound_effect is None:
        raise ValueError('gun_effects.xml missing source or sound template')
    private_effect = copy.deepcopy(source_effect)
    source_sound = private_effect.find('.//shotSound')
    template_sound = sound_effect.find('.//shotSound')
    if source_sound is None or template_sound is None:
        raise ValueError('gun_effects entry is missing shotSound')
    for event in ('wwsoundPC', 'wwsoundNPC'):
        template = template_sound.find(event)
        target = source_sound.find(event)
        if template is None or target is None or not (template.text or '').strip():
            raise ValueError('gun_effects shotSound missing ' + event)
        target.text = template.text
    private_key = 'shot_TW_' + hashlib.sha1(
        (vehicle_name + '|' + gun.tag + '|' + category + '|' + effects_key).encode('utf-8')).hexdigest()[:12]
    private_effect.tag = private_key
    existing = registry.find(private_key)
    if existing is not None:
        if ET.tostring(existing) != ET.tostring(private_effect):
            raise ValueError('private gun effect key collision: ' + private_key)
    else:
        registry.append(private_effect)
    _set(gun, 'effects', private_key)
    report = {'requested': profile, 'applied': True, 'category': category,
              'source_effect': effects_key, 'private_effect': private_key,
              'wwsoundPC': template_sound.findtext('wwsoundPC'),
              'wwsoundNPC': template_sound.findtext('wwsoundNPC')}
    return report, serialize_xml(registry)


def apply_gun_performance(scene, sources, nation, name, vehicle, files, registries=None):
    """Prepare all XML first, then commit the isolated main-gun change atomically."""
    if 'gun_performance' not in scene.settings:
        return dict(applied=False, native_data_written=False, game_tested=False, reason='no gun_performance setting')
    values = validate_performance(scene.settings['gun_performance'])
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name):
        raise ValueError('invalid private vehicle name')
    prefix = f'scripts/item_defs/vehicles/{nation}/'
    gun_path, shell_path = [prefix + 'components/' + k + '.xml' for k in ('guns', 'shells')]
    guns = copy.deepcopy(registries['guns']) if registries is not None and 'guns' in registries else _registry(sources, files, gun_path)
    shells = _registry(sources, files, shell_path)
    turrets = vehicle.find('turrets0')
    if turrets is None or not len(turrets):
        raise ValueError('main turret missing')
    installed = turrets[0].find('guns')
    if installed is None or not len(installed):
        raise ValueError('main installed gun missing')
    original = installed[0]
    gun = _effective_gun(original, guns)
    _supported(gun)
    max_ammo = values.get('max_ammo', int(gun.findtext('maxAmmo', '1')))
    source_shots = list(gun.findall('shots/*'))
    if not source_shots:
        raise ValueError('source gun has no shot template')
    from .id_inventory import scan_installed_ids
    inventory = scan_installed_ids(sources, [nation])
    if inventory.get('errors'):
        raise ValueError('incomplete installed ID inventory')
    occupied = inventory.get('occupied', {}).get(nation, {})
    gun_name = 'Gun_' + name + '_Main'
    shell_names = ['Shell_' + name + '_' + str(i) for i in range(1, 4)]
    names = {r['name'] for r in inventory.get('records', []) if r.get('nation') == nation and r.get('kind') == 'guns'}
    if gun_name in names or any(c.tag == gun_name for section in guns for c in section):
        raise ValueError('private gun name already exists: ' + gun_name)
    shell_taken = {r['name'] for r in inventory.get('records', []) if r.get('nation') == nation and r.get('kind') == 'shells'}
    if any(n in shell_taken or shells.find(n) is not None for n in shell_names):
        raise ValueError('private shell name already exists')
    ids = guns.find('ids')
    if ids is None:
        raise ValueError('guns registry missing ids')
    used_guns = set(occupied.get('guns', [])) | {int(c.text) for c in ids}
    used_shells = set(occupied.get('shells', [])) | {int(c.findtext('id')) for c in shells if c.find('id') is not None}
    gun_id = _free(used_guns)
    shell_ids = [_free(used_shells) for _ in shell_names]
    sound_report, gun_effects_raw = _set_gun_sound(sources, gun, name, values['sound_profile'])
    multi_effects = (gun.findtext('multiGunEffects') or '').split()
    if sound_report['applied'] and multi_effects and multi_effects[0] == sound_report['source_effect']:
        multi_effects[0] = sound_report['private_effect']
        _set(gun, 'multiGunEffects', ' '.join(multi_effects))
    gun.tag = gun_name
    gun.text = None  # Full private definition; no shared inheritance after mode switch.
    for key in ('clip', 'autoreload'):
        for child in list(gun.findall(key)):
            gun.remove(child)
    _set(gun, 'reloadTime', values['reload_time'])
    _set(gun, 'maxAmmo', max_ammo)
    if values['mode'] != 'single':
        _set(gun, 'clip/count', values['clip_size'])
        _set(gun, 'clip/rate', 60 / values['burst_interval'])
    if values['mode'] == 'autoreload':
        _set(gun, 'autoreload/reloadTime', ' '.join(format(v, '.15g') for v in values['reload_times']))
    for child in list(gun.findall('shots')):
        gun.remove(child)
    shots_node = ET.SubElement(gun, 'shots')
    shell_report = []
    for index, (slot, new_name, number) in enumerate(zip(values['shells'], shell_names, shell_ids)):
        kind = KINDS[slot['type']]
        compatible = [(shot, shells.find(shot.tag)) for shot in source_shots]
        compatible = [(shot, shell) for shot, shell in compatible if shell is not None and shell.findtext('kind') == kind]
        if compatible:
            shot_template, shell_template = compatible[0]
        else:
            shell_template = next((s for s in shells if s.findtext('kind') == kind), None)
            shot_template = source_shots[min(index, len(source_shots) - 1)]
        if shell_template is None:
            raise ValueError('no native compatible shell template for ' + slot['type'])
        shell = copy.deepcopy(shell_template)
        shell.tag = new_name
        _set(shell, 'id', number)
        _set(shell, 'damage/armor', slot['damage'])
        _set(shell, 'damage/devices', slot['module_damage'])
        price = _set(shell, 'price', slot['price'])
        for child in list(price):
            price.remove(child)
        price.attrib.clear()
        for child in list(shell.findall('priceCurrency')):
            shell.remove(child)
        if 'explosion_radius' in slot and slot['type'] == 'HE':
            _set(shell, 'explosionRadius', slot['explosion_radius'])
        shot = copy.deepcopy(shot_template)
        shot.tag = new_name
        _set(shot, 'piercingPower', f"{slot['penetration']:.15g} {slot['penetration_500m']:.15g}")
        _set(shot, 'speed', slot['velocity'])
        shots_node.append(shot)
        shells.append(shell)
        shell_report.append(dict(name=new_name, id=number, type=slot['type'], kind=kind, template=shell_template.tag))
    ET.SubElement(ids, gun_name).text = str(gun_id)
    # Register the full private definition once, then install it through the
    # shared/local reader.  Inline-only components take the permissive reader
    # that silently accepts an unresolved effects key.
    shared = guns.find('shared')
    if shared is None:
        shared = ET.SubElement(guns, 'shared')
    shared.append(copy.deepcopy(gun))
    prepared_vehicle = copy.deepcopy(vehicle)
    prepared_installed = prepared_vehicle.find('turrets0')[0].find('guns')
    prepared_installed.remove(prepared_installed[0])
    installed_gun = copy.deepcopy(gun)
    installed_gun.text = 'shared'
    prepared_installed.insert(0, installed_gun)
    updates = {gun_path: serialize_xml(guns), shell_path: serialize_xml(shells),
               prefix + name + '.xml': serialize_xml(prepared_vehicle)}
    if gun_effects_raw is not None:
        updates[_GUN_EFFECTS_PATH] = gun_effects_raw
    for path, raw in files.items():
        if not path.endswith('_siege_mode.xml'):
            continue
        variant = ET.fromstring(raw)
        turrets = variant.find('turrets0')
        if turrets is None or not len(turrets):
            raise ValueError('siege mode definition has no turret: ' + path)
        variant_guns = turrets[0].find('guns')
        if variant_guns is None or not len(variant_guns):
            raise ValueError('siege mode definition has no gun: ' + path)
        index = next((i for i, node in enumerate(variant_guns) if node.tag == original.tag), 0)
        variant_guns.remove(variant_guns[index])
        variant_guns.insert(index, copy.deepcopy(installed_gun))
        updates[path] = serialize_xml(variant)
    installed.remove(original)
    installed.insert(0, copy.deepcopy(installed_gun))
    files.update(updates)
    if registries is not None:
        registries['guns'] = guns
    return dict(applied=True, native_data_written=True, game_tested=False,
                originals_preserved=True, scope='main gun loading and three shell slots',
                private_gun=dict(name=gun_name, id=gun_id, source=original.tag, max_ammo=max_ammo), shells=shell_report, sound=sound_report,
                mechanism=dict(mode=values['mode'], reload_time=values['reload_time'],
                               clip_size=values['clip_size'] if values['mode'] != 'single' else None,
                               burst_interval=values['burst_interval'] if values['mode'] != 'single' else None,
                               native_clip_rate=60 / values['burst_interval'] if values['mode'] != 'single' else None,
                               reload_times=values['reload_times'] if values['mode'] == 'autoreload' else [],
                               reload_times_order='native near-full first; empty-magazine last'),
                source_refs=dict(guns=gun_path, shells=shell_path, installed_gun=original.tag),
                files=list(updates))
