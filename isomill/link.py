"""Byte transport: the real CH340 port, or a simulated machine that behaves
the way the real one was measured to behave."""
from __future__ import annotations

import queue
import threading
import time

from . import protocol as P


class SerialLink:
    def __init__(self, port: str):
        import serial  # pyserial

        self.name = port
        self._s = serial.Serial(port, 9600, bytesize=8, parity="N", stopbits=1, timeout=0.2)
        self._s.dtr = True      # as Wegstr's serial library does
        self._s.rts = True
        self._closed = False

    def write(self, data: bytes) -> None:
        self._s.write(data)

    def read(self) -> bytes | None:
        """Blocks up to 0.2 s; returns b'' on timeout and None once closed.
        The CH340 driver can abort a read right after opening; unread bytes
        stay in the driver, so errors while the port is open are retried."""
        import serial

        if self._closed:
            return None
        try:
            return self._s.read(max(1, self._s.in_waiting))
        except (serial.SerialException, OSError):
            if self._closed or not self._s.is_open:
                return None
            time.sleep(0.001)
            return b""

    def close(self) -> None:
        self._closed = True
        try:
            self._s.close()
        except Exception:
            pass


class SimMachine:
    """Simulated controller.

    Measured behaviour it reproduces:
    - 0xFF packets queue (17 deep) and are answered on arrival; 0x3F packets
      wait for the queue, run, then answer.
    - Contact is checked only on ticks that move Z down. That includes
      contact with the side of the tool (2026-10-30, clip on the tool: five of
      five one-step dips were reported; empty packets, sideways moves and
      lifts never were).
    - A packet whose last moving tick is not its last tick is answered early,
      before that tick runs. A touch found after the answer is held and
      reported with the next answer, even to a settings packet; a held touch
      also stops the packet it is reported to.
    - The touch value is a down-positive Z count.
    The board is a warped, tilted surface 1.5 mm below the start position, with
    a raised conductive block from X = edge_x (150 mm) for edge-probing tests.
    """

    name = "SIM"

    def __init__(self, tick_ms: float = P.TICK_MS, steps_per_mm: float = 250.0):
        self.tick_ms = tick_ms
        self.spm = steps_per_mm
        self.x = self.y = self.z = 0          # tool tip, steps, Z up positive
        self.spindle = False
        self.board_top = -1.5
        self.warp = 0.08
        self.tilt_per_100 = 0.05
        self.edge_x = 150.0
        self.edge_y = -1e9                     # block occupies x >= edge_x and y >= edge_y
        self.edge_height = 3.0
        self.hole: tuple | None = None   # a plate with one hole: (x, y, radius) or (x, y, width, height)
        self.released = False
        self._latched: int | None = None      # touch found but not yet reported
        self._cv = threading.Condition()
        self._queue: list[bytes] = []
        self._waiting_move: bytes | None = None
        self._armed: bytes | None = None
        self._inbuf = bytearray()
        self._out: queue.Queue[bytes | None] = queue.Queue()
        self._closed = False
        threading.Thread(target=self._run, name="sim-machine", daemon=True).start()

    def surface_mm(self, x: float, y: float) -> float:
        if self.hole is not None:
            if len(self.hole) == 3:                     # round: (x, y, radius)
                hx, hy, hr = self.hole
                inside = (x - hx) ** 2 + (y - hy) ** 2 < hr * hr
            else:                                       # rectangular: (x, y, width, height), centred
                hx, hy, hw, hh = self.hole
                inside = abs(x - hx) < hw / 2 and abs(y - hy) < hh / 2
            return self.board_top - 10 if inside else self.board_top + self.edge_height
        if x >= self.edge_x and y >= self.edge_y:
            return self.board_top + self.edge_height
        dx, dy = (x - 35) / 60, (y + 20) / 60          # gentle dome around (35, -20)
        return self.board_top + self.warp * (1 - dx * dx - dy * dy) + self.tilt_per_100 * x / 100

    def contact(self) -> bool:
        """Electrical contact, as the machine's LED would show it."""
        return self.z / self.spm <= self.surface_mm(self.x / self.spm, self.y / self.spm)

    def _answer(self) -> bytes:
        if self._latched is not None:
            v, self._latched = self._latched, None
            return bytes((P.REPLY_TOUCH, v >> 8, v & 0xFF))
        return bytes((P.REPLY_READY,))

    def write(self, data: bytes) -> None:
        with self._cv:
            self._inbuf += data
            while self._inbuf:
                need = P.pc_frame_length(self._inbuf[0])
                if len(self._inbuf) < need:
                    return
                f = bytes(self._inbuf[:need])
                del self._inbuf[:need]
                if self.released and len(f) == 7:
                    self._out.put(bytes((P.REPLY_RELEASED,)))
                elif len(f) == 2:
                    self._out.put(self._answer())
                elif len(f) == 7 and f[0] == P.HEADER_MOVE:
                    if len(self._queue) < P.QUEUE_DEPTH:
                        self._queue.append(f)
                        self._out.put(bytes((P.REPLY_READY,)))
                    else:
                        self._waiting_move = f
                elif len(f) == 7:
                    self._armed = f
                self._cv.notify_all()

    def _tick(self, t: P.Tick) -> None:
        self.x += t.x
        self.y += t.y
        self.z += t.z
        self.spindle = t.spindle

    def _wait(self, next_t: float) -> float:
        next_t += self.tick_ms / 1000
        wait = next_t - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        elif wait < -0.1:
            next_t = time.perf_counter()
        return next_t

    def _run(self) -> None:
        next_t = time.perf_counter()
        while not self._closed:
            with self._cv:
                if self._queue:
                    job, armed = self._queue.pop(0), False
                elif self._armed is not None:
                    job, armed, self._armed = self._armed, True, None
                else:
                    self._cv.wait(0.05)
                    next_t = time.perf_counter()
                    continue
            ticks = [P.decode(job[1 + 2 * k], job[2 + 2 * k]) for k in range(3)]
            if not armed:
                for t in ticks:
                    self._tick(t)
                    next_t = self._wait(next_t)
            elif self._latched is not None:
                self._out.put(self._answer())        # held touch reported; this packet does not run
            else:
                last = max((k for k, t in enumerate(ticks) if t.x or t.y or t.z), default=-1)
                answered = False
                for k, t in enumerate(ticks):
                    if k == last and last < 2:
                        self._out.put(bytes((P.REPLY_READY,)))
                        answered = True
                    if t.z < 0:
                        # downward: contact is caught at the step it happens (repeated
                        # touches on the machine give the same value to the step)
                        self._tick(P.Tick(t.x, t.y, 0, t.spindle))
                        for _ in range(-t.z):
                            self.z -= 1
                            if self.contact():
                                self._latched = (1000 - self.z) & 0xFFFF
                                break
                        next_t = self._wait(next_t)
                        if self._latched is not None:
                            break
                    else:
                        self._tick(t)
                        next_t = self._wait(next_t)
                if not answered:
                    self._out.put(self._answer())
            with self._cv:
                if self._waiting_move is not None and len(self._queue) < P.QUEUE_DEPTH:
                    self._queue.append(self._waiting_move)
                    self._waiting_move = None
                    self._out.put(bytes((P.REPLY_READY,)))

    def read(self) -> bytes | None:
        try:
            d = self._out.get(timeout=0.2)
        except queue.Empty:
            return b""
        return d

    def close(self) -> None:
        self._closed = True
        with self._cv:
            self._cv.notify_all()
        self._out.put(None)
