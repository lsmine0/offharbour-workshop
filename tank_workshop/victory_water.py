"""Build-only HMS Victory water adapter. Never edits shared water runtime/config."""
from pathlib import Path
import ast
import hashlib
import json
import os
import subprocess


def _py27(root):
    """Locate the bundled Python 2.7 embeddable interpreter under *root*."""
    override = os.environ.get('WOT_WORKSHOP_PY27')
    if override and Path(override).is_file():
        return Path(override)
    for relative in (('core_tools', 'python27_embed', 'python.exe'),
                    ('核心工具与脚本', '02_核心工具', 'python27_embed', 'python.exe'),
                    ('Core Tools & Scripts', '02_Core Tools', 'python27_embed', 'python.exe')):
        candidate = Path(root).joinpath(*relative)
        if candidate.is_file():
            return candidate
    raise ValueError('Missing embedded Python 2.7 (set WOT_WORKSHOP_PY27 to override)')

PROFILE = dict(RAW_TYPES=('uk:HMS_Victory',), RAW_DRAFT=0.,
    RAW_ENTER_DEPTH=7.25, RAW_PROBE_FRONT=27., RAW_PROBE_REAR=25.5,
    RAW_PROBE_HALF_WIDTH=6.8, RAW_PROBE_Y=-6., RAW_MAX_SPEED=5.144,
    RAW_ACCEL=.24, RAW_DRAG=.12, RAW_TURN_RATE=.034906585,
    RAW_BANK=.001745329, RAW_TURN_ROLL=.006981317, RAW_TRIM=.001745329,
    RAW_HEAVE=.035, RAW_SWAY=.015, RAW_SURGE=.015,
    RAW_HEAVE_DAMP=2.8, RAW_HEAVE_QUAD=.7, RAW_ANGULAR_DAMP=4.,
    RAW_BUOYANCY_MAX=2.8, RAW_BOW_PITCH=0., RAW_BOW_HEAVE=0.,
    RAW_WAKE_SCALE=1., RAW_SLAM_BOOST=0.)
KEEL_Y = -6.9929

BRIDGE = '''# Python 2.7; scoped Victory water startup and drowning arbitration.
from gui.mods.offhangar2 import hooks, drowning, drive, battle
from gui.mods.offhangar2 import victorywaterdrive as water
import BigWorld

def _supported(state):
    if not water._mine(state) or not battle.arenaLive():
        return False
    f = getattr(state, water.SLOT, None)
    if f is None or f.get('space') != state.spaceID or f.get('wet', 0.) < .20:
        return False
    samples = water._samples(state, f['pitch'], f['roll'])
    return sum(s[2] is not None for s in samples) >= 3

@hooks.override(drowning, 'tick')
def tick(original, states):
    # Only omit an actual floating Victory; other state objects are unmodified.
    selected = dict(states)
    for vehicle_id, state in states.items():
        if _supported(state):
            selected.pop(vehicle_id, None)
            previous = drowning._state.pop(vehicle_id, None)
            if previous is not None and previous.get('level', 0) != drowning._SAFE:
                avatar = BigWorld.player()
                if getattr(avatar, 'playerVehicleID', None) == vehicle_id:
                    drowning._showLevel(avatar, vehicle_id, drowning._SAFE, 0.)
    return original(selected)

@hooks.override(drive, '_animate')
def victory_fx_animate(original, state, vehicle, pitch, roll, dt):
    from gui.mods.offhangar2 import victorywaterfx
    victorywaterfx.on_step(state)
    return original(state, vehicle, pitch, roll, dt)

_started = False
def init():
    global _started
    if _started:
        return
    _started = True
    water.init()
    from gui.mods.offhangar2 import victorywaterfx
    victorywaterfx.init(water)
    print('[VICTORY-WATER] scoped adapter loaded; native water rays; keel=-6.9929; no new Havok')

def fini():
    global _started
    if _started:
        _started = False
        from gui.mods.offhangar2 import victorywaterfx
        victorywaterfx.fini()
        water.fini()
'''

