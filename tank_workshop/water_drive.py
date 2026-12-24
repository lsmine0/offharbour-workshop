"""Amphibious v2: four-point entry, buoyancy, damping and gentle water motion.

Compiled to Python 2.7. Internal pitch is nose-up and roll is right-side-up;
only publication uses OH2's native sign conversion. Water never assigns an
instant float height. Ground and water forces share one substepped body.
"""
from __future__ import print_function
import math
import weakref
import BigWorld
import Math
from gui.mods.offhangar2 import battle, drive, hooks

RAW_TYPES = ()
RAW_DRAFT = .55
RAW_ENTER_DEPTH = 1.
RAW_MAX_SPEED = 5.556
RAW_ACCEL = 2.2
RAW_DRAG = 1.6
RAW_TURN_RATE = .611
RAW_BANK = .014
RAW_TURN_ROLL = 0.
RAW_PROBE_FRONT = 2.70
RAW_PROBE_REAR = 2.65
RAW_PROBE_HALF_WIDTH = 1.10
RAW_PROBE_Y = .16
RAW_BUOYANCY_MAX = 2.8
RAW_HEAVE_DAMP = 2.1
RAW_HEAVE_QUAD = .85
RAW_ANGULAR_DAMP = 3.2
RAW_ENTRY_DRAG = .9
RAW_SUBSTEP = 1. / 120.
RAW_HEAVE = .04
RAW_SWAY = .025
RAW_SURGE = .035
RAW_TRIM = .048869219
RAW_BOW_PITCH, RAW_BOW_HEAVE = 0., 0.
RAW_BOW_PERIOD, RAW_BOW_MIN_SPEED = 2.6, 1.5
RAW_WAKE_DIAMETER, RAW_WAKE_INTERVAL, RAW_WAKE_SCALE = 0., .35, 1.
RAW_SLAM_DIAMETER, RAW_SLAM_SPEED, RAW_SLAM_COOLDOWN = 0., .35, .95
RAW_WATER_FRONT, RAW_WATER_REAR, RAW_WATER_WIDTH = 0., 0., 0.
RAW_SLAM_BOOST, RAW_SLAM_PULSE = 0., .65

RAY_TOP = 1000.
SLOT = '_oh2WaterFloat'
_logged = [0]
_fx_hooks = []
_fx_context = [None]
_fx_enabled = [False]
_fx_attempted = [False]
_fx_lines = [0]
_fx_managers = []
_surface_enabled = [True]


def _register_fx_manager(manager):
    if not getattr(manager, '_oh2WaterScaleRegistered', False):
        _fx_managers.append(weakref.ref(manager))
        manager._oh2WaterScaleRegistered = True


def _restore_water_anchors(manager, sensor=None):
    records = getattr(manager, '_oh2WaterAnchors', {})
    if not records:
        return
    shift = None
    try:
        appearance = manager._CustomEffectManager__appearance
        sensor = sensor if sensor is not None else getattr(appearance, 'waterSensor', None)
        if sensor is not None:
            matrix = Math.Matrix(appearance.compoundModel.matrix)
            matrix.invert()
            height = float(sensor.waterHeight) if sensor.isInWater else 0.
            shift = matrix.applyVector(Math.Vector3(0.,height,0.))
    except (AttributeError, ReferenceError, TypeError, ValueError):
        pass
    for node, previous in list(records.values()):
        try:
            if shift is None:
                node.node.local.translation = previous
            else:
                node.correctWater(shift)
        except (AttributeError, ReferenceError, TypeError, ValueError):
            try:
                node.node.local.translation = previous
            except (AttributeError, ReferenceError, TypeError, ValueError):
                pass
    manager._oh2WaterAnchors = {}

