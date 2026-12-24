"""J-5 held percentage engine control, Python 2.7 client runtime."""
from __future__ import print_function
import math
import BigWorld
import Keys

RATE = .10  # ten percentage points per second; zero to full in ten seconds
THROTTLE_HOLD_RAMP_ENABLED = False  # project builder opts in for hold_throttle
THROTTLE_HOLD_INITIAL_RATE = .05
THROTTLE_HOLD_ACCELERATION = .20
THROTTLE_HOLD_MAX_RATE = .35
THROTTLE_HOLD_RAMP_SECONDS = 1.5
MINIMUM = -.10
MAXIMUM = 1.0
FORWARD_KMH = .85 * 340.294 * 3.6  # Mach reference: ISA sea level, 15 C
REVERSE_KMH = 20.
TEST_POWER_HP = 60000.  # ground speed-test power; retained native traction limit
_SLOT = '_j5Throttle'
_installed = False
_hud_nodes = []
_hud_node_states = []
_hud_callback = None
_hud_failed = False
_hud_rendered = False

# Gunsight HUD layout in normalised clip space. Speed tape left, altitude tape
# right, pitch ladder and bank index in the centre. Every element is a text
# node, so no texture asset is required and placement is metric-independent.
HUD_INTERVAL = 1. / 30.
HUD_SPEED_STEP_KMH = 20.
HUD_ALT_STEP_M = 100.
HUD_SPEED_SUBDIVISIONS = 4
HUD_ALT_SUBDIVISIONS = 5
HUD_TAPE_ROWS = 3
HUD_TAPE_SPACING = .115
HUD_TAPE_HALF_HEIGHT = HUD_TAPE_ROWS * HUD_TAPE_SPACING
HUD_TAPE_CENTRE_GAP = .035
HUD_TAPE_EDGE_FADE = .035
HUD_PITCH_STEP_DEGREES = 5.
HUD_PITCH_SPACING = .010
HUD_LADDER_ROWS = 3
HUD_BANK_MARKS = (-180, -150, -120, -90, -60, -45, -30, 0, 30, 45, 60, 90, 120, 150, 180)
HUD_HORIZON_POINTS = 17
HUD_HORIZON_HALF_WIDTH = .14
HUD_BANK_HALF_WIDTH = .30
HUD_SPEED_X = -.34
HUD_ALT_X = .34
HUD_OIL_X = -.48
HUD_OIL_SEGMENTS = 8
HUD_OIL_HALF_HEIGHT = .28
HUD_BRIGHT = (120, 255, 140, 255)
HUD_DIM = (80, 200, 105, 190)
HUD_WARN = (255, 205, 100, 255)
HUD_SMALL = 'default_small.font'
HUD_BIG = 'default_medium.font'
HUD_OUTLINE_PIXELS = 1.25
HUD_OUTLINE_OFFSETS = ((-1., -1.), (-1., 1.), (1., -1.), (1., 1.))


def advance(value, up, down, dt):
    dt = min(.1, max(0., float(dt)))
    return max(MINIMUM, min(MAXIMUM, value + (int(bool(up))-int(bool(down))) * RATE * dt))


def reset_throttle_hold(state):
    state._j5ThrottleHoldDirection = 0
    state._j5ThrottleHoldElapsed = 0.


def throttle_hold_integral(elapsed):
    """Integrated throttle fraction, including a frame crossing the rate cap."""
    elapsed = max(0., _hud_finite(elapsed))
    ramp = min(elapsed, THROTTLE_HOLD_RAMP_SECONDS)
    return (THROTTLE_HOLD_INITIAL_RATE * ramp +
            .5 * THROTTLE_HOLD_ACCELERATION * ramp * ramp +
            THROTTLE_HOLD_MAX_RATE * (elapsed - ramp))


def advance_held_throttle(state, value, up, down, dt, ready=True):
    direction = int(bool(up)) - int(bool(down))
    if not ready or not direction:
        reset_throttle_hold(state)
        return value
    elapsed = max(0., _hud_finite(getattr(state, '_j5ThrottleHoldElapsed', 0.)))
    if direction != getattr(state, '_j5ThrottleHoldDirection', 0):
        elapsed = 0.
    end = elapsed + max(0., _hud_finite(dt))
    change = throttle_hold_integral(end) - throttle_hold_integral(elapsed)
    state._j5ThrottleHoldDirection = direction
    state._j5ThrottleHoldElapsed = end
    return _hud_clamp(value + direction * change, MINIMUM, MAXIMUM)


