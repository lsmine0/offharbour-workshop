"""J-5 first-stage pitch flight: S up / W down above 100 km/h."""
from __future__ import print_function
import math
import BigWorld
import Math
from gui.mods import mod_zzzzz_j5_throttle as throttle

AIRBORNE_LIMITS_ENABLED = False  # opt in from saved flight_envelope; legacy projects unchanged
AIRBORNE_MIN_KMH = 110.
LOW_SPEED_MAX_KMH = 150.
LOW_SPEED_SINK_M_S = 2.
AIRBRAKE_GAIN_PER_SECOND = .35
AIRBRAKE_MAX_DECELERATION_M_S2 = 0.  # opt-in saved tuning; legacy exponential when zero
AIRBORNE_CLEARANCE_M = .05
ENABLE_SPEED = 100. / 3.6
PITCH_RATE = math.radians(20.)
ROLL_RATE = math.radians(60.)
ROLL_SPEED_SCALING = False
ROLL_REFERENCE_KMH = 300.
ROLL_MAX_RATE_DEGREES = 100.
PITCH_RADIUS_SCALE = 1.0
YAW_RATE = math.radians(30.)
CONTROL_RISE_SECONDS = .18
CONTROL_RELEASE_SECONDS = .12
ORIENTATION_PIVOT = (0., 0., 0.)  # native vehicle-local meters, injected from Workshop


def _finite(value):
    return not (math.isnan(value) or math.isinf(value))


def flight_rates(speed_m_s):
    """Return pitch/roll rates in radians per second for current airspeed."""
    pitch_rate = PITCH_RATE
    if not ROLL_SPEED_SCALING and PITCH_RADIUS_SCALE == 1.0:
        return pitch_rate, ROLL_RATE
    try:
        speed = float(speed_m_s)
    except (TypeError, ValueError, OverflowError):
        speed = float('nan')
    reference = float(ROLL_REFERENCE_KMH)
    if not _finite(reference) or reference <= 0.:
        reference = 300.
    if not _finite(speed):
        speed = reference / 3.6
    pitch_scale = float(PITCH_RADIUS_SCALE)
    if not _finite(pitch_scale) or pitch_scale <= 1.e-9:
        pitch_scale = 1.0
    pitch_rate = PITCH_RATE / pitch_scale
    if not ROLL_SPEED_SCALING:
        return pitch_rate, ROLL_RATE
    max_rate = float(ROLL_MAX_RATE_DEGREES)
    if not _finite(max_rate) or max_rate <= 0.:
        max_rate = math.degrees(ROLL_RATE)
    roll_degrees = min(max_rate, math.degrees(ROLL_RATE) * max(0., speed * 3.6) / reference)
    return pitch_rate, math.radians(roll_degrees)


def eased_control(current, target, dt):
    """Return endpoint and interval-average input using an exact exponential."""
    tau = CONTROL_RELEASE_SECONDS if target == 0. else CONTROL_RISE_SECONDS
    if tau <= 0. or dt <= 0.:
        return float(target), float(target)
    decay = math.exp(-dt / tau)
    endpoint = target + (current - target) * decay
    average = target + (current - target) * tau * (1. - decay) / dt
    return endpoint, average


def pivot_origin_shift(before, after, pivot):
    old = q_rotate(before, pivot)
    new = q_rotate(after, pivot)
    return tuple(a-b for a,b in zip(old,new))


def q_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw*bw-ax*bx-ay*by-az*bz,
            aw*bx+ax*bw+ay*bz-az*by,
            aw*by-ax*bz+ay*bw+az*bx,
            aw*bz+ax*by-ay*bx+az*bw)


def q_normalize(q):
    length = math.sqrt(sum(v*v for v in q))
    return tuple(v/length for v in q) if length > 1.e-12 else (1., 0., 0., 0.)


def q_rotate(q, vector):
    rotated = q_mul(q_mul(q, (0., vector[0], vector[1], vector[2])), (q[0], -q[1], -q[2], -q[3]))
    return rotated[1:]


def q_from_euler(yaw, pitch, roll):
    # Body X right / Y up / Z forward. Positive control pitch raises the
    # nose; positive control roll lowers the right wing.
    cy, sy = math.cos(yaw*.5), math.sin(yaw*.5)
    cp, sp = math.cos(pitch*.5), math.sin(pitch*.5)
    cr, sr = math.cos(roll*.5), math.sin(roll*.5)
    return q_normalize(q_mul(q_mul((cy, 0., sy, 0.), (cp, -sp, 0., 0.)), (cr, 0., 0., -sr)))


def q_step(q, pitch_command, roll_command, dt, yaw_command=0., pitch_rate=None, roll_rate=None):
    # Right multiplication integrates BODY rates, including local-Y yaw.
    pitch_rate = PITCH_RATE if pitch_rate is None else pitch_rate
    roll_rate = ROLL_RATE if roll_rate is None else roll_rate
    if not _finite(pitch_rate):
        pitch_rate = PITCH_RATE
    if not _finite(roll_rate):
        roll_rate = ROLL_RATE
    x, y, z = -pitch_command * pitch_rate, yaw_command * YAW_RATE, -roll_command * roll_rate
    rate = math.sqrt(x*x+y*y+z*z)
    if rate <= 1.e-12 or dt <= 0.:
        return q
    half = rate * dt * .5
    scale = math.sin(half) / rate
    return q_normalize(q_mul(q, (math.cos(half), x*scale, y*scale, z*scale)))


def _near(angle, reference):
    return reference + (angle-reference+math.pi) % (2.*math.pi) - math.pi