def _anchor_water_nodes(manager):
    """Only a scoped live water manager may move the shared track HPs.

    Authoritative model chain: identity Scene Root -> identity nodes_01 -> HP.
    Keep HP orientation/defaults and land nodes intact; inverse world transform
    puts each bow/stern HP exactly on the sampled world water plane.
    """
    if min(RAW_WATER_FRONT,RAW_WATER_REAR,RAW_WATER_WIDTH) <= 0.:
        return
    records = getattr(manager, '_oh2WaterAnchors', {})
    try:
        matrix = Math.Matrix(manager._CustomEffectManager__appearance.compoundModel.matrix)
        inverse = Math.Matrix(matrix); inverse.invert()
        targets = {'HP_Track_LFront':(-RAW_WATER_WIDTH,RAW_WATER_FRONT),
                   'HP_Track_RFront':(RAW_WATER_WIDTH,RAW_WATER_FRONT),
                   'HP_Track_LRear':(-RAW_WATER_WIDTH,-RAW_WATER_REAR),
                   'HP_Track_RRear':(RAW_WATER_WIDTH,-RAW_WATER_REAR)}
        for selector in manager._CustomEffectManager__selectors:
            for node in selector.effectNodes:
                name = getattr(node, 'nodeName', '')
                if name not in targets or getattr(node, '_EffectNode__remappedNode', None) is not None:
                    continue
                effects = getattr(node, '_EffectNode__effects', {}) or {}
                if not any(getattr(effect, '_PixieEffect__effectName', '').lower().startswith('particles/tank/movement/water/trail_medium_')
                           and getattr(effect, 'enabled', False) and getattr(effect, '_PixieEffect__pixieRef', None) is not None
                           for effect in effects.values()):
                    continue
                lx,lz = targets[name]
                world = matrix.applyPoint(Math.Vector3(lx,RAW_DRAFT,lz))
                water = _waterY(world.x,world.z)
                if water is None:
                    continue
                world.y = water
                if id(node) not in records:
                    old = node.node.local.translation
                    records[id(node)] = (node,Math.Vector3(old.x,old.y,old.z))
                    manager._oh2WaterAnchors = records
                    _register_fx_manager(manager)
                node.node.local.translation = inverse.applyPoint(world)
        if records and not getattr(manager, '_oh2WaterAnchorsReported', False):
            manager._oh2WaterAnchorsReported = True
            print('[WATER-FLOW] anchors=%s front=%.2f rear=%.2f width=%.2f; native directional trails' %
                  (len(records),RAW_WATER_FRONT,RAW_WATER_REAR,RAW_WATER_WIDTH))
    except (AttributeError, ReferenceError, TypeError, ValueError) as error:
        if not getattr(manager, '_oh2WaterAnchorError', False):
            manager._oh2WaterAnchorError = True
            print('[WATER-FLOW] anchor correction unavailable: %s' % error)
    manager._oh2WaterAnchors = records


def _scale_one_water_particle(effect, records, factor=None):
    name = getattr(effect, '_PixieEffect__effectName', '').lower()
    if not name.startswith('particles/tank/movement/water/trail_medium_'):
        return
    pixie = getattr(effect, '_PixieEffect__pixieRef', None)
    if pixie is None:
        return
    key = id(pixie)
    if key not in records:
        original = float(pixie.scale)
        if original <= 0. or math.isnan(original) or math.isinf(original):
            return
        records[key] = (weakref.ref(effect), pixie, original)
    pixie.scale = records[key][2] * (RAW_WAKE_SCALE if factor is None else factor)


def _scale_water_particles(manager, eligible, current=None):
    records = getattr(manager, '_oh2WaterParticleScales', {})
    # Restore detached/changed instances, rather than retaining cached particles.
    for key, (effect_ref, pixie, original) in list(records.items()):
        effect = effect_ref()
        if not eligible or effect is None or getattr(effect, '_PixieEffect__pixieRef', None) is not pixie:
            try:
                pixie.scale = original
            except (AttributeError, ReferenceError):
                pass
            del records[key]
    if eligible and RAW_WAKE_SCALE > 1.:
        try:
            for selector in manager._CustomEffectManager__selectors:
                for node in selector.effectNodes:
                    for effect in getattr(node, '_EffectNode__effects', {}).values():
                        try:
                            factor = RAW_WAKE_SCALE
                            if current is not None and getattr(node, 'nodeName', '') in ('HP_Track_LFront','HP_Track_RFront'):
                                f = current[1]
                                age = f['t']-f.get('slam_pulse_at', -100.)
                                if 0. <= age < RAW_SLAM_PULSE and f['v'] > RAW_BOW_MIN_SPEED:
                                    factor *= 1.+RAW_SLAM_BOOST*f.get('slam_strength', 0.)*math.exp(-age/.22)
                            _scale_one_water_particle(effect, records, factor)
                        except (AttributeError, ReferenceError, TypeError, ValueError) as error:
                            if not getattr(manager, '_oh2WaterScaleError', False):
                                print('[WATER-SLAM] water particle scale unavailable: %s' % error)
                                manager._oh2WaterScaleError = True
        except (AttributeError, ReferenceError, TypeError, ValueError) as error:
            if not getattr(manager, '_oh2WaterScaleError', False):
                print('[WATER-SLAM] water particle scale unavailable: %s' % error)
                manager._oh2WaterScaleError = True
    if records:
        _register_fx_manager(manager)
    manager._oh2WaterParticleScales = records
    if eligible and records and not getattr(manager, '_oh2WaterScaleReported', False):
        manager._oh2WaterScaleReported = True
        print('[WATER-SLAM] water particles scaled count=%s factor=%.2f' % (len(records), RAW_WAKE_SCALE))


def _unscale_vehicle(vehicle_id=None):
    for ref in list(_fx_managers):
        manager = ref()
        if manager is None:
            _fx_managers.remove(ref)
            continue
        try:
            matches = vehicle_id is None or getattr(getattr(manager, '_CustomEffectManager__vehicle', None), 'id', None) == vehicle_id
        except ReferenceError:
            matches = True
        if matches:
            _restore_water_anchors(manager)
            _scale_water_particles(manager, False)
            manager._oh2WaterScaleRegistered = False
            _fx_managers.remove(ref)


