"""J-5 native control surfaces; Python 2.7, outside pitch and airbrake hooks.

The five tracks use the approved editor evaluator. Flight controls are observed,
never changed: eased endpoint inputs, ground yaw, and actual automatic rates.
"""
from __future__ import print_function
import math
try:
    import BigWorld
    import Math
except ImportError:
    BigWorld = Math = None

PROFILE = None  # populated by the surfaces builder
_SLOT = '_j5SurfacesRuntime'
_installed = False
_enabled = False
_active = {}
_yaw_rate = math.radians(30.)
_ERRORS = (AttributeError, TypeError, ValueError, KeyError, RuntimeError)


def _finite(value, default=0.):
    try:
        value = float(value)
        return default if math.isnan(value) or math.isinf(value) else value
    except (TypeError, ValueError, OverflowError):
        return default


def _unit(value):
    value = max(-1., min(1., _finite(value)))
    return 0. if abs(value) < 1.e-8 else value


def _normalized_rate(value, limit):
    limit = abs(_finite(limit))
    return _unit(_finite(value) / limit) if limit > 1.e-12 else 0.


def _qmul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw*bw-ax*bx-ay*by-az*bz, aw*bx+ax*bw+ay*bz-az*by,
            aw*by-ax*bz+ay*bw+az*bx, aw*bz+ax*by-ay*bx+az*bw)


def _orientation_rates(before, after, dt):
    """Actual finite-interval body rates; pitch=-X, roll=-Z, yaw=+Y."""
    if before is None or after is None or dt <= 1.e-9:
        return None
    try:
        if len(before) != 4 or len(after) != 4:
            return None
        a, b = [tuple(_finite(v, float('nan')) for v in q) for q in (before, after)]
        lengths = [math.sqrt(sum(v*v for v in q)) for q in (a, b)]
        if any(not (v > 1.e-12) or math.isinf(v) for v in lengths):
            return None
        a, b = [tuple(v / length for v in q) for q, length in zip((a, b), lengths)]
        delta = _qmul((a[0], -a[1], -a[2], -a[3]), b)
        if delta[0] < 0.:
            delta = tuple(-v for v in delta)
        length = math.sqrt(sum(v*v for v in delta[1:]))
        scale = 2. * math.atan2(length, max(0., delta[0])) / (length * dt) if length > 1.e-12 else 0.
        return -delta[1]*scale, -delta[3]*scale, delta[2]*scale
    except (TypeError, ValueError, OverflowError):
        return None


def channels(state, before_orientation=None, dt=0.):
    """Return roll/pitch/yaw from actual drive state, without keyboard polling.

    Manual flight: _j5PitchFlight.{roll,pitch,yaw}_input (eased endpoints).
    Ground: _j5GroundYawInput. Active automatic controllers expose angular
    rates; when a pre-step quaternion exists, use actual body angular motion,
    including banked world-yaw and bounded mouse trim, normalized to live caps.
    """
    flight = getattr(state, '_j5PitchFlight', None)
    if flight is None:
        return dict(roll=0., pitch=0., yaw=_unit(getattr(state, '_j5GroundYawInput', 0.)))
    result = dict((axis, _unit(getattr(flight, axis + '_input', 0.)))
                  for axis in ('roll', 'pitch', 'yaw'))
    follow = None
    if getattr(flight, '_lock_active', False) or getattr(flight, '_sniper_active', False):
        for name in ('sniper_lock_follow', 'sniper_follow', 'lock_follow'):
            candidate = getattr(flight, name, None)
            if candidate is not None and str(getattr(candidate, 'status', '')).startswith('lock'):
                follow = candidate
                break
    trim = getattr(flight, 'aim_trim', None)
    automatic = follow is not None or getattr(trim, 'status', None) == 'tracking'
    if automatic:
        interval = min(.1, max(0., _finite(dt)))
        rates = _orientation_rates(before_orientation, getattr(flight, 'orientation', None), interval)
        if rates is None and follow is not None:
            rates = tuple(getattr(follow, axis + '_rate', 0.) for axis in ('pitch', 'roll', 'yaw'))
        if rates is not None:
            result = dict(pitch=_normalized_rate(rates[0], getattr(flight, 'pitch_rate', 0.)),
                          roll=_normalized_rate(rates[1], getattr(flight, 'roll_rate', 0.)),
                          yaw=_normalized_rate(rates[2], _yaw_rate))
    return result


