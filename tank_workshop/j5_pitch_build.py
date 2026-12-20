"""Merge J-5 pitch/gear resources into the existing shared-registry package."""
from pathlib import Path
import copy
import hashlib
import json
import shutil
import subprocess
import zipfile
from .tap import PY27


def runtime_config(scene, vehicle):
    """Convert saved Workshop world metres to the exported native hull frame."""
    from .fixed_wing_roll import default_config, validate_config
    hulls = [node for node in scene.nodes.values() if node.role == 'hull']
    if len(hulls) != 1:
        raise ValueError('Roll export requires exactly one hull origin')
    saved = scene.settings.get('fixed_wing', {}).get('roll_pivot')
    config = validate_config(saved) if saved is not None else default_config(scene)
    origin = scene.world_matrix(hulls[0].uuid)[:3, 3]
    offset = [float(v) for v in vehicle.findtext('chassis/*/hullPosition', '0 0 0').split()]
    if len(offset) != 3:
        raise ValueError('Expected three hullPosition coordinates')
    result = dict(pivot_workshop=config['pivot'], hull_origin=[float(v) for v in origin],
                  hull_attachment=offset,
                  pivot_native=[config['pivot'][i] - float(origin[i]) + offset[i] for i in range(3)],
                  roll_rate_degrees_per_second=config['roll_rate'])
    tuning = scene.settings.get('fixed_wing', {}).get('flight_response')
    if tuning is not None:
        import math
        if not isinstance(tuning, dict):
            raise ValueError('flight_response must be a dictionary')
        defaults = dict(roll_reference_kmh=300., roll_max_rate_degrees=100., pitch_radius_scale=.75)
        for key, default in defaults.items():
            value = tuning.get(key, default)
            if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                    not math.isfinite(value) or value <= 0.):
                raise ValueError('flight_response.' + key + ' must be positive and finite')
            defaults[key] = float(value)
        if defaults['roll_max_rate_degrees'] > 360. or not .05 <= defaults['pitch_radius_scale'] <= 2.:
            raise ValueError('flight_response rate/radius is outside supported bounds')
        result['adaptive_flight'] = defaults
    envelope = scene.settings.get('fixed_wing', {}).get('flight_envelope')
    if envelope is not None:
        import math
        if not isinstance(envelope, dict):
            raise ValueError('flight_envelope must be a dictionary')
        values = dict(min_airspeed_kmh=110., low_speed_max_kmh=150.,
                      sink_rate_m_s=2., brake_gain_per_second=.35, brake_max_deceleration_m_s2=9.)
        for key, default in values.items():
            value = envelope.get(key, default)
            if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                    not math.isfinite(value) or value <= 0.):
                raise ValueError('flight_envelope.' + key + ' must be positive and finite')
            values[key] = float(value)
        if (values['min_airspeed_kmh'] > values['low_speed_max_kmh'] or
                values['low_speed_max_kmh'] > .85 * 340.294 * 3.6 or
                values['sink_rate_m_s'] >= values['min_airspeed_kmh'] / 3.6):
            raise ValueError('flight_envelope speed/sink bounds are inconsistent')
        result['airborne_envelope'] = values
    ramp = scene.settings.get('fixed_wing', {}).get('throttle_hold_ramp', False)
    if not isinstance(ramp, bool):
        raise ValueError('throttle_hold_ramp must be a boolean')
    if ramp:
        result['hold_throttle'] = True
    return result


def stage_runtime(scene, vehicle, resources, generated_dir, *, nation='china', host='Ch_J5Ground', name='Ch_J5Ground'):
    """Inject only saved J-5 settings into the native GUI export before packing."""
    fixed = scene.settings.get('fixed_wing', {})
    if (nation != 'china' or name != 'Ch_J5Ground' or
            (fixed.get('roll_pivot') is None and fixed.get('airbrake_animation') is None)):
        return None
    config = runtime_config(scene, vehicle)
    compiled = compile_runtime(generated_dir, config)
    private_paths = []
    for module, path in compiled.items():
        rel = 'scripts/client/gui/mods/' + module + '.pyc'
        dest = Path(resources) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
        private_paths.append(rel)
    return dict(config, private_paths=private_paths, provider='native_model_matrix',
                composition='T(-p) * vehicle.matrix * T(p)', scope='china:Ch_J5Ground')


