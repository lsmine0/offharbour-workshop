"""Bounded mouse-intent attitude trim for J-5; Python 2.7 client runtime.

Mouse trim stays bounded relative to pilot intent. An explicit native target
lock uses a separate persistent turn; manual input always owns the actual pose.
No entities are selected and no lock state is changed by this module.
"""
from __future__ import print_function
import math

CAPTURE_DEGREES = 16.
MAX_CORRECTION_DEGREES = 10.
MAX_BANK_DEGREES = 1.5
MAX_RATE_DEGREES = 4.
RESPONSE_SECONDS = .25
MANUAL_PAUSE_SECONDS = .30
MIN_ALTITUDE_METRES = 3.
MIN_TARGET_DISTANCE_METRES = 25.
DEADZONE_DEGREES = .15
LOCK_MAX_RATE_DEGREES = 12.
LOCK_MAX_ROLL_DEGREES = 45.
LOCK_RESPONSE_SECONDS = .6
LOCK_ROLL_RESPONSE_SECONDS = .25
LOCK_BANK_ENTRY_DEGREES = 5.
LOCK_BANK_EXIT_DEGREES = 2.
LOCK_DEADZONE_DEGREES = .05
LOCK_MIN_TARGET_DISTANCE_METRES = 2.
SNIPER_MAX_PULL_DEGREES = 18.
SNIPER_MAX_ROLL_DEGREES = 0.
SNIPER_MAX_YAW_DEGREES = 30.
SNIPER_RESPONSE_SECONDS = .18
SNIPER_ROLL_RESPONSE_SECONDS = .12
SNIPER_DEADZONE_DEGREES = .08
IDENTITY = (1., 0., 0., 0.)


def _finite(value):
    return not (math.isnan(value) or math.isinf(value))


def _vector(value):
    try:
        result = tuple(float(value[i]) for i in range(3))
        return result if all(_finite(v) for v in result) else None
    except (AttributeError, TypeError, ValueError, IndexError, OverflowError):
        return None


def _unit(vector):
    vector = _vector(vector)
    if vector is None:
        return None
    size = math.sqrt(sum(v*v for v in vector))
    return tuple(v/size for v in vector) if size > 1.e-9 else None


def _mul(a, b):
    w,x,y,z = a
    v,i,j,k = b
    return (w*v-x*i-y*j-z*k, w*i+x*v+y*k-z*j,
            w*j-x*k+y*v+z*i, w*k+x*j-y*i+z*v)


def _inverse(q):
    return (q[0], -q[1], -q[2], -q[3])


def _normalize(q):
    size = math.sqrt(sum(v*v for v in q))
    return tuple(v/size for v in q) if size > 1.e-12 else IDENTITY


def _rotate(q, vector):
    return _mul(_mul(q, (0.,) + tuple(vector)), _inverse(q))[1:]


def _angle(q):
    return 2. * math.acos(max(-1., min(1., abs(q[0]))))


def _slerp(a, b, fraction):
    dot = sum(x*y for x,y in zip(a,b))
    if dot < 0.:
        b, dot = tuple(-v for v in b), -dot
    dot = max(-1., min(1., dot))
    if dot > .9995:
        return _normalize(tuple(x+(y-x)*fraction for x,y in zip(a,b)))
    theta = math.acos(dot)
    scale = math.sin(theta)
    x = math.sin((1.-fraction)*theta) / scale
    y = math.sin(fraction*theta) / scale
    return _normalize(tuple(x*v+y*w for v,w in zip(a,b)))


def _target_offset(base, direction):
    """Return a strictly bounded local offset, or neutral outside capture cone."""
    direction = _unit(direction)
    if direction is None:
        return IDENTITY, 'no_mouse_point'
    local = _rotate(_inverse(base), direction)
    error = math.atan2(math.hypot(local[0], local[1]), local[2])
    if error > math.radians(CAPTURE_DEGREES):
        return IDENTITY, 'outside_cone'
    yaw = math.atan2(local[0], local[2])
    pitch = math.atan2(local[1], math.hypot(local[0], local[2]))
    bank = max(-math.radians(MAX_BANK_DEGREES), min(math.radians(MAX_BANK_DEGREES), yaw*.25))
    cy,sy = math.cos(yaw*.5),math.sin(yaw*.5)
    cp,sp = math.cos(pitch*.5),math.sin(pitch*.5)
    cr,sr = math.cos(bank*.5),math.sin(bank*.5)
    target = _normalize(_mul(_mul((cy,0.,sy,0.), (cp,-sp,0.,0.)), (cr,0.,0.,-sr)))
    angle = _angle(target)
    maximum = math.radians(MAX_CORRECTION_DEGREES)
    if angle > maximum:
        target = _slerp(IDENTITY, target, maximum/angle)
    return target, 'tracking'