def _water_fx_state(manager):
    """Resolve the live float state afresh; never retain appearance/entity refs."""
    try:
        vehicle = getattr(manager, '_CustomEffectManager__vehicle', None)
        state = getattr(drive, '_states', {}).get(vehicle.id) if vehicle is not None else None
        if state is None or not _mine(state) or not battle.arenaLive() or not drive._isAlive(vehicle):
            return None
        f = getattr(state, SLOT, None)
        if f is None or f.get('space') != state.spaceID or f.get('wet', 0.) <= .001:
            return None
        return state, f
    except (AttributeError, ReferenceError):
        return None


def _water_fx_sample(manager, sensor, current):
    """Bounded native-input diagnostics, not a second effect update."""
    state, f = current
    try:
        app = manager._CustomEffectManager__appearance
        controller = app.trackScrollController
        variables = manager._CustomEffectManager__variableArgs
        sample = dict(in_water=bool(sensor.isInWater), underwater=bool(sensor.isUnderWater),
                      water_height=float(sensor.waterHeight),
                      contact_l=bool(controller.leftContact()), contact_r=bool(controller.rightContact()),
                      speed=variables.get('speed', 0.), delta_l=variables.get('deltaL', 0.),
                      delta_r=variables.get('deltaR', 0.), material_l=variables.get('matkindL', -1),
                      material_r=variables.get('matkindR', -1), corrected=f.get('fx_corrected', 0))
        f['fx_native'] = sample
        if _fx_lines[0] < 12 and f['t'] - f.get('fx_report_at', -100.) >= 10.:
            _fx_lines[0] += 1
            f['fx_report_at'] = f['t']
            print('[WATER-FX] id=%s wet=%.2f sensor=%s/%s contact=%s/%s material=%s/%s speed=%.3f corrected=%s' %
                  (state.vehicleID, f['wet'], sample['in_water'], sample['underwater'],
                   sample['contact_l'], sample['contact_r'], sample['material_l'], sample['material_r'],
                   sample['speed'], sample['corrected']))
    except (AttributeError, ReferenceError, TypeError):
        pass


def _install_water_fx():
    """Install on first water contact, AFTER OH2's audited track-FX startup hook.

    Only CEM's water-material input sees a surface contact. Suspension contacts,
    native slip/speed, water sensor, water-node placement and selector lifetime
    stay owned by the client. No extra particle update or splash replay.
    """
    if _fx_attempted[0]:
        return _fx_enabled[0]
    _fx_attempted[0] = True
    try:
        import material_kinds
        from CustomEffectManager import CustomEffectManager
        cls = CustomEffectManager
        key = '_CustomEffectManager__getScrollParams'
        original_update = vars(cls)['update']
        original_static = vars(cls)[key]
        original_scroll = getattr(cls, key)
        if not isinstance(original_static, staticmethod) or not callable(original_update) or not callable(original_scroll):
            raise TypeError('unexpected native water effect ABI')
        water_kind = material_kinds.getWaterMatKind()

        def update(manager, wheelsAnimator, engineState, waterSensor):
            previous = _fx_context[0]
            current = _water_fx_state(manager) if _fx_enabled[0] else None
            eligible = (current is not None and waterSensor.isInWater and not waterSensor.isUnderWater)
            if not eligible:
                _restore_water_anchors(manager, waterSensor)
            _fx_context[0] = current if eligible else None
            try:
                result = original_update(manager, wheelsAnimator, engineState, waterSensor)
            finally:
                _fx_context[0] = previous
            if eligible:
                _anchor_water_nodes(manager)
            _scale_water_particles(manager, eligible, current if eligible else None)
            if current is not None:
                _water_fx_sample(manager, waterSensor, current)
            return result

        def scroll(delta, contact, material, direction):
            current = _fx_context[0]
            if _fx_enabled[0] and current is not None and material == water_kind and not contact:
                contact = True
                f = current[1]
                f['fx_corrected'] = f.get('fx_corrected', 0) + 1
            return original_scroll(delta, contact, material, direction)

        replacement_static = staticmethod(scroll)
        setattr(cls, key, replacement_static)
        _fx_hooks.append((cls, key, original_static, replacement_static))
        setattr(cls, 'update', update)
        _fx_hooks.append((cls, 'update', original_update, update))
        _fx_enabled[0] = True
        print('[WATER-FX] native surface-contact bridge ready; original selectors, slip, speed and sensor retained')
    except Exception as error:
        _remove_water_fx()
        print('[WATER-FX] native bridge setup failed: %s' % error)
    return _fx_enabled[0]