def q_euler(q, previous_yaw=0., previous_pitch=None, previous_roll=None):
    # Conversion is only for the native render/filter interface. Orientation
    # integration and motion never depend on Euler angles or their singularity.
    right = q_rotate(q, (1., 0., 0.))
    up = q_rotate(q, (0., 1., 0.))
    forward = q_rotate(q, (0., 0., 1.))
    horizontal = math.hypot(forward[0], forward[2])
    pitch = math.atan2(-forward[1], horizontal)
    if horizontal > 1.e-10:
        yaw = math.atan2(forward[0], forward[2])
        roll = math.atan2(right[1], up[1])
    else:
        yaw = previous_yaw
        cy, sy = math.cos(yaw), math.sin(yaw)
        rx, ry, rz = cy*right[0]-sy*right[2], right[1], sy*right[0]+cy*right[2]
        roll = math.atan2(math.cos(pitch)*ry+math.sin(pitch)*rz, rx)
    yaw = _near(yaw, previous_yaw)
    if previous_pitch is not None and previous_roll is not None:
        first = (yaw, _near(pitch, previous_pitch), _near(roll, previous_roll))
        second = (_near(yaw+math.pi, previous_yaw), _near(math.pi-pitch, previous_pitch), _near(roll+math.pi, previous_roll))
        def distance(value):
            return (value[0]-previous_yaw)**2 + (value[1]-previous_pitch)**2 + (value[2]-previous_roll)**2
        return first if distance(first) <= distance(second) else second
    return yaw, pitch, roll

_SLOT = '_j5PitchFlight'
_installed = False


def pitch_step(angle, pull, push, speed, dt):
    if speed <= ENABLE_SPEED:
        return angle
    pitch_rate, unused_roll_rate = flight_rates(speed)
    return angle + (int(bool(pull)) - int(bool(push))) * pitch_rate * max(0., dt)


def airspeed_step(speed, output, pitch, dt):
    # First-stage test law: finite thrust and drag, gravity along the flight
    # path; the verified speed cap remains 0.85 Mach. No instant speed setting.
    maximum = throttle.FORWARD_KMH / 3.6
    acceleration = 8. * max(-.1, min(1., output)) - 8. * (speed / maximum) ** 2 - 9.81 * math.sin(pitch)
    return max(0., min(maximum, speed + acceleration * dt))


def envelope_number(value, fallback=0.):
    try:
        value = float(value)
        return value if _finite(value) else fallback
    except (TypeError, ValueError, OverflowError):
        return fallback


def airborne_airspeed_step(speed, output, pitch, dt, braking=False):
    """Free-air envelope only. Native collision/contact impulses still win."""
    minimum = AIRBORNE_MIN_KMH / 3.6
    maximum = throttle.FORWARD_KMH / 3.6
    speed = max(minimum, min(maximum, envelope_number(speed, minimum)))
    dt = max(0., envelope_number(dt))
    if braking:
        if AIRBRAKE_MAX_DECELERATION_M_S2 > 0.:
            # Exact integral of dv/dt=-a*(1-exp(-k*(v-vmin)/a)).
            # High-speed braking is bounded near thrust; at the floor it eases.
            scale = AIRBRAKE_MAX_DECELERATION_M_S2 / AIRBRAKE_GAIN_PER_SECOND
            speed = minimum + scale * math.log1p(math.expm1((speed-minimum)/scale) * math.exp(-AIRBRAKE_GAIN_PER_SECOND*dt))
        else:
            speed = minimum + (speed-minimum) * math.exp(-AIRBRAKE_GAIN_PER_SECOND * dt)
    else:
        speed = airspeed_step(speed, envelope_number(output), envelope_number(pitch), dt)
    return max(minimum, min(maximum, speed))


def low_speed_sink_active(speed):
    return AIRBORNE_MIN_KMH / 3.6 - 1.e-9 <= speed <= LOW_SPEED_MAX_KMH / 3.6 + 1.e-9


def low_speed_velocity(forward, speed, yaw):
    """Constant descent while preserving the total requested airspeed."""
    horizontal = math.hypot(forward[0], forward[2])
    if horizontal > 1.e-10:
        x, z = forward[0] / horizontal, forward[2] / horizontal
    else:
        x, z = math.sin(yaw), math.cos(yaw)
    vertical = -LOW_SPEED_SINK_M_S
    planar = math.sqrt(max(0., speed*speed-vertical*vertical))
    return x * planar, vertical, z * planar


def ground_height(drive, state, position, previous=None):
    try:
        from gui.mods.offhangar2 import terrain
        height = terrain.groundY(state.spaceID, position.x, position.z)
        if height is not None:
            return height
    except (ImportError, AttributeError, TypeError, RuntimeError):
        pass
    height = drive._groundHeight(state.spaceID, position)
    if height is None and previous is not None:
        probe = Math.Vector3(position.x, previous + 80., position.z)
        height = drive._groundHeight(state.spaceID, probe)
    return height


def reset_body(state):
    try:
        from gui.mods.offhangar2.simulation import runtime
        runtime._contexts.pop(state.vehicleID, None)
    except (ImportError, AttributeError):
        pass


def publish(drive, state, vehicle, pitch, roll=0.):
    # Engine pitch is positive nose-down. Keep the accumulated control angle
    # unbounded, including through vertical and inverted attitudes.
    display_pitch = -pitch
    cfg = drive.config
    if cfg.BATTLE_DRIVE_USE_TELEPORT:
        direction = Math.Vector3(0., 0., 0.)
        direction[cfg.BATTLE_DRIVE_YAW_COMPONENT] = state.yaw
        direction[cfg.BATTLE_DRIVE_PITCH_COMPONENT] = display_pitch
        direction[cfg.BATTLE_DRIVE_ROLL_COMPONENT] = roll
        drive._teleport(state, vehicle, direction)
    elif cfg.BATTLE_DRIVE_INPUT_DIRECTION:
        vehicle.filter.input(BigWorld.time(), state.spaceID, 0, state.position,
                             drive._noError(), Math.Vector3(roll, display_pitch, state.yaw))
    else:
        direction = Math.Vector3(0., 0., 0.)
        direction[cfg.BATTLE_DRIVE_YAW_COMPONENT] = state.yaw
        direction[cfg.BATTLE_DRIVE_PITCH_COMPONENT] = display_pitch
        direction[cfg.BATTLE_DRIVE_ROLL_COMPONENT] = roll
        vehicle.filter.input(BigWorld.time(), state.spaceID, 0, state.position,
                             direction, drive._noError())