def direction_to(point, origin, minimum_distance=MIN_TARGET_DISTANCE_METRES):
    point, origin = _vector(point), _vector(origin)
    if point is None or origin is None:
        return None
    delta = tuple(point[i]-origin[i] for i in range(3))
    if sum(v*v for v in delta) < minimum_distance**2:
        return None
    return _unit(delta)


def mouse_origin(avatar, fallback):
    try:
        origin = _vector(avatar.gunRotator.getCurShotPosition()[0])
        if origin is not None:
            return origin
    except (AttributeError, TypeError, ValueError, IndexError, RuntimeError):
        pass
    return _vector(fallback)


def mouse_point(avatar, vehicleid):
    """Read player intent; never use gunRotator.markerInfo or select entities."""
    if avatar is None or getattr(avatar, 'playerVehicleID', None) != vehicleid:
        return None
    handler = getattr(avatar, 'inputHandler', None)
    if handler is None or getattr(handler, 'ctrlModeName', None) not in ('arcade', 'sniper'):
        return None
    if (not getattr(handler, 'isStarted', False) or getattr(handler, 'isDetached', False) or
            avatar.isForcedGuiControlMode() or avatar.isObserver()):
        return None
    try:
        # None also means free-look/aiming disabled. Do not bypass that gate
        # with a camera-ray or a gun-marker fallback.
        return _vector(handler.getDesiredShotPoint())
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return None


def _can_read_intent(avatar, vehicleid):
    try:
        handler = getattr(avatar, 'inputHandler', None)
        return bool(avatar is not None and
                    getattr(avatar, 'playerVehicleID', None) == vehicleid and
                    handler is not None and
                    getattr(handler, 'ctrlModeName', None) in ('arcade', 'sniper') and
                    getattr(handler, 'isStarted', False) and
                    not getattr(handler, 'isDetached', False) and
                    not avatar.isForcedGuiControlMode() and not avatar.isObserver())
    except (AttributeError, TypeError, ValueError, RuntimeError, ReferenceError):
        return False


def sniper_point(avatar, vehicleid):
    if (not _can_read_intent(avatar, vehicleid) or
            getattr(avatar.inputHandler, 'ctrlModeName', None) != 'sniper' or
            getattr(avatar, 'autoAimVehicle', None) is not None):
        return None
    return mouse_point(avatar, vehicleid)


def locked_target(avatar, vehicleid):
    """Read an existing native lock and its current hull aimpoint, without lead."""
    try:
        if not _can_read_intent(avatar, vehicleid):
            return None
        target = getattr(avatar, 'autoAimVehicle', None)
        targetid = getattr(target, 'id', None)
        if (targetid is None or targetid == vehicleid or not target.isAlive() or
                not getattr(target, 'isStarted', True)):
            return None
        own_space = getattr(avatar, 'spaceID', None)
        target_space = getattr(target, 'spaceID', None)
        if own_space is not None and target_space is not None and own_space != target_space:
            return None
        # Despite its name, this installed native method returns the current
        # transformed hull aimpoint, not a velocity/flight-time prediction.
        point = _vector(avatar.gunRotator.predictLockedTargetShotPoint())
        if point is None or getattr(getattr(avatar, 'autoAimVehicle', None), 'id', None) != targetid:
            return None
        return targetid, point
    except (AttributeError, TypeError, ValueError, RuntimeError, ReferenceError):
        return None


