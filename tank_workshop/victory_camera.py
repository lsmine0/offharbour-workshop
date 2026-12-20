"""camera_fix002: distance-only recovery, never wraps native camera frame."""
from pathlib import Path
import subprocess, json, hashlib
RUNTIME = r'''# Python2.7 -- Victory CAMERA_FIX002 distance-only; native frame untouched.
import BigWorld
import Keys
from constants import ARENA_PERIOD
from AvatarInputHandler import AvatarInputHandler
from AvatarInputHandler.DynamicCameras.ArcadeCamera import ArcadeCamera
from AvatarInputHandler.DynamicCameras.arcade_camera_helper import MinMax
_TAG = '[VICTORY-CAMERA-FIX002]'
_active = {}
_hooks = []
_context = None
_wanted = True
_down = False
_started = False
_callback = None
_failed = set()
_MISSING = object()

def _current():
    a = BigWorld.player()
    if a is None or getattr(a, 'arena', None) is None or a.arena.period != ARENA_PERIOD.BATTLE:
        return None
    h = getattr(a, 'inputHandler', None)
    if h is None or not getattr(h, 'isStarted', False):
        return None
    v = a.getVehicleAttached()
    if v is None or v.id != getattr(a, 'playerVehicleID', None) or not v.isAlive():
        return None
    if getattr(getattr(getattr(v, 'typeDescriptor', None), 'type', None), 'name', '') != 'uk:HMS_Victory':
        return None
    return (a, v.id, getattr(a, 'spaceID', None), h)

def _restore(camera, reason):
    saved = _active.pop(camera, None)
    if saved is None:
        return
    # Getter overrides now automatically return originals. Never assign _cfg/_userCfg.
    try:
        camera._distRange = saved['range']
        if getattr(camera, '_ArcadeCamera__aimingSystem', None) is not None:
            camera.setCameraDistance(saved['distance'])
    except Exception:
        import traceback
        traceback.print_exc()
    print('%s stock restored reason=%s' % (_TAG, reason))

def _restore_all(reason):
    for camera in list(_active):
        _restore(camera, reason)

def _sync():
    global _context, _wanted, _down
    context = _current()
    if context != _context:
        _restore_all('context-change')
        _failed.clear()
        _context, _wanted, _down = context, True, False
    return context

def _eligible(camera):
    if not _started or not _wanted:
        return False
    context = _context
    if context is None:
        return False
    h = context[3]
    return (getattr(h, 'ctrlModeName', None) == 'arcade' and
            getattr(getattr(h, 'ctrl', None), 'camera', None) is camera and
            not getattr(camera, '_ArcadeCamera__postmortemMode', False))

def _apply(camera):
    if camera in _active or camera in _failed or not _eligible(camera):
        return
    saved = dict(cfg=dict(camera._cfg), user=dict(camera._userCfg),
                 range=camera._distRange, distance=camera.getCameraDistance())
    saved['cfg']['distRange'] = MinMax(80., 300.)
    saved['cfg']['startDist'] = 170.
    saved['user']['startDist'] = 170.
    _active[camera] = saved
    try:
        camera._distRange = MinMax(80., 300.)
        camera.setCameraDistance(170.)
        print('%s native far ON distance=%.3f range=80..300 F8=stock native-frame=untouched' % (_TAG, camera.getCameraDistance()))
    except Exception:
        _failed.add(camera)
        import traceback
        traceback.print_exc()
        _restore(camera, 'apply-error-no-retry')

def _bind(cls, name, wrapper):
    own = cls.__dict__.get(name, _MISSING)
    _hooks.append((cls, name, own, wrapper))
    setattr(cls, name, wrapper)

def _install():
    # CameraWithSettings._cfg/_userCfg are inherited read-only properties backed
    # by shared class maps. Override only getters; originals pass through for
    # every camera not present in _active. No shared config maps are mutated.
    for name, key in (('_cfg', 'cfg'), ('_userCfg', 'user')):
        original = getattr(ArcadeCamera, name)
        def make_getter(prop, slot):
            def get(camera):
                saved = _active.get(camera)
                return saved[slot] if saved is not None else prop.fget(camera)
            return get
        replacement = property(make_getter(original, key), original.fset, original.fdel, original.__doc__)
        _bind(ArcadeCamera, name, replacement)

    original_disable = ArcadeCamera.disable
    def disable(camera, *args, **kwargs):
        try:
            _restore(camera, 'disable')
        except Exception:
            import traceback
            traceback.print_exc()
        return original_disable(camera, *args, **kwargs)
    _bind(ArcadeCamera, 'disable', disable)

    original_stop = AvatarInputHandler.stop
    def stop(h, *args, **kwargs):
        global _context, _down
        try:
            if _context is not None and _context[3] is h:
                _restore_all('stop')
                _context, _down = None, False
        except Exception:
            import traceback
            traceback.print_exc()
        return original_stop(h, *args, **kwargs)
    _bind(AvatarInputHandler, 'stop', stop)

    original_key = AvatarInputHandler.handleKeyEvent
    def key(h, event):
        global _down, _wanted
        if not _started:
            return original_key(h, event)
        try:
            import game
            isDown, keyCode, mods, repeated = game.convertKeyEvent(event)
            if keyCode != Keys.KEY_F8:
                return original_key(h, event)
            context = _sync()
            if context is None or context[3] is not h:
                return original_key(h, event)
            if not isDown:
                _down = False
                return True
            if _down or repeated:
                return True
            _down = True
            _wanted = not _wanted
            if not _wanted:
                _restore_all('F8')
            else:
                camera = getattr(getattr(h, 'ctrl', None), 'camera', None)
                if isinstance(camera, ArcadeCamera):
                    _apply(camera)
            return True
        except Exception:
            import traceback
            traceback.print_exc()
            return original_key(h, event)
    _bind(AvatarInputHandler, 'handleKeyEvent', key)

def _tick():
    global _callback
    _callback = None
    if not _started:
        return
    try:
        context = _sync()
        for camera in list(_active):
            if not _eligible(camera):
                _restore(camera, 'inactive-camera')
        if context is not None and _wanted:
            camera = getattr(getattr(context[3], 'ctrl', None), 'camera', None)
            if isinstance(camera, ArcadeCamera):
                _apply(camera)
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        if _started:
            _callback = BigWorld.callback(.25, _tick)

def init():
    global _started
    if _started:
        return
    _started = True
    _install()
    _tick()
    print('%s installed DISTANCE ONLY; no native frame/pivot/zoom hooks' % _TAG)

def fini():
    global _started, _callback, _context, _wanted, _down
    _started = False
    if _callback is not None:
        BigWorld.cancelCallback(_callback)
        _callback = None
    _restore_all('fini')
    for cls, name, own, wrapper in reversed(_hooks):
        if cls.__dict__.get(name) is wrapper:
            if own is _MISSING:
                delattr(cls, name)
            else:
                setattr(cls, name, own)
    del _hooks[:]
    _failed.clear()
    _context, _wanted, _down = None, True, False
    print('%s fini restored' % _TAG)
'''
ENTRY = '''from gui.mods.offhangar2 import victorycamera

def init():
    victorycamera.init()

def fini():
    victorycamera.fini()
'''

