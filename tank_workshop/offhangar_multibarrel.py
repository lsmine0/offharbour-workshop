"""Offhangar2 runtime entry for Workshop multi-barrel vehicle resources."""
import json
import re
from math import degrees, radians

from .barrel_runtime import clamp_pitch, rotate_pitch, validate_config
from .offhangar_salvo import SalvoBridge


def make_loader(resources):
    cache = {}

    def load(descriptor):
        tag = getattr(descriptor.type, 'name', '')
        if not re.match(r'^[a-z]+:[A-Za-z][A-Za-z0-9_]{0,63}\Z', tag):
            return None
        if tag not in cache:
            cache[tag] = None
            nation, name = tag.split(':')
            resource = resources.openSection('tank_workshop/multibarrel/%s/%s.json' % (nation, name))
            if resource is not None:
                config = json.loads(resource.asBinary)
                if config.get('vehicle') == name and config.get('nation') == nation:
                    validate_config(config)
                    cache[tag] = config
        return cache[tag]
    return load


def apply_barrel_pose(math, model, barrels, parent_pitch_radians, pivot_parent='gun', retained=None):
    parent_pitch = -degrees(parent_pitch_radians)
    main_pivot = barrels[0]['pivot_turret_local']
    pending = []
    for barrel in barrels[1:]:
        pivot = model.node(barrel['pivot_node'])
        if pivot is None:
            return False
        angle = clamp_pitch(barrel, parent_pitch)
        matrix = math.Matrix()
        if pivot_parent == 'turret':
            matrix.setRotateX(radians(-angle))
            matrix.translation = math.Vector3(*barrel['pivot_turret_local'])
        else:
            offset = tuple(v-u for v, u in zip(barrel['pivot_turret_local'], main_pivot))
            matrix.setRotateX(radians(parent_pitch-angle))
            matrix.translation = math.Vector3(*rotate_pitch(offset, -parent_pitch))
        pending.append((pivot, matrix))
    for pivot, matrix in pending:
        pivot.localMatrix = matrix
    if retained is not None:
        retained[:] = pending
    return True


def attach_runtime(world, math, resources, shooting, mechanics, server, turret, turret_node):
    if getattr(turret.publishServerGunAngles, '_workshop_multibarrel', False):
        return True
    logger = getattr(shooting, 'log', None)
    reported = set()

    def report(key, message):
        if logger is not None and key not in reported:
            reported.add(key)
            logger.info('Workshop multibarrel: %s', message)

    load = make_loader(resources)

    def frame(vehicle):
        return math.Matrix(vehicle.appearance.compoundModel.node(turret_node))

    bridge = SalvoBridge(world, math, shooting, mechanics, load, frame, report)
    if not bridge.install(server):
        return False
    report('attached', 'shooting and pitch hooks attached')
    stock = turret.publishServerGunAngles

    def publish(vehicle, rotator):
        result = stock(vehicle, rotator)
        avatar = world.player()
        if rotator is not None and vehicle.id == getattr(avatar, 'playerVehicleID', None):
            try:
                config = load(vehicle.typeDescriptor)
                if config is not None:
                    tag = config['vehicle']
                    applied = apply_barrel_pose(math, vehicle.appearance.compoundModel, config['barrels'], rotator.gunPitch)
                    if applied:
                        report(('pose', tag), '%s: side pivots bound' % tag)
                    else:
                        report(('missing-pivot', tag), '%s: a side pivot node is missing' % tag)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                report(('pose-failed', type(exc)), 'pitch update failed: %r' % exc)
        return result

    publish._workshop_multibarrel = True
    turret.publishServerGunAngles = publish
    return True


SUPPORTED_OH2_VERSION = '5.24'


def init():
    try:
        from gui.mods import offhangar2
    except ImportError:
        return False
    if getattr(offhangar2, 'VERSION', None) != SUPPORTED_OH2_VERSION:
        return False
    import BigWorld
    import Math
    import ResMgr
    from gui.mods.offhangar2 import battle_server, mechanics, shooting, turret
    from vehicle_systems.tankStructure import TankPartNames
    def attach(attempts):
        if attach_runtime(BigWorld, Math, ResMgr, shooting, mechanics, battle_server,
                          turret, TankPartNames.TURRET):
            return True
        if attempts and hasattr(BigWorld, 'callback'):
            BigWorld.callback(0.5, lambda: attach(attempts - 1))
        elif getattr(shooting, 'log', None) is not None:
            shooting.log.info('Workshop multibarrel: compatible vehicle_shoot handler not found')
        return False

    return attach(30)
