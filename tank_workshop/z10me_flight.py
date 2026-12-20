"""Player Z-10ME flight in Offhangar battles."""
from __future__ import print_function

import math
import random

import BigWorld
import Keys
import Math

CLIMB_RATE = 30.0
DESCENT_RATE = 35.0
AUDIO_SPEED_DEADBAND = .05
VERTICAL_RAMP_TIME = 15.0
VERTICAL_BRAKE = 7.0
HOVER_PITCH = math.radians(.75)
HOVER_ROLL = math.radians(.95)
FORWARD_RATE = 200. / 3.6
SIDE_RATE = 50. / 3.6
FORWARD_ACCEL = 12.
SIDE_ACCEL = 8.
COAST_BRAKE = 8.
YAW_RATE = math.radians(30.)
YAW_TRANSITION = 2.
MAX_PITCH = math.radians(30.)
MAX_ROLL = math.radians(10.)
PITCH_TRANSITION = 2.
ROLL_TRANSITION = 2.
# None retains the original Z10 eased transition for legacy packages.
# Configured Workshop builds set these to radians per second.
PITCH_RATE = None
ROLL_RATE = None
DISABLE_MOVEMENT_BOUNDS = True
_SLOT = '_z10VerticalFlight'
_installed = False


class _HoverSway(object):
    def __init__(self):
        self.time = 0.
        self.blend = 0.
        self.phases = tuple(random.uniform(0., 2. * math.pi) for _ in range(4))

    def step(self, dt, hovering):
        self.time += dt
        delta = dt / .8 if hovering else -dt / .35
        self.blend = max(0., min(1., self.blend + delta))
        weight = self.blend * self.blend * (3. - 2. * self.blend)
        t = self.time
        a, b, c, d = self.phases
        pitch = HOVER_PITCH * (.72 * math.sin(1.17 * t + a) + .28 * math.sin(2.11 * t + b))
        roll = HOVER_ROLL * (.72 * math.sin(1.41 * t + c) + .28 * math.sin(2.39 * t + d))
        return pitch * weight, roll * weight


def _ease(segment, value, target, dt, duration):
    start, previous_target, elapsed = segment
    if target != previous_target:
        start, elapsed = value, 0.
    elapsed = min(duration, elapsed + dt)
    t = elapsed / duration
    weight = t * t * (3. - 2. * t)
    return (target if t >= 1. else start + (target - start) * weight,
            (start, target, elapsed))


def _attitude_step(segment, value, target, dt, duration, rate):
    if rate is None:
        return _ease(segment, value, target, dt, duration)
    delta = max(0., rate) * max(0., dt)
    next_value = value + max(-delta, min(delta, target - value))
    return next_value, (next_value, target, 0.)