def update_controls(state, up, down, dt, airborne=False, ready=True):
    """Airborne Ctrl stops at zero, then needs a fresh press to brake."""
    value = _hud_finite(getattr(state, _SLOT, 0.))
    was_down = bool(getattr(state, '_j5CtrlHeld', False))
    was_braking = bool(getattr(state, '_j5AirBrake', False))
    state._j5CtrlHeld = bool(down)
    state._j5AirBrake = False
    if airborne:
        value = max(0., min(MAXIMUM, value))
    next_value = (advance_held_throttle(state, value, up, down, dt, ready)
                  if THROTTLE_HOLD_RAMP_ENABLED else
                  advance(value, up, down, dt) if ready else value)
    if not ready:
        reset_throttle_hold(state)
    if ready:
        if airborne:
            if down and not up and value <= 1.e-9:
                value = 0.
                state._j5AirBrake = bool(was_braking or not was_down)
            else:
                value = max(0., next_value)
        else:
            value = next_value
    if abs(value) < 1.e-9:
        value = 0.
    setattr(state, _SLOT, value)
    return value


def matches(state):
    name = getattr(getattr(getattr(state, 'descriptor', None), 'type', None), 'name', '')
    return bool(getattr(state, 'isPlayer', False) and name in ('china:Ch_J5Ground', 'Ch_J5Ground'))


def input_ready(avatar):
    if avatar is None:
        return False
    handler = getattr(avatar, 'inputHandler', None)
    if handler is None:
        return False
    if not getattr(handler, 'isStarted', getattr(handler, '_AvatarInputHandler__isStarted', False)):
        return False
    if getattr(handler, 'isDetached', getattr(handler, '_AvatarInputHandler__isDetached', False)):
        return False
    if avatar.isForcedGuiControlMode() or avatar.isObserver():
        return False
    return True


def key(name):
    code = getattr(Keys, name, None)
    return code is not None and BigWorld.isKeyDown(code)


def player_state(drive):
    avatar = BigWorld.player()
    state = drive._states.get(getattr(avatar, 'playerVehicleID', None))
    return state if matches(state) else None


def _hud_finite(value, fallback=0.):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    return fallback if value != value or value in (float('inf'), float('-inf')) else value


def _hud_clamp(value, low, high):
    return low if value < low else high if value > high else value


def hud_tape_rows(value, step, count=HUD_TAPE_ROWS):
    """Visible scale marks with fractional offsets from the exact current value.

    Marks belong to the numeric scale, never to a fixed screen row. Computing
    each position from (mark - value) also preserves it across grid crossings
    and below zero altitude; only off-screen marks enter or leave the pool.
    """
    value = _hud_finite(value)
    step = _hud_finite(step)
    if step <= 0. or count < 0:
        return []
    anchor = int(math.floor(value / step))
    rows = []
    for index in range(anchor - count, anchor + count + 2):
        mark = index * step
        offset = (mark - value) / step
        if abs(offset) <= count:
            rows.append((offset, mark))
    return rows


def _hud_tape_colour(y):
    fade = _hud_clamp((HUD_TAPE_HALF_HEIGHT - abs(y)) / HUD_TAPE_EDGE_FADE, 0., 1.)
    return HUD_DIM[:3] + (int(round(HUD_DIM[3] * fade)),)


def _hud_tape_layout(value, step, subdivisions, x, name):
    rows = []
    for offset, mark in hud_tape_rows(value, step):
        y = offset * HUD_TAPE_SPACING
        if abs(y) < HUD_TAPE_CENTRE_GAP:
            continue
        text = '%4d --' % round(mark) if name == 'speed' else '-- %4d' % round(mark)
        rows.append(dict(text=text, x=x, y=y, font=HUD_SMALL,
                         colour=_hud_tape_colour(y), part=name + '_major', value=mark))
    minor_step = step / subdivisions
    tick_x = x + .085 if name == 'speed' else x - .085
    for offset, mark in hud_tape_rows(value, minor_step, HUD_TAPE_ROWS * subdivisions):
        if int(round(mark / minor_step)) % subdivisions == 0:
            continue
        y = offset * HUD_TAPE_SPACING / subdivisions
        if abs(y) < HUD_TAPE_CENTRE_GAP:
            continue
        rows.append(dict(text='-', x=tick_x, y=y, font=HUD_SMALL,
                         colour=_hud_tape_colour(y), part=name + '_minor', value=mark))
    rows.append(dict(text='>%4d<' % round(value), x=x, y=0., font=HUD_SMALL,
                     colour=HUD_BRIGHT, part=name + '_current', value=value))
    return rows