def roll_axis(position, orientation, pivot):
    offset = q_rotate(orientation, pivot)
    return tuple(position[i]+offset[i] for i in range(3)), q_rotate(orientation, (0.,0.,1.))


def trace_native_basis(flight, state, vehicle):
    # Read-only samples expose native/filter versus integrator disagreement.
    now = BigWorld.time()
    if now < getattr(flight, 'next_basis_trace', 0.):
        return
    flight.next_basis_trace = now+2.
    expected = q_rotate(flight.orientation, (0.,0.,1.))
    observations = []
    try:
        frames = [('entity', vehicle.matrix)]
        model = getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)
        if model is not None:
            frames.append(('hullV', model.node('V')))
        for name, provider in frames:
            frame = Math.Matrix(provider)
            v = frame.applyVector(Math.Vector3(0.,0.,1.))
            length = math.sqrt(sum(v[i]*v[i] for i in range(3))) or 1.
            axis = tuple(v[i]/length for i in range(3))
            error = math.sqrt(sum((axis[i]-expected[i])**2 for i in range(3)))
            basis_error = []
            for local in ((1.,0.,0.), (0.,1.,0.), (0.,0.,1.)):
                a = frame.applyVector(Math.Vector3(*local))
                b = q_rotate(flight.orientation, local)
                basis_error.append(math.sqrt(sum((a[i]-b[i])**2 for i in range(3))))
            local_pivot = ORIENTATION_PIVOT if name == 'entity' else tuple(ORIENTATION_PIVOT[i]-HULL_ATTACHMENT[i] for i in range(3))
            measured = frame.applyPoint(Math.Vector3(*local_pivot))
            pivot_error = math.sqrt(sum((measured[i]-state._j5RollAxisOrigin[i])**2 for i in range(3)))
            observations.append('%s_axis=%r error=%.6f xyz_error=%r pivot_error=%.6f' % (name, axis, error, tuple(basis_error), pivot_error))
        print('[J5] roll-axis body_origin=%r direction=%r native_pose=%s %s' % (state._j5RollAxisOrigin, expected, flight.native_pose, ' '.join(observations)))
    except (AttributeError, TypeError, ValueError, RuntimeError):
        pass


HULL_ATTACHMENT = (0., 1.38762838, 0.)  # generated from chassis/hullPosition
_render_active = {}


def release_render_frame(flight):
    binding = getattr(flight, 'render_binding', None)
    if binding is None:
        return
    try:
        binding['model'].matrix = binding['vehicle'].matrix
        binding['node'].localMatrix = binding['original_v']
    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
        print('[J5] body render binding restore:', exc)
    flight.render_binding = None
    _render_active.pop(id(flight), None)


def apply_render_frame(flight, state, vehicle):
    if not hasattr(Math, 'Matrix'):
        return False
    model = getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)
    binding = getattr(flight, 'render_binding', None)
    if binding is not None and binding['model'] is not model:
        release_render_frame(flight)
        binding = None
    if model is None:
        return False
    try:
        if binding is None:
            node = model.node('V')
            if node is None:
                return False
            frame, attachment = Math.Matrix(), Math.Matrix()
            attachment.setTranslate(Math.Vector3(*HULL_ATTACHMENT))
            binding = dict(model=model, vehicle=vehicle, node=node,
                           original_v=node.localMatrix, frame=frame, attachment=attachment)
            flight.render_binding = binding
            _render_active[id(flight)] = flight
        frame = binding['frame']
        frame.setRotateYPR((flight.yaw, flight.render_pitch, flight.render_roll))
        frame.translation = state.position
        model.matrix = frame
        binding['node'].localMatrix = binding['attachment']
        if not binding.get('logged'):
            binding['logged'] = True
            print('[J5] airborne render root bound: quaternion body frame; V=%r; native provider restored on landing' % (HULL_ATTACHMENT,))
        return True
    except (AttributeError,TypeError,ValueError,RuntimeError) as exc:
        if not getattr(flight, 'render_bind_error', False):
            flight.render_bind_error = True
            print('[J5] airborne render binding error:', exc)
        release_render_frame(flight)
        return False


def flight_static_sweep(drive, state, proposed, previous, dt):
    cast = getattr(BigWorld, 'wg_collideSegment', None)
    if cast is None:
        return proposed
    # Ground-tank perimeter rays graze runway terrain during rotation. Probe
    # the flight segment above the contact origin; terrain clearance is handled
    # separately below. A contact flag is not an impulse or a full stop.
    clearance = 1.
    start = Math.Vector3(previous.x, previous.y + clearance, previous.z)
    end = Math.Vector3(proposed.x, proposed.y + clearance, proposed.z)
    hit = cast(state.spaceID, start, end, 128)
    point = getattr(hit, 'closestPoint', None)
    normal = getattr(hit, 'normal', None)
    if point is None or normal is None:
        return proposed
    size = math.sqrt(normal.x * normal.x + normal.y * normal.y + normal.z * normal.z)
    if size < 1.e-9:
        return proposed
    nx, ny, nz = normal.x / size, normal.y / size, normal.z / size
    if ny >= .55:
        return proposed
    dx, dy, dz = proposed.x - previous.x, proposed.y - previous.y, proposed.z - previous.z
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if length < 1.e-9:
        return proposed
    inward = (dx * nx + dy * ny + dz * nz) / length
    if inward >= 0.:
        return proposed
    tangent = math.sqrt(max(0., 1. - inward * inward))
    state.speed *= tangent
    rest_x, rest_y, rest_z = end.x - point.x, end.y - point.y, end.z - point.z
    penetration = min(0., rest_x * nx + rest_y * ny + rest_z * nz)
    skin = .05
    corrected = Math.Vector3(proposed.x + nx * (skin - penetration),
                             proposed.y + ny * (skin - penetration),
                             proposed.z + nz * (skin - penetration))
    if not getattr(state, '_j5FlightContactLogged', False):
        state._j5FlightContactLogged = True
        print('[J5] flight obstacle contact: retained speed=%.1f km/h tangential=%.4f' % (state.speed * 3.6, tangent))
    return corrected