def sample(track, command):
    """Sample [-1,+1] rigid deltas; exact center is the saved identity pose."""
    fraction = (_unit(command) + 1.) * .5
    clock = fraction * (len(track) - 1)
    first = min(len(track) - 1, int(clock))
    second = min(len(track) - 1, first + 1)
    alpha = clock - first
    values = [a + (b-a)*alpha for a, b in zip(track[first], track[second])]
    fallback = track[first if alpha <= .5 else second]
    x = values[:3]
    length = math.sqrt(sum(v*v for v in x))
    if length < 1.e-12:
        return list(fallback[:9]) + values[9:]
    x = [v/length for v in x]
    dot = sum(a*b for a, b in zip(x, values[3:6]))
    y = [v-dot*a for a, v in zip(x, values[3:6])]
    length = math.sqrt(sum(v*v for v in y))
    if length < 1.e-12:
        return list(fallback[:9]) + values[9:]
    y = [v/length for v in y]
    z = [x[1]*y[2]-x[2]*y[1], x[2]*y[0]-x[0]*y[2], x[0]*y[1]-x[1]*y[0]]
    return x + y + z + values[9:]


def matrix(values):
    result = Math.Matrix()
    result.setIdentity()
    for row in range(4):
        for column in range(3):
            result.setElement(row, column, values[row*3+column])
    return result


def _release_binding(runtime):
    for joint, original in runtime.get('originals') or ():
        try:
            joint.localMatrix = original
        except _ERRORS:
            pass
    runtime.update(model=None, nodes=None, originals=None)


def release(state):
    runtime = getattr(state, _SLOT, None)
    if runtime is not None:
        _release_binding(runtime)
        delattr(state, _SLOT)
    _active.pop(id(state), None)


def update(state, vehicle, dt, before_orientation=None):
    if PROFILE is None:
        release(state)
        return False
    runtime = getattr(state, _SLOT, None)
    if runtime is None:
        runtime = dict(model=None, nodes=None, originals=None)
        setattr(state, _SLOT, runtime)
        _active[id(state)] = state
    model = getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)
    if model is not runtime['model']:
        _release_binding(runtime)
    if model is None:
        return False
    if runtime['nodes'] is None:
        try:
            nodes = [model.node(track['node']) for track in PROFILE['tracks']]
            if any(node is None for node in nodes):
                return False
            originals = [(node, node.localMatrix) for node in nodes]
        except _ERRORS:
            return False
        runtime.update(model=model, nodes=nodes, originals=originals)
    controls = channels(state, before_orientation, dt)
    runtime['channels'] = controls
    try:
        for joint, track in zip(runtime['nodes'], PROFILE['tracks']):
            joint.localMatrix = matrix(sample(track['samples'], controls[track['channel']]))
    except _ERRORS:
        _release_binding(runtime)
        return False
    return True


def _prune(drive, battle):
    """Restore retired states even when their own _step is no longer scheduled."""
    live = battle.isInBattle() and battle.arenaLive()
    states = getattr(drive, '_states', None)
    for state in list(_active.values()):
        retired = states is not None and states.get(state.vehicleID) is not state
        vehicle = BigWorld.entity(state.vehicleID) if live and not retired else None
        if vehicle is None or not drive._isAlive(vehicle):
            release(state)


def init():
    global _installed, _enabled, _yaw_rate
    if PROFILE is None:
        return
    _enabled = True
    if _installed:
        return
    from gui.mods import mod_zzzzzz_j5_pitch as pitch
    pitch.init()
    try:
        from gui.mods import mod_zzzzzzzz_j5_airbrake as airbrake
    except ImportError:
        airbrake = None
    if airbrake is not None:
        airbrake.init()
    _yaw_rate = abs(_finite(pitch.YAW_RATE))
    from gui.mods.offhangar2 import drive, battle, hooks
    from gui.mods.mod_zzzzz_j5_throttle import matches

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        previous_flight = getattr(state, '_j5PitchFlight', None)
        before = getattr(previous_flight, 'orientation', None)
        result = original(state, dt)
        _prune(drive, battle)
        if not _enabled or not matches(state):
            release(state)
            return result
        vehicle = BigWorld.entity(state.vehicleID)
        if (vehicle is None or not drive._isAlive(vehicle) or
                not battle.isInBattle() or not battle.arenaLive()):
            release(state)
            return result
        if getattr(state, '_j5PitchFlight', None) is not previous_flight:
            before = None
        try:
            update(state, vehicle, dt, before)
        except Exception as exc:
            release(state)
            print('[J5] surfaces runtime error:', exc)
        return result

    def cleanup(owner, name, vehicle_only=False):
        if not hasattr(owner, name):
            return

        @hooks.override(owner, name)
        def teardown(original, *args, **kwargs):
            for active_state in list(_active.values()):
                if not vehicle_only or (args and active_state.vehicleID == args[0]):
                    release(active_state)
            return original(*args, **kwargs)

    # drive.stopVehicle removes a state before the next tick. battle.leave and
    # _endBattle can halt ticks entirely, so restore providers before teardown.
    cleanup(drive, 'stopVehicle', True)
    cleanup(drive, 'stop')
    cleanup(battle, 'leave')
    cleanup(battle, '_endBattle')
    _installed = True
    print('[J5] native flight surfaces installed: eased roll/pitch/yaw; ground yaw; actual automatic body rates')


def fini():
    global _enabled
    _enabled = False
    for state in list(_active.values()):
        release(state)
