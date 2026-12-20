# -*- coding: utf-8 -*-
"""Engine-free Victory broadside logic, compatible with Python 2.7 and 3.

Ship coordinates: +X starboard, +Y up, +Z bow. Source *_world_m fields
are authored model coordinates. schedule(delay, callback) must defer callbacks.
Input is discrete press/release edges; optional tokens deduplicate presses.
The double-click window is half-open: [first press, first press + window).
"""
from __future__ import division
import math
import re


def _finite(v):
    try:
        return not math.isnan(float(v)) and not math.isinf(float(v))
    except (TypeError, ValueError, OverflowError):
        return False


def _vec(v):
    try:
        v = tuple(float(x) for x in v)
        return v if len(v) == 3 and all(_finite(x) for x in v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x-y for x, y in zip(a, b))


def _unit(v):
    n = math.sqrt(_dot(v, v))
    return tuple(x/n for x in v) if _finite(n) and n > 1e-12 else None


def target_side(target):
    """Centerline and nonfinite targets have no broadside."""
    target = _vec(target)
    if target is None or target[0] == 0:
        return None
    return 'starboard' if target[0] > 0 else 'port'


def gun_can_bear(gun, local_target):
    """Aim from pivot in this bore's yaw/pitch plane, not a shared +Z frame.

    Right = normalize(cross(ship-up, bore)); up = cross(bore, right).
    Positive yaw is toward right, positive pitch toward up. Vertical bores
    are excluded. Target must also be strictly forward of the muzzle.
    """
    target = _vec(local_target)
    pivot = _vec(gun.get('pivot_world_m'))
    muzzle = _vec(gun.get('muzzle_world_m'))
    bore = _vec(gun.get('outward_bore_vector'))
    if target is None or pivot is None or muzzle is None or bore is None:
        return False
    if target_side(target) != gun.get('side'):
        return False
    bore = _unit(bore)
    if bore is None:
        return False
    right = _unit((bore[2], 0.0, -bore[0]))
    if right is None:
        return False
    up = (bore[1]*right[2]-bore[2]*right[1],
          bore[2]*right[0]-bore[0]*right[2],
          bore[0]*right[1]-bore[1]*right[0])
    # The static barrel never rotates: the independent launch ray starts at
    # the original muzzle, so its angular gate must use that same origin.
    ray = _unit(_sub(target, muzzle))
    muzzle_ray = ray
    if ray is None or muzzle_ray is None or _dot(muzzle_ray, bore) <= 0:
        return False
    forward, lateral, vertical = _dot(ray, bore), _dot(ray, right), _dot(ray, up)
    if forward <= 0:
        return False
    yaw = math.degrees(math.atan2(lateral, forward))
    pitch = math.degrees(math.atan2(vertical, math.hypot(forward, lateral)))
    limits = [gun.get(k) for k in ('yaw_min_deg', 'yaw_max_deg',
                                  'pitch_min_deg', 'pitch_max_deg')]
    if not all(_finite(v) for v in limits):
        return False
    lo_y, hi_y, lo_p, hi_p = [float(v) for v in limits]
    return lo_y <= yaw <= hi_y and lo_p <= pitch <= hi_p


def _matrix_key(gun):
    x, y, z = _vec(gun['pivot_world_m'])
    station = int(math.floor(z / 0.25 + 0.5))
    return (-station, int(gun['deck_index']), y, str(gun['gun_id']))


def build_plan(guns, local_target, deck_index=None, is_clear=None, frame=None,
               interval_s=0.2):
    """Copy source rows; 0.25m stations descending, then deck/Y/gun_id ascending.

    native_index derives from Gun_001/Gun001; ordinal is independent.
    Live skips never compact slots or redistribute proposed_damage.
    """
    if not _finite(interval_s) or float(interval_s) <= 0:
        raise ValueError('interval_s must be positive and finite')
    selected = []
    for gun in guns:
        if deck_index is not None and gun.get('deck_index') != deck_index:
            continue
        if not gun_can_bear(gun, local_target):
            continue
        match = re.match(r'^Gun_?(\d+)$', str(gun.get('gun_id', '')))
        if match is None or int(match.group(1)) < 1:
            continue
        if not _finite(gun.get('proposed_damage')) or float(gun['proposed_damage']) < 0:
            continue
        if is_clear is not None and not is_clear(gun, local_target, frame):
            continue
        record = dict(gun)
        record['native_index'] = int(match.group(1)) - 1
        selected.append(record)
    selected.sort(key=_matrix_key)
    for ordinal, gun in enumerate(selected):
        gun['ordinal'] = ordinal
        gun['delay_s'] = ordinal * float(interval_s)
    return selected