class _FlightMotion(object):
    def __init__(self, floor, ground):
        self.floor = floor
        self.ground_valid = ground is not None
        self.offset = max(0., min(2., floor - ground)) if ground is not None else 0.
        self.vx = self.vz = 0.
        self.pitch = self.roll = 0.
        self.pitch_segment = self.roll_segment = (0., 0., 0.)
        self.yaw_rate = 0.
        self.yaw_segment = (0., 0., 0.)
        self.deep_probe_logged = False
        self.block_log_at = 0.
        self.sway = _HoverSway()

    def move(self, drive, bots, state, longitudinal, lateral, turn, dt):
        pos = state.position
        previous_rate = self.yaw_rate
        self.yaw_rate, self.yaw_segment = _ease(self.yaw_segment, previous_rate,
                                               turn * YAW_RATE, dt, YAW_TRANSITION)
        angle = (previous_rate + self.yaw_rate) * .5 * dt
        yaw = (state.yaw + angle + math.pi) % (2. * math.pi) - math.pi if angle else state.yaw
        sin_y, cos_y = math.sin(yaw), math.cos(yaw)
        forward, side = longitudinal * FORWARD_RATE, lateral * SIDE_RATE
        target_x = forward * sin_y + side * cos_y
        target_z = forward * cos_y - side * sin_y
        accel = FORWARD_ACCEL if longitudinal else SIDE_ACCEL if lateral else COAST_BRAKE

        # Yaw rotates the thrust target, not the existing world-space velocity.
        vx, vz = self.vx, self.vz
        dx, dz = target_x - vx, target_z - vz
        duration = math.hypot(dx, dz) / accel
        ramp = min(dt, duration)
        if ramp < duration:
            self.vx = vx + dx * ramp / duration
            self.vz = vz + dz * ramp / duration
        else:
            self.vx, self.vz = target_x, target_z
        travel_x = (vx + self.vx) * .5 * ramp + self.vx * (dt - ramp)
        travel_z = (vz + self.vz) * .5 * ramp + self.vz * (dt - ramp)
        if not (travel_x or travel_z):
            return pos.x, pos.z, yaw
        x, z = pos.x + travel_x, pos.z + travel_z
        bounds = None if DISABLE_MOVEMENT_BOUNDS else bots.getArenaBounds()
        if bounds:
            clipped_x = max(bounds[0], min(bounds[2], x))
            clipped_z = max(bounds[1], min(bounds[3], z))
            if clipped_x != x:
                self.vx = 0.
            if clipped_z != z:
                self.vz = 0.
            x, z = clipped_x, clipped_z
        if (x, z) == (pos.x, pos.z):
            return x, z, yaw
        ground = drive._groundHeight(state.spaceID, Math.Vector3(x, pos.y, z))
        if ground is None:
            depth = getattr(drive.config, 'BATTLE_DRIVE_GROUND_PROBE_DEPTH', 200.)
            retry_y = self.floor + min(60., depth * .5)
            if pos.y > retry_y + 2.5:
                ground = drive._groundHeight(state.spaceID, Math.Vector3(x, retry_y, z))
                if ground is not None and not self.deep_probe_logged:
                    self.deep_probe_logged = True
                    print('[Z10ME] high-altitude ground probe recovered: %s agl=%.1f' % (
                        state.vehicleID, pos.y - ground))
        if ground is None:
            if self.ground_valid:
                print('[Z10ME] entered no-ground airspace: %s target=(%.2f,%.2f)' % (state.vehicleID, x, z))
            self.ground_valid = False
            return x, z, yaw
        if ground + self.offset >= pos.y:
            now = BigWorld.time()
            if now >= self.block_log_at:
                self.block_log_at = now + 2.
                print('[Z10ME] flight movement blocked: terrain-clearance id=%s pos=(%.2f,%.2f,%.2f) target=(%.2f,%.2f) ground=%r floor=%.2f offset=%.2f' % (
                    state.vehicleID, pos.x, pos.y, pos.z, x, z, ground, self.floor, self.offset))
            self.vx = self.vz = 0.
            return pos.x, pos.z, yaw
        if not self.ground_valid:
            print('[Z10ME] ground reacquired: %s ground=%.2f' % (state.vehicleID, ground))
        self.ground_valid = True
        self.floor = ground + self.offset
        return x, z, yaw


def _key(name):
    code = getattr(Keys, name, None)
    return code is not None and BigWorld.isKeyDown(code)


def _publish(drive, state, vehicle, pitch, roll):
    config = drive.config
    if config.BATTLE_DRIVE_USE_TELEPORT:
        direction = Math.Vector3(0., 0., 0.)
        direction[config.BATTLE_DRIVE_YAW_COMPONENT] = state.yaw
        direction[config.BATTLE_DRIVE_PITCH_COMPONENT] = pitch
        direction[config.BATTLE_DRIVE_ROLL_COMPONENT] = roll
        drive._teleport(state, vehicle, direction)
    elif config.BATTLE_DRIVE_INPUT_DIRECTION:
        direction = Math.Vector3(roll, pitch, state.yaw)
        vehicle.filter.input(BigWorld.time(), state.spaceID, 0, state.position,
                             drive._noError(), direction)
    else:
        direction = Math.Vector3(0., 0., 0.)
        direction[config.BATTLE_DRIVE_YAW_COMPONENT] = state.yaw
        vehicle.filter.input(BigWorld.time(), state.spaceID, 0, state.position,
                             direction, drive._noError())


def _install_movement_bounds_hook(drive, bots, hooks):
    depth = [0]

    @hooks.override(bots, 'getArenaBounds')
    def arena_bounds(original):
        return None if DISABLE_MOVEMENT_BOUNDS and depth[0] else original()

    def movement_step(original, state, dt):
        depth[0] += 1
        try:
            return original(state, dt)
        finally:
            depth[0] -= 1

    hooks.override(drive, '_step')(movement_step)
    if hasattr(drive, '_simpleStep'):
        hooks.override(drive, '_simpleStep')(movement_step)