def _remove_water_fx():
    try:
        _unscale_vehicle()
    finally:
        _fx_enabled[0] = False
        _fx_context[0] = None
        while _fx_hooks:
            holder, key, previous, installed = _fx_hooks.pop()
            if vars(holder).get(key) is installed:
                setattr(holder, key, previous)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _waterY(x, z):
    try:
        dist = BigWorld.wg_collideWater(Math.Vector3(x, RAY_TOP, z),
                                       Math.Vector3(x, -RAY_TOP, z), False)
    except Exception:
        return None
    if dist is None or dist < 0.:
        return None
    return RAY_TOP - float(dist)


def _waterHere(spaceID, x, z):
    surface = _waterY(x, z)
    if surface is None:
        return None
    bed = drive._groundHeight(spaceID, Math.Vector3(x, surface, z))
    if bed is not None and surface - bed < RAW_ENTER_DEPTH:
        return None
    return surface, bed


def _mine(state):
    name = getattr(getattr(state.descriptor, 'type', None), 'name', '') or ''
    return name in RAW_TYPES or name.split(':')[-1] in RAW_TYPES


def _drop(state):
    if hasattr(state, SLOT):
        _unscale_vehicle(state.vehicleID)
        delattr(state, SLOT)


def _publish(state, vehicle, pitch, roll):
    """OH2 INPUT_DIRECTION ABI: fifth=position error, sixth=(roll,pitch,yaw)."""
    config = drive.config
    if getattr(config, 'BATTLE_DRIVE_USE_TELEPORT', False):
        direction = Math.Vector3(0., 0., 0.)
        direction[config.BATTLE_DRIVE_YAW_COMPONENT] = state.yaw
        direction[config.BATTLE_DRIVE_PITCH_COMPONENT] = pitch
        direction[config.BATTLE_DRIVE_ROLL_COMPONENT] = roll
        drive._teleport(state, vehicle, direction)
    elif config.BATTLE_DRIVE_INPUT_DIRECTION:
        vehicle.filter.input(BigWorld.time(), state.spaceID, 0, state.position,
                             drive._noError(), Math.Vector3(roll, pitch, state.yaw))
    else:
        direction = Math.Vector3(0., 0., 0.)
        direction[config.BATTLE_DRIVE_YAW_COMPONENT] = state.yaw
        direction[config.BATTLE_DRIVE_PITCH_COMPONENT] = pitch
        direction[config.BATTLE_DRIVE_ROLL_COMPONENT] = roll
        vehicle.filter.input(BigWorld.time(), state.spaceID, 0, state.position,
                             direction, drive._noError())
    if getattr(config, 'BATTLE_DRIVE_SET_ENTITY_YAW', False):
        drive._setEntityYaw(state, vehicle)


def _say(text):
    if _logged[0] < 24:
        _logged[0] += 1
        print('[WATER] ' + text)


def _point(lx, ly, lz, pitch, roll):
    """Rigid local offset: (horizontal right, horizontal forward, up, dUp/dp, dUp/dr)."""
    sp, cp, sr, cr = math.sin(pitch), math.cos(pitch), math.sin(roll), math.cos(roll)
    side = lx * cr - ly * sr
    fore = lz * cp - (lx * sr + ly * cr) * sp
    up = (lx * sr + ly * cr) * cp + lz * sp
    jp = lz * cp - (lx * sr + ly * cr) * sp
    jr = (lx * cr - ly * sr) * cp
    return side, fore, up, jp, jr


def _samples(state, pitch, roll):
    sy, cy = math.sin(state.yaw), math.cos(state.yaw)
    out = []
    for lz in (RAW_PROBE_FRONT, -RAW_PROBE_REAR):
        for lx in (-RAW_PROBE_HALF_WIDTH, RAW_PROBE_HALF_WIDTH):
            side, fore, up, jp, jr = _point(lx, RAW_PROBE_Y, lz, pitch, roll)
            x = state.position.x + side * cy + fore * sy
            z = state.position.z - side * sy + fore * cy
            surface = _waterY(x, z)
            ref = max(state.position.y, surface) if surface is not None else state.position.y
            bed = drive._groundHeight(state.spaceID, Math.Vector3(x, ref, z))
            floating = surface is not None and (bed is None or surface - bed >= RAW_ENTER_DEPTH)
            out.append((lx, lz, surface if floating else None, bed))
    return out


def _add_damping(d, amount, jp, jr):
    # Upper triangular 3x3 in generalized velocities (heave, pitch, roll).
    d[0] += amount
    d[1] += amount * jp
    d[2] += amount * jr
    d[3] += amount * jp * jp
    d[4] += amount * jp * jr
    d[5] += amount * jr * jr


