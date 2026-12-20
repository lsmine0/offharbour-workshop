"""J-5 native Wwise jet loops, camera mix and percentage-throttle pitch."""
from __future__ import print_function
import math
import BigWorld

SPINUP = 6.
START_LEAD = 6.
STEP = .05
_installed = False
_callback = None
_voice = None
_failed_vehicle = None


def pitch_ratio(throttle):
    return 1. + .5 * max(0., min(1., float(throttle)))


def bass_gains(throttle):
    t = max(0., min(1., float(throttle)))
    return max(0., (t-.5)/.5), max(0., (t-.9)/.1)


def startup_ratio(elapsed):
    return max(0., min(1., float(elapsed) / SPINUP))


def pitch_cents(ratio):
    # Wwise pitch is expressed in cents; silence at zero avoids log(0).
    return 1200. * math.log(max(.015625, float(ratio)), 2.)


def is_sniper(avatar):
    return getattr(getattr(avatar, 'inputHandler', None), 'ctrlModeName', None) in ('sniper', 'dualgun', 'twinGun')


def is_j5(vehicle):
    desc = getattr(vehicle, 'typeDescriptor', None)
    return getattr(getattr(desc, 'type', None), 'name', '') in ('china:Ch_J5Ground', 'Ch_J5Ground')


class JetVoice(object):
    def __init__(self, vehicle_id):
        import SoundGroups
        self.vehicle_id = vehicle_id
        self.started = BigWorld.time()
        self.last = self.started
        self.camera_mix = 0.
        self.sounds = []
        self.last_camera = None
        try:
            for event in ('j5_jet_external', 'j5_jet_sniper'):
                sound = SoundGroups.g_instance.getSound2D(event)
                self.sounds.append(sound)
                sound.setRTPC('j5_jet_pitch', -7200.)
                sound.setRTPC('j5_jet_external_gain' if event == 'j5_jet_external' else 'j5_jet_sniper_gain', 0.)
                if event == 'j5_jet_external':
                    sound.setRTPC('j5_jet_bass_gain', 0.)
                    sound.setRTPC('j5_jet_sub_gain', 0.)
                    sound.setRTPC('j5_jet_rumble_gain', 0.)
                result = sound.play()
                if result is not True:
                    raise RuntimeError('Wwise play failed: ' + event)
                print('[J5] jet Wwise event=%s play=%r' % (event, result))
        except Exception:
            self.close()
            raise

    def pump(self, throttle, sniper):
        now = BigWorld.time()
        dt = max(0., min(.25, now-self.last))
        self.last = now
        startup = startup_ratio(now-self.started)
        ratio = startup * pitch_ratio(throttle)
        target = 1. if sniper else 0.
        delta = min(dt/.15, abs(target-self.camera_mix))
        self.camera_mix += delta if target > self.camera_mix else -delta
        # Ratio zero is represented by silence; native Wwise is clamped to its
        # finite -7200-cent floor until the rising ramp reaches 1/64 speed.
        gain = startup if ratio >= 1./64. else 0.
        for sound, mix, gain_rtpc in zip(self.sounds, (1.-self.camera_mix, self.camera_mix), ('j5_jet_external_gain', 'j5_jet_sniper_gain')):
            sound.setRTPC('j5_jet_pitch', pitch_cents(ratio))
            tone_gain = 1.-.2*bass_gains(throttle)[0] if gain_rtpc == 'j5_jet_external_gain' else 1.
            sound.setRTPC(gain_rtpc, max(0., min(1., gain*mix*tone_gain)))
        low, sub = bass_gains(throttle)
        external = gain*(1.-self.camera_mix)
        self.sounds[0].setRTPC('j5_jet_bass_gain', low*external)
        self.sounds[0].setRTPC('j5_jet_sub_gain', sub*external)
        self.sounds[0].setRTPC('j5_jet_rumble_gain', low*external)
        if sniper != self.last_camera:
            self.last_camera = sniper
            print('[J5] jet view=%s throttle=%.1f%% target_ratio=%.4f' % ('sniper/JET_DIST' if sniper else 'external/front+rear+lift', throttle*100., pitch_ratio(throttle)))

    def close(self):
        for sound in self.sounds:
            try:
                sound.stop()
            except Exception:
                pass
        self.sounds = []


