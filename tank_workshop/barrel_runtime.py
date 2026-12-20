"""Pure Python 2.7/3 shot planning for the Workshop offline adapter."""
from math import cos, sin, radians, isinf, isnan


def clamp_pitch(barrel, requested):
    return min(barrel['max_pitch'], max(barrel['min_pitch'], requested))


def rotate_pitch(point, pitch):
    """Editor convention: Y up, Z forward, positive pitch raises the muzzle."""
    x, y, z = point
    angle = radians(pitch)
    c, s = cos(angle), sin(angle)
    return (x, y*c + z*s, z*c - y*s)


def _number(value, low, high):
    return (not isinstance(value, bool) and isinstance(value, (int, float)) and
            not isnan(value) and not isinf(value) and low <= value <= high)


def validate_config(config):
    if config.get('schema') != 1:
        raise ValueError('unsupported barrel schema')
    barrels = config['barrels']
    if not isinstance(barrels, list) or len(barrels) < 2:
        raise ValueError('a multi-barrel configuration needs at least two barrels')
    for index, barrel in enumerate(barrels):
        if barrel['index'] != index:
            raise ValueError('barrel order does not match the vehicle XML')
        if (not _number(barrel['min_pitch'], -90, 0) or
                not _number(barrel['max_pitch'], 0, 90) or
                not _number(barrel['damage'], 0, 1000000)):
            raise ValueError('invalid barrel limits or nominal damage')
        for key in ('pivot_turret_local', 'muzzle_pivot_local'):
            if len(barrel[key]) != 3 or not all(_number(v, -10000, 10000) for v in barrel[key]):
                raise ValueError('invalid barrel offset: ' + key)
    for key in ('id', 'pivot_node', 'muzzle_node'):
        values = [barrel[key] for barrel in barrels]
        if not all(values) or len(set(values)) != len(values):
            raise ValueError('missing or duplicate barrel ' + key)
    return barrels


def build_salvo(barrels, requested_pitch, speed, available_rounds, interval=0.2):
    """Capture local trajectories at trigger time, using one round per barrel."""
    if not _number(requested_pitch, -360, 360) or not _number(speed, 0.001, 100000):
        raise ValueError('invalid pitch or shell speed')
    if not _number(interval, 0, 10):
        raise ValueError('invalid salvo interval')
    shots = []
    for barrel in barrels[:max(0, available_rounds)]:
        pitch = clamp_pitch(barrel, requested_pitch)
        offset = rotate_pitch(barrel['muzzle_pivot_local'], pitch)
        origin = tuple(a+b for a, b in zip(barrel['pivot_turret_local'], offset))
        velocity = rotate_pitch((0.0, 0.0, speed), pitch)
        shots.append({'index': barrel['index'], 'id': barrel['id'],
                      'delay': len(shots)*interval, 'pitch': pitch,
                      'origin': origin, 'velocity': velocity, 'damage': barrel['damage']})
    return shots


def dispatch_salvo(shots, is_current, schedule, fire):
    """Send each captured shot once; stale callbacks do not fire after vehicle changes.

    The host owns ammo, reload, tracer and damage resolution through ``fire``.
    ``schedule`` is the offline host's cancellable battle scheduler.
    """
    def callback(shot):
        attempted = [False]

        def invoke():
            if attempted[0]:
                return
            attempted[0] = True
            if is_current():
                fire(shot)
        return invoke

    if not shots or not is_current():
        return False
    for shot in shots:
        invoke = callback(dict(shot))
        if shot['delay'] > 0:
            schedule(shot['delay'], invoke)
        else:
            invoke()
    return True