def q_from_basis(right, up, forward):
    # Native Matrix.applyVector returns world-space body axes (column basis).
    m00,m10,m20 = right
    m01,m11,m21 = up
    m02,m12,m22 = forward
    trace = m00+m11+m22
    if trace > 0.:
        s = math.sqrt(trace+1.)*2.
        q = (.25*s, (m21-m12)/s, (m02-m20)/s, (m10-m01)/s)
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.+m00-m11-m22)*2.
        q = ((m21-m12)/s, .25*s, (m01+m10)/s, (m02+m20)/s)
    elif m11 > m22:
        s = math.sqrt(1.+m11-m00-m22)*2.
        q = ((m02-m20)/s, (m01+m10)/s, .25*s, (m12+m21)/s)
    else:
        s = math.sqrt(1.+m22-m00-m11)*2.
        q = ((m10-m01)/s, (m02+m20)/s, (m12+m21)/s, .25*s)
    return q_normalize(q)


def vehicle_orientation(vehicle):
    if vehicle is None or not hasattr(vehicle, 'matrix'):
        return None
    try:
        frame = Math.Matrix(vehicle.matrix)
        axes = []
        for values in ((1.,0.,0.), (0.,1.,0.), (0.,0.,1.)):
            v = frame.applyVector(Math.Vector3(*values))
            length = math.sqrt(sum(v[i]*v[i] for i in range(3)))
            if length < 1.e-9:
                return None
            axes.append(tuple(v[i]/length for i in range(3)))
        return q_from_basis(*axes)
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return None


def aim_runtime():
    try:
        from gui.mods import mod_zzzzzz_j5_aim_assist
        return mod_zzzzzz_j5_aim_assist
    except ImportError:
        return None


def set_follow_rate_caps(follow, aiming, pitch_rate, roll_rate, sniper=False):
    if follow is None or aiming is None:
        return
    pull_name = 'SNIPER_MAX_PULL_DEGREES' if sniper else 'LOCK_MAX_RATE_DEGREES'
    roll_name = 'SNIPER_MAX_ROLL_DEGREES' if sniper else 'LOCK_MAX_ROLL_DEGREES'
    pitch_ratio = pitch_rate / PITCH_RATE if abs(PITCH_RATE) > 1.e-12 else 1.
    roll_ratio = roll_rate / ROLL_RATE if abs(ROLL_RATE) > 1.e-12 else 1.
    pull_fallback = getattr(type(follow), 'max_pull_degrees', follow.max_pull_degrees)
    roll_fallback = getattr(type(follow), 'max_roll_degrees', follow.max_roll_degrees)
    follow.max_pull_degrees = getattr(aiming, pull_name, pull_fallback) * pitch_ratio
    follow.max_roll_degrees = getattr(aiming, roll_name, roll_fallback) * roll_ratio
    if getattr(follow, 'world_yaw', False):
        follow.max_roll_degrees = 0.
        follow.max_yaw_degrees = min(getattr(aiming, 'SNIPER_MAX_YAW_DEGREES', 30.), math.degrees(YAW_RATE))


