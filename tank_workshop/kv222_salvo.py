"""KV222-only delayed registration; leaves model pitch and other vehicles alone."""
from .offhangar_multibarrel import apply_barrel_pose, make_loader
from .offhangar_salvo import SalvoBridge


def bind(world, math, resources, shooting, mechanics, server, emit, turret=None):
    original_register = server.register
    if getattr(original_register, '_kv222_salvo', False):
        return True
    load = make_loader(resources)
    seen = set()

    def report(key, message):
        if key not in seen:
            seen.add(key)
            emit(message)

    def kv222(descriptor):
        if (getattr(descriptor.type, 'name', '') == 'ussr:KV222' and
                getattr(descriptor.gun, 'name', '') == 'Gun_KV222_Main'):
            config = load(descriptor)
            if config is None:
                report('missing-config', 'KV222 config missing')
            return config
        return None

    def register(name, handler, *args, **kwargs):
        if name == 'vehicle_shoot' and callable(handler) and not getattr(handler, '_kv222_salvo', False):
            bridge = SalvoBridge(world, math, shooting, mechanics, kv222, None, report)
            bridge.stock = handler

            def wrapped(*a, **kw):
                return bridge.trigger(*a, **kw)

            wrapped.__dict__.update(getattr(handler, '__dict__', {}))
            wrapped._kv222_salvo = True
            handler = wrapped
            emit('vehicle_shoot handler wrapped')
        return original_register(name, handler, *args, **kwargs)

    register.__dict__.update(getattr(original_register, '__dict__', {}))
    register._kv222_salvo = True
    server.register = register
    current = server._handlers.get('vehicle_shoot')
    if callable(current):
        server.register('vehicle_shoot', current)
    if turret is not None:
        stock_publish = turret.publishServerGunAngles
        sample = [None, None]
        bindings = [None, []]

        def publish(vehicle, rotator):
            result = stock_publish(vehicle, rotator)
            avatar = world.player()
            if rotator is not None and vehicle.id == getattr(avatar, 'playerVehicleID', None):
                try:
                    config = kv222(vehicle.typeDescriptor)
                    if config is not None and all(b.get('pivot_parent') == 'turret' for b in config['barrels'][1:]):
                        model = vehicle.appearance.compoundModel
                        if bindings[0] is not model:
                            bindings[:] = [model, []]
                            sample[:] = [None, None]
                        pitch = rotator.gunPitch
                        if apply_barrel_pose(math, model, config['barrels'], pitch, 'turret', bindings[1]):
                            report('turret-pivots', 'turret-mounted side pivot matrices assigned')
                            if sample[0] is None or abs(pitch - sample[0]) >= 0.14:
                                from vehicle_systems.tankStructure import TankPartNames
                                up = math.Matrix(model.node(TankPartNames.TURRET)).applyVector(math.Vector3(0, 1, 0))
                                offsets = []
                                for barrel in config['barrels'][1:]:
                                    muzzle = math.Matrix(model.node(barrel['muzzle_node'])).translation
                                    pivot = math.Matrix(model.node(barrel['pivot_node'])).translation
                                    offsets.append(round((muzzle - pivot).dot(up), 4))
                                bucket = int(pitch / 0.14)
                                report(('pivot-sample', bucket), 'pitch %.3f rad; muzzle rise in turret frame: %r' % (pitch, offsets))
                                sample[:] = [pitch, offsets]
                        else:
                            report('turret-pivots-missing', 'turret-mounted side pivot missing')
                except (AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
                    report('turret-pivots-error', 'side pitch update failed: %r' % exc)
            return result

        turret.publishServerGunAngles = publish
    emit('registration hook armed')
    return True


def init():
    import BigWorld
    import Math
    import ResMgr
    from gui.mods import offhangar2
    from gui.mods.offhangar2 import battle_server, log, mechanics, shooting
    if getattr(offhangar2, 'VERSION', None) == '5.24':
        from gui.mods.offhangar2 import turret
        return bind(BigWorld, Math, ResMgr, shooting, mechanics, battle_server,
                    lambda message: log.info('KV222 salvo: %s', message), turret=turret)
    return False
