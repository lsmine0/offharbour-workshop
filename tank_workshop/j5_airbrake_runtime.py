"""J-5 native airbrake joints; generated samples use the editor evaluator.

Client module: mod_zzzzzzzz_j5_airbrake (Python 2.7).
"""
from __future__ import print_function
import math
try:
    import BigWorld
    import Math
except ImportError:
    # Offline builders import the pure sampler; game bindings exist in-client.
    BigWorld = Math = None

PROFILE = None  # populated by the airbrake builder
_SLOT = '_j5AirbrakeRuntime'
_installed = False
_enabled = False
_active = {}
_ERRORS = (AttributeError, TypeError, ValueError, KeyError, RuntimeError)


def _finite(value, default=0.):
    try:
        value = float(value)
        return default if math.isnan(value) or math.isinf(value) else value
    except (TypeError, ValueError, OverflowError):
        return default


def advance(fraction, braking, dt, open_seconds=.7, close_seconds=.7):
    """Actual braking opens; releasing braking closes from the current pose."""
    fraction = max(0., min(1., _finite(fraction)))
    duration = _finite(open_seconds if braking else close_seconds, .7)
    duration = duration if duration > 0. else .7
    change = max(0., _finite(dt)) / duration
    value = min(1., fraction + change) if braking else max(0., fraction - change)
    if value < 1.e-10:
        return 0.
    return 1. if value > 1. - 1.e-10 else value


def _rigid_rows(values, fallback):
    x = values[:3]
    length = math.sqrt(sum(value * value for value in x))
    if length < 1.e-12:
        return list(fallback[:9]) + values[9:]
    x = [value / length for value in x]
    y = values[3:6]
    dot = sum(a * b for a, b in zip(x, y))
    y = [b - dot * a for a, b in zip(x, y)]
    length = math.sqrt(sum(value * value for value in y))
    if length < 1.e-12:
        return list(fallback[:9]) + values[9:]
    y = [value / length for value in y]
    z = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2],
         x[0] * y[1] - x[1] * y[0]]
    return x + y + z + values[9:]


def sample(track, fraction):
    clock = max(0., min(1., _finite(fraction))) * (len(track) - 1)
    first = min(len(track) - 1, int(clock))
    second = min(len(track) - 1, first + 1)
    alpha = clock - first
    values = [a + (b - a) * alpha for a, b in zip(track[first], track[second])]
    # Gram-Schmidt projects interpolated rotation rows onto SO(3), preventing
    # panel shrink between samples. Translation keeps the sampled linear chord.
    return _rigid_rows(values, track[first if alpha <= .5 else second])


def matrix(values):
    # Same BigWorld row-vector 4x3 representation as the gear runtime.
    result = Math.Matrix()
    result.setIdentity()
    for row in range(4):
        for col in range(3):
            result.setElement(row, col, values[row * 3 + col])
    return result


def _release_binding(runtime):
    for joint, original in runtime.get('originals') or ():
        try:
            joint.localMatrix = original
        except _ERRORS:
            pass
    runtime['model'] = None
    runtime['nodes'] = None
    runtime['originals'] = None


def release(state):
    """Restore the exact native node providers and forget this state's clock."""
    runtime = getattr(state, _SLOT, None)
    if runtime is not None:
        _release_binding(runtime)
        delattr(state, _SLOT)
    _active.pop(id(state), None)


def update(state, vehicle, dt):
    """Apply only _j5AirBrake; this function never reads keyboard/Ctrl state."""
    if PROFILE is None:
        release(state)
        return False
    runtime = getattr(state, _SLOT, None)
    if runtime is None:
        runtime = dict(fraction=0., model=None, nodes=None, originals=None)
        setattr(state, _SLOT, runtime)
        _active[id(state)] = state
    runtime['fraction'] = advance(runtime['fraction'], bool(getattr(state, '_j5AirBrake', False)),
                                  dt, PROFILE['open_seconds'], PROFILE['close_seconds'])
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
    try:
        for joint, track in zip(runtime['nodes'], PROFILE['tracks']):
            joint.localMatrix = matrix(sample(track['samples'], runtime['fraction']))
    except _ERRORS:
        # Roll back a partial assignment; missing/replaced joints retry next step.
        _release_binding(runtime)
        return False
    return True


def init():
    global _installed, _enabled
    if PROFILE is None:
        return
    _enabled = True
    if _installed:
        return
    # Install outside pitch: it updates actual braking and can bypass native _step.
    from gui.mods import mod_zzzzzz_j5_pitch as pitch
    pitch.init()
    from gui.mods.offhangar2 import drive, battle, hooks
    from gui.mods.mod_zzzzz_j5_throttle import matches

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        result = original(state, dt)
        if not _enabled or not matches(state):
            release(state)
            return result
        vehicle = BigWorld.entity(state.vehicleID)
        if (vehicle is None or not drive._isAlive(vehicle) or
                not battle.isInBattle() or not battle.arenaLive()):
            release(state)
            return result
        try:
            update(state, vehicle, dt)
        except Exception as exc:
            release(state)
            print('[J5] airbrake runtime error:', exc)
        return result

    _installed = True
    print('[J5] native airbrake installed: actual _j5AirBrake; %.3fs open / %.3fs close' % (
        PROFILE['open_seconds'], PROFILE['close_seconds']))


def fini():
    global _enabled
    _enabled = False
    for state in list(_active.values()):
        release(state)