class LockFollow(object):
    """Generate body roll/pull controls; never command automatic body yaw."""
    max_pull_degrees = LOCK_MAX_RATE_DEGREES
    max_roll_degrees = LOCK_MAX_ROLL_DEGREES
    response_seconds = LOCK_RESPONSE_SECONDS
    roll_response_seconds = LOCK_ROLL_RESPONSE_SECONDS
    deadzone_degrees = LOCK_DEADZONE_DEGREES

    def __init__(self):
        self.pause = 0.
        self.status = 'no_lock'
        self.error_degrees = 0.
        self.pitch_rate = self.roll_rate = self.yaw_rate = 0.
        self._target_id = None
        self._phase = None
        self._rear_remaining = None
        self._rear_pull = False

    def _reset_maneuver(self):
        self._phase = None
        self._rear_remaining = None
        self._rear_pull = False

    def controls(self, orientation, direction, dt, enabled=True, manual=False, target_id=None):
        dt = min(.1, max(0., float(dt)))
        self.pause = max(0., self.pause-dt)
        self.pitch_rate = self.roll_rate = self.yaw_rate = 0.
        if target_id != self._target_id:
            self._reset_maneuver()
            self._target_id = target_id
        direction = _unit(direction)
        if direction is not None:
            local = _rotate(_inverse(orientation), direction)
            lateral = math.hypot(local[0], local[1])
            error = math.atan2(lateral, local[2])
            self.error_degrees = math.degrees(error)
        else:
            self.error_degrees = 0.
        if manual:
            self.pause = MANUAL_PAUSE_SECONDS
        if manual or self.pause > 1.e-9:
            self._reset_maneuver()
            self.status = 'manual'
            return 0., 0.
        if not enabled or direction is None:
            self._reset_maneuver()
            self._target_id = None
            self.status = 'inactive' if not enabled else 'no_lock'
            return 0., 0.
        if error <= math.radians(self.deadzone_degrees):
            self._reset_maneuver()
            self.status = 'lock_aligned'
            return 0., 0.
        if dt <= 0.:
            self.status = 'lock_bank' if self._phase == 'bank' else 'lock_pull'
            return 0., 0.
        if self._rear_pull and error < math.radians(170.):
            self._rear_pull = False
        # Exact rear has no bank bearing. Latch one right 90-degree bank,
        # then pull; never re-arm that bank on every frame of the maneuver.
        if (self._rear_remaining is None and not self._rear_pull and
                lateral < 1.e-6 and local[2] < 0.):
            self._rear_remaining = math.pi*.5
            self._phase = 'bank'
        if self._rear_remaining is not None:
            amount = min(self._rear_remaining,
                         math.radians(self.max_roll_degrees)*dt,
                         self._rear_remaining*(1.-math.exp(-dt/self.roll_response_seconds)))
            if self._rear_remaining <= math.radians(.05):
                amount = min(self._rear_remaining, math.radians(self.max_roll_degrees)*dt)
            self._rear_remaining = max(0., self._rear_remaining-amount)
            self.roll_rate = amount/dt
            self.status = 'lock_bank'
            if self._rear_remaining < 1.e-10:
                self._rear_remaining = None
                self._rear_pull = True
                self._phase = 'pull'
            return 0., self.roll_rate
        bank = 0. if self._rear_pull and lateral < 1.e-6 else math.atan2(local[0], local[1])
        if self._phase is None:
            self._phase = 'bank' if abs(bank) > math.radians(LOCK_BANK_EXIT_DEGREES) else 'pull'
        elif self._phase == 'pull' and abs(bank) > math.radians(LOCK_BANK_ENTRY_DEGREES):
            self._phase = 'bank'
        elif self._phase == 'bank' and abs(bank) <= math.radians(LOCK_BANK_EXIT_DEGREES):
            self._phase = 'pull'
        roll_step = min(abs(bank)*(1.-math.exp(-dt/self.roll_response_seconds)),
                        math.radians(self.max_roll_degrees)*dt)
        self.roll_rate = (roll_step/dt) * (1. if bank >= 0. else -1.)
        if self._phase == 'bank':
            self.status = 'lock_bank'
            return 0., self.roll_rate
        pull_error = math.atan2(max(0., local[1]), local[2])
        pull_step = min(pull_error, pull_error*(1.-math.exp(-dt/self.response_seconds)),
                        math.radians(self.max_pull_degrees)*dt)
        self.pitch_rate = pull_step/dt
        self.status = 'lock_pull'
        return self.pitch_rate, self.roll_rate

    def apply(self, orientation, direction, dt, enabled=True, manual=False, target_id=None):
        """Pure-math harness for the same body-axis controls used by q_step."""
        dt = min(.1, max(0., float(dt)))
        pitch, roll = self.controls(orientation, direction, dt, enabled, manual, target_id)
        speed = math.hypot(pitch, roll)
        if speed < 1.e-12 or dt <= 0.:
            return orientation
        half = speed*dt*.5
        sine = math.sin(half)/speed
        change = (math.cos(half), -pitch*sine, 0., -roll*sine)
        result = _normalize(_mul(orientation, change))
        direction = _unit(direction)
        if direction is not None:
            local = _rotate(_inverse(result), direction)
            self.error_degrees = math.degrees(math.atan2(math.hypot(local[0], local[1]), local[2]))
        return result