def _velocity(v, inertia_p, inertia_r, force, damping, dt):
    """Cholesky solve (M + dt*D)v' = Mv + dt*F; D is positive semidefinite."""
    a00 = 1. + dt * damping[0]
    a01, a02 = dt * damping[1], dt * damping[2]
    a11, a12 = inertia_p + dt * damping[3], dt * damping[4]
    a22 = inertia_r + dt * damping[5]
    l00 = math.sqrt(a00)
    l10, l20 = a01 / l00, a02 / l00
    l11 = math.sqrt(max(1e-12, a11 - l10 * l10))
    l21 = (a12 - l20 * l10) / l11
    l22 = math.sqrt(max(1e-12, a22 - l20 * l20 - l21 * l21))
    u0 = (v[0] + dt * force[0]) / l00
    u1 = (inertia_p * v[1] + dt * force[1] - l10 * u0) / l11
    u2 = (inertia_r * v[2] + dt * force[2] - l20 * u0 - l21 * u1) / l22
    vr = u2 / l22
    vp = (u1 - l21 * vr) / l11
    vy = (u0 - l10 * vp - l20 * vr) / l00
    return vy, vp, vr


def _release(state, f, samples):
    """Transfer actual momentum and internal attitude to land/air, never to a water target."""
    state.speed, state.vSpeed = f['v'], f['vy']
    state.attitude = state.attitudeTarget = (f['pitch'], f['roll'])
    state.attitudeVel = (f['pv'], f['rv'])
    state.pitchVel, state.rollVel = f['pv'], f['rv']
    floors = []
    for lx, lz, water, bed in samples:
        if bed is not None:
            floors.append(bed - _point(lx, 0., lz, f['pitch'], f['roll'])[2])
    state.airborne = not floors or state.position.y > max(floors) + .12
    if state.airborne:
        state.airborneTick = state.ticks
        state.airPitch, state.airRoll = f['pitch'], f['roll']
    _drop(state)


def _bow_forcing(f, depth_error, dt, fully_wet):
    """Speed-driven wave lift enters the existing force solver, never the pose."""
    ratio = _clamp((f['v']-RAW_BOW_MIN_SPEED) / max(.1, RAW_MAX_SPEED-RAW_BOW_MIN_SPEED), 0., 1.)
    ratio = ratio*ratio*(3.-2.*ratio)
    safe = _clamp((f['t']-2.)/1.5, 0., 1.) * _clamp(1.-max(0.,depth_error-.45)/.35, 0., 1.)
    safe *= _clamp(1.-max(0.,abs(f['vy'])-1.5)/2., 0., 1.) if fully_wet and not f.get('contact_count', 0) else 0.
    gain = f.get('bow_gain', 0.) + (ratio*safe-f.get('bow_gain', 0.)) * (1.-math.exp(-dt/.8))
    phase = (f.get('bow_phase', f['seed']) + 2.*math.pi*dt/RAW_BOW_PERIOD) % (2.*math.pi)
    f['bow_gain'], f['bow_phase'] = gain, phase
    cycle = phase/(2.*math.pi)
    rising = cycle < .76
    duration = RAW_BOW_PERIOD*(.76 if rising else .24)
    u = cycle/.76 if rising else (cycle-.76)/.24
    u2,u3 = u*u,u*u*u
    smooth = u3*(10.+u*(-15.+6.*u))
    slope = 30.*u2*(1.-u)*(1.-u)
    curvature = 60.*u*(1.-u)*(1.-2.*u)
    direction = 1. if rising else -1.
    heave = RAW_BOW_HEAVE*gain*((2.*smooth-1.) if rising else (1.-2.*smooth))
    f['heave_target_v'] = 2.*RAW_BOW_HEAVE*gain*direction*slope/duration
    f['heave_target_a'] = 2.*RAW_BOW_HEAVE*gain*direction*curvature/(duration*duration)
    return RAW_BOW_PITCH*gain*math.sin(phase), heave


def _bow_contact(f, x, y, z, yaw, water, dt):
    """Re-arm above the actual waterline; only a descending crossing is a slam."""
    if f['t'] < 2.:
        f['slam_armed'] = False
        return
    side, fore, up, jp, jr = _point(0., RAW_DRAFT, RAW_PROBE_FRONT, f['pitch'], f['roll'])
    clearance = y + up - water
    velocity = f['vy'] + jp*f['pv'] + jr*f['rv']
    if clearance > .06:
        f['slam_armed'] = True
    if (RAW_SLAM_BOOST > 0. and f.get('slam_armed', False) and clearance <= .01
            and velocity < -RAW_SLAM_SPEED and f['v'] > RAW_BOW_MIN_SPEED
            and f['t'] >= f.get('slam_next_at', 0.)):
        sy, cy = math.sin(yaw), math.cos(yaw)
        f['slam_pending'] = (x+side*cy+fore*sy, water, z-side*sy+fore*cy, -velocity)
        f['slam_armed'] = False
        f['slam_next_at'] = f['t'] + RAW_SLAM_COOLDOWN
    f['bow_clearance'], f['bow_velocity'] = clearance, velocity