def init():
    global _installed
    if _installed:
        return
    from gui.mods.offhangar2 import battle, bots, drive, hooks

    _install_movement_bounds_hook(drive, bots, hooks)

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        if not state.isPlayer:
            return original(state, dt)
        name = getattr(getattr(state.descriptor, 'type', None), 'name', '')
        if name not in ('china:Ch_Z10ME', 'Ch_Z10ME'):
            return original(state, dt)
        vehicle = BigWorld.entity(state.vehicleID)
        if (vehicle is None or not drive._isAlive(vehicle) or
                getattr(vehicle, 'filter', None) is None or not battle.arenaLive()):
            if hasattr(state, _SLOT):
                delattr(state, _SLOT)
                del state.z10VerticalAudioMode
            return original(state, dt)

        up = bool(_key('KEY_SPACE'))
        down = bool(_key('KEY_LCONTROL') or _key('KEY_RCONTROL'))
        flight = getattr(state, _SLOT, None)
        if flight is None:
            if not up or down or state.airborne:
                return original(state, dt)
            from gui.mods.mod_z10me_rotors import steady
            if not steady(state.vehicleID):
                return original(state, dt)
            pos = state.position
            ground = drive._groundHeight(state.spaceID, pos)
            flight = _FlightMotion(pos.y, ground)
            setattr(state, _SLOT, flight)
            state.z10VerticalAudioMode = 0
            state.vSpeed = 0.
            print('[Z10ME] vertical takeoff: %s y=%.3f yaw=%.3f' % (state.vehicleID, pos.y, state.yaw))

        dt = min(.1, max(0., dt))
        turn = int(_key('KEY_E')) - int(_key('KEY_Q'))
        longitudinal = int(_key('KEY_W')) - int(_key('KEY_S'))
        lateral = int(_key('KEY_D')) - int(_key('KEY_A'))
        x, z, yaw = flight.move(drive, bots, state, longitudinal, lateral, turn, dt)
        floor = flight.floor
        y = state.position.y
        if not flight.ground_valid:
            floor = max(floor, min(y, floor + 2.))
        remaining = max(0., y - floor)
        old_speed = state.vSpeed
        if up and not down:
            target = CLIMB_RATE
        elif down and not up:
            target = -min(DESCENT_RATE, math.sqrt(2. * VERTICAL_BRAKE * remaining))
        else:
            target = 0.
        braking = old_speed * target <= 0. or abs(target) < abs(old_speed)
        acceleration = VERTICAL_BRAKE if braking and old_speed else (
            (DESCENT_RATE if target < 0. else CLIMB_RATE) / VERTICAL_RAMP_TIME)
        max_delta = acceleration * dt
        speed = old_speed + max(-max_delta, min(max_delta, target - old_speed))
        next_y = max(floor, y + (old_speed + speed) * .5 * dt)
        state.position = Math.Vector3(x, next_y, z)
        state.yaw = yaw
        state.speed = state.rotationSpeed = 0.
        state.movementDir = state.rotationDir = 0
        at_floor = next_y == floor and speed <= 0. and not (up and not down)
        landed = flight.ground_valid and at_floor
        hovering = not (turn or flight.yaw_rate or longitudinal or lateral or up or down or
                        flight.vx or flight.vz or flight.pitch or flight.roll) and abs(speed) < AUDIO_SPEED_DEADBAND
        sway_pitch, sway_roll = flight.sway.step(dt, hovering)
        flight.pitch, flight.pitch_segment = _attitude_step(
            flight.pitch_segment, flight.pitch, MAX_PITCH * longitudinal,
            dt, PITCH_TRANSITION, PITCH_RATE)
        flight.roll, flight.roll_segment = _attitude_step(
            flight.roll_segment, flight.roll, -MAX_ROLL * lateral,
            dt, ROLL_TRANSITION, ROLL_RATE)
        pitch = 0. if landed else max(-MAX_PITCH, min(MAX_PITCH, flight.pitch + sway_pitch))
        roll = 0. if landed else max(-MAX_ROLL, min(MAX_ROLL, flight.roll + sway_roll))
        state.attitude = state.attitudeTarget = (pitch, roll)
        state.attitudeVel = (0., 0.)
        state.vSpeed = 0. if at_floor else speed
        if state.vSpeed < -AUDIO_SPEED_DEADBAND:
            state.z10VerticalAudioMode = -1
        elif state.vSpeed > AUDIO_SPEED_DEADBAND or longitudinal or lateral:
            state.z10VerticalAudioMode = 1
        else:
            state.z10VerticalAudioMode = 0
        state.airborne = not landed
        state.stepDt = dt
        _publish(drive, state, vehicle, pitch, roll)
        drive._animate(state, vehicle, pitch, roll, dt)
        if landed:
            state.fallFrom = next_y
            state.landVSpeed = 0.
            delattr(state, _SLOT)
            del state.z10VerticalAudioMode
            print('[Z10ME] vertical touchdown: %s y=%.3f' % (state.vehicleID, next_y))
        state.ticks += 1

    _installed = True
    print('[Z10ME] flight installed: WASD move, Q/E pivot, SPACE/CTRL lift')