def sniper_angles(orientation):
    """World heading/elevation and actual bank, independent of body-axis history."""
    forward = _rotate(orientation, (0., 0., 1.))
    right = _rotate(orientation, (1., 0., 0.))
    up = _rotate(orientation, (0., 1., 0.))
    heading = math.atan2(forward[0], forward[2])
    elevation = math.atan2(forward[1], math.hypot(forward[0], forward[2]))
    bank = math.atan2(-right[1], up[1])
    return heading, elevation, bank


class SniperFollow(LockFollow):
    """World pitch/yaw steering; hold actual bank instead of banking to aim."""
    world_yaw = True
    max_pull_degrees = SNIPER_MAX_PULL_DEGREES
    max_roll_degrees = SNIPER_MAX_ROLL_DEGREES
    max_yaw_degrees = SNIPER_MAX_YAW_DEGREES
    response_seconds = SNIPER_RESPONSE_SECONDS
    roll_response_seconds = SNIPER_ROLL_RESPONSE_SECONDS
    deadzone_degrees = SNIPER_DEADZONE_DEGREES

    def controls(self, orientation, direction, dt, enabled=True, manual=False, target_id=None):
        dt = min(.1, max(0., float(dt)))
        self.pause = max(0., self.pause-dt)
        self.pitch_rate = self.roll_rate = self.yaw_rate = 0.
        self._target_id = target_id
        direction = _unit(direction)
        if manual:
            self.pause = MANUAL_PAUSE_SECONDS
        if manual or self.pause > 1.e-9:
            self.status = 'manual'
            return 0., 0.
        if not enabled or direction is None:
            self.error_degrees = 0.
            self.status = 'inactive' if not enabled else 'no_lock'
            return 0., 0.
        heading, elevation, bank = sniper_angles(orientation)
        forward = _rotate(orientation, (0., 0., 1.))
        self.error_degrees = math.degrees(math.acos(max(-1., min(1., sum(a*b for a,b in zip(forward,direction))))))
        if self.error_degrees <= self.deadzone_degrees:
            self.status = 'lock_aligned'
            return 0., 0.
        self.status = 'lock_pitch_yaw'
        if dt <= 0.:
            return 0., 0.
        target_heading = math.atan2(direction[0], direction[2])
        target_pitch = math.atan2(direction[1], math.hypot(direction[0], direction[2]))
        limit = math.radians(89.5)
        target_pitch = max(-limit, min(limit, target_pitch))
        yaw_error = math.atan2(math.sin(target_heading-heading), math.cos(target_heading-heading))
        pitch_error = target_pitch-elevation
        def bounded_rate(error, response, maximum):
            amount = min(abs(error)*(1.-math.exp(-dt/response)), math.radians(maximum)*dt)
            return (amount/dt) * (1. if error >= 0. else -1.)
        self.pitch_rate = bounded_rate(pitch_error, self.response_seconds, self.max_pull_degrees)
        self.yaw_rate = bounded_rate(yaw_error, self.roll_response_seconds, self.max_yaw_degrees)
        return self.pitch_rate, 0.

    def step_orientation(self, orientation, dt):
        """Integrate world yaw/elevation, retaining current bank on every step."""
        dt = min(.1, max(0., float(dt)))
        if dt <= 0. or abs(self.pitch_rate)+abs(self.yaw_rate) < 1.e-12:
            return orientation
        heading, elevation, bank = sniper_angles(orientation)
        heading += self.yaw_rate*dt
        limit = math.radians(89.5)
        elevation = max(-limit, min(limit, elevation+self.pitch_rate*dt))
        cy,sy = math.cos(heading*.5),math.sin(heading*.5)
        cp,sp = math.cos(elevation*.5),math.sin(elevation*.5)
        cr,sr = math.cos(bank*.5),math.sin(bank*.5)
        return _normalize(_mul(_mul((cy,0.,sy,0.), (cp,-sp,0.,0.)), (cr,0.,0.,-sr)))

    def apply(self, orientation, direction, dt, enabled=True, manual=False, target_id=None):
        self.controls(orientation, direction, dt, enabled, manual, target_id)
        result = self.step_orientation(orientation, dt)
        direction = _unit(direction)
        if direction is not None:
            forward = _rotate(result, (0.,0.,1.))
            self.error_degrees = math.degrees(math.acos(max(-1., min(1., sum(a*b for a,b in zip(forward,direction))))))
        return result


