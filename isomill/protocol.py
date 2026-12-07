"""Wire format of the Wegstr controller.

Reverse-engineered from Wegstr 3.2.0 and measured on the machine on
2026-10-29; see ../../wegstr-protocol.md. 9600 baud 8N1 over a CH340.

PC -> machine
  0xFF + 3 ticks (7 bytes)  motion, queued on the machine (~17 packets deep),
                            answered with 1 as soon as it is accepted
  0x3F + 3 ticks (7 bytes)  touch-armed motion: waits for the queue to drain,
                            runs, then answers 1, or 4 + value on touch
  0x7F n         (2 bytes)  settings; Wegstr sends n=4 every second when idle
Machine -> PC
  1 ready, 2 spindle overload, 3 machine released, 4 hi lo = touch, where the
  signed 16-bit value is the machine's own Z count (increasing downward).
"""
from __future__ import annotations

from dataclasses import dataclass

HEADER_MOVE = 0xFF
HEADER_TOUCH = 0x3F
HEADER_SETTING = 0x7F
MAX_STEPS = 14          # per axis per tick
QUEUE_DEPTH = 17        # 0xFF packets the machine accepts ahead
TICK_MS = 19.7          # measured: 59 ms per 3-tick packet

REPLY_READY, REPLY_OVERLOAD, REPLY_RELEASED, REPLY_TOUCH = 1, 2, 3, 4


@dataclass(frozen=True)
class Tick:
    x: int = 0
    y: int = 0
    z: int = 0
    spindle: bool = False


ZERO = Tick()


def encode(t: Tick) -> bytes:
    """Two bytes per tick, as Wegstr's encoder (com.cnc.wegstr.i.a) builds them."""
    for v in (t.x, t.y, t.z):
        if abs(v) > 15:
            raise ValueError(f"tick step {v} does not fit")
    a = abs(t.x) + (16 if t.x < 0 else 0)
    b = abs(t.y) + (16 if t.y < 0 else 0) + (64 if t.z < 0 else 0)
    n = abs(t.z)
    if n >= 8:
        a += (n - 8) << 5
        b += 32
    else:
        a += n << 5
    if t.spindle:
        b += 128
    return bytes((a, b))


def decode(a: int, b: int) -> Tick:
    x = a & 0x0F
    if a & 0x10:
        x = -x
    y = b & 0x0F
    if b & 0x10:
        y = -y
    z = ((a >> 5) & 7) + (8 if b & 0x20 else 0)
    if b & 0x40:
        z = -z
    return Tick(x, y, z, bool(b & 0x80))


def packet(header: int, ticks: list[Tick] | tuple[Tick, ...]) -> bytes:
    if len(ticks) != 3:
        raise ValueError("a packet holds exactly three ticks")
    return bytes((header,)) + b"".join(encode(t) for t in ticks)


def setting(n: int) -> bytes:
    return bytes((HEADER_SETTING, n & 0xFF))


def pc_frame_length(first: int) -> int:
    if first in (HEADER_MOVE, HEADER_TOUCH):
        return 7
    if first == HEADER_SETTING:
        return 2
    return 1


def reply_length(first: int) -> int:
    return 3 if first == REPLY_TOUCH else 1


def touch_value(frame: bytes) -> int:
    v = (frame[1] << 8) | frame[2]
    return v - 0x10000 if v & 0x8000 else v
