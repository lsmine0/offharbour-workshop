"""Validated mobility settings and vehicle-local XML edits."""
from copy import deepcopy
import math
import xml.etree.ElementTree as ET

from .mobility_dynamics import (
    GROUNDS, component, component_value, effective, field, mass_terms, registry_reader, sum_mass, vector,
)


FACTOR_LIMITS = dict(power_factor=(.1, 5.), mass_factor=(.1, 5.),
                     terrain_factor=(.1, 5.), brake_factor=(.1, 5.))


def _numeric(value, minimum, maximum):
    return (type(value) in (int, float) and minimum <= value <= maximum
            and math.isfinite(value))


def validate_mobility_performance(values):
    if not isinstance(values, dict) or type(values.get('version')) is not int or values['version'] != 1:
        raise ValueError('Mobility performance requires version 1 config.')
    result = {}
    for key in ('forward', 'backward'):
        value = values.get(key)
        if not _numeric(value, 0., math.inf):
            raise ValueError('Forward/reverse speeds require non-negative finite values, in km/h.')
        result[key] = float(value)
    for key, (minimum, maximum) in {**FACTOR_LIMITS, 'climb_angle': (1., 89.)}.items():
        if key in values:
            value = values[key]
            if not _numeric(value, minimum, maximum):
                raise ValueError(f'Mobility performance {key} range is {minimum:g}–{maximum:g}。')
            result[key] = float(value)
    return result


def _set_path(root, path, value):
    node = root
    for key in path.split('/'):
        child = node.find(key)
        node = child if child is not None else ET.SubElement(node, key)
    before = node.text
    node.text = value
    return before


def _required(value, path):
    if value is None:
        raise ValueError('Mobility performance is missing valid native fields: ' + path)
    return value


def _format(value):
    return format(value, '.15g')


def _effective_chassis(vehicle, chassis, registry, sources, nation, host):
    source = effective(chassis, 'chassis', registry)
    if source is not None or chassis is None or not (sources and nation and host):
        return source
    # clone_host allocates private chassis keys in original chassis order.
    try:
        original = sources.xml(f'scripts/item_defs/vehicles/{nation}/{host}.xml')
    except (OSError, ValueError, KeyError):
        return None
    index = list(vehicle.find('chassis')).index(chassis)
    originals = original.findall('chassis/*')
    if index < len(originals) and (originals[index].text or '').strip() == 'shared':
        return effective(originals[index], 'chassis', registry)
    return None


def _inline_chassis(chassis, source):
    inline = deepcopy(source)
    inline.tag = chassis.tag
    inline.tail = chassis.tail
    inline.attrib.update(chassis.attrib)
    # Preserve existing vehicle-local overrides and staged binding changes.
    for tag in dict.fromkeys(child.tag for child in chassis):
        for child in inline.findall(tag):
            inline.remove(child)
        inline.extend(deepcopy(child) for child in chassis.findall(tag))
    return inline


