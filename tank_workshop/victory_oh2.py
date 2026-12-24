# -*- coding: utf-8 -*-
"""Victory-only Offhangar2 5.24 bridge. Host imports are confined to init().

AP/APCR only: the host's HE splash path ignores direct damageFactor.
No shared gun reload gate, shell mutation, stock barrel rotation or timer queue.
"""
from __future__ import division
import json
import math as _math

from .victory_broadside import VictoryBroadsideController, gun_can_bear, build_plan
from .offhangar_salvo import converged_velocity

PROFILE_PATH = 'tank_workshop/victory/HMS_Victory.json'


def load_profile(resources, path=PROFILE_PATH):
    section = resources.openSection(path)
    if section is None:
        raise ValueError('Victory profile missing: ' + path)
    raw = section.asBinary
    if callable(raw):
        raw = raw()
    if not isinstance(raw, str):
        raw = raw.decode('utf-8')
    return json.loads(raw)


def _triple(v):
    """Never pass reflected/wrapped engine vectors to Vector.fromTuple."""
    try:
        return (float(v.x), float(v.y), float(v.z))
    except AttributeError:
        if len(v) != 3:
            raise ValueError('Victory aim point requires exactly three coordinates')
        return (float(v[0]), float(v[1]), float(v[2]))


def _engine_vector(math, value):
    return math.Vector3(*_triple(value))


def _positive(v):
    return v > 0 and not _math.isnan(v) and not _math.isinf(v)


