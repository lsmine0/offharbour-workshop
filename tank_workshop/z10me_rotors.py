"""Ground-only Z-10ME battlefield rotor and Hunter audio controller."""
from __future__ import print_function
import math
import random
import BigWorld
import Math

STEP = 1.0 / 30
START_LEAD = 5.0
SPINUP = 4.0
NODES = (('HP_z10_main_rotor', 0, 3.6), ('HP_z10_tail_rotor', 1, -7.4))
_slots = {}
_installed = False
_audio = None
_wind_logged = False
_dust_loaded_logged = False
_DUST_LIMIT = 20.
DUST_AGL = 20.
DUST_ENABLED = True
_DUST_ASSET = 'particles/Tank/movement/sand/dust_large.eff'
_DUST_RADIUS = 30.
_DUST_COUNT = 160
_DUST_RIM = 44
_DUST_FADE_IN = 2.5
_DUST_FADE_OUT = 2.0


def _smooth01(value):
    t = max(0., min(1., value))
    return t * t * (3. - 2. * t)


class _Puff(object):
    __slots__ = ('radius', 'angle', 'rim', 'emitter', 'recycled')

    def __init__(self, radius, angle, rim):
        self.radius = radius
        self.angle = angle
        self.rim = rim
        self.emitter = None
        self.recycled = False


class _DustField(object):
    """Radial downwash: puffs spawn near the hull, drift outward, die at the rim."""

    def __init__(self):
        self.puffs = []
        for i in range(_DUST_COUNT):
            rim = i < _DUST_RIM
            if rim:
                self.puffs.append(_Puff(random.uniform(_DUST_RADIUS * .85, max(_DUST_RADIUS * .85, _DUST_RADIUS - .5)),
                                        random.uniform(0., 2. * math.pi), True))
            else:
                self.puffs.append(_Puff(random.uniform(.8, _DUST_RADIUS),
                                        random.uniform(0., 2. * math.pi), False))

    def drift(self, dt, strength):
        for puff in self.puffs:
            if puff.rim:
                puff.radius += random.uniform(-.6, .6) * dt
                puff.radius = min(_DUST_RADIUS - .4, max(_DUST_RADIUS * .85, puff.radius))
                puff.angle += .05 * dt
                continue
            speed = (2.2 + 6.8 * strength) * (1. - .55 * puff.radius / _DUST_RADIUS)
            puff.radius += max(.05, speed) * dt
            puff.angle += (.18 + .42 * strength) * dt
            puff.recycled = puff.radius >= _DUST_RADIUS
            if puff.recycled:
                puff.radius = random.uniform(.8, 2.)
                puff.angle = random.uniform(0., 2. * math.pi)

    def scale(self, puff):
        size = 1.4 + 1.6 * (puff.radius / _DUST_RADIUS) ** .8
        if puff.rim:
            return size
        return size * _smooth01((puff.radius - 2.) / 4.) * _smooth01((_DUST_RADIUS - puff.radius) / 4.)


class _DustEmitter(object):
    def __init__(self, avatar, position):
        from helpers import newFakeModel
        from helpers.PixieBG import PixieBG
        self.avatar = avatar
        self.model = newFakeModel()
        self.model.position = position
        self.node = self.model.node('')
        self.attached = None
        self.effect = None
        self.bucket = 8
        avatar.addModel(self.model)
        try:
            self.effect = PixieBG(_DUST_ASSET, self._loaded)
        except Exception:
            self.close()
            raise

    def _loaded(self, effect):
        global _dust_loaded_logged
        if self.model is None:
            return
        try:
            self.node.attach(effect.pixie)
            self.attached = effect.pixie
            self._apply_scale(effect)
            if not _dust_loaded_logged:
                _dust_loaded_logged = True
                print('[Z10ME] native ground dust attached:', _DUST_ASSET)
        except Exception as exc:
            print('[Z10ME] ground dust attachment failed:', exc)

    def _apply_scale(self, effect):
        try:
            effect.scale(self.bucket / 8.)
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass  # Keep native-size dust visible if scaling is rejected.

    def place(self, position, scale):
        if self.model is not None:
            self.model.position = position
        bucket = int(scale * 8.)
        if bucket != self.bucket:
            self.bucket = bucket
            if self.effect is not None:
                self._apply_scale(self.effect)

    def recycle(self):
        if self.attached is not None:
            self.attached.clear()

    def close(self):
        model, self.model = self.model, None
        if model is None:
            return
        try:
            if self.attached is not None:
                self.node.detach(self.attached)
        finally:
            try:
                if self.effect is not None:
                    self.effect.destroy(True)
            finally:
                self.avatar.delModel(model)
                self.effect = self.attached = self.node = None