def _surface_effects(state, vehicle, f, samples):
    """A bow impact only boosts existing directional flow; no impact emitter."""
    event = f.pop('slam_pending', None)
    if not _surface_enabled[0]:
        f['slam_armed'] = False
        f.pop('slam_pulse_at', None)
        return
    waters = [s[2] for s in samples if s[2] is not None]
    sensor = getattr(getattr(vehicle, 'appearance', None), 'waterSensor', None)
    if (len(waters) != 4 or f['wet'] < .25 or f.get('contact_count', 0)
            or abs(sum(waters)/4.-state.position.y-RAW_DRAFT) > .55
            or sensor is not None and (not sensor.isInWater or sensor.isUnderWater)):
        f['slam_armed'] = False
        f.pop('slam_pulse_at', None)
        return
    if event is not None:
        f['slam_pulse_at'] = f['t']
        f['slam_strength'] = _clamp(event[3]/.6, .5, 1.)
        f['slam_count'] = f.get('slam_count', 0) + 1
        if f['slam_count'] <= 8:
            print('[WATER-FLOW] hull slam id=%s impact=%.3f vy=%.3f pitch=%.2f; existing front water trails only' %
                  (state.vehicleID, event[3], f['vy'], math.degrees(f['pitch'])))


def _phase(f, y, surfaces, prev_vy=None):
    depth = sum(surfaces) / len(surfaces) - y if surfaces else 0.
    if f['wet'] < .001:
        return 'approach'
    # A sign change is the real turnaround; a velocity band would miss it at
    # 20 Hz because a hard fall can cross zero between two samples.
    if prev_vy is not None and ((prev_vy < 0. <= f['vy']) or (prev_vy > 0. >= f['vy'])):
        return 'turnaround'
    if f['vy'] < -.18:
        return 'entry'
    if f['vy'] > .18 and depth > RAW_DRAFT + .08:
        return 'ascent'
    if depth > RAW_DRAFT + .10:
        return 'turnaround'
    if abs(f['vy']) < .12 and abs(depth - RAW_DRAFT) < .10:
        return 'afloat'
    return 'settling'