class VictoryBridge(object):
    def __init__(self, world, math, shooting, mechanics, profile,
                 battle_period=3, report=None):
        self.world, self.math = world, math
        self.shooting, self.mechanics = shooting, mechanics
        self.profile, self.battle_period = profile, battle_period
        self.report = report or (lambda key, message: None)
        self.controller = None
        self.deck = int(profile.get('default_deck', 0))
        self.must_release, self._held, self._deck_held = False, False, False
        self._identity, self._handler = None, None
        self._watch_handle, self._watch_generation = None, 0
        self._reports = set()
        self._effect_players = {}
        self.left_key, self.deck_key, self.escape_key = 'LMB', 'F6', 'ESCAPE'
        self._profile_error = self._validate_profile()

    def _note(self, key, message):
        if key not in self._reports:
            self._reports.add(key)
            self.report(key, message)

    def _validate_profile(self):
        try:
            rows = self.profile['guns']
            if self.profile.get('schema') != 1 or len(rows) != 106:
                raise ValueError('schema 1 and 106 guns required')
            indices = [g['native_index'] for g in rows]
            if sorted(indices) != list(range(106)):
                raise ValueError('native_index must cover 0..105 exactly')
            for g in rows:
                number = int(str(g['gun_id']).replace('Gun_', '').replace('Gun', ''))
                if number - 1 != g['native_index']:
                    raise ValueError('gun_id/native_index mismatch')
                if g['deck_index'] not in (0, 1, 2, 3):
                    raise ValueError('deck_index outside 0..3')
                if not g['muzzle_node'] or not g['pivot_node']:
                    raise ValueError('muzzle/pivot node required')
            return None
        except Exception as exc:
            return str(exc)

    def _context(self):
        avatar = self.world.player()
        vehicle = self.world.entity(getattr(avatar, 'playerVehicleID', 0)) if avatar is not None else None
        return avatar, vehicle

    def is_victory(self, avatar=None, vehicle=None):
        if avatar is None and vehicle is None:
            avatar, vehicle = self._context()
        try:
            desc = vehicle.typeDescriptor
            return (desc.type.name == self.profile['vehicle_tag'] and
                    desc.gun.name == self.profile['gun_name'])
        except (AttributeError, KeyError):
            return False

    def _ready(self, avatar, vehicle, handler=None):
        try:
            handler = handler if handler is not None else avatar.inputHandler
            return bool(self.is_victory(avatar, vehicle) and handler is not None and
                        getattr(handler, 'isStarted', getattr(handler, '_AvatarInputHandler__isStarted', False)) and
                        not getattr(handler, 'isDetached', getattr(handler, '_AvatarInputHandler__isDetached', False)) and
                        vehicle.isStarted and vehicle.isAlive() and
                        avatar.arena.period == self.battle_period and
                        not avatar.isForcedGuiControlMode() and
                        avatar.userSeesWorld() and not avatar.isObserver())
        except Exception:
            return False

    def _stop_watch(self):
        self._watch_generation += 1
        handle, self._watch_handle = self._watch_handle, None
        if handle is not None:
            self.world.cancelCallback(handle)

    def _watch(self):
        if self._watch_handle is not None:
            return
        generation, consumed = self._watch_generation, [False]
        def tick():
            if generation != self._watch_generation or consumed[0]:
                return
            consumed[0] = True
            self._watch_handle = None
            avatar, vehicle = self._sync()
            if not self._ready(avatar, vehicle, self._handler):
                self._pause()
            if self.is_victory(avatar, vehicle) and self.controller is not None:
                self._watch()
        self._watch_handle = self.world.callback(0.1, tick)

    def _pause(self):
        if self.controller is not None:
            self.controller.cancel()
        if self._held:
            self.must_release = True

    def _sync(self):
        avatar, vehicle = self._context()
        identity = (avatar, vehicle, getattr(avatar, 'arena', None))
        if self._identity != identity:
            held = self._held
            if self.controller is not None:
                self.controller.cancel(reset_reload=True)
            self.controller = None
            self._stop_watch()
            self._identity = identity
            self._handler = getattr(avatar, 'inputHandler', None)
            self.must_release = self.must_release or held
            self.deck = int(self.profile.get('default_deck', 0))
        return avatar, vehicle

    def _validate_host(self, avatar, vehicle):
        if self._profile_error:
            raise ValueError(self._profile_error)
        desc = vehicle.typeDescriptor
        rows = sorted(self.profile['guns'], key=lambda g: g['native_index'])
        if tuple(g.gunFire for g in desc.gun.multiGun) != tuple(g['muzzle_node'] for g in rows):
            raise ValueError('native 106 muzzle order mismatch')
        model = vehicle.appearance.compoundModel
        for g in rows:
            for name in (g['muzzle_node'], g['pivot_node']):
                if model.node(name) is None:
                    raise ValueError('missing node ' + name)
        if not getattr(vehicle.appearance, 'collisions', None) or not callable(getattr(vehicle, 'collideSegmentExt', None)):
            raise ValueError('own-vehicle collision capability missing')
        cycle = self.shooting._gunCycle(desc)
        if (cycle['clipSize'] != 1 or cycle['burstSize'] != 1 or cycle['isTwinGun'] or
                self.shooting.dualGunFor(desc) is not None or
                self.mechanics.hasGunReloadServer(vehicle.id)):
            raise ValueError('unsupported shared reload mechanic')
        kind = getattr(desc.shot.shell, 'kind', None)
        if kind not in ('ARMOR_PIERCING', 'ARMOR_PIERCING_CR'):
            raise ValueError('only AP/APCR direct-damage shells supported: %r' % kind)
        return True

    def _ensure(self, avatar, vehicle):
        try:
            self._validate_host(avatar, vehicle)
            if self.controller is None:
                identity = self._identity
                self.controller = VictoryBroadsideController(
                    self.profile['guns'], self.world.time, self.world.callback,
                    self.world.cancelCallback, self._target, self._frame, self._local,
                    self._fire, is_clear=self._clear,
                    is_active=lambda: self._active(identity), has_ammo=self._ammo,
                    double_click_s=self.profile.get('double_click_s', 0.28),
                    interval_s=self.profile.get('interval_s', 0.2),
                    reload_s=self.profile.get('reload_s', 32.0))
            self._watch()
            return True
        except Exception as exc:
            self._note(('host', str(exc)), 'Victory blocked: %s' % exc)
            self._pause()
            return False

    def _active(self, identity):
        avatar, vehicle = self._context()
        current = (avatar, vehicle, getattr(avatar, 'arena', None))
        return identity == current and self._ready(avatar, vehicle, self._handler)

    def _target(self):
        avatar, vehicle = self._context()
        handler = avatar.inputHandler
        point = handler.getDesiredShotPoint()
        if point is None:
            self._note('no-aim-point',
                       'Victory aim unavailable: native desired point=None; mode=%s; hold fire' %
                       getattr(handler, 'ctrlModeName', '?'))
        return point

    def _frame(self):
        avatar, vehicle = self._context()
        return self.math.Matrix(vehicle.matrix)

    def _local(self, target, frame):
        inverse = self.math.Matrix(frame)
        inverse.invert()
        return _triple(inverse.applyPoint(_engine_vector(self.math, target)))

    def _ammo(self, gun):
        avatar, vehicle = self._context()
        try:
            available = self.shooting._currentShells(avatar)[0] > 0
            if not available:
                self._note('ammo-empty', 'Victory slot skipped: shared ammunition exhausted')
            return available
        except Exception as exc:
            self._note(('ammo', str(exc)), 'Victory ammunition query failed: %s' % exc)
            return False

    def _verified_clearance_hull(self):
        cached = getattr(self, '_clearance_hull_ok', None)
        if cached is None:
            cached = False
            try:
                import ResMgr
                import hashlib
                section = ResMgr.openSection('vehicles/british/HMS_Victory/collision_client/Hull.havok')
                cached = section is not None and hashlib.sha256(section.asBinary).hexdigest() == '8c9c97ebb48042516a66e98eac978ca86ea63bb59f348c25e0d477c78798da30'
            except Exception as exc:
                self._note('clearance-hash-error', 'Victory clearance resource check failed: %s' % exc)
            self._clearance_hull_ok = bool(cached)
        return self._clearance_hull_ok

    def _allow_initial_self_exit(self, vehicle, gun, origin, direction, end, local_direction):
        # Exact audited HP only: the projectile origin is never reassigned.
        if (gun.get('native_index') != 31 or
                gun.get('muzzle_node') != 'HP_Victory_Gun_032' or
                gun.get('side') != 'port'):
            return False
        reference = (-6.160106258421949, 6.1693862986671375, 16.54105585955361)
        if any(abs(a-b) > 1e-8 for a, b in zip(_triple(gun['muzzle_world_m']), reference)):
            return False
        if local_direction[0] >= 0 or (end-origin).length <= 0.15:
            return False
        if not self._verified_clearance_hull():
            return False
        # Only the check starts farther out. Any later own-hull obstruction
        # still rejects; external world/target tracing stays in _flyAndResolve.
        if vehicle.collideSegmentExt(origin + direction.scale(0.15), end):
            return False
        self._note('clearance-032', 'Victory Gun_032 verified initial own-hull exit; original muzzle retained')
        return True

    def _solution(self, gun, target, frame):
        avatar, vehicle = self._context()
        self._validate_host(avatar, vehicle)
        if not self.mechanics.canShoot(vehicle.id):
            return None
        shot = vehicle.typeDescriptor.shot
        speed, gravity, max_distance = float(shot.speed), float(shot.gravity), float(shot.maxDistance)
        if not _positive(speed) or not _positive(max_distance) or gravity < 0:
            return None
        # math.isfinite is absent on Python 2.7.
        if _math.isnan(gravity) or _math.isinf(gravity):
            return None
        origin = self.math.Matrix(vehicle.appearance.compoundModel.node(gun['muzzle_node'])).translation
        expected = frame.applyPoint(_engine_vector(self.math, gun['muzzle_world_m']))
        self._note(('origin', gun['side']),
                   'Victory muzzle ABI: node=%s deck=%s actual=%s ship_origin=%s expected=%s delta_m=%.4f' %
                   (gun['muzzle_node'], gun['deck_index'], _triple(origin),
                    _triple(frame.translation), _triple(expected), (origin-expected).length))
        displacement = _engine_vector(self.math, target) - origin
        distance = displacement.length
        if not _positive(distance) or distance > max_distance:
            return None
        velocity = converged_velocity(displacement, speed, gravity)
        if velocity is None:
            return None
        inverse = self.math.Matrix(frame)
        inverse.invert()
        local_direction = _triple(inverse.applyVector(velocity))
        angular = dict(gun, pivot_world_m=(0, 0, 0), muzzle_world_m=(0, 0, 0))
        if not gun_can_bear(angular, local_direction):
            return None
        direction = velocity.scale(1.0 / velocity.length)
        start = origin + direction.scale(0.05)
        end = origin + direction.scale(min(distance, 150.0))
        if vehicle.collideSegmentExt(start, end):
            if not self._allow_initial_self_exit(vehicle, gun, origin, direction, end, local_direction):
                return None
        return origin, velocity

    def _clear(self, gun, local_target, frame):
        try:
            target = frame.applyPoint(self.math.Vector3(*local_target))
            return self._solution(gun, target, frame) is not None
        except Exception as exc:
            self._note(('clear', str(exc)), 'Victory trajectory blocked: %s' % exc)
            return False

    def _muzzle_effect(self, avatar, vehicle, descriptor, gun, velocity):
        """Archive-proven EffectsListPlayer route, isolated to one static HP.

        EffectsList._NodeWithLocal attaches the particle with this local
        rotation; neither the node nor any model transform is assigned.
        Passing entity is required by native _ShotSoundEffectDesc.create.
        """
        from helpers.EffectsList import EffectsListPlayer
        from items import vehicles
        name = self.profile.get('muzzle_effect', 'shot_medium')
        entry = vehicles.g_cache.gunEffects.get(name)
        if entry is None:
            raise ValueError('Native gun effect missing: ' + name)
        stages, effects, _ = entry
        model = vehicle.appearance.compoundModel
        node = model.node(gun['muzzle_node'])
        if node is None:
            raise ValueError('Native muzzle node missing: ' + gun['muzzle_node'])
        inverse = self.math.Matrix(node)
        inverse.invert()
        local = inverse.applyVector(velocity)
        rotation = self.math.Matrix()
        yaw = _math.atan2(local.x, local.z)
        pitch = _math.atan2(local.y, _math.hypot(local.x, local.z))
        rotation.setRotateYPR((yaw, -pitch, 0.0))
        # A rotation-only local transform: never duplicate world translation.
        rotation.translation = self.math.Vector3(0.0, 0.0, 0.0)
        player = EffectsListPlayer(effects, stages,
                                  position=(gun['muzzle_node'], rotation),
                                  entity=vehicle, entity_id=vehicle.id,
                                  _shellType=descriptor.shot.shell.kindIdx,
                                  _gunModel=model)
        player.play(model, None, None)
        # One retained native timeline per independent barrel. Completed
        # timelines clean themselves; replacing after 32s is bounded at 106.
        self._effect_players[gun['native_index']] = player
        cancel = getattr(avatar, 'cancelWaitingForShot', None)
        if callable(cancel):
            cancel()

    def _fire(self, gun, target, frame):
        avatar, vehicle = self._context()
        if not self._ready(avatar, vehicle, self._handler):
            return False
        try:
            solution = self._solution(gun, target, frame)
            if solution is None:
                return False
            total, in_clip = self.shooting._currentShells(avatar)
            ammo = self.shooting._ammoCtrl(avatar)
            cd = ammo.getCurrentShellCD()
            if total <= 0 or cd is None:
                return False
            descriptor, shooting = vehicle.typeDescriptor, self.shooting
            shot, shell = descriptor.shot, descriptor.shot.shell
            nominal = shell.armorDamage
            nominal = float(nominal[0] if isinstance(nominal, (tuple, list)) else nominal)
            if not _positive(nominal):
                return False
            factor = float(shooting._mechanicFactor(vehicle.id, shell)) * float(gun['proposed_damage']) / nominal
            if _math.isnan(factor) or _math.isinf(factor) or factor < 0:
                return False
            origin, velocity = solution
            shot_id = shooting._nextShotID
            # The commit point: once deducted, every subsequent exception still
            # returns True so the core records reload and cannot duplicate ammo.
            try:
                avatar.updateVehicleAmmo(vehicle.id, cd, total-1, min(1, total-1), 0, 0, 0)
                observed_total = shooting._currentShells(avatar)[0]
                if observed_total != total - 1:
                    self._note(('ammo-count', observed_total), 'Victory ammunition update mismatch: expected %s, got %s' % (total-1, observed_total))
                    return observed_total < total
            except Exception as exc:
                try:
                    committed = shooting._currentShells(avatar)[0] < total
                except Exception:
                    committed = True  # uncertain commit must not permit a duplicate
                if committed:
                    self._note(('ammo-commit', str(exc)), 'Victory committed ammunition update error: %s' % exc)
                    return True
                raise
        except Exception as exc:
            self._note(('preflight', str(exc)), 'Victory preflight failed: %s' % exc)
            return False
        try:
            shooting._nextShotID += 1
            shooting._shotsFired += 1
            shooting._stat(shooting._vehicleStats, vehicle.id)['shots'] += 1
        except Exception as exc:
            self._note(('stats', str(exc)), 'Victory committed statistics error: %s' % exc)
        index = gun['native_index']
        effects = [
            lambda: self._muzzle_effect(avatar, vehicle, descriptor, gun, velocity),
            lambda: avatar.showTracer(vehicle.id, shot_id, False, shell.effectsIndex,
                                      shooting._prefabIndex(shell), shell.kindIdx, shell.caliber,
                                      origin, velocity, shot.gravity, shot.maxDistance, index, 0)]
        for effect in effects:
            try:
                effect()
            except Exception as exc:
                self._note(('visual', str(exc)), 'Victory feedback error: %s' % exc)
        try:
            shooting._flyAndResolve(avatar, vehicle, shot_id, shot, shell, origin, velocity,
                                    damageFactor=factor)
        except Exception as exc:
            self._note(('resolver', str(exc)), 'Victory committed resolver error: %s' % exc)
        return True

    def _select_deck(self):
        if not self.profile.get('auto_next_ready_deck', True):
            return self.deck
        try:
            target = self._target()
            if target is None:
                return self.deck
            frame = self._frame()
            local = self._local(target, frame)
            now = self.world.time()
            for offset in range(4):
                deck = (self.deck + offset) % 4
                rows = build_plan(self.controller.guns, local, deck,
                                  self._clear, frame, self.profile.get('interval_s', 0.2))
                if any(now >= self.controller.ready_at(g['gun_id']) and self._ammo(g) for g in rows):
                    return deck
        except Exception as exc:
            self._note(('deck', str(exc)), 'Victory ready-deck selection failed: %s' % exc)
        return self.deck

    def input(self, down, key, repeat=False, handler=None):
        avatar, vehicle = self._sync()
        if not down and key == self.left_key:
            self._held, self.must_release = False, False
            if self.controller is not None:
                self.controller.release()
            return self._ready(avatar, vehicle, handler if handler is not None else self._handler)
        if not down and key == self.deck_key:
            self._deck_held = False
            return self._ready(avatar, vehicle, handler if handler is not None else self._handler)
        if not self.is_victory(avatar, vehicle):
            return False
        if handler is not None:
            self._handler = handler
        if key == self.escape_key and down:
            self._pause()
            return False
        if key not in (self.left_key, self.deck_key):
            return False
        if not self._ready(avatar, vehicle, self._handler):
            if down and key == self.left_key:
                self._held, self.must_release = True, True
            if down and key == self.deck_key:
                self._deck_held = True
            self._pause()
            return False
        if key == self.deck_key:
            if down and not repeat and not self._deck_held:
                self._deck_held = True
                if self._ready(avatar, vehicle, self._handler):
                    self.deck = (self.deck + 1) % 4
            return True
        if not down:
            return True
        if self._held or repeat or self.must_release:
            return True
        self._held = True
        if not self._ready(avatar, vehicle, self._handler):
            self.must_release = True
            self._pause()
            return False
        if self._ensure(avatar, vehicle):
            deck = self.deck
            if self.controller.pending is None and not self.controller.busy:
                deck = self._select_deck()
            self.controller.press(deck)
        return True

    def suppress_stock(self):
        avatar, vehicle = self._sync()
        if not self.is_victory(avatar, vehicle):
            return False
        if not self._ready(avatar, vehicle, self._handler):
            self._pause()
        return True