def render(source):
    tree = ast.parse(source)
    first = next(n for n in tree.body if isinstance(n, ast.FunctionDef))
    lines = source.splitlines(True)
    block = '\n# Dedicated ship constants: design waterline=local Y0, not tank draft.\n'
    block += ''.join('%s = %r\n' % item for item in sorted(PROFILE.items()))
    block += "SLOT = '_oh2VictoryWaterFloat'\n"
    lines.insert(first.lineno-1, block)
    out = ''.join(lines)
    out = out.replace("return name in RAW_TYPES or name.split(':')[-1] in RAW_TYPES", "return name == 'uk:HMS_Victory'")
    # Ground contact is keel-relative. Preserve all genuine bed contacts.
    out = out.replace('_point(lx, 0., lz,', '_point(lx, -6.9929, lz,')
    out = out.replace('_point(lx,0.,lz,', '_point(lx,-6.9929,lz,')
    # Existing FX wrapper remains dormant: donor track HPs are not ship wake HPs.
    out = out.replace('        _install_water_fx()\n', '        # Native donor water FX deliberately not remapped.\n')
    # Keep the existing donor footprint collision solvers; no ship-sized Havok claim.
    out = out.replace('    state.position = Math.Vector3(x,y,z)', '''    proposed = Math.Vector3(x,y,z)
    proposed, vehicle_hit = drive._resolveVehicleCollisions(state, proposed)
    proposed, static_hit = drive._resolveStaticHullCollisions(state, proposed, state.position)
    if vehicle_hit or static_hit:
        f['v'] = 0.
    state.position = proposed
    f['last_position'] = (proposed.x, proposed.y, proposed.z)''')
    # Resample actual rays every tick; log source and motion for real-client acceptance.
    out = out.replace("    f['y'] = y", """    if f['t'] - f.get('ship_log_at', -10.) >= 2.:
        f['ship_log_at'] = f['t']
        print('[VICTORY-WATER] id=%s space=%s water=%s bed=%s y=%.3f vy=%.3f v=%.3f yaw=%.4f wet=%.3f contacts=%s' %
              (state.vehicleID, state.spaceID, [s[2] for s in samples], [s[3] for s in samples], y, f['vy'], f['v'], state.yaw, f['wet'], f.get('contact_count',0)))
    f['y'] = y""")
    return out

def build(root=None, output=None):
    root = Path(root or Path(__file__).resolve().parents[1])
    output = Path(output or root/'artifacts/victory_camera_20261203/water_fix')
    source = (root/'tank_workshop/water_drive.py').read_text(encoding='utf-8')
    destination = output/'overlay/res/scripts/client/gui/mods/offhangar2'
    destination.mkdir(parents=True, exist_ok=True)
    generated = render(source)
    (destination/'victorywaterdrive.py').write_text(generated, encoding='utf-8')
    (destination/'victorywaterbridge.py').write_text(BRIDGE, encoding='utf-8')
    py27 = _py27(root)
    for name in ('victorywaterdrive', 'victorywaterbridge'):
        path = destination/(name+'.py')
        subprocess.run([str(py27), '-B', '-c', 'import py_compile,sys;py_compile.compile(sys.argv[1],sys.argv[2],doraise=True)', str(path), str(path.with_suffix('.pyc'))], check=True)
    entry = destination.parents[0]/'mod_zzzzzzzzzzzzzzzzzzzzzzzzzz_victory_water.py'
    entry.write_text("from gui.mods.offhangar2 import victorywaterbridge\n_started = False\ndef init():\n    global _started\n    if not _started:\n        _started = True\n        victorywaterbridge.init()\ndef fini():\n    global _started\n    if _started:\n        _started = False\n        victorywaterbridge.fini()\n", encoding='utf-8')
    subprocess.run([str(py27), '-B', '-c', 'import py_compile,sys;py_compile.compile(sys.argv[1],sys.argv[2],doraise=True)', str(entry), str(entry.with_suffix('.pyc'))], check=True)
    # Keep sources outside deployable overlay; Python imports cache modules, so
    # decorator wrappers install once even when init is called repeatedly.
    source_dir = output/'source'
    source_dir.mkdir(exist_ok=True)
    for path in list((output/'overlay').rglob('*.py')):
        (source_dir/path.name).write_bytes(path.read_bytes())
        path.unlink()
    fx_source = output/'source/victorywaterfx.py'
    fx_source.write_text((root/'tank_workshop/victory_water_fx.py').read_text(encoding='utf-8'), encoding='utf-8')
    fx_destination = destination/'victorywaterfx.pyc'
    subprocess.run([str(py27), '-B', '-c', 'import py_compile,sys;py_compile.compile(sys.argv[1],sys.argv[2],doraise=True)', str(fx_source), str(fx_destination)], check=True)
    (output/'profile.json').write_text(json.dumps(dict(runtime=PROFILE, keel_y=KEEL_Y, design_waterline_y=0., source_sha256=hashlib.sha256(source.encode()).hexdigest(), startup='Standalone mod_zzzzzzzzzzzzzzzzzzzzzzzzzz_victory_water.pyc auto-loads bridge; no OH2 loader edits. init is idempotent.', wake=dict(bow_scale=2.2,stern_scale=2.8,speed_start_m_s=.35,speed_full_m_s=2.05,rise_s=.65,fade_s=1.1,water_offset_m=.025,anchors={'HP_Victory_Water_BowL':[-4.8,0,29.5],'HP_Victory_Water_BowR':[4.8,0,29.5],'HP_Victory_Water_SternL':[-5.8,0,-28.],'HP_Victory_Water_SternR':[5.8,0,-28.]})), indent=2), encoding='utf-8')
    return output

if __name__ == '__main__':
    print(build())
