"""Map editor gun elevation limits onto WoT's down-positive pitch curves.

Two conventions exist and they are mirrored, not equal:

* Editor / wizard: ``pitch_min`` .. ``pitch_max``, negative = barrel down,
  positive = barrel up (human convention, min < max).
* WoT XML ``pitchLimits``: angles are down-positive. ``maxPitch`` is the deepest
  depression, ``minPitch`` the highest elevation, so ``minPitch`` carries the
  negative number.

Calibrated against the Gustav archive (``_fix_pitch15.py``): the stock gun could
not depress because ``maxPitch`` was 0, and the fix wrote ``maxPitch 15`` for a
15 degree depression. Client reads ``absolute = (min(minPitch), max(maxPitch))``
and Offhanger logs that pair straight from the vehicle XML, so the vehicle-local
``pitchLimits`` is the effective location; ``components/guns.xml`` is shadowed.
"""
import math
import xml.etree.ElementTree as ET
from zipfile import ZipFile

FIELDS = (('minPitch', 'min'), ('maxPitch', 'max'))


def to_wot(limits):
    """Editor (min_pitch, max_pitch) -> (minPitch, maxPitch) down-positive."""
    low, high = limits
    return -high, -low


def from_wot(min_pitch, max_pitch):
    """Down-positive curve extremes -> editor (pitch_min, pitch_max)."""
    return -max_pitch, -min_pitch


def resolve_pitch_limits(scene, gun_node=None):
    """Explicit per-gun values win over the project-wide wizard value."""
    weapon = gun_node.settings.get('weapon', {}) if gun_node is not None else {}
    if 'pitch_min' in weapon and 'pitch_max' in weapon:
        saved = {'min_pitch': weapon['pitch_min'], 'max_pitch': weapon['pitch_max']}
    else:
        saved = getattr(scene, 'settings', {}).get('gun_pitch_limits') or {}
    if not saved:
        return None
    try:
        low = float(saved['min_pitch'])
        high = float(saved['max_pitch'])
    except (KeyError, TypeError, ValueError):
        raise ValueError('Gun pitch limit is missing valid min_pitch/max_pitch.')
    if not math.isfinite(low) or not math.isfinite(high) or not -90 <= low <= high <= 90:
        raise ValueError('Gun pitch limit should satisfy -90 <= min_pitch <= max_pitch <= 90.')
    return low, high


def _numbers(node, field):
    tokens = (node.text or '').split()
    try:
        points = [float(token) for token in tokens]
    except ValueError as exc:
        raise ValueError('pitchLimits/' + field + ' contains an invalid number.') from exc
    if not all(math.isfinite(point) for point in points):
        raise ValueError('pitchLimits/' + field + ' contains non-finite numbers.')
    return points


def _limit_node(parent, field, alias):
    node = parent.find(field)
    return node if node is not None else parent.find(alias)


def _flat_curve(parent, field, alias, value):
    node = _limit_node(parent, field, alias)
    if node is None:
        raise ValueError('Gun pitchLimits is missing ' + field)
    points = _numbers(node, field)
    if len(points) == 1:
        node.text = format(value, '.9g')
        return
    if len(points) < 2 or len(points) % 2:
        raise ValueError('pitchLimits/' + field + ' should be a time/angle pair curve.')
    for index in range(1, len(points), 2):
        points[index] = value
    node.text = ' '.join(format(point, '.9g') for point in points)


def apply_pitch_limits(gun, limits):
    """Write one gun block from editor limits; returns what was stored."""
    if limits is None:
        return None
    wot_min, wot_max = to_wot(limits)
    pitch = gun.find('pitchLimits')
    if pitch is None:
        pitch = ET.SubElement(gun, 'pitchLimits')
        ET.SubElement(pitch, 'minPitch').text = f'0 {wot_min} 1 {wot_min}'
        ET.SubElement(pitch, 'maxPitch').text = f'0 {wot_max} 1 {wot_max}'
    else:
        _flat_curve(pitch, 'minPitch', 'min', wot_min)
        _flat_curve(pitch, 'maxPitch', 'max', wot_max)
    return {'min_pitch': limits[0], 'max_pitch': limits[1],
            'wot_min_pitch': wot_min, 'wot_max_pitch': wot_max, 'written': True}


def absolute_pitch_limits(gun):
    """Read a gun block back in editor convention (depression negative)."""
    pitch = gun.find('pitchLimits')
    if pitch is None:
        return None
    angles = {}
    for field, alias in FIELDS:
        node = _limit_node(pitch, field, alias)
        if node is None:
            continue
        points = _numbers(node, field)
        if len(points) < 2 or len(points) % 2:
            continue
        angles[field] = points[1::2]
    if 'minPitch' not in angles or 'maxPitch' not in angles:
        return None
    wot_min, wot_max = min(angles['minPitch']), max(angles['maxPitch'])
    low, high = from_wot(wot_min, wot_max)
    return {'min_pitch': low, 'max_pitch': high, 'wot_min_pitch': wot_min,
            'wot_max_pitch': wot_max, 'min_samples': len(angles['minPitch']),
            'max_samples': len(angles['maxPitch'])}


def apply_pitch_limits_bytes(raw, limits, only_existing=True):
    """Apply to a siege-mode sidecar; untouched when that sidecar declares nothing."""
    if limits is None or raw is None:
        return raw, []
    root = ET.fromstring(raw)
    changed = []
    for holder in root:
        if not holder.tag.startswith('turrets') or not holder.tag[7:].isdigit():
            continue
        for turret in holder:
            for gun in turret.findall('guns/*'):
                if only_existing and gun.find('pitchLimits') is None:
                    continue
                apply_pitch_limits(gun, limits)
                changed.append(gun.tag)
    if not changed:
        return raw, []
    from .vehicles import serialize_xml
    return serialize_xml(root), changed


def describe_mod_pitch(mod_path, vehicle_name=None):
    """Read back every gun block in a built .wotmod; no client interaction."""
    report = {'path': str(mod_path), 'vehicles': [], 'errors': []}
    with ZipFile(mod_path) as archive:
        for name in archive.namelist():
            if not name.startswith('res/scripts/item_defs/vehicles/') or not name.endswith('.xml'):
                continue
            parts = name.split('/')
            if 'components' in parts or 'common' in parts or parts[-1] == 'list.xml':
                continue
            if vehicle_name and parts[-1] not in (vehicle_name + '.xml', vehicle_name + '_siege_mode.xml'):
                continue
            try:
                root = ET.fromstring(archive.read(name))
            except ET.ParseError as exc:
                report['errors'].append({'file': name, 'error': str(exc)})
                continue
            guns = []
            for holder in root:
                if not holder.tag.startswith('turrets') or not holder.tag[7:].isdigit():
                    continue
                for turret in holder:
                    for gun in turret.findall('guns/*'):
                        guns.append({'gun': gun.tag, 'shared': (gun.text or '').strip() == 'shared',
                                     'limits': absolute_pitch_limits(gun)})
            if guns:
                report['vehicles'].append({'file': name, 'guns': guns})
    return report
