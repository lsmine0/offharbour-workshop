"""Native J-5 body-centre render pivot; deploy as mod_zzzzzzzzz_j5_render_pivot.pyc.

The entity/filter owns motion. Only the compound-model provider is replaced,
with a live native T(-p) * entity * T(p) row-vector chain. V is untouched.
"""
from __future__ import print_function
import math
import BigWorld
import Math

DEFAULT_PIVOT = (0., 1.38762838, -.94058)
_SLOT = '_j5PitchFlight'
_active = {}
_installed = False


def _pitch():
    try:
        return __import__('gui.mods.mod_zzzzzz_j5_pitch', fromlist=['_SLOT'])
    except ImportError:
        return None


def corrected_source(source, pivot):
    """Return the native provider and all its strong references."""
    before = Math.Matrix()
    before.setIdentity()
    before.translation = Math.Vector3(*tuple(-v for v in pivot))
    first = Math.MatrixProduct()
    first.a, first.b = before, source
    after = Math.Matrix()
    after.setIdentity()
    after.translation = Math.Vector3(*pivot)
    corrected = Math.MatrixProduct()
    corrected.a, corrected.b = first, after
    return corrected, (before, source, first, after, corrected)


def native_provider_selftest():
    """Detached native-engine proof; no entity/model is used or changed."""
    root = (10., 100., 20.)
    pivot = DEFAULT_PIVOT
    source = Math.Matrix()
    corrected, chain = corrected_source(source, pivot)
    maximum = 0.
    for bank in (0., math.pi * .5, math.pi):
        source.setRotateYPR((.7, -.4, bank))
        source.translation = Math.Vector3(*root)
        point = Math.Matrix(corrected).applyPoint(Math.Vector3(*pivot))
        maximum = max(maximum, sum((point[i]-root[i]-pivot[i])**2
                                   for i in range(3))**.5)
    if maximum >= .0001:
        raise RuntimeError('J5 render pivot native composition error: %r' % maximum)
    print('[J5] render pivot detached native selftest max_error_m=%.9f' % maximum)
    return maximum


def release(vehicleid):
    """Restore the exact original model provider and forget a binding."""
    binding = _active.pop(vehicleid, None)
    if binding is None:
        return
    try:
        binding['model'].matrix = binding['original_source']
        print('[J5] render pivot restored: id=%s' % vehicleid)
    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
        print('[J5] render pivot restore error: id=%s %s' % (vehicleid, exc))


def apply(vehicle):
    """Bind once, or return the existing binding; also usable by proof probes.

    Never compare model.matrix identities: native getters can return new wrappers.
    The captured vehicle provider remains live, independent of the model setter.
    """
    vehicleid = vehicle.id
    model = getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)
    binding = _active.get(vehicleid)
    if binding is not None:
        if binding['model'] is model and binding['vehicle'] is vehicle:
            return binding
        release(vehicleid)
    if model is None:
        return None
    try:
        pitch = _pitch()
        pivot = tuple(getattr(pitch, 'ORIENTATION_PIVOT', DEFAULT_PIVOT))
        source = vehicle.matrix
        original = model.matrix
        corrected, chain = corrected_source(source, pivot)
        binding = dict(vehicle=vehicle, model=model, source=source,
                       original_source=original, corrected=corrected,
                       chain=chain, pivot=pivot)
        model.matrix = corrected
        _active[vehicleid] = binding
        print('[J5] render pivot bound: id=%s pivot=%r' % (vehicleid, pivot))
        return binding
    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
        release(vehicleid)
        print('[J5] render pivot binding error: id=%s %s' % (vehicleid, exc))
        return None


def _flight_active(state):
    pitch = _pitch()
    return hasattr(state, getattr(pitch, '_SLOT', _SLOT))


def init():
    global _installed
    if _installed:
        return
    native_provider_selftest()
    from gui.mods.offhangar2 import drive, hooks

    @hooks.override(drive, '_animate')
    def animate(original, state, vehicle, pitch, roll, dt):
        result = original(state, vehicle, pitch, roll, dt)
        if _flight_active(state):
            apply(vehicle)
        else:
            release(state.vehicleID)
        return result

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        result = original(state, dt)
        vehicleid = state.vehicleID
        if vehicleid in _active:
            vehicle = BigWorld.entity(vehicleid)
            alive = getattr(drive, '_isAlive', None)
            if (not _flight_active(state) or vehicle is None or
                    (alive is not None and not alive(vehicle)) or
                    getattr(vehicle, 'filter', None) is None):
                release(vehicleid)
            elif (_active[vehicleid]['vehicle'] is not vehicle or
                  _active[vehicleid]['model'] is not
                  getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)):
                release(vehicleid)
        return result

    _installed = True


def fini():
    for vehicleid in list(_active):
        release(vehicleid)