def hud_wrap_degrees(value):
    """HUD-only signed full-turn angle; preserve the sign at exactly 180.

    180 -> 180, 181 -> -179, 270 -> -90, 360 -> 0. The inverse and
    repeated turns follow the same rule without changing flight integration.
    """
    angle = math.fmod(_hud_finite(value), 360.)
    if angle > 180.:
        angle -= 360.
    elif angle < -180.:
        angle += 360.
    return 0. if angle == 0. else angle


def hud_angle_label(value):
    label = '%+.1f' % hud_wrap_degrees(value)
    return '+0.0' if label == '-0.0' else label


def hud_pitch_offset(pitch_degrees):
    """Nose up moves the horizon down; a complete turn restores its centre."""
    return _hud_clamp(-hud_wrap_degrees(pitch_degrees) * HUD_PITCH_SPACING, -.34, .34)


def hud_bank_x(roll_degrees):
    return HUD_BANK_HALF_WIDTH * hud_wrap_degrees(roll_degrees) / 180.


def hud_attitude_degrees(orientation, pitch_degrees=0., roll_degrees=0.):
    """Actual body attitude relative to world up, independent of input history.

    Body X points right, Y up, Z forward. A nose-up rotation has negative
    quaternion X; a right bank has negative Z. Quaternion sign and scale do
    not change the instrument. At vertical pitch, bank is undefined and uses
    zero for that frame; returning to level immediately restores world-up bank.
    """
    try:
        values = tuple(_hud_finite(value, None) for value in orientation)
        if len(values) != 4 or None in values:
            raise ValueError('invalid attitude quaternion')
        scale = max(abs(value) for value in values)
        if scale == 0.:
            raise ValueError('zero attitude quaternion')
        values = tuple(value / scale for value in values)
        norm = math.sqrt(sum(value * value for value in values))
        w, x, y, z = tuple(value / norm for value in values)
        forward_y = _hud_clamp(2. * (y*z - w*x), -1., 1.)
        right_y = 2. * (x*y + w*z)
        up_y = 1. - 2. * (x*x + z*z)
        pitch = math.degrees(math.asin(forward_y))
        roll = math.degrees(math.atan2(-right_y, up_y)) if math.hypot(right_y, up_y) > 1.e-10 else 0.
        return (0. if abs(pitch) < 1.e-8 else pitch,
                0. if abs(roll) < 1.e-8 else hud_wrap_degrees(roll))
    except (TypeError, ValueError, OverflowError):
        return hud_wrap_degrees(pitch_degrees), hud_wrap_degrees(roll_degrees)


def hud_ladder_rows(pitch_degrees):
    """Visible pitch marks follow actual attitude instead of a fixed +/-15 set."""
    pitch = hud_wrap_degrees(pitch_degrees)
    rows = []
    for offset, mark in hud_tape_rows(pitch, HUD_PITCH_STEP_DEGREES, HUD_LADDER_ROWS):
        y = offset * HUD_PITCH_STEP_DEGREES * HUD_PITCH_SPACING
        if mark and abs(mark) <= 90. and abs(y) >= .025:
            rows.append((mark, y))
    return rows


def hud_status(state):
    """Keep the aiming diagnostics that the legacy readout carried."""
    try:
        if getattr(state, '_j5LockTargetID', None) is not None:
            return 'LOCK %s %s ERR %.2fdeg' % (
                state._j5LockTargetID, getattr(state, '_j5AimStatus', 'lock'),
                getattr(state, '_j5LockErrorDegrees', 0.))
        if getattr(state, '_j5SniperFollow', False):
            return 'SCOPE %s ERR %.2fdeg' % (
                getattr(state, '_j5AimStatus', 'sniper'), getattr(state, '_j5LockErrorDegrees', 0.))
        if getattr(state, '_j5AimStatus', None) is not None:
            return 'AIM %s %.1fdeg' % (state._j5AimStatus, getattr(state, '_j5AimTrimDegrees', 0.))
    except (AttributeError, TypeError, ValueError):
        pass
    return ''