def _dust_ground(space, pos, dx, dz):
    x, z = pos.x + dx, pos.z + dz
    a = Math.Vector3(x, pos.y + .15, z)
    b = Math.Vector3(x, pos.y - _DUST_LIMIT, z)
    hit = BigWorld.wg_collideSegment(space, a, b, 3)
    point = getattr(hit, 'closestPoint', None)
    if point is not None and -.15 <= pos.y - point.y < _DUST_LIMIT:
        return Math.Vector3(x, point.y + .15, z)
    return None


def _update_dust(avatar, state, motion, active, now):
    global _wind_logged
    if not DUST_ENABLED:
        if state.get('dustField') is not None:
            _clear_dust(state)
        return
    if active and not _wind_logged:
        _wind_logged = True
        import Pixie
        print('[Z10ME] native wind bindings:', [(m.__name__, [n for n in dir(m)
              if any(k in n.lower() for k in ('wind', 'flora', 'speedtree'))])
              for m in (BigWorld, Pixie)])
    if now < state.get('dustAt', 0.):
        return
    previous = state.get('dustLast', now)
    state['dustLast'] = now
    state['dustAt'] = now + .1
    dt = min(.25, max(0., now - previous))
    field = state.get('dustField')
    pos = motion.position if active else None
    center = _dust_ground(motion.spaceID, pos, 0., 0.) if pos is not None else None
    visible = center is not None
    if field is None:
        if not visible:
            return
        field = state['dustField'] = _DustField()
        state['dustBlend'] = 0.
    blend = state['dustBlend']
    blend += dt / _DUST_FADE_IN if visible else -dt / _DUST_FADE_OUT
    state['dustBlend'] = max(0., min(1., blend))
    if not visible and blend <= 0.:
        _clear_dust(state)
        return
    envelope = _smooth01(blend)
    if not visible:
        for puff in field.puffs:
            if puff.emitter is not None:
                puff.emitter.place(puff.emitter.model.position, envelope * field.scale(puff))
        return
    agl = pos.y - center.y + .15
    strength = max(0., min(1., 1. - agl / DUST_AGL))
    field.drift(dt, strength)
    live = 0
    for puff in field.puffs:
        point = _dust_ground(motion.spaceID, pos,
                             puff.radius * math.cos(puff.angle),
                             puff.radius * math.sin(puff.angle))
        if point is None:
            if puff.emitter is not None:
                puff.emitter.close()
                puff.emitter = None
            continue
        live += 1
        if puff.emitter is None:
            puff.emitter = _DustEmitter(avatar, point)
        elif puff.recycled:
            puff.emitter.recycle()
        puff.emitter.place(point, envelope * field.scale(puff))
    if live and not state.get('dustLogged'):
        state['dustLogged'] = True
        print('[Z10ME] rotor dust field active: agl=%.1f puffs=%d strength=%.2f' % (
            pos.y - center.y + .15, live, strength))


def _clear_dust(state):
    field = state.pop('dustField', None)
    for puff in field.puffs if field is not None else ():
        emitter, puff.emitter = puff.emitter, None
        if emitter is None:
            continue
        try:
            emitter.close()
        except Exception as exc:
            print('[Z10ME] ground dust cleanup:', exc)


def _clear(key):
    state = _slots.pop(key, None)
    if state:
        _clear_dust(state)
        if state['callback'] is not None:
            BigWorld.cancelCallback(state['callback'])
        if state['voice'] is not None:
            state['voice'].close()