def _clear():
    global _voice
    voice, _voice = _voice, None
    if voice is not None:
        voice.close()


def _tick():
    global _callback, _voice, _failed_vehicle
    _callback = None
    try:
        from constants import ARENA_PERIOD
        from gui.mods.offhangar2 import drive
        avatar = BigWorld.player()
        vehicle_id = getattr(avatar, 'playerVehicleID', None)
        vehicle = BigWorld.entity(vehicle_id) if vehicle_id is not None else None
        arena = getattr(avatar, 'arena', None)
        period = getattr(arena, 'period', None)
        valid = vehicle is not None and is_j5(vehicle) and vehicle.isAlive() and period in (ARENA_PERIOD.PREBATTLE, ARENA_PERIOD.BATTLE)
        if not valid:
            _clear()
            _failed_vehicle = None
        else:
            end = getattr(arena, 'periodEndTime', 0.)
            due = period == ARENA_PERIOD.BATTLE or bool(end and 0. <= end-BigWorld.serverTime() <= START_LEAD)
            if _voice is not None and _voice.vehicle_id != vehicle_id:
                _clear()
            if due and _voice is None and _failed_vehicle != vehicle_id:
                try:
                    _voice = JetVoice(vehicle_id)
                    print('[J5] jet startup frequency ramp: %.1fs 0->1, throttle0..100%% ratio1->1.5' % SPINUP)
                except Exception as exc:
                    _failed_vehicle = vehicle_id
                    print('[J5] jet audio start error:', exc)
            if _voice is not None:
                motion = drive._states.get(vehicle_id)
                name = getattr(getattr(getattr(motion, 'descriptor', None), 'type', None), 'name', '')
                matching = bool(motion is not None and getattr(motion, 'isPlayer', False) and getattr(motion, 'vehicleID', None) == vehicle_id and name in ('china:Ch_J5Ground', 'Ch_J5Ground'))
                output = getattr(motion, '_j5Throttle', 0.) if matching and period == ARENA_PERIOD.BATTLE else 0.
                _voice.pump(output, is_sniper(avatar))
    except Exception as exc:
        _clear()
        print('[J5] jet audio interrupted:', exc)
    _callback = BigWorld.callback(STEP, _tick)


def init():
    global _installed, _callback
    if _installed:
        return
    from gui.mods.offhangar2 import hooks, spawn
    @hooks.override(spawn, 'engineEvents')
    def engine_events(original, vehicle):
        if is_j5(vehicle) and vehicle.id == getattr(BigWorld.player(), 'playerVehicleID', None):
            return None, None
        return original(vehicle)
    from vehicle_systems import model_assembler
    class JetAuditionQueue(object):
        def __init__(self, wrapped):
            self.wrapped = wrapped
        def __getattr__(self, name):
            return getattr(self.wrapped, name)
        def createComponent(self, *args, **kwargs):
            if len(args) == 5 and args[1] is model_assembler.Vehicular.VehicleAudition:
                data = args[4]
                if isinstance(data, tuple) and len(data) >= 8:
                    args = args[:4] + (data[:3] + (('z10_hunter_stock_silent',)*2,) + data[4:],)
            return self.wrapped.createComponent(*args, **kwargs)
    @hooks.override(model_assembler, 'assembleVehicleAudition')
    def assemble_audition(original, isPlayer, appearance, queue):
        if isPlayer and is_j5(appearance):
            queue = JetAuditionQueue(queue)
        return original(isPlayer, appearance, queue)
    _installed = True
    _callback = BigWorld.callback(STEP, _tick)
    print('[J5] jet audio installed: native Wwise; sniper=JET_DIST external=front+rear+lift; startup6s throttle ratio=1+0.5*t')


def fini():
    global _callback
    if _callback is not None:
        BigWorld.cancelCallback(_callback)
        _callback = None
    _clear()
