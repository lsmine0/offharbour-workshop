"""Helicopter settings v1, atomic rotor binding, and Python 2.7 runtime profiles."""
import ast
import copy
import math
from numbers import Real
import numpy as np

VERSION = 1
ROTOR_KEYS = ('main_rotor', 'tail_rotor')
RUNTIME_NODES = ('HP_z10_main_rotor', 'HP_z10_tail_rotor')
AXIS_INDICES = {'Y': 0, 'X': 1, 'Z': 2}  # BigWorld setRotateYPR
DOWNWASH_DEFAULTS = {'enabled': True, 'agl_m': 20., 'radius_m': 30.,
                     'particle_count': 160, 'fade_in_s': 2.5, 'fade_out_s': 2.}
FLIGHT_DEFAULTS = {
    'yaw_rate_deg_s': 30., 'pitch_rate_deg_s': 15., 'pitch_limit_deg': 30.,
    'roll_rate_deg_s': 5., 'roll_limit_deg': 10.,
    'yaw_transition_s': 2., 'pitch_transition_s': 2., 'roll_transition_s': 2.,
    'forward_kmh': 200., 'side_kmh': 50., 'climb_m_s': 30., 'descent_m_s': 35.,
}


def _base_config():
    return {'version': VERSION,
            'main_rotor': {'node_id': None, 'member_ids': [], 'axis': 'Y', 'speed_rps': 3.6},
            'tail_rotor': {'node_id': None, 'member_ids': [], 'axis': 'X', 'speed_rps': -7.4},
            'spinup_s': 4., 'start_delay_s': 5., 'flight': dict(FLIGHT_DEFAULTS),
            'downwash': dict(DOWNWASH_DEFAULTS)}


def default_config(scene):
    """Return a fresh saved config or infer unambiguous explicit legacy groups.

    No scene mutation occurs. Ambiguous/missing pivots remain None. Rotor axes
    are pivot-local; angles are degrees, distances metres, times seconds.
    """
    if 'helicopter' in scene.settings:
        return validate_config(scene.settings['helicopter'], scene)
    result = _base_config()
    choices = {key: [] for key in ROTOR_KEYS}
    for node in scene.nodes.values():
        pivot = node.settings.get('rotation_pivot', {})
        if node.mesh_id or node.role != 'empty' or pivot.get('purpose') != 'custom':
            continue
        axes = pivot.get('axes', [])
        if axes == ['Y']:
            choices['main_rotor'].append((node, 'Y'))
        elif axes in (['X'], ['Z']):
            choices['tail_rotor'].append((node, axes[0]))
    for key, candidates in choices.items():
        if len(candidates) == 1:
            node, axis = candidates[0]
            result[key].update(node_id=node.uuid, axis=axis,
                               member_ids=[n.uuid for n in scene.nodes.values() if n.parent == node.uuid])
    return result


def _number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError('%s must be a finite number' % label)
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError('%s must be finite and in [%s, %s]' % (label, low, high))
    return value


def _mapping(value, label, allowed):
    if not isinstance(value, dict):
        raise ValueError('%s must be an object' % label)
    unknown = set(value) - set(allowed)
    if unknown:
        raise ValueError('%s has unknown fields: %s' % (label, ', '.join(sorted(map(str, unknown)))))


def _ancestors(scene, uid):
    seen = set()
    while uid is not None:
        if uid in seen or uid not in scene.nodes:
            raise ValueError('Invalid helicopter scene hierarchy')
        seen.add(uid)
        yield uid
        uid = scene.nodes[uid].parent


