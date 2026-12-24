"""Water / amphibious settings v1 and Python 2.7 runtime profile injection.

Same contract as helicopter_config: validate before any write, then inject
numeric overrides into the checked-in runtime source before its first
definition, so the shipped runtime is a normal py2.7 module and the source on
disk is never rewritten.
"""
import ast
import math
from numbers import Real

VERSION = 2
WATER_DEFAULTS = {
    'enter_depth_m': 1.0,     # water this deep starts the float takeover
    'draft_m': 0.55,          # hull origin sits this far below the surface
    'max_speed_kmh': 20.0,    # water speed cap
    'accel_m_s2': 2.2,
    'drag_m_s2': 1.6,         # coast-down with no throttle
    'turn_deg_s': 35.0,
    'bank_deg': 0.8,          # idle pitch/roll sway
    'turn_roll_deg': 0.,      # optional inward bank while turning afloat
    'probe_front_m': 2.70,
    'probe_rear_m': 2.65,
    'probe_half_width_m': 1.10,
    'probe_y_m': .16,
    'buoyancy_max': 2.8,      # maximum displacement / equilibrium displacement
    'heave_damp_s': 2.1,
    'heave_quad_m': .85,
    'angular_damp_s': 3.2,
    'entry_drag_s': .9,
    'substep_s': 1. / 120.,
    'heave_m': .04,
    'sway_m': .025,
    'surge_m': .035,
    'trim_deg': 2.8,
    'bow_pitch_deg': 0.,     # optional forward-running bow rise / fall
    'bow_heave_m': 0.,
    'bow_period_s': 2.6,
    'bow_min_speed_kmh': 5.4,
    'wake_diameter_m': 0.,   # native water ripples; zero preserves old profiles
    'wake_scale': 1.,
    'wake_interval_s': .35,
    'slam_diameter_m': 0.,
    'slam_min_speed_m_s': .35,
    'slam_cooldown_s': .95,
    'water_anchor_front_m': 0.,
    'water_anchor_rear_m': 0.,
    'water_anchor_half_width_m': 0.,
    'slam_boost': 0.,
    'slam_pulse_s': .65,
}
RANGES = {
    'enter_depth_m': (.2, 8.0),
    'draft_m': (0.05, 1.40),   # must stay under BATTLE_DROWNING_WARN_DEPTH (1.5)
    'max_speed_kmh': (1.0, 80.0),
    'accel_m_s2': (0.2, 20.0),
    'drag_m_s2': (0.1, 20.0),
    'turn_deg_s': (5.0, 180.0),
    'bank_deg': (0.0, 10.0),
    'turn_roll_deg': (0., 4.),
    'probe_front_m': (.5, 8.),
    'probe_rear_m': (.5, 8.),
    'probe_half_width_m': (.3, 3.),
    'probe_y_m': (0., .8),
    'buoyancy_max': (1.2, 5.),
    'heave_damp_s': (.1, 10.),
    'heave_quad_m': (0., 5.),
    'angular_damp_s': (.1, 15.),
    'entry_drag_s': (0., 5.),
    'substep_s': (.002, .02),
    'heave_m': (0., .20),
    'sway_m': (0., .15),
    'surge_m': (0., .15),
    'trim_deg': (0., 8.),
    'bow_pitch_deg': (0., 8.),
    'bow_heave_m': (0., .35),
    'bow_period_s': (1.5, 5.),
    'bow_min_speed_kmh': (2., 20.),
    'wake_diameter_m': (0., 8.),
    'wake_scale': (1., 3.),
    'wake_interval_s': (.2, 2.),
    'slam_diameter_m': (0., 12.),
    'slam_min_speed_m_s': (.15, 2.),
    'slam_cooldown_s': (.6, 5.),
    'water_anchor_front_m': (0., 8.),
    'water_anchor_rear_m': (0., 8.),
    'water_anchor_half_width_m': (0., 3.),
    'slam_boost': (0., 1.5),
    'slam_pulse_s': (.2, 2.),
}


def _number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError('%s must be a finite number' % label)
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError('%s must be finite and in [%s, %s]' % (label, low, high))
    return value


def base_config():
    return dict(WATER_DEFAULTS)


