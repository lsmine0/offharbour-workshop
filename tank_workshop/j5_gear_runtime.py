"""J-5 source-clock landing gear, generated profile injected by j5_gear_build.

Client module: mod_zzzzzzz_j5_gear (Python 2.7).
"""
from __future__ import print_function
import math
import BigWorld
import Math

RETRACT_AGL_M = 50.
DEPLOY_AGL_M = 50.
DEPLOY_MAX_KMH = 250.
PROFILE = None  # populated by the overlay builder
_installed = False
_SLOT = '_j5GearRuntime'


def advance(fraction, latched, agl, dt, duration):
    latched = bool(latched or (agl is not None and float(agl) > RETRACT_AGL_M))
    if latched:
        fraction = max(0., float(fraction) - max(0., float(dt)) / duration)
    return fraction, latched


def deployment_step(fraction, latched, agl, speed, dt, duration, extending=False):
    try:
        agl, kmh = float(agl), abs(float(speed)) * 3.6
        valid = not any(math.isnan(v) or math.isinf(v) for v in (agl, kmh))
    except (TypeError, ValueError, OverflowError):
        valid, agl, kmh = False, None, 0.
    deploy = bool(valid and 0. <= agl < DEPLOY_AGL_M and kmh < DEPLOY_MAX_KMH)
    if deploy or extending:
        fraction = min(1., max(0., float(fraction)) + max(0., float(dt)) / duration)
        if fraction > 1. - 1.e-10:
            fraction = 1.
        return fraction, False, fraction < 1.
    fraction, latched = advance(fraction, latched, agl if valid else None, dt, duration)
    return fraction, latched, False


def sample(track, fraction):
    clock = max(0., min(1., float(fraction))) * (len(track) - 1)
    first = min(len(track) - 1, int(clock))
    second = min(len(track) - 1, first + 1)
    alpha = clock - first
    return [a + (b-a) * alpha for a, b in zip(track[first], track[second])]


def matrix(values):
    # BigWorld matrices use row vectors: authored column-vector matrix is transposed.
    result = Math.Matrix()
    result.setIdentity()
    for i in range(4):
        result.setElement(i, 0, values[i * 3])
        result.setElement(i, 1, values[i * 3 + 1])
        result.setElement(i, 2, values[i * 3 + 2])
    return result


def update(state, vehicle, dt):
    if PROFILE is None:
        return
    model = getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)
    runtime = getattr(state, _SLOT, None)
    if runtime is None:
        runtime = {'fraction': 1., 'latched': False, 'model': None, 'nodes': None}
        setattr(state, _SLOT, runtime)
    agl = getattr(state, '_j5AGL', None)
    was_latched, previous_fraction = runtime['latched'], runtime['fraction']
    was_extending = runtime.get('extending', False)
    runtime['fraction'], runtime['latched'], runtime['extending'] = deployment_step(
        runtime['fraction'], runtime['latched'], agl, getattr(state, 'speed', 0.), dt,
        PROFILE['duration'], was_extending)
    if runtime['latched'] and not was_latched:
        runtime['startTime'] = BigWorld.time()
        print('[J5] gear retract START: AGL=%.3fm threshold>50m duration=%.9fs' % (agl, PROFILE['duration']))
    if previous_fraction > 0. and runtime['fraction'] <= 0.:
        print('[J5] gear retract COMPLETE: source clock %.9fs; fraction=0' % PROFILE['duration'])
    if runtime['fraction'] > previous_fraction and not was_extending:
        print('[J5] gear deploy START: AGL=%rm speed=%.2fkm/h duration=%.9fs' % (agl, abs(getattr(state, 'speed', 0.))*3.6, PROFILE['duration']))
    if previous_fraction < 1. and runtime['fraction'] >= 1.:
        print('[J5] gear deploy COMPLETE: source clock %.9fs; fraction=1' % PROFILE['duration'])
    if model is not runtime['model']:
        runtime['model'], runtime['nodes'] = model, None
    if model is None:
        return
    if runtime['nodes'] is None:
        try:
            joints = [model.node(track['node']) for track in PROFILE['tracks']]
            if any(joint is None for joint in joints):
                return
            runtime['nodes'] = joints
            print('[J5] gear joints ready: %d, duration %.9fs' % (len(joints), PROFILE['duration']))
        except (AttributeError, ValueError, KeyError, RuntimeError):
            return
    for joint, track in zip(runtime['nodes'], PROFILE['tracks']):
        joint.localMatrix = matrix(sample(track['samples'], runtime['fraction']))


def init():
    global _installed
    if _installed:
        return
    # Explicit ordering: pitch may bypass original drive._step in flight.
    from gui.mods import mod_zzzzzz_j5_pitch as pitch
    pitch.init()
    from gui.mods.offhangar2 import drive, battle, hooks

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        result = original(state, dt)
        from gui.mods.mod_zzzzz_j5_throttle import matches
        if not matches(state):
            return result
        vehicle = BigWorld.entity(state.vehicleID)
        if vehicle is None or not drive._isAlive(vehicle) or not battle.isInBattle() or not battle.arenaLive():
            if hasattr(state, _SLOT):
                delattr(state, _SLOT)
            return result
        try:
            update(state, vehicle, dt)
        except Exception as exc:
            if not getattr(state, '_j5GearError', False):
                state._j5GearError = True
                print('[J5] gear runtime error:', exc)
        return result

    _installed = True
    print('[J5] automatic gear installed: retract AGL>50m; deploy AGL<50m and speed<250km/h; source-clock animation; completed extension before retract')


def fini():
    pass