class Flight(object):
    def __init__(self, state, ground, vehicle=None, config=None):
        self.pitch_sign = float(getattr(config, 'BATTLE_DRIVE_PITCH_SIGN', 1.)) or 1.
        self.roll_sign = float(getattr(config, 'BATTLE_DRIVE_ROLL_SIGN', 1.)) or 1.
        self._pitch = -float(state.attitude[0])*self.pitch_sign
        self._roll = -float(state.attitude[1])*self.roll_sign
        self.yaw = state.yaw
        self.orientation = vehicle_orientation(vehicle)
        self.native_pose = self.orientation is not None
        if self.orientation is None:
            self.orientation = q_from_euler(self.yaw, self._pitch, self._roll)
            self.render_pitch,self.render_roll = -self._pitch,-self._roll
        else:
            self.yaw,self.render_pitch,self.render_roll = q_euler(self.orientation, self.yaw, -self._pitch, -self._roll)
            self._pitch,self._roll = -self.render_pitch,-self.render_roll
        self.ground = ground
        self.offset = max(0., min(2., state.position.y - ground)) if ground is not None else 0.
        # A runway launch owns its vertical path until it first clears the
        # low-speed band. Merely lifting a few centimetres is not a completed
        # takeoff: enabling sink there repeatedly hands the body back to ground.
        self._takeoff_pending = bool(AIRBORNE_LIMITS_ENABLED and
            (state.position.y - ground - self.offset <= AIRBORNE_CLEARANCE_M if ground is not None
             else not getattr(state, 'airborne', False)))
        self.age = 0.
        self.initial_speed = state.speed
        self.pitch_rate, self.roll_rate = flight_rates(state.speed)
        self.handover_logged = False
        self.pitch_input = 0.
        self.roll_input = 0.
        self.yaw_input = 0.
        self.aim_runtime = aim_runtime()
        self.aim_trim = self.aim_runtime.Trim() if self.aim_runtime is not None else None
        self.lock_follow = (self.aim_runtime.LockFollow() if self.aim_runtime is not None and
                            hasattr(self.aim_runtime, 'LockFollow') else None)
        self._lock_active = False
        self.sniper_follow = (self.aim_runtime.SniperFollow() if self.aim_runtime is not None and
                              hasattr(self.aim_runtime, 'SniperFollow') else None)
        self.sniper_lock_follow = (self.aim_runtime.SniperFollow() if self.sniper_follow is not None else None)
        self._sniper_active = False

    @property
    def pitch(self):
        return self._pitch

    @pitch.setter
    def pitch(self, value):
        self._pitch = float(value)
        self.orientation = q_from_euler(self.yaw, self._pitch, self._roll)
        self.render_pitch, self.render_roll = -self._pitch, -self._roll

    @property
    def roll(self):
        return self._roll

    @roll.setter
    def roll(self, value):
        self._roll = float(value)
        self.orientation = q_from_euler(self.yaw, self._pitch, self._roll)
        self.render_pitch, self.render_roll = -self._pitch, -self._roll

    def airborne_rules(self, state):
        if not AIRBORNE_LIMITS_ENABLED:
            return False
        if getattr(self, '_envelope_airborne', False):
            return True
        clear = (bool(getattr(state, 'airborne', False)) if self.ground is None else
                 state.position.y - self.ground - self.offset > AIRBORNE_CLEARANCE_M)
        if clear:
            self._envelope_airborne = True
        return clear

    def step(self, drive, state, vehicle, dt, pull, push, left=False, right=False, yaw_left=False, yaw_right=False):
        old_position = state.position
        landed = False
        manual = any((pull, push, left, right, yaw_left, yaw_right))
        avatar = BigWorld.player()
        ready = throttle.input_ready(avatar)
        lock_reserved = bool(ready and getattr(avatar, 'autoAimVehicle', None) is not None)
        locked = (self.aim_runtime.locked_target(avatar, state.vehicleID)
                  if self.lock_follow is not None and ready else None)
        sniper_view = bool(ready and self.sniper_follow is not None and
                           getattr(getattr(avatar, 'inputHandler', None), 'ctrlModeName', None) == 'sniper')
        sniper_mode = bool(sniper_view and not lock_reserved)
        sniper_point = (self.aim_runtime.sniper_point(avatar, state.vehicleID) if sniper_mode else None)
        aim_point = (self.aim_runtime.mouse_point(avatar, state.vehicleID)
                     if self.aim_runtime is not None and ready and not lock_reserved and not sniper_mode else None)
        aim_origin = (self.aim_runtime.mouse_origin(avatar, state.position)
                      if self.aim_runtime is not None else None)
        muzzle_offset = (self.aim_runtime._rotate(self.aim_runtime._inverse(self.orientation),
                         tuple(aim_origin[i]-old_position[i] for i in range(3)))
                         if aim_origin is not None else (0., 0., 0.))
        # Substeps keep terrain and obstacle sweeps short even at test speed.
        remaining = min(.1, max(0., dt))
        while remaining > 1.e-9:
            step = min(.02, remaining)
            remaining -= step
            pitch_rate, roll_rate = flight_rates(state.speed)
            self.pitch_rate, self.roll_rate = pitch_rate, roll_rate
            set_follow_rate_caps(self.lock_follow, self.aim_runtime, pitch_rate, roll_rate)
            set_follow_rate_caps(self.sniper_follow, self.aim_runtime, pitch_rate, roll_rate, True)
            set_follow_rate_caps(self.sniper_lock_follow, self.aim_runtime, pitch_rate, roll_rate, True)
            clear_ground = (self.aim_trim is not None and self.ground is not None and
                            state.position.y-self.ground-self.offset > self.aim_runtime.MIN_ALTITUDE_METRES)
            aim_enabled = bool(ready and clear_ground and state.speed > ENABLE_SPEED)
            lock_active = bool(aim_enabled and lock_reserved and self.lock_follow is not None)
            sniper_active = bool(aim_enabled and sniper_mode)
            if self.aim_trim is not None:
                self.orientation = self.aim_trim.base_orientation(
                    self.orientation, manual or not ready or lock_active or self._lock_active or
                    sniper_active or self._sniper_active)
            pitch_target = int(bool(pull)) - int(bool(push))
            roll_target = int(bool(right)) - int(bool(left))
            yaw_target = int(bool(yaw_right)) - int(bool(yaw_left))
            if state.speed > ENABLE_SPEED:
                self.pitch_input, pitch_command = eased_control(self.pitch_input, pitch_target, step)
                self.roll_input, roll_command = eased_control(self.roll_input, roll_target, step)
                # Native render provider handles the body pivot; translation
                # here follows flight velocity only, without duplicate compensation.
                self._pitch += pitch_command * pitch_rate * step
                self._roll += roll_command * roll_rate * step
            else:
                self.pitch_input = self.roll_input = 0.
                pitch_command = roll_command = 0.
            self.yaw_input, yaw_command = eased_control(self.yaw_input, yaw_target, step)
            active_follow = (self.sniper_lock_follow if lock_active and sniper_view else
                             self.lock_follow if lock_active else self.sniper_follow if sniper_active else None)
            if active_follow is not None:
                rotated_offset = self.aim_runtime._rotate(self.orientation, muzzle_offset)
                moving_origin = tuple(state.position[i]+rotated_offset[i] for i in range(3))
                follow_point = locked[1] if lock_active and locked is not None else sniper_point if sniper_active else None
                direction = self.aim_runtime.direction_to(
                    follow_point, moving_origin, self.aim_runtime.LOCK_MIN_TARGET_DISTANCE_METRES)
                auto_pitch, auto_roll = active_follow.controls(
                    self.orientation, direction, step, True, manual or not ready,
                    locked[0] if lock_active and locked is not None else 'sniper' if sniper_active else None)
                if not manual and active_follow.status.startswith('lock'):
                    pitch_command = max(-1., min(1., auto_pitch / pitch_rate)) if abs(pitch_rate) > 1.e-12 else 0.
                    roll_command = max(-1., min(1., auto_roll / roll_rate)) if abs(roll_rate) > 1.e-12 else 0.
                    yaw_command = 0.
            for inactive_follow in (self.lock_follow, self.sniper_follow, self.sniper_lock_follow):
                if inactive_follow is not None and inactive_follow is not active_follow:
                    inactive_follow.controls(self.orientation, None, step, False, manual or not ready)
            if (active_follow is not None and getattr(active_follow, 'world_yaw', False) and
                    not manual and active_follow.status.startswith('lock')):
                active_follow.pitch_rate = max(-pitch_rate, min(pitch_rate, auto_pitch))
                active_follow.yaw_rate = max(-YAW_RATE, min(YAW_RATE, active_follow.yaw_rate))
                active_follow.roll_rate = 0.
                self.orientation = active_follow.step_orientation(self.orientation, step)
            else:
                self.orientation = q_step(self.orientation, pitch_command, roll_command, step, yaw_command,
                                          pitch_rate=pitch_rate, roll_rate=roll_rate)
            if self.aim_trim is not None:
                if active_follow is not None:
                    status = active_follow.status
                    state._j5AimStatus = status.replace('lock', 'sniper', 1) if sniper_active else status
                    state._j5AimTrimDegrees = 0.
                    state._j5LockTargetID = locked[0] if lock_active and locked is not None else None
                    state._j5LockErrorDegrees = active_follow.error_degrees
                    state._j5SniperFollow = sniper_active
                else:
                    moving_origin = (tuple(aim_origin[i]+state.position[i]-old_position[i] for i in range(3))
                                     if aim_origin is not None else state.position)
                    direction = self.aim_runtime.direction_to(aim_point, moving_origin) if aim_enabled else None
                    self.orientation = self.aim_trim.apply(self.orientation, direction, step,
                                                          aim_enabled, manual or not ready)
                    state._j5AimStatus = self.aim_trim.status
                    state._j5AimTrimDegrees = self.aim_trim.correction_degrees
                    state._j5LockTargetID = None
                    state._j5LockErrorDegrees = 0.
                    state._j5SniperFollow = False
            self._lock_active = lock_active
            self._sniper_active = sniper_active
            forward = q_rotate(self.orientation, (0., 0., 1.))
            self.yaw, self.render_pitch, self.render_roll = q_euler(
                self.orientation, self.yaw, self.render_pitch, self.render_roll)
            state.yaw = self.yaw
            limited = self.airborne_rules(state)
            previous_speed = max(AIRBORNE_MIN_KMH / 3.6, state.speed) if limited else state.speed
            path_pitch = math.asin(max(-1., min(1., forward[1])))
            if limited:
                state.speed = airborne_airspeed_step(previous_speed, getattr(state, throttle._SLOT, 0.),
                                                    path_pitch, step, getattr(state, '_j5AirBrake', False))
            else:
                state.speed = airspeed_step(previous_speed, getattr(state, throttle._SLOT, 0.), path_pitch, step)
                state._j5AirBrake = False
            speed = (previous_speed + state.speed) * .5
            if self._takeoff_pending and limited and state.speed > LOW_SPEED_MAX_KMH / 3.6 + 1.e-9:
                self._takeoff_pending = False
                print('[J5] takeoff phase complete: speed=%.2fkm/h; low-speed sink armed until touchdown' % (state.speed * 3.6))
            state._j5LowSpeedSink = bool(limited and not self._takeoff_pending and low_speed_sink_active(state.speed))
            if state._j5LowSpeedSink:
                state._j5StallVelocity = 0.
                vx, vy, vz = low_speed_velocity(forward, speed, self.yaw)
            else:
                falling = max(0., 1. - state.speed / ENABLE_SPEED) * 9.81
                state._j5StallVelocity = min(0., getattr(state, '_j5StallVelocity', 0.) - falling * step) if falling else 0.
                vx, vy, vz = forward[0] * speed, forward[1] * speed + state._j5StallVelocity, forward[2] * speed
            pos = state.position
            proposed = Math.Vector3(pos.x + vx * step, pos.y + vy * step, pos.z + vz * step)
            # Native vehicle resolution already applies its actual impulse.
            # Its boolean also means harmless separation, so never zero speed
            # merely because it reports contact.
            resolve = getattr(drive, '_resolveVehicleCollisions', None)
            if resolve is not None:
                proposed, hit = resolve(state, proposed, step)
            proposed = flight_static_sweep(drive, state, proposed, pos, step)
            ground = ground_height(drive, state, proposed, self.ground)
            if ground is not None:
                self.ground = ground
                floor = ground + self.offset
                if proposed.y <= floor:
                    proposed.y = floor
                    # S can build the first positive pitch at the runway;
                    # touching ground while descending hands control back.
                    landed = vy <= 0.
            state.position = proposed
            if landed:
                break
        state.yaw = self.yaw
        state.rotationSpeed = state.rotationDir = 0
        state.movementDir = 0
        state.attitude = state.attitudeTarget = (self.render_pitch/self.pitch_sign, self.render_roll/self.roll_sign)
        state.attitudeVel = (0., 0.)
        state.vSpeed = (state.position.y - old_position.y) / max(dt, 1.e-6)
        state.airborne = not landed
        state.stepDt = dt
        state._j5AGL = max(0., state.position.y - self.ground) if self.ground is not None else None
        state._j5PitchDegrees = math.degrees(self.pitch)
        state._j5RollDegrees = math.degrees(self.roll)
        state._j5AdaptiveRates = bool(ROLL_SPEED_SCALING or PITCH_RADIUS_SCALE != 1.0)
        state._j5PitchRateDegrees = math.degrees(self.pitch_rate)
        state._j5RollRateDegrees = math.degrees(self.roll_rate)
        state._j5Orientation = self.orientation
        state._j5RollAxisOrigin,state._j5RollAxisDirection = roll_axis(state.position, self.orientation, ORIENTATION_PIVOT)
        state.ticks += 1
        if landed:
            forward = q_rotate(self.orientation, (0., 0., 1.))
            horizontal = math.sqrt(forward[0]**2 + forward[2]**2)
            # Rejoin native ground drive along the current horizontal heading.
            # The cosine sign keeps the prior inverted pitch-only landing law.
            projection = horizontal if math.cos(self.render_pitch) >= 0. else -horizontal
            state.speed = max(-throttle.REVERSE_KMH / 3.6, state.speed * projection)
            state.attitude = state.attitudeTarget = (0., 0.)
            state.attitudeVel = (0., 0.)
            state.vSpeed = 0.
            state.landVSpeed = 0.
            state.fallFrom = state.position.y
            state._j5StallVelocity = 0.
            state._j5AirBrake = False
            state._j5LowSpeedSink = False
            state._j5PitchDegrees = 0.
            state._j5RollDegrees = 0.
            state._j5AdaptiveRates = False
            state._j5PitchRateDegrees = 0.
            state._j5RollRateDegrees = 0.
            state._j5Orientation = None
            state._j5AimStatus = 'ground'
            state._j5AimTrimDegrees = 0.
            state._j5LockTargetID = None
            state._j5LockErrorDegrees = 0.
            state._j5SniperFollow = False
            reset_body(state)
            delattr(state, _SLOT)
            publish(drive, state, vehicle, 0.)
            print('[J5] pitch test ground contact:', state.vehicleID)
        else:
            publish(drive, state, vehicle, -self.render_pitch, self.render_roll)
        drive._animate(state, vehicle, self.render_pitch if not landed else 0., self.render_roll if not landed else 0., dt)
        if landed:
            release_render_frame(self)
        # Native filter remains the sole render provider; no per-tick root rebinding.
        self.age += dt
        if not self.handover_logged and (self.age >= .25 or landed):
            self.handover_logged = True
            print('[J5] takeoff handover: initial=%.1f current=%.1f km/h pitch=%.2f deg agl=%r elapsed=%.3fs landed=%s' % (self.initial_speed * 3.6, state.speed * 3.6, math.degrees(self.pitch), state._j5AGL, self.age, landed))