def apply_mobility_performance(scene, vehicle, *, sources=None, nation=None, registries=None, host=None):
    values = scene.settings.get('mobility_performance')
    if values is None:
        return {'applied': False, 'game_tested': False}
    settings = validate_mobility_performance(values)
    registry = registry_reader(sources, nation, registries)
    edits = {'speedLimits/' + key: _format(settings[key]) for key in ('forward', 'backward')}
    details = {}
    original_forward = field(vehicle, 'speedLimits/forward', zero=True)
    if original_forward is not None and _format(original_forward) != edits['speedLimits/forward']:
        for engine in vehicle.findall('physics/detailed/engines/*'):
            path = f'physics/detailed/engines/{engine.tag}/smplFwMaxSpeed'
            if vehicle.find(path) is not None:
                edits[path] = edits['speedLimits/forward']

    terrain_factor = settings.get('terrain_factor', 1.)
    brake_factor = settings.get('brake_factor', 1.)
    mass_factor = settings.get('mass_factor', 1.)
    chassis = component(vehicle, 'chassis')
    chassis_local = None
    inline = None
    if terrain_factor != 1. or brake_factor != 1. or mass_factor != 1. or 'climb_angle' in settings:
        chassis = _required(chassis, 'chassis')
        chassis_local = _required(_effective_chassis(vehicle, chassis, registry, sources, nation, host),
                                  f'chassis/{chassis.tag}')

    power_factor = settings.get('power_factor', 1.)
    if power_factor != 1.:
        engine = _required(component(vehicle, 'engines'), 'engines')
        power_path = f'engines/{engine.tag}/power'
        power = _required(component_value(engine, 'engines', 'power', registry), power_path)
        detailed_path = f'physics/detailed/engines/{engine.tag}/smplEnginePower'
        detailed_power = _required(field(vehicle, detailed_path), detailed_path)
        edits[power_path] = _format(power * power_factor)
        edits[detailed_path] = _format(detailed_power * power_factor)
        details.update(power_hp=power * power_factor, smpl_power=detailed_power * power_factor)

    if mass_factor != 1.:
        terms = [(chassis_local if kind == 'chassis' else node, kind, lookup)
                 for node, kind, lookup in mass_terms(vehicle, registry)]
        mass, missing = sum_mass(terms)
        if missing or mass <= 0.:
            raise ValueError('Mobility performance is missing valid component weights: ' + ', '.join(missing or ['total weight']))
        hull_path = 'hull/weight'
        hull_weight = _required(field(vehicle, hull_path, zero=True), hull_path)
        target_mass = mass * mass_factor
        target_hull = hull_weight + target_mass - mass
        if target_hull < 0.:
            minimum = 1. - hull_weight / mass
            raise ValueError(f'Mobility performance: whole-vehicle mass multiplier must not be less than {minimum:.4f}, otherwise hull weight is negative.')
        edits[hull_path] = _format(target_hull)
        details.update(mass_kg=target_mass, original_mass_kg=mass)

    if terrain_factor != 1. or brake_factor != 1. or 'climb_angle' in settings:
        chassis_path = f'chassis/{chassis.tag}'
        if terrain_factor != 1.:
            resistance_path = chassis_path + '/terrainResistance'
            resistance = _required(vector(chassis_local, 'terrainResistance'), resistance_path)
            if not resistance[0] <= resistance[1] <= resistance[2]:
                raise ValueError('Terrain drag should increase by hard, medium, soft ground.')
            edits[resistance_path] = ' '.join(_format(value * terrain_factor) for value in resistance)
            for ground in GROUNDS:
                path = f'physics/detailed/chassis/{chassis.tag}/grounds/{ground}/rollingFriction'
                edits[path] = _format(_required(field(vehicle, path), path) * terrain_factor)
        if brake_factor != 1.:
            path = chassis_path + '/brakeForce'
            edits[path] = _format(_required(field(chassis_local, 'brakeForce'), path) * brake_factor)
        if 'climb_angle' in settings:
            source_climb = field(chassis_local, 'maxClimbAngle') or 25.
            if abs(settings['climb_angle'] - source_climb) > 1e-9:
                edits[chassis_path + '/maxClimbAngle'] = _format(settings['climb_angle'])
        if (chassis.text or '').strip() == 'shared' and any(path.startswith(chassis_path + '/') for path in edits):
            inline = _inline_chassis(chassis, chassis_local)
            details['materialized_chassis'] = chassis.tag

    # All source dependencies are checked before the first XML mutation.
    before_paths = {}
    for path in edits:
        if inline is not None and path.startswith(chassis_path + '/'):
            node = chassis_local.find(path.removeprefix(chassis_path + '/'))
        else:
            node = vehicle.find(path)
        before_paths[path] = node.text if node is not None else None
    if inline is not None:
        holder = vehicle.find('chassis')
        index = list(holder).index(chassis)
        holder.remove(chassis)
        holder.insert(index, inline)
    for path, value in edits.items():
        _set_path(vehicle, path, value)
    before = {key: before_paths['speedLimits/' + key] for key in ('forward', 'backward')}
    report = {'applied': True, **settings, 'units': 'km/h', 'before': before,
              'paths': list(edits), 'game_tested': False}
    if len(edits) > 2:
        report.update(details=details, before_paths=before_paths)
    return report
