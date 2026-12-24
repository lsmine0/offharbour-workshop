"""Offhangar2 5.24 candidate bridge; host modules are injected for offline tests."""
from math import degrees, sqrt

from .barrel_runtime import build_salvo, dispatch_salvo, validate_config


def converged_velocity(displacement, speed, gravity):
    distance_squared = displacement.dot(displacement)
    b = speed * speed - gravity * displacement.y
    discriminant = b * b - gravity * gravity * distance_squared
    if distance_squared <= 1e-8 or b <= 0 or discriminant < 0:
        return None
    time = sqrt(2 * distance_squared / (b + sqrt(discriminant)))
    velocity = displacement.scale(1 / time)
    velocity.y += 0.5 * gravity * time
    return velocity


class _UseStock(Exception):
    pass


class SalvoBridge(object):
    def __init__(self, world, math, shooting, mechanics, load_config, turret_matrix, report=None):
        self.report = report or (lambda key, message: None)
        self.world = world
        self.math = math
        self.shooting = shooting
        self.mechanics = mechanics
        self.load_config = load_config
        self.turret_matrix = turret_matrix
        self.pending = None

    def install(self, battle_server):
        handlers = battle_server._handlers
        current = handlers.get('vehicle_shoot')
        if getattr(current, '__self__', None) is self:
            return True
        if not callable(current):
            return False
        self.stock = current
        battle_server.register('vehicle_shoot', self.trigger)
        return True

    def trigger(self, *args, **kwargs):
        avatar = self.world.player()
        vehicle = self.world.entity(getattr(avatar, 'playerVehicleID', 0)) if avatar is not None else None
        if vehicle is None or not getattr(vehicle, 'isStarted', False):
            return self.stock(*args, **kwargs)
        descriptor = vehicle.typeDescriptor
        shooting = self.shooting
        config = None
        try:
            config = self.load_config(descriptor)
            if config is None:
                raise _UseStock
            barrels = validate_config(config)
            native = descriptor.gun.multiGun
            if tuple(b['muzzle_node'] for b in barrels) != tuple(g.gunFire for g in native):
                raise _UseStock('muzzle names do not match the installed gun')
            cycle = shooting._gunCycle(descriptor)
            if (cycle['clipSize'] != 1 or cycle['burstSize'] != 1 or cycle['isTwinGun'] or
                    shooting.dualGunFor(descriptor) is not None):
                raise _UseStock
            if self.pending is not None and self.pending():
                return
            if not self.mechanics.canShoot(vehicle.id) or shooting._gateRemaining() > 0:
                return
            total, in_clip = shooting._currentShells(avatar)
            if total < 0:
                raise _UseStock
            if total == 0 or in_clip == 0:
                return
            ammo = shooting._ammoCtrl(avatar)
            shell_cd = ammo.getCurrentShellCD()
            shot = descriptor.shot
            shell = shot.shell
            nominal = shell.armorDamage
            if isinstance(nominal, (tuple, list)):
                nominal = nominal[0]
            nominal = float(nominal)
            if shell_cd is None or nominal <= 0:
                raise _UseStock
            appearance = vehicle.appearance.compoundModel
            if self.turret_matrix is None:
                _, velocity = avatar.gunRotator.getCurShotPosition()
                get_point = getattr(getattr(avatar, 'inputHandler', None), 'getDesiredShotPoint', None)
                target = get_point() if callable(get_point) else None
                if target is not None:
                    target = self.math.Vector3(target)
                planned = [dict(index=i, muzzle=b['muzzle_node'], velocity=velocity, target=target,
                                damage=b['damage'], delay=i * 0.2)
                           for i, b in enumerate(barrels[:int(total)])]
            else:
                frame = self.turret_matrix(vehicle)
                planned = build_salvo(barrels, -degrees(avatar.gunRotator.gunPitch), shot.speed, int(total))
                for entry in planned:
                    entry['origin'] = frame.applyPoint(self.math.Vector3(*entry['origin']))
                    entry['velocity'] = frame.applyVector(self.math.Vector3(*entry['velocity']))
        except (_UseStock, AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            if config is not None or not isinstance(exc, _UseStock):
                self.report(('salvo-fallback', repr(exc)), 'single-shot fallback: %r' % exc)
        else:
            self.report(('salvo', vehicle.id), '%s: planned %d barrel shots' % (config.get('vehicle'), len(planned)))
            return self._dispatch(avatar, vehicle, descriptor, ammo, shell_cd, shot, shell,
                                  nominal, appearance, cycle, planned)
        return self.stock(*args, **kwargs)

    def _dispatch(self, avatar, vehicle, descriptor, ammo, shell_cd, shot, shell,
                  nominal, appearance, cycle, planned):
        shooting = self.shooting

        def is_current():
            return (self.world.player() is avatar and avatar.playerVehicleID == vehicle.id and
                    self.world.entity(vehicle.id) is vehicle and vehicle.isAlive() and
                    vehicle.typeDescriptor is descriptor and vehicle.appearance.compoundModel is appearance)

        def fire(entry):
            index = entry['index']
            total, in_clip = shooting._currentShells(avatar)
            if ammo.getCurrentShellCD() != shell_cd or total <= 0:
                if index:
                    shooting._startReload(avatar, vehicle, cycle, shell_cd, *shooting._shellTotalAndClip(ammo, shell_cd))
                self.pending = None
                return
            last = index == len(planned)-1
            if 'muzzle' in entry:
                try:
                    node = appearance.node(entry['muzzle'])
                    if node is None:
                        raise ValueError('missing muzzle %s' % entry['muzzle'])
                    entry['origin'] = self.math.Matrix(node).translation
                    target = entry['target']
                    if target is not None:
                        velocity = converged_velocity(target - entry['origin'], entry['velocity'].length, shot.gravity)
                        if velocity is not None:
                            entry.update(velocity=velocity, converged=True)
                            self.report(('converged', vehicle.id), 'salvo locked to one aim point')
                        else:
                            self.report(('unreachable', vehicle.id), 'aim point unreachable; retaining native direction')
                    else:
                        self.report(('no-aim-point', vehicle.id), 'no aim point; retaining native direction')
                except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
                    self.pending = None
                    self.report(('muzzle', index), 'muzzle sampling failed: %r' % exc)
                    if index:
                        shooting._startReload(avatar, vehicle, cycle, shell_cd, *shooting._shellTotalAndClip(ammo, shell_cd))
                    return
            try:
                self._fire(avatar, vehicle, descriptor, shot, shell, nominal, entry)
            finally:
                shooting._afterShell(avatar, vehicle, cycle, isLast=last)
                if last:
                    self.pending = None

        def active():
            return self.pending is active and is_current()

        self.pending = active
        if not dispatch_salvo(planned, active, shooting._schedule, fire):
            self.pending = None

    def _fire(self, avatar, vehicle, descriptor, shot, shell, nominal, entry):
        shooting = self.shooting
        index, origin, velocity = entry['index'], entry['origin'], entry['velocity']
        if shooting.rngEnabled() and not entry.get('converged'):
            velocity = shooting._scatterVelocity(velocity, avatar.gunRotator.dispersionAngle)
        shot_id = shooting._nextShotID
        shooting._nextShotID += 1
        shooting._shotsFired += 1
        shooting._stat(shooting._vehicleStats, vehicle.id)['shots'] += 1
        try:
            shooting._predictedShotEffect(avatar, vehicle, descriptor, 1, gunIndex=index)
            avatar.showTracer(vehicle.id, shot_id, False, shell.effectsIndex, shooting._prefabIndex(shell),
                              shell.kindIdx, shell.caliber, origin, velocity, shot.gravity, shot.maxDistance, index, 0)
            shooting._playShotSound(vehicle, descriptor)
            shooting.applyShotFeedback(vehicle, (index,))
        except Exception:
            shooting.log.exc('workshop: barrel visual feedback')
        # This host's resolver applies damageFactor to direct impact; splash uses the native shell.
        factor = shooting._mechanicFactor(vehicle.id, shell) * entry['damage'] / nominal
        shooting._flyAndResolve(avatar, vehicle, shot_id, shot, shell, origin, velocity, damageFactor=factor)
        if self.turret_matrix is None:
            self.report(('projectile', index), 'barrel %d dispatched projectile %d' % (index + 1, shot_id))