class VictoryBroadsideController(object):
    """Callbacks: get_target()->world target; get_frame()->current ship frame;
    to_local(target, frame)->local triple; fire(gun, target, frame)->bool.
    Only True starts per-barrel reload; fire owns ammo consumption.
    is_clear(gun, local_target, frame), has_ammo(gun), is_active() are live gates.
    busy/pending/last_plan and ready_at(gun_id) are bridge-facing state.
    """
    def __init__(self, guns, clock, schedule, cancel, get_target, get_frame,
                 to_local, fire, is_clear=None, is_active=None, has_ammo=None,
                 double_click_s=0.28, interval_s=0.2, reload_s=32.0):
        for name, value in (('double_click_s', double_click_s),
                            ('interval_s', interval_s), ('reload_s', reload_s)):
            if not _finite(value) or float(value) <= 0:
                raise ValueError(name + ' must be positive and finite')
        self.guns = [dict(g) for g in guns]
        self.clock, self.schedule, self._cancel = clock, schedule, cancel
        self.get_target, self.get_frame, self.to_local = get_target, get_frame, to_local
        self.fire = fire
        self.is_clear = is_clear or (lambda gun, target, frame: True)
        self.is_active = is_active or (lambda: True)
        self.has_ammo = has_ammo or (lambda gun: True)
        self.double_click_s, self.interval_s, self.reload_s = (
            float(double_click_s), float(interval_s), float(reload_s))
        self.busy, self.pending, self.last_plan = False, None, []
        self._generation, self._handles, self._reload = 0, [], {}
        self._down, self._tokens = False, set()
        self._suppress_until = float('-inf')

    def ready_at(self, gun_id):
        return self._reload.get(gun_id, float('-inf'))

    def _snapshot(self):
        if not self.is_active():
            return None
        target, frame = self.get_target(), self.get_frame()
        if target is None:
            return None
        local = _vec(self.to_local(target, frame))
        if local is None or target_side(local) is None:
            return None
        return target, frame, local

    def _later(self, delay, callback):
        generation = self._generation
        consumed, holder = [False], []
        def guarded():
            if consumed[0] or generation != self._generation:
                return
            consumed[0] = True
            if holder and holder[0] in self._handles:
                self._handles.remove(holder[0])
            callback()
        handle = self.schedule(max(0.0, delay), guarded)
        holder.append(handle)
        self._handles.append(handle)

    def press(self, deck_index, token=None):
        """Arm/upgrade one edge, returning bool; release before another press.

        At the exact deadline the single commits before processing this edge.
        A second edge on another side is consumed without upgrading.
        Busy inputs are discarded. Tokens must be unique until cancel().
        """
        if self._down:
            return False
        self._down = True
        if token is not None:
            if token in self._tokens:
                return False
            self._tokens.add(token)
        if self.busy:
            return False
        now = self.clock()
        if now < self._suppress_until:
            return False
        if self.pending is not None and now >= self.pending['deadline']:
            self._confirm(self.pending)
            if self.busy:
                return False
        snapshot = self._snapshot()
        if snapshot is None:
            return False
        side = target_side(snapshot[2])
        if self.pending is not None:
            pending = self.pending
            if side != pending['side']:
                return False
            self.pending = None
            self._suppress_until = pending['deadline']
            self._start(None, side)
            return True
        pending = dict(deck_index=deck_index, side=side,
                       deadline=now + self.double_click_s)
        self.pending = pending
        self._later(self.double_click_s, lambda: self._confirm(pending))
        return True

    def release(self, token=None):
        """Release held input; token is accepted for bridge symmetry."""
        self._down = False

    def _confirm(self, pending):
        if self.pending is pending:
            self.pending = None
            self._start(pending['deck_index'], pending['side'])

    def _start(self, deck_index, side):
        snapshot = self._snapshot()
        if snapshot is None or target_side(snapshot[2]) != side:
            return
        target, frame, local = snapshot
        plan = build_plan(self.guns, local, deck_index, self.is_clear,
                          frame, self.interval_s)
        now = self.clock()
        plan = [gun for gun in plan if now >= self.ready_at(gun['gun_id']) and self.has_ammo(gun)]
        for ordinal, gun in enumerate(plan):
            gun['ordinal'], gun['delay_s'] = ordinal, ordinal * self.interval_s
        self.last_plan = plan
        if not plan:
            return
        self.busy = True
        generation, started = self._generation, self.clock()
        for gun in plan[1:]:
            self._later(max(0.0, started + gun['delay_s'] - self.clock()),
                        lambda gun=gun: self._slot(gun, generation))
        self._slot(plan[0], generation)

    def _slot(self, gun, generation):
        if generation != self._generation or not self.busy:
            return
        try:
            snapshot = self._snapshot()
            if snapshot is None:
                return
            target, frame, local = snapshot
            if (self.clock() < self.ready_at(gun['gun_id']) or
                    not self.has_ammo(gun) or not gun_can_bear(gun, local) or
                    not self.is_clear(gun, local, frame)):
                return
            if self.fire(gun, target, frame) is True and generation == self._generation:
                self._reload[gun['gun_id']] = self.clock() + self.reload_s
        finally:
            if generation == self._generation and gun['ordinal'] == len(self.last_plan) - 1:
                self.busy = False

    def cancel(self, reset_reload=False):
        """Invalidate all old callbacks, including cancellation races.

        Use reset_reload=True when changing vehicle, False to abort a salvo.
        """
        self._generation += 1
        handles, self._handles = self._handles, []
        self.pending, self.busy, self._down = None, False, False
        self._tokens.clear()
        self._suppress_until = float('-inf')
        if reset_reload:
            self._reload.clear()
        for handle in handles:
            self._cancel(handle)