class Trim(object):
    def __init__(self):
        self.offset = IDENTITY
        self.pause = 0.
        self.status = 'idle'
        self.correction_degrees = 0.

    def base_orientation(self, orientation, manual=False):
        if manual:
            # Accept the actual pose as the new pilot base; no recenter snap.
            self.offset = IDENTITY
            self.correction_degrees = 0.
            self.pause = MANUAL_PAUSE_SECONDS
            return orientation
        return _normalize(_mul(orientation, _inverse(self.offset)))

    def apply(self, base, direction, dt, enabled=True, manual=False):
        dt = min(.1, max(0., dt))
        self.pause = max(0., self.pause-dt)
        if manual:
            self.pause = MANUAL_PAUSE_SECONDS
        if not enabled or manual or self.pause > 0.:
            target = IDENTITY
            self.status = 'manual' if manual or self.pause > 0. else 'inactive'
        else:
            target, self.status = _target_offset(base, direction)
        delta = _angle(_mul(_inverse(self.offset), target))
        if self.status == 'tracking' and delta < math.radians(DEADZONE_DEGREES):
            delta = 0.
        if delta > 1.e-10 and dt > 0.:
            fraction = min(1.-math.exp(-dt/RESPONSE_SECONDS),
                           math.radians(MAX_RATE_DEGREES)*dt/delta, 1.)
            self.offset = _slerp(self.offset, target, fraction)
        self.correction_degrees = math.degrees(_angle(self.offset))
        return _normalize(_mul(base, self.offset))


# The native sniper view feeds all mouse deltas into an aiming-system object.
# This J5-only adapter owns a world-stabilized view, independent of TD gun arcs.
_sniper_hooks = None
_sniper_cameras = []
SNIPER_VIEW_PITCH_DEGREES = 89.5


