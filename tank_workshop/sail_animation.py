"""Deterministic eased per-sail transitions, independent of frame rate."""
from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from types import MappingProxyType


def _unit_hash(uid: str, seed: int, channel: str) -> float:
    payload = f'{seed}\0{channel}\0{uid}'.encode('utf-8')
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], 'big') / (2 ** 64)


class SailTransition:
    """A random-access transition from per-sail starts to a shared target.

    ``duration_s`` is the global time at which the last moving sail finishes.
    With staggering enabled each sail has its own delay, duration and gentle
    time warp, all derived from its ID and seed rather than frame history.
    Already-finished sails stay constant and do not affect the schedule.
    An entirely stationary transition has duration zero and is finished at once.
    """

    def __init__(self, starts: Mapping[str, float], target: float,
                 duration_s: float, *, stagger: bool = True, seed: int = 0):
        duration = float(duration_s)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('duration_s must be finite and positive')
        target = float(target)
        if not math.isfinite(target):
            raise ValueError('target must be finite')
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise ValueError('seed must be an integer')
        if not isinstance(starts, Mapping):
            raise ValueError('starts must be a mapping of IDs to progress values')
        copied = {}
        for uid, value in starts.items():
            if not isinstance(uid, str) or not uid:
                raise ValueError('sail IDs must be nonempty strings')
            value = float(value)
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError('starting progress must be finite and in [0,1]')
            copied[uid] = value
        self.starts = MappingProxyType(copied)
        self.target = min(max(target, 0.), 1.)
        moving = [uid for uid, value in copied.items() if value != self.target]
        self.duration_s = duration if moving else 0.
        schedule = {}
        if stagger and len(moving) > 1:
            ranked = sorted(moving, key=lambda uid: (_unit_hash(uid, seed, 'order'), uid))
            raw = {}
            for index, uid in enumerate(ranked):
                delay = .20 * index / (len(ranked) - 1)
                length = .68 + .12 * _unit_hash(uid, seed, 'duration')
                bias = .40 * _unit_hash(uid, seed, 'bias') - .20
                raw[uid] = (delay, length, bias)
            global_end = max(delay + length for delay, length, _ in raw.values())
            scale = duration / global_end
            schedule = {uid: (delay * scale, length * scale, bias)
                        for uid, (delay, length, bias) in raw.items()}
        else:
            schedule = {uid: (0., duration, 0.) for uid in moving}
        self._schedule = MappingProxyType(schedule)

    @staticmethod
    def _elapsed(elapsed_s: float) -> float:
        elapsed = float(elapsed_s)
        if not math.isfinite(elapsed):
            raise ValueError('elapsed_s must be finite')
        return max(elapsed, 0.)

    def sample(self, elapsed_s: float) -> dict[str, float]:
        elapsed = self._elapsed(elapsed_s)
        result = dict(self.starts)
        if elapsed >= self.duration_s:
            return {uid: self.target for uid in result}
        for uid, (delay, length, bias) in self._schedule.items():
            t = min(max((elapsed - delay) / length, 0.), 1.)
            if t <= 0.:
                continue
            if t >= 1.:
                result[uid] = self.target
                continue
            # Monotone warp: derivative 1+bias*(1-2*t) stays >=.8.
            warped = t + bias * t * (1. - t)
            ease = warped ** 3 * (10. + warped * (-15. + 6. * warped))
            ease = min(max(ease, 0.), 1.)
            start = self.starts[uid]
            result[uid] = min(max(start + (self.target - start) * ease,
                                  min(start, self.target)), max(start, self.target))
        return result

    def finished(self, elapsed_s: float) -> bool:
        return self._elapsed(elapsed_s) >= self.duration_s
