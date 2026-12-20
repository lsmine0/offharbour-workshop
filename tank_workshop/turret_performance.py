"""Turret speed and yaw export shared by native and scene-bound vehicles."""
from math import isfinite
import xml.etree.ElementTree as ET


def apply_turret_yaw_limits(scene, vehicle, gun_registry, *, main_turret=None):
    """Export explicit editor settings on the primary installed gun."""
    if main_turret is None:
        main_turret = next((node for node in getattr(scene, 'nodes', {}).values()
                            if node.role == 'turret' and
                            node.settings.get('weapon', {}).get('control', 'main') == 'main'), None)
    weapon = main_turret.settings.get('weapon', {}) if main_turret is not None else {}
    project = scene.settings.get('turret_limits') or {}
    if 'yaw_min' in weapon or 'yaw_max' in weapon:
        settings = weapon
    elif any(key in project for key in ('yaw_min', 'yaw_max', 'full_rotation')):
        settings = project
    else:
        return None

    low, high = settings.get('yaw_min'), settings.get('yaw_max')
    if low is None and high is None and settings.get('full_rotation') is True:
        low, high = -180, 180
    if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value)
            for value in (low, high)) or not -180 <= low <= high <= 180):
        raise ValueError('Turret horizontal limits must be within -180° to 180°, arranged from lower to upper.')
    full_rotation = (low, high) == (-180, 180)
    turret = vehicle.find('turrets0/*')
    gun = turret.find('guns/*') if turret is not None else None
    if gun is None:
        raise ValueError('Turret horizontal limits are missing the main gun install entry.')
    inherited = ((gun.text or '').strip() == 'shared' and
                 gun_registry.find('shared/' + gun.tag + '/turretYawLimits') is not None)
    for field in gun.findall('turretYawLimits'):
        gun.remove(field)
    # Stock unrestricted guns omit this field. An explicit pair overrides a shared arc.
    if not full_rotation or inherited:
        ET.SubElement(gun, 'turretYawLimits').text = f'{low:.15g} {high:.15g}'
    return {'yaw_min': low, 'yaw_max': high, 'full_rotation': full_rotation,
            'path': f'turrets0/{turret.tag}/guns/{gun.tag}/turretYawLimits'}


def turret_rotation_speed(scene):
    limits=scene.settings.get('turret_limits') or {}
    if 'rotation_speed' not in limits:return None
    value=limits['rotation_speed']
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(value) or value<=0:
        raise ValueError('Turret traverse speed requires a positive number, in degrees/sec.')
    return float(value)


def apply_turret_rotation_speed(scene,vehicle):
    speed=turret_rotation_speed(scene)
    if speed is None:return {'applied':False,'game_tested':False}
    turrets=vehicle.find('turrets0')
    if turrets is None or not len(turrets):raise ValueError('Turret traverse speed is missing the main turret definition.')
    import xml.etree.ElementTree as ET
    target=turrets[0].find('rotationSpeed')
    if target is None:target=ET.SubElement(turrets[0],'rotationSpeed')
    before=target.text;target.text=format(speed,'.15g')
    return {'applied':True,'rotation_speed':speed,'units':'degrees_per_second','before':before,
            'path':'turrets0/'+turrets[0].tag+'/rotationSpeed','game_tested':False}