class WorldSniperAiming(object):
    def __init__(self, native):
        import Math
        self._native = native
        self._matrix = Math.Matrix()
        self._matrix.setIdentity()
        self._gun_matrix = None
        self.yaw = 0.
        self.elevation = 0.
        self._enabled = False
        self._native_enabled = False
        self._vehicle_id = None
        self._last_origin = (0., 0., 0.)
        self._last_relative = (0., 0.)

    def __getattr__(self, name):
        return getattr(self._native, name)

    @property
    def matrix(self):
        return self._matrix

    @property
    def matrixProvider(self):
        return self._matrix

    def _vehicle(self):
        import BigWorld
        try:
            avatar = BigWorld.player()
            vehicle = avatar.getVehicleAttached() if avatar is not None else None
            if (vehicle is not None and not avatar.isObserver() and
                    getattr(vehicle, 'inWorld', True) and getattr(vehicle, 'isStarted', True) and
                    vehicle.id == avatar.playerVehicleID and vehicle.isAlive() and
                    (self._vehicle_id is None or vehicle.id == self._vehicle_id)):
                return vehicle
        except (AttributeError, TypeError, ValueError, RuntimeError, ReferenceError, SystemError):
            pass
        return None

    def _origin(self):
        import Math
        if self._vehicle() is None:
            return self._last_origin
        if self._gun_matrix is not None:
            try:
                value = _vector(Math.Matrix(self._gun_matrix(0., 0.)).translation)
                if value is not None:
                    self._last_origin = value
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
        return self._last_origin

    def _refresh(self):
        import Math
        self._matrix.setRotateYPR((self.yaw, -self.elevation, 0.))
        origin = self._origin()
        if origin is not None:
            self._matrix.translation = Math.Vector3(*origin)

    def enable(self, targetPos, playerGunMatFunction):
        import Math
        self.disable()
        self._gun_matrix = playerGunMatFunction
        vehicle = self._vehicle()
        self._vehicle_id = getattr(vehicle, 'id', None)
        # The engine keeps its own aiming-system lifecycle. Keep it balanced
        # even though mouse direction and rendering use our world matrix.
        self._native_enabled = True
        try:
            self._native.enable(targetPos, playerGunMatFunction)
            origin = self._origin()
            direction = direction_to(targetPos, origin, .01)
            if direction is None and vehicle is not None:
                direction = _unit(Math.Matrix(vehicle.matrix).applyVector(Math.Vector3(0., 0., 1.)))
            if direction is not None:
                self.yaw = math.atan2(direction[0], direction[2])
                self.elevation = math.atan2(direction[1], math.hypot(direction[0], direction[2]))
            limit = math.radians(SNIPER_VIEW_PITCH_DEGREES)
            self.elevation = max(-limit, min(limit, self.elevation))
            self._enabled = True
            self._refresh()
        except Exception:
            try:
                self.disable()
            except Exception:
                pass
            raise

    def disable(self):
        self._enabled = False
        self._gun_matrix = None
        if self._native_enabled:
            self._native_enabled = False
            self._native.disable()

    def handleMovement(self, dx, dy):
        # calcYawPitchDelta supplies native radians. Positive pitch is down.
        if (not self._enabled or self._vehicle() is None or
                not (_finite(dx) and _finite(dy))):
            return
        self.yaw = (self.yaw+dx+math.pi) % (2.*math.pi)-math.pi
        limit = math.radians(SNIPER_VIEW_PITCH_DEGREES)
        self.elevation = max(-limit, min(limit, self.elevation-dy))
        self._refresh()

    def update(self, deltaTime):
        if self._enabled:
            self._refresh()

    def getDesiredShotPoint(self):
        import Math
        from AvatarInputHandler import AimingSystems
        if not self._enabled or self._vehicle() is None:
            return None
        self._refresh()
        direction = self._matrix.applyVector(Math.Vector3(0., 0., 1.))
        return AimingSystems.getDesiredShotPoint(self._matrix.translation, direction)

    def _relative_angles(self):
        import Math
        vehicle = self._vehicle()
        if vehicle is None:
            return self._last_relative
        try:
            inverse = Math.Matrix(vehicle.matrix)
            inverse.invert()
            forward = self._matrix.applyVector(Math.Vector3(0., 0., 1.))
            local = inverse.applyVector(forward)
            angles = math.atan2(local.x, local.z), -math.atan2(local.y, math.hypot(local.x, local.z))
            if all(_finite(value) for value in angles):
                self._last_relative = angles
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass
        return self._last_relative

    turretYaw = property(lambda self: self._relative_angles()[0])
    gunPitch = property(lambda self: self._relative_angles()[1])

    def overrideZoom(self, zoom):
        return zoom

    def enableHorizontalStabilizerRuntime(self, enabled):
        pass

    def forceFullStabilization(self, enabled):
        pass

    def enableAutoRotation(self, enabled):
        pass

    def onSiegeStateChanged(self, state):
        pass


def _local_j5_camera():
    import BigWorld
    try:
        avatar = BigWorld.player()
        if avatar is None or avatar.isObserver():
            return False
        vehicle = avatar.getVehicleAttached()
        name = getattr(getattr(getattr(vehicle, 'typeDescriptor', None), 'type', None), 'name', '')
        return bool(vehicle is not None and getattr(vehicle, 'id', None) == avatar.playerVehicleID and
                    getattr(vehicle, 'inWorld', True) and getattr(vehicle, 'isStarted', True) and
                    vehicle.isAlive() and name in ('china:Ch_J5Ground', 'Ch_J5Ground'))
    except (AttributeError, TypeError, ValueError, RuntimeError, ReferenceError, SystemError):
        return False


