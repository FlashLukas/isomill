"""One request in flight at a time, as the controller expects: send a frame,
wait for its reply. Also finds the machine among the serial ports and keeps
a byte-level trace for diagnosing problems."""
from __future__ import annotations

import enum
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import protocol as P


class Reply(enum.Enum):
    READY = "ready"
    OVERLOAD = "overload"
    RELEASED = "released"
    TOUCH = "touch"
    TIMEOUT = "timeout"
    OTHER = "other"


_CODES = {P.REPLY_READY: Reply.READY, P.REPLY_OVERLOAD: Reply.OVERLOAD,
          P.REPLY_RELEASED: Reply.RELEASED, P.REPLY_TOUCH: Reply.TOUCH}


@dataclass
class Answer:
    reply: Reply
    value: int | None = None        # touch value
    latency_ms: float = 0.0


class Machine:
    def __init__(self, link, log: Callable[[str, str], None], trace_dir: Path | None = None):
        self.link = link
        self._log = log
        self._replies: queue.Queue[bytes] = queue.Queue()
        self._lock = threading.Lock()
        self._running = True
        self._t0 = time.perf_counter()
        self._trace = None
        if trace_dir is not None:
            trace_dir.mkdir(parents=True, exist_ok=True)
            path = trace_dir / time.strftime("trace_%Y%m%d_%H%M%S.csv")
            self._trace = open(path, "w", buffering=1, encoding="ascii")
            self._trace.write("t_ms,dir,hex\n")
        self.unsolicited: Callable[[Reply], None] | None = None
        threading.Thread(target=self._reader, name="machine-reader", daemon=True).start()

    def _trace_write(self, direction: str, data: bytes) -> None:
        if self._trace:
            self._trace.write(f"{(time.perf_counter() - self._t0) * 1000:.2f},{direction},{data.hex(' ')}\n")

    def _reader(self) -> None:
        buf = bytearray()
        while self._running:
            data = self.link.read()
            if data is None:
                break
            if not data:
                continue
            self._trace_write("M>PC", data)
            buf += data
            while buf and len(buf) >= P.reply_length(buf[0]):
                n = P.reply_length(buf[0])
                self._replies.put(bytes(buf[:n]))
                del buf[:n]

    def send(self, data: bytes, timeout: float = 2.0) -> Answer:
        with self._lock:
            while True:     # anything waiting here arrived unasked: overload or release
                try:
                    stale = self._replies.get_nowait()
                except queue.Empty:
                    break
                r = _CODES.get(stale[0], Reply.OTHER)
                self._log("warn", f"unsolicited machine message {stale.hex()} ({r.value})")
                if self.unsolicited:
                    self.unsolicited(r)
            t = time.perf_counter()
            self._trace_write("PC>M", data)
            self.link.write(data)
            try:
                frame = self._replies.get(timeout=timeout)
            except queue.Empty:
                return Answer(Reply.TIMEOUT, latency_ms=timeout * 1000)
            r = _CODES.get(frame[0], Reply.OTHER)
            return Answer(r, P.touch_value(frame) if r is Reply.TOUCH else None,
                          (time.perf_counter() - t) * 1000)

    def close(self) -> None:
        self._running = False
        self.link.close()
        if self._trace:
            self._trace.close()
            self._trace = None


def list_ports() -> list[dict]:
    from serial.tools import list_ports as lp

    return [{"port": p.device, "description": p.description,
             "wegstr_like": "CH340" in (p.description or "") or (p.vid == 0x1A86)}
            for p in lp.comports()]


def probe_port(port: str) -> bool:
    """Sends the empty touch-armed packet Wegstr's port search uses and waits
    500 ms for 1, 2 or 3."""
    from .link import SerialLink

    try:
        link = SerialLink(port)
    except Exception:
        return False
    try:
        link.write(P.packet(P.HEADER_TOUCH, (P.ZERO, P.ZERO, P.ZERO)))
        end = time.perf_counter() + 0.5
        while time.perf_counter() < end:
            d = link.read()
            if d:
                return d[0] in (1, 2, 3)
        return False
    finally:
        link.close()


def find_port() -> str | None:
    ports = sorted(list_ports(), key=lambda p: not p["wegstr_like"])
    for p in ports:
        if probe_port(p["port"]):
            return p["port"]
    return None