@hooks.override(drive, '_step')
def step(original, state, dt):
    if not _mine(state):
        _drop(state)
        return original(state, dt)
    vehicle = BigWorld.entity(state.vehicleID)
    if (vehicle is None or getattr(vehicle, 'filter', None) is None
            or not drive._isAlive(vehicle) or not battle.arenaLive()):
        _drop(state)
        return original(state, dt)
    dt = min(.25, max(0., dt))
    if dt <= 0.:
        return None
    f = getattr(state, SLOT, None)
    if f is not None:
        last = f.get('last_position')
        p = state.position
        if f['space'] != state.spaceID or (last is not None and
                (p.x-last[0])**2 + (p.y-last[1])**2 + (p.z-last[2])**2 > 16.):
            _drop(state)
            f = None
    pitch, roll = getattr(state, 'attitude', (0., 0.)) if f is None else (f['pitch'], f['roll'])
    samples = _samples(state, pitch, roll)
    g = float(getattr(drive.config, 'BATTLE_DRIVE_GRAVITY', 12.2625))
    if f is None:
        pv, rv = getattr(state, 'attitudeVel', (0., 0.))
        vy = float(getattr(state, 'vSpeed', 0.))
        touch = False
        for lx, lz, water, bed in samples:
            if water is None:
                continue
            side, fore, up, jp, jr = _point(lx, RAW_PROBE_Y, lz, pitch, roll)
            py = state.position.y + up
            predicted = py + (vy + pv*jp + rv*jr) * dt - .5*g*dt*dt
            if min(py, predicted) <= water + .005:
                touch = True
        if not touch:
            return original(state, dt)
        f = {'v': float(state.speed), 'vy': vy, 'pitch': pitch, 'roll': roll,
             'pv': pv, 'rv': rv, 't': 0., 'phase': 'approach', 'wet': 0.,
             'space': state.spaceID, 'entry_at': BigWorld.time(), 'entry_vy': vy,
             'entry_speed': float(state.speed), 'deepest': 0.,
             'seed': (state.vehicleID % 29) * .217, 'last_phase_log': -10.}
        setattr(state, SLOT, f)
        _install_water_fx()
        _say('entry contact id=%s y=%.3f vy=%.3f speed=%.3f' %
             (state.vehicleID, state.position.y, vy, f['v']))
    elif not any(s[2] is not None for s in samples):
        floors = [s[3] - _point(s[0], 0., s[1], pitch, roll)[2]
                  for s in samples if s[3] is not None]
        if not floors or state.position.y >= max(floors) - .04:
            _release(state, f, samples)
            return original(state, dt)

    n = max(1, int(math.ceil(dt / RAW_SUBSTEP)))
    h = dt / n
    inertia_p = max(1., (RAW_PROBE_FRONT + RAW_PROBE_REAR)**2 / 12. * 1.7)
    inertia_r = max(.35, (2.*RAW_PROBE_HALF_WIDTH)**2 / 12. * 1.8)
    x, y, z = state.position.x, state.position.y, state.position.z
    previous_vy = f['vy']
    old_speed = f['v']
    limit = abs(getattr(state, 'rotationLimit', 0.) or 0.)
    yaw_rate = state.rotationDir * min(limit, RAW_TURN_RATE) if limit else 0.
    yaw_request = yaw_rate
    state.rotationSpeed = yaw_rate if RAW_TURN_ROLL <= 0. else f.get('water_yaw_rate',0.)
    target = min(RAW_MAX_SPEED, abs(state.fwdLimit)) if state.movementDir > 0 else (
            -min(RAW_MAX_SPEED, abs(state.bkwdLimit)) if state.movementDir < 0 else 0.)
    surfaces = [s[2] for s in samples if s[2] is not None]
    for unused in range(n):
        t, seed = f['t'], f['seed']
        p, r, vy, pv, rv = f['pitch'], f['roll'], f['vy'], f['pv'], f['rv']
        depth_error = abs((sum(surfaces)/len(surfaces) - y) - RAW_DRAFT) if surfaces else 10.
        calm = 1. / (1. + 1.5*abs(vy) + 2.*depth_error)
        heave = RAW_HEAVE * (.65*math.sin(t*.9+seed) + .35*math.sin(t*1.4+seed*.3))
        speed_ratio = _clamp(f['v'] / max(.1, RAW_MAX_SPEED), -1., 1.)
        trim = RAW_TRIM * speed_ratio * abs(speed_ratio)
        # Acceleration/deceleration adds a small transient trim without pose assignment.
        trim += _clamp(f.get('long_accel', 0.) * math.radians(.45), -RAW_TRIM*.5, RAW_TRIM*.5)
        bow_pitch, bow_heave = _bow_forcing(f, depth_error, h, len(surfaces) == 4)
        trim_gain = calm + (1.-calm)*f.get('bow_gain',0.) if RAW_BOW_HEAVE > 0. else calm
        target_p = (calm*RAW_BANK*math.sin(t*1.1+seed) + trim_gain*trim + bow_pitch
                    if RAW_BOW_HEAVE > 0. else calm*(RAW_BANK*math.sin(t*1.1+seed)+trim)+bow_pitch)
        target_r = calm * RAW_BANK*.8*math.sin(t*.9+1.7+seed)
        if RAW_TURN_ROLL > 0.:
            steer_gain = _clamp((abs(f['v'])-.28)/(1.4-.28),0.,1.)
            steer_gain = steer_gain*steer_gain*(3.-2.*steer_gain)
            wanted_yaw = yaw_request*steer_gain
            previous_yaw = f.get('water_yaw_rate',0.)
            response = .9 if wanted_yaw else .65
            f['water_yaw_rate'] = previous_yaw+(wanted_yaw-previous_yaw)*(1.-math.exp(-h/response))
            yaw_rate = f['water_yaw_rate']*steer_gain
            state.rotationSpeed = yaw_rate
            # Internal positive roll lifts the right side. Positive yaw turns
            # right, so inward right-bank requires negative internal roll.
            desired_bank = -RAW_TURN_ROLL*_clamp(yaw_rate/max(.01,RAW_TURN_RATE),-1.,1.)
            if len(surfaces) != 4 or f.get('contact_count',0):
                desired_bank = 0.
            f['turn_bank'] = f.get('turn_bank',0.)+(desired_bank-f.get('turn_bank',0.))*(1.-math.exp(-h/.65))
            target_r += f['turn_bank']
        force, damping = [-g, 0., 0.], [0.]*6
        wet, floors, contacts = 0., [], 0
        for lx, lz, water, bed in samples:
            side, fore, up, jp, jr = _point(lx, RAW_PROBE_Y, lz, p, r)
            point_v = vy + pv*jp + rv*jr
            if water is not None:
                water_plane = water + calm*heave + bow_heave + math.sin(target_p)*lz + math.sin(target_r)*lx
                depth = water_plane - (y + up)
                q = _clamp(depth / max(.01, RAW_DRAFT-RAW_PROBE_Y), 0., RAW_BUOYANCY_MAX)
                wi = min(1., q)
                wet += wi * .25
                lift = g * .25 * q
                force[0] += lift; force[1] += lift*jp; force[2] += lift*jr
                _add_damping(damping, wi*.25*(RAW_HEAVE_DAMP + RAW_HEAVE_QUAD*abs(point_v)), jp, jr)
            if bed is not None:
                gu = _point(lx, 0., lz, p, r)
                penetration = bed - (y + gu[2])
                floors.append(bed - gu[2])
                if penetration > -.035:
                    contact = _clamp((penetration+.035)/.05, 0., 1.)
                    support = max(0., g*.25 + 120.*.25*penetration) * contact
                    force[0] += support; force[1] += support*gu[3]; force[2] += support*gu[4]
                    _add_damping(damping, 20.*.25*contact, gu[3], gu[4])
                    contacts += 1
        # Common heave force acts through the mass centre, without a pitch
        # moment: feed forward the smooth lift/drop acceleration and drag.
        # Entry, partial water and shore contacts never receive this forcing.
        if not contacts and len(surfaces) == 4:
            force[0] += wet*(f.get('heave_target_a',0.)
                            + (RAW_HEAVE_DAMP+RAW_HEAVE_QUAD*abs(vy))*f.get('heave_target_v',0.))
        force[1] -= inertia_p * 3.5 * math.sin(p-target_p) * wet
        force[2] -= inertia_r * 5.0 * math.sin(r-target_r) * wet
        damping[3] += inertia_p * RAW_ANGULAR_DAMP * wet
        damping[5] += inertia_r * (RAW_ANGULAR_DAMP+.6) * wet
        vy, pv, rv = _velocity((vy,pv,rv), inertia_p, inertia_r, force, damping, h)
        y += vy*h; p += pv*h; r += rv*h
        # Solid contact only. Water has no hard height clamp or velocity reset.
        if floors:
            bound = max(bed - _point(lx,0.,lz,p,r)[2]
                        for lx,lz,water,bed in samples if bed is not None)
            if y < bound - .025:
                y = bound - .025
                vy = max(0., vy)
        speed_before = f['v']
        dv = (RAW_ACCEL if target else RAW_DRAG) * h
        f['v'] += _clamp(target-f['v'], -dv, dv)
        excess = max(0., abs(f['v']) - RAW_MAX_SPEED)
        if excess:
            sign = 1. if f['v'] > 0. else -1.
            f['v'] = sign * (RAW_MAX_SPEED + excess/(1.+wet*(.6+.12*excess)*h))
        # Entry cross-flow drag is continuous with immersion and falling rate.
        impact = wet * min(1., max(0., -vy)/3.)
        f['v'] /= 1. + RAW_ENTRY_DRAG*impact*h
        f['long_accel'] = (f['v']-speed_before)/h
        state.yaw += yaw_rate*h
        sy, cy = math.sin(state.yaw), math.cos(state.yaw)
        sw = RAW_SWAY * (math.sin((t+h)*.7+seed)-math.sin(t*.7+seed)) * wet * calm
        su = RAW_SURGE * (math.sin((t+h)*.83+seed*.4)-math.sin(t*.83+seed*.4)) * wet * calm
        x += sy*(f['v']*h+su) + cy*sw
        z += cy*(f['v']*h+su) - sy*sw
        f.update(vy=vy, pitch=p, roll=r, pv=pv, rv=rv, wet=wet, t=t+h)
        f['contact_count'] = contacts
        if (len(surfaces) == 4 and wet >= .25 and not contacts
                and abs(sum(surfaces)/4.-y-RAW_DRAFT) <= .55):
            _bow_contact(f, x, y, z, state.yaw, (samples[0][2]+samples[1][2])*.5, h)
        else:
            f['slam_armed'] = False
            f.pop('slam_pending', None)
    f['y'] = y
    f['last_position'] = (x,y,z)
    if surfaces:
        f['deepest'] = max(f['deepest'], max(surfaces)-y)
    phase = _phase(f,y,surfaces,previous_vy)
    if phase != f['phase'] and f['t']-f['last_phase_log'] >= .15:
        _say('entry id=%s phase=%s y=%.3f vy=%.3f pitch=%.2f wet=%.2f' %
             (state.vehicleID,phase,y,f['vy'],math.degrees(f['pitch']),f['wet']))
        f['last_phase_log'] = f['t']
    f['phase'] = phase
    state.position = Math.Vector3(x,y,z)
    state.speed, state.vSpeed = f['v'], f['vy']
    state.airborne = f['wet'] < .001 and f['contact_count'] == 0
    state.attitude = state.attitudeTarget = (f['pitch'], f['roll'])
    state.attitudeVel = (f['pv'], f['rv'])
    state.pitchVel, state.rollVel = f['pv'], f['rv']
    state.lastAccel = (f['v']-old_speed)/dt
    state.stepDt = dt
    native_p = f['pitch'] * getattr(drive.config, 'BATTLE_DRIVE_PITCH_SIGN', -1.)
    native_r = f['roll'] * getattr(drive.config, 'BATTLE_DRIVE_ROLL_SIGN', 1.)
    _publish(state,vehicle,native_p,native_r)
    drive._animate(state,vehicle,native_p,native_r,dt)
    if RAW_SLAM_BOOST > 0.:
        _surface_effects(state, vehicle, f, samples)
    state.ticks += 1


def init():
    print('[WATER] amphibious runtime v2.0 continuous-entry four-point buoyancy ready: %s' % (RAW_TYPES,))


def fini():
    _surface_enabled[0] = False
    _remove_water_fx()
    return None