def _tick(vehicle, state):
    key = vehicle.id
    if _slots.get(key) is not state:
        return
    state['callback'] = None
    try:
        from constants import ARENA_PERIOD
        avatar = BigWorld.player()
        arena = getattr(avatar, 'arena', None)
        if arena is None or BigWorld.entity(key) is not vehicle or not vehicle.isAlive():
            _clear(key)
            return
        now = BigWorld.time()
        period = arena.period
        remaining = None
        if period == ARENA_PERIOD.PREBATTLE:
            end = getattr(arena, 'periodEndTime', 0.0)
            if end and end > 0.0:
                remaining = end - BigWorld.serverTime()
        due = period == ARENA_PERIOD.BATTLE or (
            remaining is not None and remaining <= START_LEAD)
        if due and state['start'] is None:
            state['start'] = state['last'] = now
            if _audio and key == getattr(avatar, 'playerVehicleID', None):
                try:
                    state['voice'] = _audio()
                    state['voice'].pump(1.0)
                    print('[Z10ME] Hunter audio started:', key)
                except Exception as exc:
                    print('[Z10ME] Hunter audio error:', exc)
            print('[Z10ME] battle rotor spin-up: %s (countdown=%s)' % (key, remaining))
        elif period not in (ARENA_PERIOD.PREBATTLE, ARENA_PERIOD.BATTLE) and state['start'] is not None:
            _update_dust(avatar, state, None, False, now)
            if state.get('dustField') is not None:
                state['callback'] = BigWorld.callback(STEP, lambda: _tick(vehicle, state))
            else:
                _clear(key)
            return
        if state['start'] is not None:
            model = getattr(getattr(vehicle, 'appearance', None), 'compoundModel', None)
            if model is not state['model']:
                state['model'], state['joints'] = model, None
            if model is not None and state['joints'] is None:
                try:
                    nodes = [model.node(name) for name, _, _ in NODES]
                    if all(n is not None for n in nodes):
                        state['joints'] = [(n, Math.Matrix(n.localMatrix)) for n in nodes]
                        print('[Z10ME] dual rotors mapped:', key)
                except (ValueError, AttributeError, KeyError, RuntimeError):
                    pass
            elapsed = max(0., now - state['start'])
            dt = min(.1, max(0., now - state['last']))
            state['last'] = now
            from gui.mods.offhangar2 import drive
            motion = drive._states.get(key)
            throttle = _audio_mode(motion) if period == ARENA_PERIOD.BATTLE else 0
            if key == getattr(avatar, 'playerVehicleID', None) and not state.get('dustFailed'):
                try:
                    source = motion if motion is not None else vehicle
                    _update_dust(avatar, state, source, due, now)
                except Exception as exc:
                    _clear_dust(state)
                    state['dustFailed'] = True
                    print('[Z10ME] ground dust interrupted:', exc)
            state['phase'] += min(1., elapsed / SPINUP) * dt
            if elapsed >= SPINUP and not state['steady']:
                state['steady'] = True
                print('[Z10ME] rotor normal speed:', key)
            for (_, axis, hz), (node, rest) in zip(NODES, state['joints'] or ()):
                angles = [0., 0., 0.]
                angles[axis] = state['phase'] * hz * 2. * math.pi % (2. * math.pi)
                matrix = Math.Matrix()
                matrix.setRotateYPR(tuple(angles))
                matrix.postMultiply(rest)
                node.localMatrix = matrix
            if state['voice'] is not None:
                try:
                    state['voice'].pump(throttle)
                except Exception as exc:
                    state['voice'].close()
                    state['voice'] = None
                    print('[Z10ME] Hunter audio interrupted:', exc)
        state['callback'] = BigWorld.callback(STEP, lambda: _tick(vehicle, state))
    except Exception as exc:
        _clear(key)
        print('[Z10ME] rotor driver stopped:', exc)


def _is_z10(vehicle):
    descriptor = getattr(vehicle, 'typeDescriptor', None)
    return getattr(getattr(descriptor, 'type', None), 'name', '') in ('china:Ch_Z10ME', 'Ch_Z10ME')


def steady(vehicleID):
    state = _slots.get(vehicleID)
    return bool(state and state['steady'])


