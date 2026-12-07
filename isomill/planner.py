"""Straight segments in machine steps -> ticks.

A tick is the per-axis step count the machine executes every ~19.7 ms, at
most 14 per axis. Speed ramps with a fixed acceleration and slows through
sharp corners, using one segment of look-ahead. Positions are rounded from
the exact line every tick, so rounding error never accumulates.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterator

from . import protocol as P


@dataclass
class Segment:
    x: int
    y: int
    z: int
    feed: float = 0.0       # mm/min; ignored for rapids
    rapid: bool = False


class Planner:
    def __init__(self, steps_per_mm: float = 250.0, tick_ms: float = P.TICK_MS,
                 accel: float = 2.0, corner_speed: float = 4.0,
                 override: Callable[[], float] = lambda: 1.0):
        self.spm = steps_per_mm
        self.tick_ms = tick_ms
        self.accel = accel                  # steps/tick per tick
        self.corner_speed = corner_speed    # steps/tick through sharp corners
        self.min_speed = 0.5
        self.override = override
        self.x = self.y = self.z = 0
        self.v = 0.0

    def set_position(self, x: int, y: int, z: int) -> None:
        self.x, self.y, self.z = x, y, z
        self.v = 0.0

    def feed_to_speed(self, feed_mm_min: float) -> float:
        return feed_mm_min / 60000.0 * self.tick_ms * self.spm

    def max_feed(self) -> float:
        return P.MAX_STEPS / self.tick_ms * 60000.0 / self.spm

    def _target(self, s: Segment, fx: int, fy: int, fz: int) -> float:
        dx, dy, dz = s.x - fx, s.y - fy, s.z - fz
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length == 0:
            return 0.0
        cap = P.MAX_STEPS * length / max(abs(dx), abs(dy), abs(dz))
        if s.rapid:
            return cap
        return max(self.min_speed, min(cap, self.feed_to_speed(s.feed) * self.override()))

    def ticks(self, s: Segment, nxt: Segment | None, spindle: bool) -> Iterator[P.Tick]:
        x0, y0, z0 = self.x, self.y, self.z
        dx, dy, dz = s.x - x0, s.y - y0, s.z - z0
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length == 0:
            return
        exit_v = 0.0
        if nxt is not None:
            nx, ny, nz = nxt.x - s.x, nxt.y - s.y, nxt.z - s.z
            nl = math.sqrt(nx * nx + ny * ny + nz * nz)
            if nl > 0:
                cos = (dx * nx + dy * ny + dz * nz) / (length * nl)
                nv = self._target(nxt, s.x, s.y, s.z)
                exit_v = nv if cos > 0.9 else min(nv, max(self.corner_speed * (cos + 1) / 1.9, self.corner_speed * 0.5))
        travelled = 0.0
        px, py, pz = x0, y0, z0
        while travelled < length - 1e-9:
            target = self._target(s, x0, y0, z0)
            ev = min(exit_v, target)
            brake = math.sqrt(ev * ev + 2 * self.accel * (length - travelled))
            self.v = max(self.min_speed, min(target, self.v + self.accel, brake))
            s2 = min(length, travelled + self.v)
            if s2 >= length:
                nxp, nyp, nzp = s.x, s.y, s.z
            else:
                f = s2 / length
                nxp = x0 + math.floor(dx * f + 0.5)
                nyp = y0 + math.floor(dy * f + 0.5)
                nzp = z0 + math.floor(dz * f + 0.5)
            t = P.Tick(_clamp(nxp - px), _clamp(nyp - py), _clamp(nzp - pz), spindle)
            px, py, pz = px + t.x, py + t.y, pz + t.z
            travelled = s2
            self.x, self.y, self.z = px, py, pz
            yield t
        while (self.x, self.y, self.z) != (s.x, s.y, s.z):   # only if clamping left a remainder
            t = P.Tick(_clamp(s.x - self.x), _clamp(s.y - self.y), _clamp(s.z - self.z), spindle)
            self.x, self.y, self.z = self.x + t.x, self.y + t.y, self.z + t.z
            yield t

    def dwell(self, seconds: float, spindle: bool) -> Iterator[P.Tick]:
        self.v = 0.0
        for _ in range(math.ceil(seconds * 1000 / self.tick_ms)):
            yield P.Tick(0, 0, 0, spindle)

    def estimate_seconds(self, segments: list[Segment], x: int, y: int, z: int) -> float:
        """Time at target speed, ignoring ramps; good enough for an ETA."""
        ticks = 0.0
        for s in segments:
            length = math.dist((x, y, z), (s.x, s.y, s.z))
            v = self._target(s, x, y, z)
            if v > 0:
                ticks += length / v
            x, y, z = s.x, s.y, s.z
        return ticks * self.tick_ms / 1000


def _clamp(d: int) -> int:
    return max(-P.MAX_STEPS, min(P.MAX_STEPS, int(d)))