def attach(world, math, shooting, mechanics, server, input_class, avatar_class,
           convert_key, keys, profile, battle_period):
    existing = getattr(server, '_victory_bridge', None)
    if existing is not None:
        return existing
    bridge = VictoryBridge(world, math, shooting, mechanics, profile, battle_period)
    bridge.left_key, bridge.deck_key = keys.KEY_LEFTMOUSE, keys.KEY_F6
    bridge.escape_key = keys.KEY_ESCAPE
    original_input = input_class.handleKeyEvent
    original_shoot = avatar_class.shoot
    original_register = server.register

    def handle(self, event):
        down, key, mods, repeat = convert_key(event)
        if bridge.input(down, key, repeat, self):
            return True
        return original_input(self, event)

    def shoot(self, *args, **kwargs):
        if bridge.suppress_stock():
            return None
        return original_shoot(self, *args, **kwargs)

    def register(name, handler, *args, **kwargs):
        if name == 'vehicle_shoot' and callable(handler) and not getattr(handler, '_victory_wrapper', False):
            stock = handler
            def wrapped(*a, **kw):
                if bridge.suppress_stock():
                    return None
                return stock(*a, **kw)
            wrapped._victory_wrapper = True
            handler = wrapped
        return original_register(name, handler, *args, **kwargs)

    input_class.handleKeyEvent, avatar_class.shoot = handle, shoot
    server.register = register
    server._victory_bridge = bridge
    current = server._handlers.get('vehicle_shoot')
    if callable(current):
        server.register('vehicle_shoot', current)
    return bridge


def init():
    import BigWorld
    import Math
    import ResMgr
    import Keys
    import game
    import Avatar
    import AvatarInputHandler
    from constants import ARENA_PERIOD
    from gui.mods import offhangar2
    from gui.mods.offhangar2 import shooting, mechanics, battle_server, log
    if getattr(offhangar2, 'VERSION', None) != '5.24':
        return False
    try:
        profile = load_profile(ResMgr)
        bridge = attach(BigWorld, Math, shooting, mechanics, battle_server,
                        AvatarInputHandler.AvatarInputHandler, Avatar.PlayerAvatar,
                        game.convertKeyEvent, Keys, profile, ARENA_PERIOD.BATTLE)
        bridge.report = lambda key, message: log.info('Victory: %s', message)
        return True
    except Exception as exc:
        log.info('Victory initialization failed: %s', exc)
        return False