def _audio_mode(motion):
    vertical = getattr(motion, 'z10VerticalAudioMode', None)
    if vertical is not None:
        return vertical
    direction = getattr(motion, 'movementDir', 0)
    return 1 if direction > 0 else -1 if direction < 0 else 0


class HunterVoice(object):
    def __init__(self):
        import SoundGroups
        self.sounds = SoundGroups.g_instance
        self.voices = []
        self.next = BigWorld.time() + SPINUP
        self.slot = 0
        self.mode = None
        self.pending = None
        self.pending_since = 0.
        self.retiring = ()
        self.retire_at = 0.
        self.play('z10_hunter_spinup')

    def play(self, name):
        sound = self.sounds.getSound2D(name)
        result = sound.play()
        print('[Z10ME] Hunter Wwise event=%s play=%r isPlaying=%r' % (name, result, sound.isPlaying))
        if result is not True:
            raise RuntimeError('Wwise play failed: ' + name)
        self.voices.append(sound)
        return sound

    def pump(self, throttle):
        now = BigWorld.time()
        if throttle != self.pending:
            self.pending, self.pending_since = throttle, now
        if self.retiring:
            if now < self.retire_at:
                return
            for v in self.retiring:
                if v.isPlaying:
                    v.stop()
            self.retiring = ()
        if self.mode is None and now < self.next:
            return
        change = self.mode is not None and throttle != self.mode and now - self.pending_since >= .10
        if not change and now < self.next:
            return
        mode = throttle if change or self.mode is None else self.mode
        self.voices = [v for v in self.voices if v.isPlaying]
        old = list(self.voices)
        self.play('z10_hunter_%s_%s' % (('reverse', 'steady', 'forward')[mode + 1], 'ab'[self.slot]))
        if change and old:
            self.retiring = old
            self.retire_at = now + .24
            print('[Z10ME] Hunter shift overlap=0.24s')
        self.mode = mode
        self.slot ^= 1
        self.next = now + 8.

    def close(self):
        for v in self.voices:
            v.stop()
        self.voices = []


def init():
    global _installed, _audio
    if _installed:
        return
    from gui.mods.offhangar2 import hooks, mechanics, spawn
    _audio = HunterVoice

    @hooks.override(spawn, 'engineEvents')
    def engine_events(original, vehicle):
        if _audio and _is_z10(vehicle) and (bool(getattr(vehicle, 'isPlayerVehicle', False)) or
                vehicle.id == getattr(BigWorld.player(), 'playerVehicleID', None)):
            return None, None
        return original(vehicle)

    from vehicle_systems import model_assembler

    class AuditionQueue(object):
        def __init__(self, wrapped):
            self.wrapped = wrapped

        def __getattr__(self, name):
            return getattr(self.wrapped, name)

        def createComponent(self, *args, **kwargs):
            if len(args) == 5 and args[1] is model_assembler.Vehicular.VehicleAudition:
                data = args[4]
                if isinstance(data, tuple) and len(data) >= 8:
                    silent = ('z10_hunter_stock_silent',) * 2
                    args = args[:4] + (data[:3] + (silent,) + data[4:],)
                    print('[Z10ME] native player engine event isolated; chassis event retained')
            return self.wrapped.createComponent(*args, **kwargs)

    @hooks.override(model_assembler, 'assembleVehicleAudition')
    def assemble_audition(original, isPlayer, appearance, queue):
        if isPlayer and _is_z10(appearance):
            queue = AuditionQueue(queue)
        return original(isPlayer, appearance, queue)

    @hooks.override(mechanics, 'onVehicleAppearanceReady')
    def battle_appearance(original, vehicle, *args, **kwargs):
        result = original(vehicle, *args, **kwargs)
        if _is_z10(vehicle) and vehicle.id not in _slots:
            state = dict(callback=None, joints=None, model=None, start=None,
                         last=None, phase=0., voice=None, steady=False)
            _slots[vehicle.id] = state
            state['callback'] = BigWorld.callback(0., lambda: _tick(vehicle, state))
        return result

    _installed = True
    print('[Z10ME] battle rotor hooks installed; Hunter backend=%s; flight disabled' % bool(_audio))


def fini():
    for key in list(_slots):
        _clear(key)