def native_basis_contract(config):
    if not hasattr(Math, 'Matrix'):
        return
    try:
        maximum = 0.
        for yaw, up, bank in ((.7,.4,1.1), (1.57079632679,.6,.9)):
            q = q_from_euler(yaw, up, bank)
            frame = Math.Matrix()
            frame.setRotateYPR((yaw,-up,-bank))
            for axis in ((1.,0.,0.), (0.,1.,0.), (0.,0.,1.)):
                got = frame.applyVector(Math.Vector3(*axis))
                expected = q_rotate(q,axis)
                maximum = max(maximum, math.sqrt(sum((got[i]-expected[i])**2 for i in range(3))))
        print('[J5] native basis contract max_axis_error=%.9f pitchSign=%r rollSign=%r teleport=%r inputDirection=%r' % (maximum, getattr(config,'BATTLE_DRIVE_PITCH_SIGN',1.), getattr(config,'BATTLE_DRIVE_ROLL_SIGN',1.), config.BATTLE_DRIVE_USE_TELEPORT, config.BATTLE_DRIVE_INPUT_DIRECTION))
    except (AttributeError,TypeError,ValueError,RuntimeError) as exc:
        print('[J5] native basis contract check:',exc)


def init():
    global _installed
    if _installed:
        return
    throttle.init()
    aiming = aim_runtime()
    if ROLL_SPEED_SCALING or PITCH_RADIUS_SCALE != 1.0:
        print('[J5] adaptive rates installed: ROLL_SPEED_SCALING=%r ROLL_REFERENCE_KMH=%.1f ROLL_MAX_RATE_DEGREES=%.1f PITCH_RADIUS_SCALE=%.3f' % (ROLL_SPEED_SCALING, ROLL_REFERENCE_KMH, ROLL_MAX_RATE_DEGREES, PITCH_RADIUS_SCALE))
    if aiming is not None:
        print('[J5] bounded mouse trim installed: capture=%.1fdeg correction<=%.1fdeg rate<=%.1fdeg/s bank<=%.1fdeg; airborne only, manual priority' % (aiming.CAPTURE_DEGREES, aiming.MAX_CORRECTION_DEGREES, aiming.MAX_RATE_DEGREES, aiming.MAX_BANK_DEGREES))
    if aiming is not None and hasattr(aiming, 'LockFollow'):
        print('[J5] native lock bank-and-pull installed: roll<=%.1fdeg/s pull<=%.1fdeg/s yaw=0 deadzone=%.2fdeg; native flight controls, manual priority' % (aiming.LOCK_MAX_ROLL_DEGREES, aiming.LOCK_MAX_RATE_DEGREES, aiming.LOCK_DEADZONE_DEGREES))
    if aiming is not None and hasattr(aiming, 'SniperFollow'):
        print('[J5] sniper crosshair flight installed: pull<=%.1fdeg/s roll<=%.1fdeg/s response=%.2fs/%.2fs; manual priority, native lock first' % (aiming.SNIPER_MAX_PULL_DEGREES, aiming.SNIPER_MAX_ROLL_DEGREES, aiming.SNIPER_RESPONSE_SECONDS, aiming.SNIPER_ROLL_RESPONSE_SECONDS))
    if AIRBORNE_LIMITS_ENABLED:
        print('[J5] sniper world pitch-yaw installed: automatic roll=0; actual bank held; native lock also pitch-yaw')
        print('[J5] soft airbrake installed: max_deceleration=%.2fm/s2; asymptotic floor=%.1fkm/h' % (AIRBRAKE_MAX_DECELERATION_M_S2, AIRBORNE_MIN_KMH))
        print('[J5] takeoff priority installed: runway sink suppressed until airborne speed>150km/h; armed until touchdown; airborne spawn immediate sink')
        print('[J5] airborne envelope installed: min=%.1fkm/h sink_band=%.1f..%.1fkm/h sink=%.2fm/s brake_gain=%.3f/s; zero throttle release/repress Ctrl; actual clearance gate' % (AIRBORNE_MIN_KMH, AIRBORNE_MIN_KMH, LOW_SPEED_MAX_KMH, LOW_SPEED_SINK_M_S, AIRBRAKE_GAIN_PER_SECOND))
    print('[J5] yaw input installed: Q left / E right; local-Y %.1fdeg/s; ground and air; no yaw speed lock; eased controls' % math.degrees(YAW_RATE))
    print('[J5] pitch/roll input easing: rise_tau=%.3fs release_tau=%.3fs max_pitch=%.1fdeg/s max_roll=%.1fdeg/s' % (CONTROL_RISE_SECONDS, CONTROL_RELEASE_SECONDS, math.degrees(PITCH_RATE), math.degrees(ROLL_RATE)))
    from gui.mods.offhangar2 import battle, drive, hooks
    native_basis_contract(drive.config)

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        if not throttle.matches(state):
            return original(state, dt)
        vehicle = BigWorld.entity(state.vehicleID)
        if (vehicle is None or not drive._isAlive(vehicle) or
                getattr(vehicle, 'filter', None) is None or not battle.isInBattle() or not battle.arenaLive()):
            if hasattr(state, _SLOT):
                release_render_frame(getattr(state, _SLOT))
                delattr(state, _SLOT)
            state._j5AGL = None
            state._j5AirBrake = False
            state._j5LowSpeedSink = False
            return original(state, dt)
        ready = throttle.input_ready(BigWorld.player())
        pull = ready and throttle.key('KEY_S')
        push = ready and throttle.key('KEY_W')
        left = ready and throttle.key('KEY_A')
        right = ready and throttle.key('KEY_D')
        yaw_left = ready and throttle.key('KEY_Q')
        yaw_right = ready and throttle.key('KEY_E')
        flight = getattr(state, _SLOT, None)
        if flight is None:
            result = original(state, dt)
            ground = ground_height(drive, state, state.position)
            state._j5AGL = max(0., state.position.y - ground) if ground is not None else None
            # Ground drive retains translation, collision and wheel contact.
            # Yaw alone does not enter flight or depend on forward speed.
            yaw_value = getattr(state, '_j5GroundYawInput', 0.)
            yaw_target = int(bool(yaw_right)) - int(bool(yaw_left))
            yaw_value, yaw_average = eased_control(yaw_value, yaw_target, min(.1, max(0., dt)))
            state._j5GroundYawInput = yaw_value
            if abs(yaw_average) > 1.e-9:
                state.yaw += yaw_average * YAW_RATE * min(.1, max(0., dt))
                state.rotationSpeed = state.rotationDir = 0
                publish(drive, state, vehicle, -state.attitude[0]*float(getattr(drive.config, 'BATTLE_DRIVE_PITCH_SIGN', 1.)), state.attitude[1]*float(getattr(drive.config, 'BATTLE_DRIVE_ROLL_SIGN', 1.)))
            if state.speed > ENABLE_SPEED and (bool(pull) != bool(push) or bool(left) != bool(right)):
                flight = Flight(state, ground, vehicle, drive.config)
                flight.yaw_input = yaw_value
                state._j5GroundYawInput = 0.
                reset_body(state)
                setattr(state, _SLOT, flight)
                print('[J5] body-axis flight activated: id=%s speed=%.1f km/h pitch=20 deg/s roll=60 deg/s; S/W local-X A/D local-Z; unlimited angles' % (state.vehicleID, state.speed * 3.6))
            return result
        throttle.update_controls(state, throttle.key('KEY_SPACE'),
                                 throttle.key('KEY_LCONTROL') or throttle.key('KEY_RCONTROL'), dt,
                                 flight.airborne_rules(state), ready)
        return flight.step(drive, state, vehicle, dt, pull, push, left, right, yaw_left, yaw_right)

    import Avatar
    @hooks.override(Avatar.PlayerAvatar, 'handleKey')
    def handle_key(original, avatar, isDown, code, mods):
        state = throttle.player_state(drive)
        if state is not None and battle.isInBattle() and throttle.input_ready(avatar):
            if code in tuple(getattr(throttle.Keys, k, -1) for k in ('KEY_W', 'KEY_S', 'KEY_A', 'KEY_D', 'KEY_Q', 'KEY_E')):
                return True
        return original(avatar, isDown, code, mods)

    _installed = True
    print('[J5] body-axis quaternion flight installed: speed>100 km/h S/W pitch20deg/s A/D roll60deg/s; unlimited pitch/roll; flight direction follows current aircraft axes')


def fini():
    for flight in list(_render_active.values()):
        release_render_frame(flight)