def hud_snapshot(state):
    """Read only already-published flight state; no physics or entity access."""
    return dict(speed_kmh=_hud_finite(getattr(state, 'speed', 0.)) * 3.6,
                altitude_m=_hud_finite(getattr(getattr(state, 'position', None), 'y', 0.)),
                agl_m=getattr(state, '_j5AGL', None),
                orientation=getattr(state, '_j5Orientation', None),
                pitch_degrees=hud_wrap_degrees(getattr(state, '_j5PitchDegrees', None)),
                roll_degrees=hud_wrap_degrees(getattr(state, '_j5RollDegrees', None)),
                throttle=getattr(state, _SLOT, 0.),
                air_brake=bool(getattr(state, '_j5AirBrake', False)),
                low_speed_sink=bool(getattr(state, '_j5LowSpeedSink', False)),
                vspeed=getattr(state, 'vSpeed', 0.),
                adaptive=getattr(state, '_j5AdaptiveRates', False),
                rate_pitch=getattr(state, '_j5PitchRateDegrees', 0.),
                rate_roll=getattr(state, '_j5RollRateDegrees', 0.),
                status=hud_status(state))


def hud_oil_rows(throttle):
    value = _hud_clamp(_hud_finite(throttle), 0., 1.)
    percent = value * 100.
    rows = []
    for index in range(HUD_OIL_SEGMENTS):
        y = -HUD_OIL_HALF_HEIGHT + (index + .5) * (2. * HUD_OIL_HALF_HEIGHT / HUD_OIL_SEGMENTS)
        rows.append(dict(text='|', x=HUD_OIL_X, y=y, font=HUD_SMALL,
                         colour=HUD_DIM, part='oil_background', segment=index, value=percent))
        if index < int(math.ceil(value * HUD_OIL_SEGMENTS)):
            rows.append(dict(text='=', x=HUD_OIL_X, y=y, font=HUD_SMALL,
                             colour=HUD_BRIGHT, part='oil_fill', segment=index, value=percent))
    rows.append(dict(text='%.0f%%' % percent, x=HUD_OIL_X, y=-.34, font=HUD_SMALL,
                     colour=HUD_BRIGHT, part='oil_value', value=percent))
    return rows


