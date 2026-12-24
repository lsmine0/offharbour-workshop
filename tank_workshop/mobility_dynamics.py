"""Source assembly metadata and bounded flat-road preview dynamics."""
from collections.abc import Mapping
import math

GROUNDS = ('firm', 'medium', 'soft')
GRAVITY = 12.2625
DEFAULT_SOURCE = dict(mass_kg=40000., power_hp=700., smpl_power=700.,
                      rolling=(.077, .088, .176), terrain_resistance=(1., 1.2, 2.),
                      brake_force=40000., climb_angle=25., forward=60., backward=20.)


def number(value, *, zero=False):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and (value >= 0 if zero else value > 0) else None


def field(node, path, *, zero=False):
    return number(node.findtext(path) if node is not None else None, zero=zero)


def vector(node, path):
    text = node.findtext(path, '') if node is not None else ''
    values = tuple(number(x) for x in text.split())
    return values if len(values) == 3 and None not in values else None


def component(root, holder, label=None):
    collection = root.find(holder) if root is not None else None
    return choice(collection, label)


def choice(collection, label=None):
    if collection is None:
        return None
    return next((node for node in collection if not label or node.tag == label), None)


def turrets(root):
    return tuple(node for node in root if node.tag.startswith('turrets') and node.tag[7:].isdigit()) if root is not None else ()


def registry_reader(sources, nation, registries=None):
    cache = dict(registries or {})

    def get(kind):
        if kind not in cache:
            cache[kind] = None
            if sources is not None and nation:
                try:
                    cache[kind] = sources.xml(f'scripts/item_defs/vehicles/{nation}/components/{kind}.xml', True)
                except (OSError, ValueError, KeyError):
                    pass
        return cache[kind]

    return get


def effective(node, kind, registry):
    if node is None or (node.text or '').strip() != 'shared':
        return node
    table = registry(kind)
    return table.find('shared/' + node.tag) if table is not None else None


def component_value(node, kind, path, registry, *, zero=False):
    if kind == 'engines' and path == 'power' and node is not None and node.find(path) is not None:
        return field(node, path, zero=zero)
    return field(effective(node, kind, registry), path, zero=zero)


def mass_terms(vehicle, registry):
    terms = [(vehicle.find('hull'), None, registry)]
    terms.extend((component(vehicle, kind), kind, registry) for kind in ('chassis', 'engines', 'fuelTanks', 'radios'))
    for holder in turrets(vehicle):
        turret = choice(holder)
        terms.extend(((turret, 'turrets', registry), (component(turret, 'guns'), 'guns', registry)))
    return terms


def sum_mass(terms):
    mass = 0.
    missing = []
    for node, kind, registry in terms:
        value = component_value(node, kind, 'weight', registry, zero=True)
        if value is None:
            missing.append(node.tag if node is not None else (kind or 'hull'))
        else:
            mass += value
    return mass, missing


def load_mobility_source(sources, parts, *, host=None, nation=None):
    """Resolve selected part weights, chassis physics and the host drivetrain."""
    if isinstance(parts, Mapping):
        parts = [parts] if 'role' in parts else [dict(p, role=r) for r, p in parts.items() if isinstance(p, Mapping)]
    selected = {}
    for part in parts or ():
        if isinstance(part, Mapping) and part.get('role'):
            selected.setdefault(part['role'], part)
    seed = selected.get('hull') or selected.get('chassis') or {}
    nation, host = nation or seed.get('nation'), host or seed.get('vehicle')
    vehicles, registries, notes = {}, {}, []

    def read_vehicle(country, name):
        key = country, name
        if key not in vehicles:
            vehicles[key] = None
            if sources is not None and country and name:
                try:
                    vehicles[key] = sources.xml(f'scripts/item_defs/vehicles/{country}/{name}.xml')
                except (OSError, ValueError, KeyError):
                    notes.append(f'Vehicle definition missing: {country}/{name}')
        return vehicles[key]

    def registry(country):
        if country not in registries:
            registries[country] = registry_reader(sources, country)
        return registries[country]

    def donor(role):
        part = selected.get(role, {})
        country = part.get('nation') or nation
        return read_vehicle(country, part.get('vehicle') or host), registry(country), part.get('label')

    root = read_vehicle(nation, host)
    hull_root, hull_registry, _ = donor('hull')
    chassis_root, chassis_registry, chassis_label = donor('chassis')
    turret_root, turret_registry, turret_label = donor('turret')
    gun_root, gun_registry, gun_label = donor('gun')
    hull = hull_root.find('hull') if hull_root is not None else None
    chassis = component(chassis_root, 'chassis', chassis_label)
    turret = component(turret_root, 'turrets0', turret_label)
    gun = component(turret, 'guns') if 'gun' not in selected else next(
        (entry for holder in turrets(gun_root) for mount in holder
         if (entry := component(mount, 'guns', gun_label)) is not None), None)
    if 'gun' not in selected:
        gun_registry = turret_registry
    host_registry = registry(nation)
    engine = component(root, 'engines')
    terms = [(hull, None, hull_registry), (chassis, 'chassis', chassis_registry),
             (turret, 'turrets', turret_registry), (gun, 'guns', gun_registry),
             (engine, 'engines', host_registry)]
    terms.extend((component(root, kind), kind, host_registry) for kind in ('fuelTanks', 'radios'))
    for holder in turrets(root):
        if holder.tag != 'turrets0':
            extra = choice(holder)
            terms.extend(((extra, 'turrets', host_registry), (component(extra, 'guns'), 'guns', host_registry)))
    mass, missing = sum_mass(terms)
    if missing:
        notes.append('Component weight missing: ' + ', '.join(missing))

    power = component_value(engine, 'engines', 'power', host_registry)
    detailed_engine = component(root, 'physics/detailed/engines', engine.tag) if engine is not None else None
    detailed_chassis = component(chassis_root, 'physics/detailed/chassis', chassis.tag) if chassis is not None else None
    chassis_physics = effective(chassis, 'chassis', chassis_registry)
    rolling = tuple(field(detailed_chassis, f'grounds/{ground}/rollingFriction') for ground in GROUNDS)
    values = dict(mass_kg=mass if mass > 0 and not missing else None, power_hp=power,
                  smpl_power=field(detailed_engine, 'smplEnginePower') or power,
                  rolling=tuple(value or default for value, default in zip(rolling, DEFAULT_SOURCE['rolling'])),
                  terrain_resistance=vector(chassis_physics, 'terrainResistance'),
                  brake_force=field(chassis_physics, 'brakeForce'), climb_angle=field(chassis_physics, 'maxClimbAngle'),
                  forward=field(root, 'speedLimits/forward', zero=True), backward=field(root, 'speedLimits/backward', zero=True))
    defaults = [name for name, value in values.items() if value is None]
    for name in defaults:
        values[name] = DEFAULT_SOURCE[name]
    if None in rolling:
        defaults.append('rolling')
    if defaults:
        notes.append('Using preview defaults: ' + ', '.join(defaults))
    values['hull_weight_kg'] = field(hull, 'weight', zero=True)
    values['notes'] = notes
    return values