def validate_config(config):
    """Return a normalized copy or raise ValueError. Omitted fields take defaults."""
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError('water must be an object')
    unknown = set(config) - set(WATER_DEFAULTS) - {'types'}
    if unknown:
        raise ValueError('water has unknown fields: ' + ', '.join(sorted(map(str, unknown))))
    result = dict(WATER_DEFAULTS)
    for key, (low, high) in RANGES.items():
        result[key] = _number(config.get(key, WATER_DEFAULTS[key]), 'water.' + key, low, high)
    if result['draft_m'] >= 1.5:
        raise ValueError('water.draft_m must stay below 1.5 m or the tank reads as drowning')
    if 'probe_y_m' not in config:
        result['probe_y_m'] = min(result['probe_y_m'], result['draft_m'] * .5)
    if result['probe_y_m'] >= result['draft_m'] - .01:
        raise ValueError('water.probe_y_m must be at least .01 m below the equilibrium draft plane')
    types = config.get('types') or []
    if not isinstance(types, list) or not all(isinstance(t, str) and t.strip() for t in types):
        raise ValueError('water.types must be a list of vehicle type names')
    result['types'] = list(types)
    return result


def runtime_values(config, vehicle, nation):
    """Constant block for the py2.7 runtime; degrees are converted here, once."""
    config = validate_config(config)
    types = config['types'] or ['%s:%s' % (nation, vehicle), vehicle]
    return {
        'RAW_TYPES': tuple(types),
        'RAW_DRAFT': config['draft_m'],
        'RAW_ENTER_DEPTH': config['enter_depth_m'],
        'RAW_MAX_SPEED': config['max_speed_kmh'] / 3.6,
        'RAW_ACCEL': config['accel_m_s2'],
        'RAW_DRAG': config['drag_m_s2'],
        'RAW_TURN_RATE': math.radians(config['turn_deg_s']),
        'RAW_BANK': math.radians(config['bank_deg']),
        'RAW_TURN_ROLL': math.radians(config['turn_roll_deg']),
        'RAW_PROBE_FRONT': config['probe_front_m'],
        'RAW_PROBE_REAR': config['probe_rear_m'],
        'RAW_PROBE_HALF_WIDTH': config['probe_half_width_m'],
        'RAW_PROBE_Y': config['probe_y_m'],
        'RAW_BUOYANCY_MAX': config['buoyancy_max'],
        'RAW_HEAVE_DAMP': config['heave_damp_s'],
        'RAW_HEAVE_QUAD': config['heave_quad_m'],
        'RAW_ANGULAR_DAMP': config['angular_damp_s'],
        'RAW_ENTRY_DRAG': config['entry_drag_s'],
        'RAW_SUBSTEP': config['substep_s'],
        'RAW_HEAVE': config['heave_m'],
        'RAW_SWAY': config['sway_m'],
        'RAW_SURGE': config['surge_m'],
        'RAW_TRIM': math.radians(config['trim_deg']),
        'RAW_BOW_PITCH': math.radians(config['bow_pitch_deg']),
        'RAW_BOW_HEAVE': config['bow_heave_m'],
        'RAW_BOW_PERIOD': config['bow_period_s'],
        'RAW_BOW_MIN_SPEED': config['bow_min_speed_kmh'] / 3.6,
        'RAW_WAKE_DIAMETER': config['wake_diameter_m'],
        'RAW_WAKE_SCALE': config['wake_scale'],
        'RAW_WAKE_INTERVAL': config['wake_interval_s'],
        'RAW_SLAM_DIAMETER': config['slam_diameter_m'],
        'RAW_SLAM_SPEED': config['slam_min_speed_m_s'],
        'RAW_SLAM_COOLDOWN': config['slam_cooldown_s'],
        'RAW_WATER_FRONT': config['water_anchor_front_m'],
        'RAW_WATER_REAR': config['water_anchor_rear_m'],
        'RAW_WATER_WIDTH': config['water_anchor_half_width_m'],
        'RAW_SLAM_BOOST': config['slam_boost'],
        'RAW_SLAM_PULSE': config['slam_pulse_s'],
    }


def render_runtime_source(source, config, vehicle, nation):
    """Insert the generated profile before the first definition of the runtime source."""
    values = runtime_values(config, vehicle, nation)
    tree = ast.parse(source)
    definitions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
    if not definitions:
        raise ValueError('Water runtime source needs a definition insertion point')
    first = definitions[0]
    line = min([first.lineno] + [d.lineno for d in first.decorator_list]) - 1
    lines = source.splitlines(True)
    profile = '\n# Workshop water configuration v2 (generated)\n'
    profile += ''.join('%s = %r\n' % item for item in sorted(values.items()))
    profile += '# End Workshop water configuration\n\n'
    lines.insert(line, profile)
    return ''.join(lines)