def _stop_sniper_callbacks(camera):
    callback = getattr(camera, '_SniperCamera__cameraUpdate', None)
    stop = getattr(camera, 'stopCallback', None)
    if callback is not None and stop is not None:
        try:
            stop(callback)
        except Exception:
            pass
    waiting = getattr(camera, '_SniperCamera__waitVehicleCallbackId', None)
    if waiting is not None:
        import BigWorld
        camera._SniperCamera__waitVehicleCallbackId = None
        try:
            BigWorld.cancelCallback(waiting)
        except Exception:
            pass


def _restore_sniper(camera):
    current = getattr(camera, '_SniperCamera__aimingSystem', None)
    if isinstance(current, WorldSniperAiming):
        _stop_sniper_callbacks(camera)
        try:
            current.disable()
        finally:
            camera._SniperCamera__aimingSystem = current._native
            _sniper_cameras[:] = [item for item in _sniper_cameras if item is not camera]
    else:
        _sniper_cameras[:] = [item for item in _sniper_cameras if item is not camera]


def _shutdown_sniper(camera, native_disable, *args, **kwargs):
    current = getattr(camera, '_SniperCamera__aimingSystem', None)
    if not isinstance(current, WorldSniperAiming):
        return native_disable(camera, *args, **kwargs)
    _stop_sniper_callbacks(camera)
    try:
        return native_disable(camera, *args, **kwargs)
    finally:
        _restore_sniper(camera)


def init():
    global _sniper_hooks
    if _sniper_hooks is not None:
        return
    from AvatarInputHandler.DynamicCameras.SniperCamera import SniperCamera
    original_enable, original_disable = SniperCamera.enable, SniperCamera.disable

    def enable(camera, targetPos, saveZoom):
        if isinstance(getattr(camera, '_SniperCamera__aimingSystem', None), WorldSniperAiming):
            _shutdown_sniper(camera, original_disable)
        native = getattr(camera, '_SniperCamera__aimingSystem', None)
        adapted = native is not None and _local_j5_camera()
        if adapted:
            camera._SniperCamera__aimingSystem = WorldSniperAiming(native)
            _sniper_cameras.append(camera)
        try:
            result = original_enable(camera, targetPos, saveZoom)
        except Exception:
            if adapted:
                try:
                    _shutdown_sniper(camera, original_disable)
                except Exception:
                    print('[J5] sniper lifecycle cleanup failed during enable')
            raise
        if adapted:
            cycle = getattr(camera, '_j5SniperCycles', 0)+1
            camera._j5SniperCycles = cycle
            if cycle <= 5 or cycle % 100 == 0:
                print('[J5] sniper lifecycle enabled: cycle=%d native=paired callbacks=owned' % cycle)
        return result

    def disable(camera, *args, **kwargs):
        adapted = isinstance(getattr(camera, '_SniperCamera__aimingSystem', None), WorldSniperAiming)
        try:
            return _shutdown_sniper(camera, original_disable, *args, **kwargs)
        finally:
            cycle = getattr(camera, '_j5SniperCycles', 0)
            if adapted and (cycle <= 5 or cycle % 100 == 0):
                print('[J5] sniper lifecycle disabled: cycle=%d callbacks=stopped' % cycle)

    SniperCamera.enable, SniperCamera.disable = enable, disable
    _sniper_hooks = SniperCamera, original_enable, original_disable
    print('[J5] sniper free view installed: yaw=360deg pitch=+/-89.5deg; world stabilized, J5 only, native gun arcs retained')
    print('[J5] sniper lifecycle fix installed: native enable/disable paired; callbacks stopped before restore; detached view held')


def fini():
    global _sniper_hooks
    if _sniper_hooks is None:
        return
    cls, enable, disable = _sniper_hooks
    try:
        for camera in list(_sniper_cameras):
            try:
                _shutdown_sniper(camera, disable)
            except Exception:
                print('[J5] sniper lifecycle cleanup failed during fini')
    finally:
        cls.enable, cls.disable = enable, disable
        _sniper_hooks = None