def hud_layout(data):
    """Pure element list: text, clip-space position, font and colour."""
    speed = _hud_finite(data.get('speed_kmh'))
    altitude = _hud_finite(data.get('altitude_m'))
    pitch = hud_wrap_degrees(data.get('pitch_degrees'))
    roll = hud_wrap_degrees(data.get('roll_degrees'))
    actual_pitch, actual_roll = hud_attitude_degrees(data.get('orientation'), pitch, roll)
    rows = _hud_tape_layout(speed, HUD_SPEED_STEP_KMH, HUD_SPEED_SUBDIVISIONS,
                            HUD_SPEED_X, 'speed')
    rows.extend(_hud_tape_layout(altitude, HUD_ALT_STEP_M, HUD_ALT_SUBDIVISIONS,
                                 HUD_ALT_X, 'altitude'))
    rows.append(dict(text='SPD K/H', x=HUD_SPEED_X, y=.44, font=HUD_SMALL, colour=HUD_DIM))
    rows.append(dict(text='ALT   M', x=HUD_ALT_X, y=.44, font=HUD_SMALL, colour=HUD_DIM))
    for offset in (-2, -1, 0, 1, 2):
        rows.append(dict(text='|', x=HUD_SPEED_X + .085, y=offset * HUD_TAPE_SPACING,
                         font=HUD_SMALL, colour=HUD_DIM))
        rows.append(dict(text='|', x=HUD_ALT_X - .085, y=offset * HUD_TAPE_SPACING,
                         font=HUD_SMALL, colour=HUD_DIM))
    for index in range(HUD_HORIZON_POINTS):
        x = (2. * index / (HUD_HORIZON_POINTS - 1) - 1.) * HUD_HORIZON_HALF_WIDTH
        rows.append(dict(text='-', x=x, y=hud_pitch_offset(actual_pitch), font=HUD_SMALL,
                         colour=HUD_DIM, roll_geometry=True, roll_degrees=actual_roll,
                         horizon_segment=True, part='attitude_horizon' if index == HUD_HORIZON_POINTS // 2 else 'attitude_horizon_segment'))
    for mark, y in hud_ladder_rows(actual_pitch):
        rows.append(dict(text='--%+d--' % mark, x=0., y=y, font=HUD_SMALL, colour=HUD_DIM, part='attitude_ladder', value=mark, roll_geometry=True, roll_degrees=actual_roll))
    for angle in HUD_BANK_MARKS:
        rows.append(dict(text='|', x=hud_bank_x(angle), y=.30, font=HUD_SMALL, colour=HUD_DIM))
    rows.append(dict(text='v', x=hud_bank_x(actual_roll), y=.265, font=HUD_SMALL, colour=HUD_WARN, part='attitude_bank', value=actual_roll))
    rows.append(dict(text='--o--', x=0., y=0., font=HUD_SMALL, colour=HUD_BRIGHT))
    rows.extend(hud_oil_rows(data.get('throttle')))
    agl = data.get('agl_m')
    rows.append(dict(text='PITCH %s  ROLL %s' % (hud_angle_label(actual_pitch), hud_angle_label(actual_roll)),
                     x=0., y=-.42, font=HUD_SMALL, colour=HUD_BRIGHT, part='flight_readout',
                     pitch_value=actual_pitch, roll_value=actual_roll))
    rows.append(dict(text='THR %+.0f%%  VS %+.1f' % (_hud_finite(data.get('throttle')) * 100.,
                                                      _hud_finite(data.get('vspeed'))),
                     x=0., y=-.49, font=HUD_SMALL, colour=HUD_DIM, part='flight_vertical'))
    rows.append(dict(text=('AGL %.0fm' % _hud_finite(agl)) if agl is not None else 'AGL --',
                     x=0., y=-.55, font=HUD_SMALL, colour=HUD_DIM, part='flight_agl'))
    flags = '  '.join(label for enabled, label in ((data.get('air_brake'), 'AIR BRAKE'),
                                                  (data.get('low_speed_sink'), 'LOW SPD')) if enabled)
    if flags:
        rows.append(dict(text=flags, x=0., y=-.61, font=HUD_SMALL, colour=HUD_WARN, part='flight_flags'))
    if data.get('adaptive'):
        rows.append(dict(text='RATE P %.1f R %.1f deg/s' % (_hud_finite(data.get('rate_pitch')),
                                                            _hud_finite(data.get('rate_roll'))),
                         x=0., y=-.67, font=HUD_SMALL, colour=HUD_DIM, part='flight_rates'))
    if data.get('status'):
        rows.append(dict(text=str(data['status'])[:38], x=0., y=-.73,
                         font=HUD_SMALL, colour=HUD_WARN, part='flight_status'))
    rows.append(dict(text='SPACE/CTRL THR   S/W PITCH',
                     x=0., y=-.80, font=HUD_SMALL, colour=HUD_DIM, part='control_hint'))
    rows.append(dict(text='A/D ROLL   Q/E YAW',
                     x=0., y=-.86, font=HUD_SMALL, colour=HUD_DIM, part='control_hint'))
    return rows


def _hud_node(index):
    import GUI
    while len(_hud_nodes) <= index:
        node = GUI.Text('')
        node.font = HUD_SMALL
        node.colour = HUD_DIM
        node.position = (0., 0., .1)
        node.visible = False
        GUI.addRoot(node)
        _hud_nodes.append(node)
        _hud_node_states.append(None)
    return _hud_nodes[index]


def _hud_hide():
    for node in _hud_nodes:
        node.visible = False


def hud_project_attitude_rows(rows, width=1920., height=1080.):
    """Project actual-bank geometry in pixel space; keep reticle/tapes fixed."""
    width = _hud_finite(width, 1920.)
    height = _hud_finite(height, 1080.)
    width = width if width > 0. else 1920.
    height = height if height > 0. else 1080.
    aspect = width / height
    result = []
    for row in rows:
        if not row.get('roll_geometry'):
            result.append(row)
            continue
        angle = math.radians(hud_wrap_degrees(row.get('roll_degrees')))
        sine, cosine = math.sin(angle), math.cos(angle)
        x = row['x'] * cosine - row['y'] * sine / aspect
        y = row['x'] * sine * aspect + row['y'] * cosine
        if abs(x) > .31 or abs(y) > .34:
            continue
        projected = dict(row, x=x, y=y)
        if row.get('horizon_segment'):
            projected['text'] = ('-' if abs(sine) < .3826834324 else
                                 '|' if abs(cosine) < .3826834324 else
                                 '/' if sine * cosine >= 0. else '\\')
        result.append(projected)
    return result


def hud_outline_rows(rows, width=1920., height=1080.):
    """Four dark diagonal strokes behind every foreground text/tick element."""
    width = _hud_finite(width, 1920.)
    height = _hud_finite(height, 1080.)
    width = width if width > 0. else 1920.
    height = height if height > 0. else 1080.
    rows = hud_project_attitude_rows(rows, width, height)
    dx, dy = 2. * HUD_OUTLINE_PIXELS / width, 2. * HUD_OUTLINE_PIXELS / height
    result = []
    for row in rows:
        for ox, oy in HUD_OUTLINE_OFFSETS:
            shadow = dict(row)
            shadow.update(x=row['x'] + ox*dx, y=row['y'] + oy*dy,
                          z=.11, colour=(0, 0, 0, row['colour'][3]), outline=True)
            result.append(shadow)
    for row in rows:
        face = dict(row)
        face.update(z=.1, outline=False)
        result.append(face)
    return result


def _hud_render(rows):
    global _hud_rendered
    import GUI
    try:
        width, height = GUI.screenResolution()
    except (AttributeError, TypeError, ValueError, RuntimeError):
        width, height = 1920., 1080.
    rows = hud_outline_rows(rows, width, height)
    for index, row in enumerate(rows):
        node = _hud_node(index)
        position = (row['x'], row['y'], row['z'])
        current = (row['text'], row['font'], row['colour'], position)
        previous = _hud_node_states[index]
        if previous is None or previous[0] != current[0]:
            node.text = current[0]
        if previous is None or previous[1] != current[1]:
            node.font = current[1]
        if previous is None or previous[2] != current[2]:
            node.colour = current[2]
        if previous is None or previous[3] != current[3]:
            node.position = current[3]
        if not node.visible:
            node.visible = True
        _hud_node_states[index] = current
    for node in _hud_nodes[len(rows):]:
        node.visible = False
    if not _hud_rendered:
        _hud_rendered = True
        print('[J5] scrolling HUD rendered: actual quaternion attitude; dark outlined elements; nodes=%d' % len(rows))


def _hud_tick():
    global _hud_callback, _hud_failed
    from gui.mods.offhangar2 import battle, drive
    try:
        state = player_state(drive)
        vehicle = BigWorld.entity(state.vehicleID) if state is not None else None
        if (state is not None and vehicle is not None and drive._isAlive(vehicle) and
                battle.isInBattle()):
            _hud_render(hud_layout(hud_snapshot(state)))
        else:
            _hud_hide()
    except Exception as exc:
        if not _hud_failed:
            _hud_failed = True
            print('[J5] gunsight HUD failed:', exc)
        _hud_hide()
    _hud_callback = BigWorld.callback(HUD_INTERVAL, _hud_tick)


def init():
    global _installed
    if _installed:
        return
    from gui.mods.offhangar2 import battle, drive, hooks, physics_controls
    from gui.mods.offhangar2.simulation import cruise, runtime
    # The client does not guarantee alphabetical init order across PKG/loose
    # modules. Both native installers are idempotent: establish dependencies
    # before wrapping their final call sites.
    runtime.install()
    physics_controls.install()

    @hooks.override(drive, '_step')
    def step(original, state, dt):
        if not matches(state):
            return original(state, dt)
        vehicle = BigWorld.entity(state.vehicleID)
        alive = vehicle is not None and drive._isAlive(vehicle)
        if not alive or not battle.isInBattle() or not battle.arenaLive():
            setattr(state, _SLOT, 0.)
            reset_throttle_hold(state)
            state._j5AirBrake = False
            state._j5LowSpeedSink = False
            state._j5CtrlHeld = bool(key('KEY_LCONTROL') or key('KEY_RCONTROL'))
            state.movementDir = 0
            return original(state, dt)
        value = update_controls(state, key('KEY_SPACE'), key('KEY_LCONTROL') or key('KEY_RCONTROL'),
                                dt, False, input_ready(BigWorld.player()))
        # Only longitudinal input is replaced. Native collision, gravity, wheels,
        # ground steering and suspension still run in the existing rigid solver.
        state.movementDir = 1 if value > 0. else -1 if value < 0. else 0
        return original(state, dt)

    @hooks.override(drive, '_wgSpeedYaw')
    def legacy_engine(original, state, vehicle, dt):
        if not matches(state):
            return original(state, vehicle, dt)
        data = state.wgData
        old_limit = drive.config.BATTLE_DRIVE_ABS_SPEED_LIMIT
        forward, backward = state.fwdLimit, state.bkwdLimit
        try:
            state.wgData = dict(data)
            state.wgData['smplPower'] = TEST_POWER_HP * abs(getattr(state, _SLOT, 0.))
            state.fwdLimit, state.bkwdLimit = FORWARD_KMH / 3.6, REVERSE_KMH / 3.6
            # This is a synchronous main-thread physics call. Restore the
            # shared absolute ceiling before any other vehicle is processed.
            drive.config.BATTLE_DRIVE_ABS_SPEED_LIMIT = max(old_limit, state.fwdLimit)
            if not getattr(state, '_j5LegacySpeedLogged', False):
                state._j5LegacySpeedLogged = True
                print('[J5] ACTIVE legacy propulsion: forward=%.5f km/h reverse=%.2f km/h maxPower=%.0f hp; scoped absolute cap removed' % (FORWARD_KMH, REVERSE_KMH, TEST_POWER_HP))
            result = original(state, vehicle, dt)
            state.speed = max(-REVERSE_KMH / 3.6, min(FORWARD_KMH / 3.6, state.speed))
            return result
        finally:
            state.wgData = data
            state.fwdLimit, state.bkwdLimit = forward, backward
            drive.config.BATTLE_DRIVE_ABS_SPEED_LIMIT = old_limit

    @hooks.override(cruise, 'step')
    def engine(original, body, dt, world, movement, turn, fraction):
        vehicle = getattr(world, 'vehicle', None)
        state = drive._states.get(getattr(vehicle, 'id', None))
        if not matches(state):
            return original(body, dt, world, movement, turn, fraction)
        power = body.power
        forward, backward = body.forward, body.backward
        try:
            body.forward, body.backward = FORWARD_KMH / 3.6, REVERSE_KMH / 3.6
            body.power = TEST_POWER_HP * 735.5 * abs(getattr(state, _SLOT, 0.))
            # Percentage is engine output, not a speed command; retain native
            # drag, traction, forward/reverse gearing, stopping and momentum.
            return original(body, dt, world, movement, turn, 1.)
        finally:
            body.power = power
            body.forward, body.backward = forward, backward

    @hooks.override(physics_controls, '_handbrake')
    def handbrake(original, state, vehicle):
        if matches(state):
            return False
        return original(state, vehicle)

    import Avatar
    @hooks.override(Avatar.PlayerAvatar, 'handleKey')
    def handle_key(original, avatar, isDown, code, mods):
        state = player_state(drive)
        throttle_keys = tuple(getattr(Keys, k, -1) for k in ('KEY_SPACE', 'KEY_LCONTROL', 'KEY_RCONTROL'))
        if state is not None and battle.isInBattle() and input_ready(avatar) and code in throttle_keys:
            return True
        return original(avatar, isDown, code, mods)

    _installed = True
    _hud_tick()
    print('[J5] central HUD installed: oil bar beside speed; pitch/roll below horizon; old left sidebar removed; outer sides clear')
    print('[J5] roll recovery HUD installed: actual bank numeric and pointer; signed180 scale; aspect-correct rotating horizon and ladder; no accumulated roll display')
    print('[J5] actual attitude HUD installed: quaternion world-up; dynamic pitch ladder; all elements dark outline 1.25px; cached GUI pool')
    print('[J5] HUD angle wrap installed: pitch/roll signed180; exact half-turn retained; full-turn zero; physics unchanged')
    print('[J5] scrolling HUD installed: speed=20km/h minor=5km/h altitude=100m minor=20m; fixed current windows; continuous offsets; refresh=30Hz')
    if THROTTLE_HOLD_RAMP_ENABLED:
        print('[J5] held throttle installed: initial=5pp/s acceleration=20pp/s2 cap=35pp/s after1.5s; full=3.5s; release/reverse/input loss resets ramp')
    else:
        print('[J5] percentage throttle installed: SPACE +10pp/s CTRL -10pp/s, range -10..100%, released hold; ground physics retained')


def fini():
    global _hud_callback
    if _hud_callback is not None:
        BigWorld.cancelCallback(_hud_callback)
        _hud_callback = None
    while _hud_nodes:
        node = _hud_nodes.pop()
        _hud_node_states.pop()
        try:
            import GUI
            GUI.delRoot(node)
        except (ImportError, AttributeError, RuntimeError):
            pass