class MobilityDynamics:
    """Flat-road approximation. A direction change brakes through zero first."""

    def __init__(self, source_values):
        self.source = {**DEFAULT_SOURCE, **source_values}
        if 'smpl_power' not in source_values:
            self.source['smpl_power'] = self.source['power_hp']
        self.reset()

    def reset(self):
        self.speed_mps = 0.
        self.distance_m = 0.

    def reachable_speed(self, settings, terrain=0, reverse=False):
        from .mobility_performance import validate_mobility_performance
        settings = validate_mobility_performance(settings)
        if type(terrain) is not int or terrain not in range(len(GROUNDS)):
            raise ValueError('Terrain number should be 0, 1 or 2.')
        mass = self.source['mass_kg'] * settings.get('mass_factor', 1.)
        power = self.source['smpl_power'] * settings.get('power_factor', 1.) / (mass / 1000.)
        rolling = GRAVITY * self.source['rolling'][terrain] * settings.get('terrain_factor', 1.)
        traction = GRAVITY * math.sin(math.radians(settings.get('climb_angle', self.source['climb_angle'])))
        cap = settings['backward' if reverse else 'forward'] / 3.6
        return min(cap, power / rolling) if rolling > 0 and traction > rolling else 0.

    def time_to_speed(self, target_kmh, settings, terrain=0, reverse=False):
        target = number(target_kmh, zero=True)
        if target is None:
            return math.inf
        goal = target / 3.6
        if goal <= 0:
            return 0.
        if goal > self.reachable_speed(settings, terrain, reverse) + 1e-9:
            return math.inf
        probe = MobilityDynamics(self.source)
        for tick in range(1, 120 * 180 + 1):
            probe.step(1 / 120, settings, reverse=reverse, terrain=terrain)
            if abs(probe.speed_mps) >= goal:
                return tick / 120
        return math.inf

    def step(self, dt, settings, reverse=False, braking=False, terrain=0):
        from .mobility_performance import validate_mobility_performance

        settings = validate_mobility_performance(settings)
        if type(terrain) is not int or terrain not in range(len(GROUNDS)):
            raise ValueError('Terrain number should be 0, 1 or 2.')
        elapsed = min(number(dt, zero=True) or 0., 1.)
        direction = -1. if reverse else 1.
        mass = self.source['mass_kg'] * settings.get('mass_factor', 1.)
        power = self.source['smpl_power'] * settings.get('power_factor', 1.) / (mass / 1000.)
        rolling = GRAVITY * self.source['rolling'][terrain] * settings.get('terrain_factor', 1.)
        traction = GRAVITY * math.sin(math.radians(settings.get('climb_angle', self.source['climb_angle'])))
        brake = GRAVITY * self.source['brake_force'] * settings.get('brake_factor', 1.) / mass
        cap = settings['backward' if reverse else 'forward'] / 3.6
        reachable = min(cap, power / rolling) if traction > rolling else 0.
        initial = self.speed_mps
        distance = 0.
        steps = max(1, math.ceil(elapsed * 120.))
        tick = elapsed / steps
        for _ in range(steps):
            old = self.speed_mps
            if braking or old * direction < 0:
                remaining = max(0., abs(old) - (brake + rolling) * tick)
                self.speed_mps = math.copysign(remaining, old) if remaining else 0.
            else:
                speed = abs(old)
                if speed > reachable:
                    speed = max(reachable, speed - rolling * tick)
                else:
                    drive = min(traction, power / max(speed, .5))
                    speed = max(0., min(reachable, speed + (drive - rolling) * tick))
                self.speed_mps = speed * direction
            distance += .5 * (old + self.speed_mps) * tick
        self.distance_m += distance
        return {'speed_kmh': abs(self.speed_mps) * 3.6, 'signed_speed_kmh': self.speed_mps * 3.6,
                'distance_delta_m': distance, 'reachable_speed_kmh': reachable * 3.6,
                'acceleration_mps2': (self.speed_mps - initial) / elapsed if elapsed else 0.}