def compile_runtime(output, config=None):
    """Compile current runtime sources, preserving input easing and native provider."""
    import math
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    compiled = {}
    for source_name, module in (('j5_throttle', 'mod_zzzzz_j5_throttle'),
                                ('j5_aim_assist', 'mod_zzzzzz_j5_aim_assist'),
                                ('j5_pitch', 'mod_zzzzzz_j5_pitch'),
                                ('j5_render_pivot', 'mod_zzzzzzzzz_j5_render_pivot')):
        source = Path(__file__).with_name(source_name + '.py').resolve()
        if source_name == 'j5_pitch' and config is not None:
            generated = source.read_text(encoding='utf-8')
            generated += '\nORIENTATION_PIVOT = %r\nHULL_ATTACHMENT = %r\nROLL_RATE = %r\n' % (
                tuple(config['pivot_native']), tuple(config['hull_attachment']),
                math.radians(config['roll_rate_degrees_per_second']))
            tuning = config.get('adaptive_flight')
            if tuning is not None:
                generated += ('\nROLL_SPEED_SCALING = True\nROLL_REFERENCE_KMH = %r\n'
                              'ROLL_MAX_RATE_DEGREES = %r\nPITCH_RADIUS_SCALE = %r\n') % (
                    tuning['roll_reference_kmh'], tuning['roll_max_rate_degrees'], tuning['pitch_radius_scale'])
            envelope = config.get('airborne_envelope')
            if envelope is not None:
                generated += ('\nAIRBORNE_LIMITS_ENABLED = True\nAIRBORNE_MIN_KMH = %r\n'
                              'LOW_SPEED_MAX_KMH = %r\nLOW_SPEED_SINK_M_S = %r\n'
                              'AIRBRAKE_GAIN_PER_SECOND = %r\nAIRBRAKE_MAX_DECELERATION_M_S2 = %r\n') % (
                    envelope['min_airspeed_kmh'], envelope['low_speed_max_kmh'],
                    envelope['sink_rate_m_s'], envelope['brake_gain_per_second'], envelope['brake_max_deceleration_m_s2'])
            source = output / (module + '.py')
            source.write_text(generated, encoding='utf-8')
        if source_name == 'j5_throttle' and config is not None and config.get('hold_throttle'):
            generated = source.read_text(encoding='utf-8') + '\nTHROTTLE_HOLD_RAMP_ENABLED = True\n'
            source = output / (module + '.py')
            source.write_text(generated, encoding='utf-8')
        dest = output / (module + '.pyc')
        subprocess.run([str(PY27), '-B', '-c', 'import py_compile,sys; py_compile.compile(sys.argv[1],sys.argv[2],sys.argv[3],True)', str(source), str(dest.resolve()), 'scripts/client/gui/mods/' + module + '.py'], check=True)
        if dest.read_bytes()[:4] != b'\x03\xf3\x0d\x0a':
            raise ValueError('Expected Python 2.7 runtime bytecode')
        compiled[module] = dest
    return compiled


def build(package, overlay_root, output, *, pivot_project=None, native_pivot_override=None, exclude_resources=()):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    resources = {}
    if overlay_root is not None:
        overlay = Path(overlay_root)
        resources = {'res/' + p.relative_to(overlay).as_posix(): p for p in overlay.rglob('*') if p.is_file()}
    pivot_settings = None
    if pivot_project is not None:
        from .core import Scene
        from .fixed_wing_roll import default_config, validate_config
        from .assembly_export import component_plan
        scene = Scene.load(pivot_project)
        saved_pivot = scene.settings.get('fixed_wing', {}).get('roll_pivot')
        pivot_settings = validate_config(saved_pivot) if saved_pivot is not None else default_config(scene)
        with zipfile.ZipFile(package) as archive:
            import xml.etree.ElementTree as ET
            vehicle = ET.fromstring(archive.read('res/scripts/item_defs/vehicles/china/Ch_J5Ground.xml'))
        config = runtime_config(scene, vehicle)
        native_pivot = config['pivot_native']
        offset = config['hull_attachment']
        if native_pivot_override is not None:
            native_pivot = [float(v) for v in native_pivot_override]
            if len(native_pivot) != 3:
                raise ValueError('Native pivot override must have three values')
    excluded = set(exclude_resources)
    if pivot_settings is not None:
        config['pivot_native'] = native_pivot
    for module, dest in compile_runtime(output, config if pivot_settings is not None else None).items():
        resources['res/scripts/client/gui/mods/' + module + '.pyc'] = dest
    target = output / 'J5_Z10ME_pitch_gear_test.wotmod'
    with zipfile.ZipFile(package) as old, zipfile.ZipFile(target, 'x', compression=zipfile.ZIP_STORED) as new:
        for info in old.infolist():
            if info.filename in excluded:
                continue
            if info.filename in resources:
                new.writestr(copy.copy(info), resources[info.filename].read_bytes())
            else:
                with old.open(info.filename) as src, new.open(copy.copy(info), 'w') as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        for name, path in resources.items():
            if name not in old.namelist():
                new.write(path, name)
    preserved = 0
    with zipfile.ZipFile(package) as old, zipfile.ZipFile(target) as new:
        assert new.testzip() is None
        assert set(new.namelist()) == (set(old.namelist()) - excluded) | set(resources)
        for name in old.namelist():
            if name in excluded:
                continue
            if name in resources:
                assert new.read(name) == resources[name].read_bytes()
                continue
            hashes = []
            for archive in (old, new):
                digest = hashlib.sha256()
                with archive.open(name) as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(chunk)
                hashes.append(digest.digest())
            assert hashes[0] == hashes[1], name
            preserved += 1
    report = dict(package=str(target.resolve()), source_package=str(Path(package).resolve()),
                  sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
                  patched_resources=sorted(resources), preserved_original_members=preserved,
                  unchanged_resources_hash_verified=True, pitch_threshold_kmh=100.,
                  pitch_rate_degrees_per_second=20., pitch_angle_limit=None,
                  roll_rate_degrees_per_second=60., roll_angle_limit=None,
                  attitude_integration='body_local_quaternion',
                  roll_keys={'left': 'A', 'right': 'D'},
                  gear_trigger_agl_m=50., actual_game_flight_tested=False)
    if pivot_settings is not None:
        report.update(pivot_project=str(Path(pivot_project).resolve()),
                      pivot_workshop=pivot_settings['pivot'], pivot_native=native_pivot,
                      roll_rate_degrees_per_second=pivot_settings['roll_rate'],
                      pivot_provider='native_model_matrix')
        if config.get('adaptive_flight') is not None:
            tuning = config['adaptive_flight']
            report.update(adaptive_flight=dict(tuning),
                          pitch_rate_degrees_per_second=20. / tuning['pitch_radius_scale'],
                          pitch_radius_ratio=tuning['pitch_radius_scale'],
                          roll_rate_is_speed_dependent=True,
                          roll_max_rate_degrees_per_second=tuning['roll_max_rate_degrees'])
        if config.get('airborne_envelope') is not None:
            report['airborne_envelope'] = dict(config['airborne_envelope'])
    (output / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report