def validate_config(config, scene=None):
    """Normalize a deep copy or raise ValueError; None pivot IDs allow drafts.

    Omitted fields receive defaults. member_ids is an optional list of mesh/group
    IDs to bind; [] retains existing descendants. Export requires bound pivots.
    """
    result = _base_config()
    _mapping(config, 'helicopter', result)
    if type(config.get('version')) is not int or config['version'] != VERSION:
        raise ValueError('helicopter.version must be 1')
    for key in ROTOR_KEYS:
        given = config.get(key, {})
        _mapping(given, key, result[key])
        result[key].update(copy.deepcopy(given))
        rotor = result[key]
        uid = rotor['node_id']
        if uid is not None and (not isinstance(uid, str) or not uid):
            raise ValueError(key + '.node_id must be a node ID or None')
        if not isinstance(rotor['axis'], str) or rotor['axis'] not in AXIS_INDICES:
            raise ValueError(key + '.axis must be X, Y or Z')
        rotor['speed_rps'] = _number(rotor['speed_rps'], key + '.speed_rps', -1000., 1000.)
        members = rotor['member_ids']
        if not isinstance(members, list) or any(not isinstance(m, str) or not m for m in members):
            raise ValueError(key + '.member_ids must be a list of node IDs')
        if len(members) != len(set(members)) or uid in members:
            raise ValueError(key + '.member_ids must be unique and exclude the pivot')
        if members and uid is None:
            raise ValueError(key + ' members require a pivot')
        if scene is not None:
            if uid is not None:
                if uid not in scene.nodes:
                    raise ValueError(key + ' pivot node does not exist')
                node = scene.nodes[uid]
                if node.mesh_id or node.role != 'empty':
                    raise ValueError(key + ' pivot must be an empty group')
                list(_ancestors(scene, uid))
            for member in members:
                if member not in scene.nodes:
                    raise ValueError(key + ' member node does not exist')
                if member in _ancestors(scene, uid):
                    raise ValueError(key + ' member is an ancestor of its pivot')
    main, tail = (result[k] for k in ROTOR_KEYS)
    if main['node_id'] is not None and main['node_id'] == tail['node_id']:
        raise ValueError('Main and tail rotors require distinct pivots')
    if set(main['member_ids']) & set(tail['member_ids']):
        raise ValueError('Main and tail rotor members overlap')
    for key, low in (('spinup_s', .01), ('start_delay_s', 0.)):
        result[key] = _number(config.get(key, result[key]), key, low, 3600.)
    flight = config.get('flight', {})
    _mapping(flight, 'flight', FLIGHT_DEFAULTS)
    for key, default in FLIGHT_DEFAULTS.items():
        low, high = 0., 360.
        if key.endswith('_transition_s'):
            low, high = .01, 120.
        elif key.endswith('_limit_deg'):
            high = 89.
        elif key.endswith('_kmh'):
            high = 2000.
        elif key.endswith('_m_s'):
            high = 500.
        result['flight'][key] = _number(flight.get(key, default), 'flight.' + key, low, high)
    downwash = config.get('downwash', {})
    _mapping(downwash, 'downwash', DOWNWASH_DEFAULTS)
    result['downwash'].update(copy.deepcopy(downwash))
    if type(result['downwash']['enabled']) is not bool:
        raise ValueError('downwash.enabled must be boolean')
    count = result['downwash']['particle_count']
    if type(count) is not int or not 1 <= count <= 2000:
        raise ValueError('downwash.particle_count must be an integer in [1, 2000]')
    for key, low, high in (('agl_m', .1, 500.), ('radius_m', 1., 200.),
                           ('fade_in_s', .01, 120.), ('fade_out_s', .01, 120.)):
        result['downwash'][key] = _number(result['downwash'][key], 'downwash.' + key, low, high)
    return result


def apply_config(scene, config):
    """Atomically reparent selected member roots preserving all world transforms.

    Annotates pivot metadata and stores settings; keeps Node identities and never
    writes a project file. Existing children remain when member_ids is empty.
    """
    from .core import Scene
    result = validate_config(config, scene)
    staged = Scene()
    staged.nodes = copy.deepcopy(scene.nodes)
    staged.settings = copy.deepcopy(scene.settings)
    before = {uid: scene.world_matrix(uid).copy() for uid in scene.nodes}
    for key in ROTOR_KEYS:
        rotor = result[key]
        pivot = rotor['node_id']
        if pivot is None:
            continue
        members = set(rotor['member_ids'])
        for uid in rotor['member_ids']:
            ancestry = list(_ancestors(staged, uid))[1:]
            if pivot not in ancestry and not any(p in members for p in ancestry):
                staged.reparent(uid, pivot, keep_world=True)
        metadata = staged.nodes[pivot].settings.setdefault('rotation_pivot', {})
        metadata.update(axes=[rotor['axis']], purpose='custom', bound=True)
    main, tail = (result[k]['node_id'] for k in ROTOR_KEYS)
    if main is not None and tail is not None:
        if main in _ancestors(staged, tail) or tail in _ancestors(staged, main):
            raise ValueError('Main and tail rotor pivots must not be nested')
        for key, other in (('main_rotor', tail), ('tail_rotor', main)):
            for uid in result[key]['member_ids']:
                if other in _ancestors(staged, uid):
                    raise ValueError('Main and tail rotor members overlap')
    for uid, matrix in before.items():
        if not np.allclose(staged.world_matrix(uid), matrix, atol=1e-6, rtol=1e-7):
            raise ValueError('Rotor binding would change world transforms')
    staged.settings['helicopter'] = copy.deepcopy(result)
    for uid, node in staged.nodes.items():
        scene.nodes[uid].__dict__.update(node.__dict__)
    scene.settings.clear()
    scene.settings.update(staged.settings)
    return copy.deepcopy(result)