def build(root=None):
    from tank_workshop.tap import PY27
    root=Path(root or Path(__file__).resolve().parents[1])
    base=root/'artifacts/victory_camera_20261203/camera_fix002'
    source=base/'source';res=base/'overlay/res/scripts/client/gui/mods'
    source.mkdir(exist_ok=True);(res/'offhangar2').mkdir(parents=True,exist_ok=True)
    manifest=[]
    for name,text,rel in [('victorycamera.py',RUNTIME,'offhangar2/victorycamera.pyc'),('mod_zzzzzzzzzzzzzzzzzzzzzzzzzzz_victory_camera.py',ENTRY,'mod_zzzzzzzzzzzzzzzzzzzzzzzzzzz_victory_camera.pyc')]:
        src=source/name;src.write_text(text,encoding='utf-8');dest=res/rel
        subprocess.run([str(PY27),'-c','import py_compile,sys;py_compile.compile(sys.argv[1],sys.argv[2],sys.argv[3],True)',str(src),str(dest),'scripts/client/gui/mods/'+rel[:-1]],check=True)
        data=dest.read_bytes();assert data[:4]==bytes.fromhex('03f30d0a')
        manifest.append(dict(path=str(dest.relative_to(base)),sha256=hashlib.sha256(data).hexdigest(),magic=data[:4].hex()))
    (base/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    return base
if __name__=='__main__':print(build())