def rotor_bindings(scene, config):
    """Return mount name -> pivot ID; require complete disjoint mesh bindings."""
    config = validate_config(config, scene)
    result = {}
    for key, name in zip(ROTOR_KEYS, RUNTIME_NODES):
        pivot = config[key]['node_id']
        if pivot is None:
            raise ValueError(key + ' requires a bound pivot for export')
        if not any(n.mesh_id and pivot in _ancestors(scene, n.uuid) for n in scene.nodes.values()):
            raise ValueError(key + ' requires mesh descendants for export')
        result[name] = pivot
    main, tail = result.values()
    if main in _ancestors(scene, tail) or tail in _ancestors(scene, main):
        raise ValueError('Main and tail rotor pivots must not be nested')
    return result


def render_runtime_source(source, config, module):
    """Insert Python 2.7 numeric overrides before definitions/installation.

    The source runtime files remain untouched. module is 'rotors' or 'flight'.
    """
    config = validate_config(config)
    if module == 'rotors':
        nodes = tuple((name, AXIS_INDICES[config[key]['axis']], config[key]['speed_rps'])
                      for key, name in zip(ROTOR_KEYS, RUNTIME_NODES))
        values = {'NODES': nodes, 'SPINUP': config['spinup_s'],
                  'START_LEAD': config['start_delay_s']}
        dust = config['downwash']
        values.update(DUST_ENABLED=dust['enabled'], DUST_AGL=dust['agl_m'],
                      _DUST_LIMIT=dust['agl_m'], _DUST_RADIUS=dust['radius_m'],
                      _DUST_COUNT=dust['particle_count'], _DUST_RIM=min(44, dust['particle_count']),
                      _DUST_FADE_IN=dust['fade_in_s'], _DUST_FADE_OUT=dust['fade_out_s'])
    elif module == 'flight':
        flight = config['flight']
        degrees = {'YAW_RATE': 'yaw_rate_deg_s', 'PITCH_RATE': 'pitch_rate_deg_s',
                   'ROLL_RATE': 'roll_rate_deg_s', 'MAX_PITCH': 'pitch_limit_deg',
                   'MAX_ROLL': 'roll_limit_deg'}
        values = {constant: math.radians(flight[key]) for constant, key in degrees.items()}
        values.update(CLIMB_RATE=flight['climb_m_s'], DESCENT_RATE=flight['descent_m_s'],
                      FORWARD_RATE=flight['forward_kmh'] / 3.6, SIDE_RATE=flight['side_kmh'] / 3.6,
                      YAW_TRANSITION=flight['yaw_transition_s'],
                      PITCH_TRANSITION=flight['pitch_transition_s'],
                      ROLL_TRANSITION=flight['roll_transition_s'])
    else:
        raise ValueError('Unknown helicopter runtime module: ' + str(module))
    tree = ast.parse(source)
    definitions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
    if not definitions:
        raise ValueError('Runtime source requires a definition insertion point')
    first = definitions[0]
    line = min([first.lineno] + [d.lineno for d in first.decorator_list]) - 1
    lines = source.splitlines(True)
    profile = '\n# Workshop helicopter configuration v1 (generated)\n'
    profile += ''.join('%s = %r\n' % item for item in sorted(values.items()))
    profile += '# End Workshop helicopter configuration\n\n'
    lines.insert(line, profile)
    return ''.join(lines)
