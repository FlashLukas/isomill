"""Machine state and everything that moves it: connection, keep-alive,
jogging, running a job, pause/stop, tool changes, Z touch-off, height-map
probing and (experimental) XY edge probing.

Rules learned on the real machine (wegstr-protocol.md):
- Probing and the moves between touches use the touch-armed header only;
  a queued 0xFF move in a probe cycle shifts the machine's Z count.
- On every touch the PC's Z is re-based on the machine's touch value, as
  Wegstr does; otherwise the PC count drifts by about a packet per touch.
- 0xFF packets are acknowledged when queued (~1 s of motion ahead), so
  stopping a job takes up to that long; armed packets stop within ~60 ms.
"""
from __future__ import annotations

import copy
import enum
import json
import math
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from . import protocol as P
from .gcode import MOTION, Kind, Move, Program, parse
from .heightmap import HeightMap
from .link import SerialLink, SimMachine
from .machine import Answer, Machine, Reply, find_port
from .planner import Planner, Segment
from .settings import Settings


class State(str, enum.Enum):
    DISCONNECTED = "disconnected"
    IDLE = "idle"
    JOG = "jog"
    RUN = "run"
    HOLD = "hold"
    PROBE = "probe"
    ALARM = "alarm"


class UserError(Exception):
    """Something the user asked for that cannot be done now."""


class MachineError(Exception):
    """The machine did not behave as expected; motion has stopped."""


class Stopped(Exception):
    pass


class Controller:
    def __init__(self, settings: Settings, data_dir: Path, sim_tick_ms: float | None = None):
        self.s = settings
        self.data_dir = data_dir
        self.sim_tick_ms = sim_tick_ms
        self._lock = threading.RLock()
        self.machine: Machine | None = None
        self.sim: SimMachine | None = None
        self.port = ""
        self.state = State.DISCONNECTED
        self.message = ""
        # Machine coordinates: the machine has no switches or position query, so
        # its zero is wherever the user sets it, and the position is counted
        # from there, saved, and restored on the next connect.
        self.mpos = [0, 0, 0]               # machine position, steps
        self.wcs = {f"G{n}": [0, 0, 0] for n in range(54, 60)}   # work zeros, machine steps
        self.active_wcs = "G54"
        self.wco = self.wcs["G54"]          # the active work zero (same list object)
        self.position_note = ""             # why the position might not be trustworthy
        self._state_path = data_dir / "state.json"
        self._saved_mpos: list[int] | None = None
        self._saved_at = ""
        self._last_saved = None
        self._map_saved_version = 0
        self.spindle = False
        self.feed_override = 1.0
        self.program: Program | None = None
        self.estimate_s: float | None = None
        self.map: HeightMap | None = None
        self.map_version = 0
        self._map_obj: HeightMap | None = None    # the map _map_wco belongs to
        self._map_wco: list[int] | None = None    # X/Y work zero (steps) the map's coordinates refer to
        self.map_applied = False
        self.job = {"line": -1, "progress": 0.0, "started": None, "elapsed": 0.0, "eta": None}
        self.op: str | None = None
        self.op_progress: dict | None = None
        self.last_touch: dict | None = None
        self.last_edge: dict | None = None
        self.hold_allows_motion = False
        self._op_thread: threading.Thread | None = None
        self._job_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._resume = threading.Event()
        self._jog_stop = threading.Event()
        self._queue_end = 0.0
        self._touch_c: int | None = None
        self._hold_seconds = 0.0
        self.in_flight = [0, 0, 0]
        self._jog_dirs = (0.0, 0.0, 0.0)
        self._jog_vmax = 1.0
        self.last_contact_test: dict | None = None
        self.probe_files: list[Program] = []     # extra G-code whose cuts count for probing
        self._log: deque = deque(maxlen=1000)
        self._log_id = 0
        log_dir = data_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self._logfile = open(log_dir / time.strftime("session_%Y%m%d_%H%M%S.log"), "a", buffering=1, encoding="utf-8")
        self._load_state()
        threading.Thread(target=self._keepalive, name="keepalive", daemon=True).start()

    # ------------------------------------------------------------ saved state

    # The simulator keeps its own files, so a simulated session can never
    # overwrite the real machine's position, work zeros or height map.
    def _state_file(self, sim: bool) -> Path:
        return self.data_dir / ("state_sim.json" if sim else "state.json")

    def _map_file(self, sim: bool) -> Path:
        return self.data_dir / ("heightmap_last_sim.csv" if sim else "heightmap_last.csv")

    def _load_state(self, sim: bool = False) -> None:
        self._state_kind = sim
        self._saved_mpos = None
        self._state_path = self._state_file(sim)
        try:
            st = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            st = {}
        except Exception as e:
            self.log("warn", f"could not read {self._state_path}: {e}")
            st = {}
        for name, v in st.get("wcs", {}).items():
            if name in self.wcs and len(v) == 3:
                self.wcs[name][:] = [int(a) for a in v]
        if st.get("active_wcs") in self.wcs:
            self.active_wcs = st["active_wcs"]
            self.wco = self.wcs[self.active_wcs]
        if st.get("mpos") and len(st["mpos"]) == 3:
            self._saved_mpos = [int(a) for a in st["mpos"]]
            self._saved_at = st.get("saved_at", "")
        path = self._map_file(sim)
        if path.exists():
            try:
                self.map = HeightMap.from_csv(path.read_text(encoding="utf-8"))
                self.map.source += " (from the last session)"
                self.map_applied = False
                self.map_version += 1
                self._map_saved_version = self.map_version
                self.log("info", "height map from the last session loaded but not applied; "
                                 "tick 'level with the height map' if the board has not moved")
            except Exception as e:
                self.log("warn", f"could not read the last height map: {e}")

    def _save_map(self) -> None:
        if self.map is not None and self.map.complete:
            try:
                self._map_file(self._state_kind).write_text(self.map.to_csv(), encoding="utf-8")
            except Exception as e:
                self.log("warn", f"could not save the height map: {e}")

    def map_coverage(self) -> str | None:
        """None if the loaded job's cuts lie inside the height map, else a description."""
        hm, p = self.map, self.program
        if hm is None or p is None or p.cut_bounds is None:
            return None
        x0, y0, x1, y1 = p.cut_bounds
        mx1, my1 = hm.x0 + hm.dx * (hm.nx - 1), hm.y0 + hm.dy * (hm.ny - 1)
        over = max(hm.x0 - x0, x1 - mx1, hm.y0 - y0, y1 - my1)
        if over <= 0.05:
            return None
        return (f"the job cuts up to {over:.1f} mm outside the height map "
                f"(map X {hm.x0:.1f}…{mx1:.1f}, Y {hm.y0:.1f}…{my1:.1f}); outside it the edge values are used")

    def _save_state(self, force: bool = False) -> None:
        snap = (tuple(self.mpos), tuple(tuple(v) for v in self.wcs.values()), self.active_wcs)
        if snap == self._last_saved and not force:
            return
        data = {"mpos": self.mpos, "wcs": self.wcs, "active_wcs": self.active_wcs,
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "note": "machine position in steps from the user-set machine zero; work zeros G54-G59 in machine steps"}
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self._state_path)
        self._last_saved = snap
        self._saved_mpos = list(self.mpos)
        self._saved_at = data["saved_at"]

    # ------------------------------------------------- coordinate systems

    def _sync_map(self) -> None:
        """Keeps the height map on the same place of the board. The map is in
        work coordinates, so when the X/Y work zero moves (zeroing, typing a
        coordinate, corner or hole probe, another G54-G59), the map moves the
        opposite way. A new map belongs to the work zero active when it is
        first seen; call this before and after changing the work zero."""
        with self._lock:
            hm = self.map
            if hm is None:
                self._map_obj = self._map_wco = None
                return
            if hm is not self._map_obj or self._map_wco is None:
                self._map_obj, self._map_wco = hm, list(self.wco[:2])
                return
            dx = (self._map_wco[0] - self.wco[0]) / self.spm[0]
            dy = (self._map_wco[1] - self.wco[1]) / self.spm[1]
            if dx == 0 and dy == 0:
                return
            hm.shift(dx, dy)
            self._map_wco = list(self.wco[:2])
            self.map_version += 1
        self.log("info", f"height map moved with the work zero (X {dx:+.3f}, Y {dy:+.3f} mm); "
                         "it stays on the same place of the board")

    def select_wcs(self, name: str) -> None:
        name = name.upper()
        if name not in self.wcs:
            raise UserError("work coordinate system must be G54 to G59")
        with self._lock:
            if self.state is State.RUN:
                raise UserError("not while a job is running")
            self._sync_map()
            self.active_wcs = name
            self.wco = self.wcs[name]
            self._sync_map()
        self.log("info", f"work coordinates {name}")
        self._save_state()

    def set_machine_zero(self, x: bool, y: bool, z: bool) -> None:
        """Defines machine zero at the current position. Work zeros keep their
        physical place, so they shift by the same amount."""
        with self._lock:
            if self.state not in (State.IDLE, State.HOLD) or self._op_alive():
                raise UserError(f"not possible while {self.state.value}")
            self._sync_map()
            for i, f in enumerate((x, y, z)):
                if not f:
                    continue
                d = self.mpos[i]
                self.mpos[i] = 0
                for v in self.wcs.values():
                    v[i] -= d
                if i < 2 and self._map_wco is not None:
                    self._map_wco[i] -= d          # work coordinates, and the map, are unchanged
                if i == 2 and self._touch_c is not None:
                    self._touch_c -= d
                if self.last_touch:
                    self.last_touch["m"][i] -= d
            self.position_note = ""
        self.log("info", "machine zero set for " + "".join(a for a, f in zip("XYZ", (x, y, z)) if f))
        self._save_state(force=True)

    def _limit_problem(self, steps: list[int]) -> str | None:
        """None if the machine position is inside the soft limits (or limits are off)."""
        if not self.s.limits_enabled:
            return None
        lim = ((self.s.limit_x_min, self.s.limit_x_max), (self.s.limit_y_min, self.s.limit_y_max),
               (self.s.limit_z_min, self.s.limit_z_max))
        for i, a in enumerate("XYZ"):
            v = steps[i] / self.spm[i]
            if v < lim[i][0] - 1e-6 or v > lim[i][1] + 1e-6:
                return f"machine {a} {v:.2f} is outside the soft limits {lim[i][0]:g} … {lim[i][1]:g} mm"
        return None

    # ---------------------------------------------------------------- logging

    def log(self, level: str, text: str) -> None:
        with self._lock:
            self._log_id += 1
            self._log.append({"id": self._log_id, "t": time.time(), "level": level, "text": text})
        self._logfile.write(f"{time.strftime('%H:%M:%S')} {level:5} {text}\n")

    def log_since(self, last_id: int) -> list[dict]:
        with self._lock:
            return [e for e in self._log if e["id"] > last_id]

    # ------------------------------------------------------------ coordinates

    @property
    def spm(self) -> tuple[float, float, float]:
        return (self.s.steps_per_mm_x, self.s.steps_per_mm_y, self.s.steps_per_mm_z)

    def work_mm(self) -> list[float]:
        return [(self.mpos[i] - self.wco[i]) / self.spm[i] for i in range(3)]

    def to_steps(self, x: float, y: float, z: float) -> list[int]:
        return [round(v * self.spm[i]) + self.wco[i] for i, v in enumerate((x, y, z))]

    def _planner(self, job: bool = False) -> Planner:
        pl = Planner(self.s.steps_per_mm_x, self.s.tick_ms, self.s.accel, self.s.corner_speed,
                     (lambda: self.feed_override) if job else (lambda: 1.0))
        pl.set_position(*self.mpos)
        return pl

    def _speed_to_feed(self, steps_per_tick: float) -> float:
        return steps_per_tick * 60000.0 / (self.s.tick_ms * self.s.steps_per_mm_x)

    # ------------------------------------------------------------- connection

    def connect(self, port: str | None = None) -> None:
        with self._lock:
            if self._busy():
                raise UserError("stop the current operation first")
        self.disconnect()
        port = (port or self.s.port or "").strip()
        is_sim = port.upper() == "SIM"
        if is_sim != self._state_kind:       # switching between simulator and machine: swap saved state
            with self._lock:
                for v in self.wcs.values():
                    v[:] = [0, 0, 0]
                self.active_wcs = "G54"
                self.wco = self.wcs["G54"]
                self.map = None
                self.map_applied = False
                self.map_version += 1
                self._last_saved = None
                self._load_state(is_sim)
        if port.upper() == "SIM":
            self.sim = SimMachine(self.sim_tick_ms or self.s.tick_ms, self.s.steps_per_mm_z)
            link = self.sim
        else:
            if not port:
                self.log("info", "searching serial ports for the machine")
                port = find_port() or ""
                if not port:
                    raise UserError("no Wegstr machine answered on any serial port")
            try:
                link = SerialLink(port)
            except Exception as e:
                raise UserError(f"cannot open {port}: {e}. Is Wegstr still running?")
        m = Machine(link, self.log, self.data_dir / "traces")
        empty = P.packet(P.HEADER_TOUCH, (P.ZERO, P.ZERO, P.ZERO))
        ans = Answer(Reply.TIMEOUT)
        for _ in range(3):
            ans = m.send(empty, timeout=1.0)
            if ans.reply is not Reply.TIMEOUT:
                break
        if ans.reply not in (Reply.READY, Reply.OVERLOAD, Reply.RELEASED, Reply.TOUCH):
            m.close()
            raise UserError(f"{link.name} did not answer like a Wegstr machine")
        m.send(P.setting(self.s.setting_byte), timeout=1.0)
        m.unsolicited = self._unsolicited
        with self._lock:
            self.machine = m
            self.port = link.name
            if self.s.restore_position and self._saved_mpos is not None:
                self.mpos = list(self._saved_mpos)
                if self.sim is not None:        # the simulated machine is where it was left
                    self.sim.x, self.sim.y, self.sim.z = self.mpos
                self.position_note = (f"position restored from {self._saved_at}; "
                                      "if the machine was switched off or moved by hand, set machine zero again")
                self.log("warn", "machine " + self.position_note)
            else:
                self.mpos = [0, 0, 0]
                self.position_note = "no saved position: machine zero is where the machine was at connect"
            self._touch_c = None
            self.spindle = False
            self.state = State.IDLE if ans.reply in (Reply.READY, Reply.TOUCH) else State.ALARM
            self.message = "" if self.state is State.IDLE else f"machine reports {ans.reply.value}"
        self.log("info", f"connected on {link.name}")

    def disconnect(self) -> None:
        self._stop.set()
        self._resume.set()
        self._jog_stop.set()
        for t in (self._op_thread, self._job_thread):
            if t and t.is_alive():
                t.join(timeout=3)
        with self._lock:
            if self.machine:
                self._save_state(force=True)
                self.machine.close()
                self.log("info", "disconnected")
            self.machine = None
            self.sim = None
            self.state = State.DISCONNECTED
            self.message = ""
            self.op = None

    def _unsolicited(self, r: Reply) -> None:
        if r is Reply.RELEASED:
            self.message = "Machine released (stop control)"
        elif r is Reply.OVERLOAD:
            self.message = "Spindle overloaded"

    def _keepalive(self) -> None:
        misses = 0
        while True:
            time.sleep(1.0)
            with self._lock:
                m = self.machine
                ok = m is not None and self.state in (State.IDLE, State.HOLD, State.ALARM) and not self._op_alive()
                if m is not None:
                    try:
                        self._save_state()      # only writes when something changed
                    except Exception as e:
                        self.log("warn", f"could not save the position: {e}")
                if self.map_version != self._map_saved_version and not self._op_alive():
                    self._map_saved_version = self.map_version
                    if self.map is None:
                        self._map_file(self._state_kind).unlink(missing_ok=True)
                    else:
                        self._save_map()
            if not ok:
                continue
            try:
                ans = m.send(P.setting(self.s.setting_byte), timeout=1.0)
            except Exception as e:
                self.log("error", f"keep-alive failed: {e}")
                continue
            if ans.reply is Reply.TOUCH:      # a held touch surfaced on the keep-alive
                with self._lock:
                    self._on_touch(ans.value)
                self.log("info", f"touch reported late, on the keep-alive (value {ans.value})")
            if ans.reply is Reply.TIMEOUT:
                misses += 1
                if misses == 3:
                    self.log("error", "machine stopped answering")
                    with self._lock:
                        self.state = State.ALARM
                        self.message = "Machine not answering - check cable and power, then reconnect"
            else:
                misses = 0

    # ---------------------------------------------------------- op framework

    def _op_alive(self) -> bool:
        return self._op_thread is not None and self._op_thread.is_alive()

    def _busy(self) -> bool:
        return self._op_alive() or (self._job_thread is not None and self._job_thread.is_alive())

    def _start(self, name: str, fn, state: State, allow_in_hold: bool = True) -> None:
        with self._lock:
            if self.machine is None:
                raise UserError("not connected")
            if self._op_alive():
                raise UserError(f"busy: {self.op}")
            in_hold = self.state is State.HOLD and self.hold_allows_motion and allow_in_hold
            if self.state is not State.IDLE and not in_hold:
                raise UserError(f"not possible while {self.state.value}"
                                + (" (pause is mid-move; only tool-change and M0 pauses allow motion)"
                                   if self.state is State.HOLD else ""))
            prev = self.state
            self._stop.clear()
            self.state = state
            self.op = name
            self.op_progress = None
            t = threading.Thread(target=self._run_op, args=(name, fn, prev), name=name, daemon=True)
            self._op_thread = t
        t.start()

    def _run_op(self, name: str, fn, prev: State) -> None:
        ok = False
        try:
            fn()
            ok = True
        except Stopped:
            self.log("warn", f"{name} stopped")
        except UserError as e:
            self.log("error", f"{name}: {e}")
        except MachineError as e:
            self.log("error", f"{name}: {e}")
            with self._lock:
                self.state = State.ALARM
                self.message = str(e)
        except Exception as e:
            self.log("error", f"{name} failed: {e}\n{traceback.format_exc()}")
        finally:
            with self._lock:
                self.op = None
                if self.state is not State.ALARM:
                    self.state = State.HOLD if prev is State.HOLD else State.IDLE
            if not ok:
                self.op_progress = None

    def stop(self) -> None:
        self._stop.set()
        self._jog_stop.set()
        self._resume.set()

    def clear_alarm(self) -> None:
        with self._lock:
            if self.state is State.ALARM and not self._busy():
                self.state = State.IDLE
                self.message = ""

    # ----------------------------------------------------------- sending

    def _send(self, data: bytes) -> Answer:
        m = self.machine
        if m is None:
            raise MachineError("not connected")
        ans = m.send(data)
        if ans.reply is Reply.TIMEOUT:
            raise MachineError("machine did not answer within 2 s")
        return ans

    def _packet(self, ticks: list[P.Tick], armed: bool) -> Answer:
        ticks = list(ticks)
        while len(ticks) < 3:
            ticks.append(P.Tick(0, 0, 0, self.spindle))
        ans = self._send(P.packet(P.HEADER_TOUCH if armed else P.HEADER_MOVE, ticks))
        now = time.perf_counter()
        if ans.reply is Reply.READY:
            for t in ticks:
                self.mpos[0] += t.x
                self.mpos[1] += t.y
                self.mpos[2] += t.z
            if armed:
                self._queue_end = now
            else:
                tick_ms = self.sim_tick_ms if self.sim is not None and self.sim_tick_ms else self.s.tick_ms
                self._queue_end = max(now, self._queue_end) + 3 * tick_ms / 1000
            # Measured 2026-10-30: a packet whose last moving tick is not its last
            # tick is answered before that tick runs, and a touch found on it is
            # held and reported with the NEXT answer. So after such a packet that
            # moves Z down, collect at once with an empty armed packet; otherwise
            # the touch would surface later, for example on a keep-alive.
            last = max((k for k, t in enumerate(ticks) if t.x or t.y or t.z), default=-1)
            if armed and last < 2 and any(t.z < 0 for t in ticks):
                chk = self._send(P.packet(P.HEADER_TOUCH, [P.Tick(0, 0, 0, self.spindle)] * 3))
                if chk.reply is Reply.TOUCH:
                    self.in_flight = [0, 0, 0]
                    self._on_touch(chk.value)
                    return chk
                if chk.reply is not Reply.READY:
                    return chk
        elif ans.reply is Reply.TOUCH:
            # Part of this packet ran before contact; how much is not reported.
            self.in_flight = [sum(t.x for t in ticks), sum(t.y for t in ticks), sum(t.z for t in ticks)]
            self._on_touch(ans.value)
        return ans

    def _dip_contact(self) -> bool:
        """True if the tool touches copper anywhere, including with its side.
        The firmware checks contact only on ticks that move Z down, so dip one
        step (0.004 mm), collect the answer, and step back up. Measured
        2026-10-30 with the clip on the tool: 5 of 5 dips reported the contact;
        empty packets without a dip never did."""
        sp = self.spindle
        ans = self._packet([P.Tick(0, 0, -1, sp), P.Tick(0, 0, 0, sp), P.Tick(0, 0, 0, sp)], armed=True)
        if ans.reply not in (Reply.READY, Reply.TOUCH):
            self._motion_reply(ans)
        up = self._packet([P.Tick(0, 0, 1, sp), P.Tick(0, 0, 0, sp), P.Tick(0, 0, 0, sp)], armed=True)
        if up.reply not in (Reply.READY, Reply.TOUCH):
            self._motion_reply(up)
        return ans.reply is Reply.TOUCH

    def _on_touch(self, value: int) -> None:
        # The touch value is the machine's Z count, increasing downward.
        if self._touch_c is None:
            self._touch_c = self.mpos[2] + value
        self.mpos[2] = self._touch_c - value
        self.last_touch = {"value": value, "m": list(self.mpos), "t": time.time()}

    def _wait_queue(self) -> None:
        dt = self._queue_end - time.perf_counter() + 0.15
        if dt > 0:
            time.sleep(dt)

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise Stopped()

    def _move(self, target: list[int], speed: float, armed: bool = True) -> Answer:
        """Straight move to machine steps at speed steps/tick. Returns on touch."""
        problem = self._limit_problem(target)
        if problem:
            raise UserError(f"move refused: {problem}")
        pl = self._planner()
        # At full speed, limit each axis to 14 steps/tick rather than the path,
        # so diagonal travel is not slowed to 10 per axis.
        seg = Segment(target[0], target[1], target[2], feed=self._speed_to_feed(speed),
                      rapid=speed >= P.MAX_STEPS)
        buf: list[P.Tick] = []
        for t in pl.ticks(seg, None, self.spindle):
            buf.append(t)
            if len(buf) == 3:
                ans = self._packet(buf, armed)
                buf = []
                if ans.reply is not Reply.READY:
                    return self._motion_reply(ans)
                self._check_stop()
        if buf:
            ans = self._packet(buf, armed)
            if ans.reply is not Reply.READY:
                return self._motion_reply(ans)
        return Answer(Reply.READY)

    def _motion_reply(self, ans: Answer) -> Answer:
        if ans.reply is Reply.OVERLOAD:
            raise MachineError("spindle overloaded")
        if ans.reply is Reply.RELEASED:
            raise MachineError("machine released (stop control)")
        if ans.reply is Reply.OTHER:
            raise MachineError("unexpected reply from the machine")
        return ans

    def _move_rel(self, dx_mm: float, dy_mm: float, dz_mm: float, speed: float, armed: bool = True) -> Answer:
        t = [self.mpos[i] + round(d * self.spm[i]) for i, d in enumerate((dx_mm, dy_mm, dz_mm))]
        return self._move(t, speed, armed)

    # ----------------------------------------------------------------- manual

    def _jog_speed(self, feed: float | None) -> float:
        """Jog feed in mm/min (None = the setting) to steps/tick, capped by the machine."""
        f = self.s.jog_feed if not feed or feed <= 0 else feed
        return max(0.05, min(P.MAX_STEPS, self._planner().feed_to_speed(f)))

    def jog_start(self, dx: int, dy: int, dz: int, feed: float | None = None) -> None:
        """Jogs until jog_stop(). Called again while jogging, it steers: the
        direction (for example X and Y together) and speed change on the fly."""
        n = math.sqrt(dx * dx + dy * dy + dz * dz)
        if n == 0:
            raise UserError("no direction")
        with self._lock:
            self._jog_dirs = (dx / n, dy / n, dz / n)
            self._jog_vmax = self._jog_speed(feed)
            if self.op == "jog" and self._op_alive() and not self._jog_stop.is_set():
                return
            stopping = self._op_thread if self.op == "jog" and self._op_alive() else None
        if stopping is not None:        # a jog that is just ending: let it finish (one packet, ~60 ms)
            stopping.join(timeout=0.5)

        def run():
            v = 0.0
            acc = [0.0, 0.0, 0.0]
            dirs = None
            armed = self.s.jog_armed
            deadline = time.time() + 300
            while not self._jog_stop.is_set() and time.time() < deadline:
                self._check_stop()
                if self._jog_dirs != dirs:          # new direction: ramp up again from a slow start
                    dirs = self._jog_dirs
                    v = min(3.0, self._jog_vmax)
                    acc = [0.0, 0.0, 0.0]
                vmax = self._jog_vmax
                buf = []
                for _ in range(3):
                    v = min(vmax, v + 1)
                    steps = []
                    for i in range(3):
                        acc[i] += dirs[i] * v
                        s = max(-P.MAX_STEPS, min(P.MAX_STEPS, round(acc[i])))
                        acc[i] -= s
                        steps.append(s)
                    buf.append(P.Tick(*steps, self.spindle))
                ahead = [self.mpos[0] + sum(t.x for t in buf), self.mpos[1] + sum(t.y for t in buf),
                         self.mpos[2] + sum(t.z for t in buf)]
                problem = self._limit_problem(ahead)
                if problem:
                    self.log("warn", f"jog stopped at the soft limit: {problem}")
                    break
                if not armed:          # keep the queue short so the jog stops promptly
                    while self._queue_end - time.perf_counter() > 0.1:
                        time.sleep(0.01)
                ans = self._packet(buf, armed)
                if ans.reply is Reply.TOUCH:
                    self.log("info", f"touch, jog stopped (value {ans.value})")
                    return
                if ans.reply is not Reply.READY:
                    self._motion_reply(ans)
                # The firmware checks contact only while Z moves down. Slow
                # sideways jogs therefore dip Z one step after every move to check
                # (a third of the speed, overshoot at most one packet).
                sideways = any(t.x or t.y for t in buf)
                if (armed and sideways and self.s.jog_side_check_feed > 0
                        and self._jog_vmax <= self._jog_speed(self.s.jog_side_check_feed) + 1e-9):
                    if self._dip_contact():
                        self.log("info", "contact, sideways jog stopped")
                        return
            self._wait_queue()

        self._jog_stop.clear()
        self._start("jog", run, State.JOG)

    def jog_stop(self) -> None:
        self._jog_stop.set()

    def jog_step(self, dx: float, dy: float, dz: float, feed: float | None = None) -> None:
        speed = self._jog_speed(feed)

        def run():
            ans = self._move_rel(dx, dy, dz, speed, self.s.jog_armed)
            if ans.reply is Reply.TOUCH:
                self.log("info", f"touch, step stopped (value {ans.value})")
            elif self.s.jog_armed and (dx or dy) and self.s.jog_side_check_feed > 0:
                # sideways steps are never stopped by the firmware: at least report contact afterwards
                if self._dip_contact():
                    self.log("warn", "contact after the sideways step")
            self._wait_queue()

        self._start("step", run, State.JOG)

    def zero(self, x: bool, y: bool, z: bool) -> None:
        with self._lock:
            if self.state not in (State.IDLE, State.HOLD):
                raise UserError(f"not possible while {self.state.value}")
            self._sync_map()
            for i, f in enumerate((x, y, z)):
                if f:
                    self.wco[i] = self.mpos[i]
            self._sync_map()
            if z and self.map:
                w = self.work_mm()
                self.map.ref_x, self.map.ref_y = w[0], w[1]
                self.map_version += 1
        self.log("info", "work zero set for " + "".join(a for a, f in zip("XYZ", (x, y, z)) if f))

    def set_work_coordinate(self, axis: str, value: float) -> None:
        """Makes the current position read `value` on one axis of the active
        work system (like G10 L20). Zeroing is the special case value = 0."""
        i = "xyz".index(axis.lower())
        with self._lock:
            if self.state not in (State.IDLE, State.HOLD):
                raise UserError(f"not possible while {self.state.value}")
            self._sync_map()
            self.wco[i] = self.mpos[i] - round(value * self.spm[i])
            self._sync_map()
            if i == 2 and self.map:
                w = self.work_mm()
                self.map.ref_x, self.map.ref_y = w[0], w[1]
                self.map_version += 1
        self.log("info", f"{self.active_wcs}: {axis.upper()} set to {value:g} here")

    def go_to_zero(self) -> None:
        def run():
            w = self.work_mm()
            safe = max(w[2], self.s.safe_z)
            if self._move(self.to_steps(w[0], w[1], safe), P.MAX_STEPS).reply is Reply.TOUCH:
                raise UserError("touch while lifting")
            if self._move(self.to_steps(0, 0, safe), P.MAX_STEPS).reply is Reply.TOUCH:
                raise UserError("touch while moving to X0 Y0")
            self.log("info", f"at X0 Y0, Z {safe:.2f}")

        self._start("go to zero", run, State.JOG)

    def go_to(self, x: float | None, y: float | None, z: float | None, machine: bool = False) -> None:
        """Moves to the given coordinates; None keeps that axis. Work mm of the
        active system, or machine mm. When X or Y change, the tool first rises
        to safe Z and travels there; without a Z it stays at that height. Z
        moves down are touch-armed and stop on copper; the last 0.5 mm above
        work Z0 is taken slowly."""
        if x is None and y is None and z is None:
            raise UserError("give at least one coordinate")
        cur = self.work_mm()

        def work(i, v):
            if v is None:
                return None
            return (v * self.spm[i] - self.wco[i]) / self.spm[i] if machine else v

        tx, ty, tz = work(0, x), work(1, y), work(2, z)
        tx = cur[0] if tx is None else tx
        ty = cur[1] if ty is None else ty
        moves_xy = abs(tx - cur[0]) > 1e-6 or abs(ty - cur[1]) > 1e-6
        problem = self._limit_problem(self.to_steps(tx, ty, tz if tz is not None else max(cur[2], self.s.safe_z)))
        if problem:
            raise UserError(f"outside the soft limits: {problem}")

        def run():
            w = self.work_mm()
            zt = w[2]
            if moves_xy:
                zt = max(w[2], self.s.safe_z)
                if self._move(self.to_steps(w[0], w[1], zt), P.MAX_STEPS).reply is Reply.TOUCH:
                    raise UserError("touch while lifting")
                if self._move(self.to_steps(tx, ty, zt), P.MAX_STEPS).reply is Reply.TOUCH:
                    raise UserError("touch while travelling")
            if tz is not None and abs(tz - zt) > 1e-6:
                slow_from = 0.5
                if tz < slow_from < zt:
                    if self._move(self.to_steps(tx, ty, slow_from), P.MAX_STEPS).reply is Reply.TOUCH:
                        self.log("warn", f"touched copper above the target, at Z {self.work_mm()[2]:.3f}; stopped")
                        return
                speed = 4 if tz < slow_from else P.MAX_STEPS
                if self._move(self.to_steps(tx, ty, tz), speed).reply is Reply.TOUCH:
                    self.log("warn", f"touched copper above the target, at Z {self.work_mm()[2]:.3f}; stopped")
                    return
            w = self.work_mm()
            self.log("info", f"at X{w[0]:.3f} Y{w[1]:.3f} Z{w[2]:.3f} ({self.active_wcs})")

        self._start("go to", run, State.JOG)

    def set_spindle(self, on: bool) -> None:
        with self._lock:
            if self._op_alive() or self.state not in (State.IDLE, State.HOLD):
                raise UserError("spindle can be switched only when idle or paused")
            self.spindle = on
            self._packet([P.Tick(0, 0, 0, on)] * 3, armed=False)
        self.log("info", f"spindle {'on' if on else 'off'}")

    # -------------------------------------------------------------------- job

    def load_program(self, name: str, text: str) -> dict:
        with self._lock:
            if self._job_thread and self._job_thread.is_alive():
                raise UserError("a job is running")
        prog = parse(name, text, self.s.arc_tolerance)
        pl = self._planner()
        segs = [Segment(*self.to_steps(m.x, m.y, m.z), feed=m.feed, rapid=m.kind is Kind.RAPID)
                for m in prog.moves if m.kind in MOTION]
        est = pl.estimate_seconds(segs, *self.mpos)
        est += sum(m.seconds for m in prog.moves if m.kind is Kind.DWELL)
        with self._lock:
            self.program = prog
            self.estimate_s = est
            self.job = {"line": -1, "progress": 0.0, "started": None, "elapsed": 0.0, "eta": est}
        self.log("info", f"loaded {name}: {len(prog.lines)} lines, {len(prog.moves)} moves, "
                         f"about {est / 60:.1f} min" + (f", {len(prog.warnings)} warnings" if prog.warnings else ""))
        if self.map is not None:
            cov = self.map_coverage()
            self.log("warn" if cov else "info",
                     f"height map kept ({'applied' if self.map_applied else 'not applied'})" + (f"; {cov}" if cov else ""))
        if prog.wcs_used:
            self.log("info", f"the program selects {', '.join(prog.wcs_used)}")
        return prog.summary()

    def start_job(self, from_line: int = 1) -> None:
        """Run the program, or continue it from a 1-based source line: the lines
        before it are skipped, apart from work-zero and spindle changes, and the
        tool goes there at safe Z first."""
        with self._lock:
            if self.program is None:
                raise UserError("no program loaded")
            from_line = int(from_line or 1)
            if from_line > 1:
                if from_line > len(self.program.lines):
                    raise UserError(f"the program has only {len(self.program.lines)} lines")
                if not any(m.line >= from_line - 1 and m.kind in MOTION for m in self.program.moves):
                    raise UserError(f"nothing moves from line {from_line} on")
                if any(m.kind is Kind.END and m.line < from_line - 1 for m in self.program.moves):
                    raise UserError(f"the program ends before line {from_line}")
            if self.machine is None:
                raise UserError("not connected")
            if self.state is not State.IDLE or self._busy():
                raise UserError(f"not possible while {self.state.value}")
            if self.map_applied and self.map and not self.map.complete:
                raise UserError("the height map is incomplete; probe it again or switch levelling off")
            if self.s.limits_enabled:
                wcs = self.active_wcs
                for m in self.program.moves:
                    if m.kind is Kind.WCS:
                        wcs = m.text
                    elif m.kind in MOTION:
                        steps = [round(v * self.spm[i]) + self.wcs[wcs][i] for i, v in enumerate((m.x, m.y, m.z))]
                        problem = self._limit_problem(steps)
                        if problem:
                            raise UserError(f"line {m.line + 1} would leave the soft limits ({problem}) "
                                            f"with the {wcs} work zero")
            self._stop.clear()
            self._pause.clear()
            self._resume.clear()
            self.state = State.RUN
            self.message = ""
            self.job.update(started=time.time(), line=from_line - 2, progress=0.0)
            t = threading.Thread(target=self._run_job, args=(from_line - 1,), name="job", daemon=True)
            self._job_thread = t
        t.start()

    def pause(self) -> None:
        if self.state is State.RUN:
            self._pause.set()

    def resume(self) -> None:
        with self._lock:
            if self.state is State.HOLD and not self._op_alive():
                self._resume.set()
            elif self.state is State.HOLD:
                raise UserError(f"wait for {self.op} to finish")

    def _hold(self, message: str, allows_motion: bool) -> None:
        with self._lock:
            self._resume.clear()
            self.state = State.HOLD
            self.message = message
            self.hold_allows_motion = allows_motion
        self.log("warn", f"hold: {message}")
        held = time.time()
        while not self._resume.wait(0.1):
            pass
        self._hold_seconds += time.time() - held
        self._check_stop()
        with self._lock:
            self.state = State.RUN
            self.message = ""
            self.hold_allows_motion = False
        self.log("info", "resumed")

    def _job_check(self) -> bool:
        self._check_stop()
        if self._pause.is_set():
            self._pause.clear()
            self._wait_queue()
            self._hold("Paused", allows_motion=False)
            return True
        return False

    def _job_packet(self, buf: list[P.Tick]) -> None:
        while True:
            ans = self._packet(buf, armed=False)
            if ans.reply is Reply.READY:
                return
            if ans.reply in (Reply.OVERLOAD, Reply.RELEASED):
                # Not accepted: the same packet is sent again after resume.
                self._wait_queue()
                self._hold("Spindle overloaded" if ans.reply is Reply.OVERLOAD
                           else "Machine released (stop control)", allows_motion=False)
                continue
            raise MachineError(f"unexpected reply {ans.reply.value} during the job")

    def _segment(self, m) -> Segment:
        return Segment(*self.to_steps(m.x, m.y, m.z), feed=m.feed, rapid=m.kind is Kind.RAPID)

    def _continue_from(self, moves: list[Move], k: int, pl: Planner) -> tuple[list[Move], float, bool]:
        """The moves to run when continuing at moves[k]. Work-zero and spindle
        changes before it are replayed; the tool rises to safe Z, travels to
        where moves[k] starts, and feeds down the last part. Also returns the
        estimated time of the skipped part and whether it cut."""
        spindle = cut = False
        last = None
        skipped = 0.0
        x, y, z = self.mpos
        for m in moves[:k]:
            if m.kind is Kind.WCS:
                with self._lock:
                    self._sync_map()
                    self.active_wcs = m.text
                    self.wco = self.wcs[m.text]
                    self._sync_map()
            elif m.kind in (Kind.SPINDLE_ON, Kind.SPINDLE_OFF):
                spindle = m.kind is Kind.SPINDLE_ON
            elif m.kind is Kind.DWELL:
                skipped += m.seconds
            elif m.kind in MOTION:
                s = self._segment(m)
                skipped += pl.estimate_seconds([s], x, y, z)
                x, y, z = s.x, s.y, s.z
                last = m
                cut = cut or m.kind is Kind.FEED
        ln = moves[k].line
        lead: list[Move] = []
        if last is not None:            # otherwise moves[k] starts from wherever the tool is
            cur = [(self.mpos[i] - self.wco[i]) / self.spm[i] for i in range(3)]
            clear = max(self.s.safe_z, cur[2], last.z)
            lead += [Move(Kind.RAPID, cur[0], cur[1], clear, line=ln),
                     Move(Kind.RAPID, last.x, last.y, clear, line=ln)]
        if spindle:
            lead.append(Move(Kind.SPINDLE_ON, 0, 0, 0, line=ln))
        if last is not None and last.z < clear:
            near = 0.5                  # work mm: rapid to here, feed the rest
            if last.z < near < clear:
                lead.append(Move(Kind.RAPID, last.x, last.y, near, line=ln))
            feed = next((m.feed for m in moves[k:] if m.kind is Kind.FEED and m.feed > 0), 60.0)
            lead.append(Move(Kind.FEED, last.x, last.y, last.z, feed=feed, line=ln)
                        if last.z < near else Move(Kind.RAPID, last.x, last.y, last.z, line=ln))
        return lead + moves[k:], skipped, cut

    def _level(self, moves: list[Move]) -> list[Move]:
        """Applies the height map, placed for the work zero each part of the
        program runs in (a program may switch G54-G59)."""
        self._sync_map()
        out: list[Move] = []
        part: list[Move] = []
        wcs = self.active_wcs

        def flush():
            if part:
                hm = copy.deepcopy(self.map)
                hm.shift(*((self._map_wco[i] - self.wcs[wcs][i]) / self.spm[i] for i in range(2)))
                out.extend(hm.apply(part, self.s.level_segment))
                part.clear()

        for m in moves:
            if m.kind is Kind.WCS and m.text != wcs:
                flush()
                wcs = m.text
            part.append(m)
        flush()
        return out

    def _run_job(self, skip_to: int = 0) -> None:
        prog = self.program
        moves = prog.moves
        if self.map_applied and self.map:
            moves = self._level(moves)
            self.log("info", f"height map applied ({len(moves)} moves after subdivision)")
        pl = self._planner(job=True)
        buf: list[P.Tick] = []
        t0 = time.time()
        skipped_s = 0.0
        cut_started = False
        if skip_to > 0:
            k = next(i for i, m in enumerate(moves) if m.line >= skip_to)
            moves, skipped_s, cut_started = self._continue_from(moves, k, pl)
            self.log("info", f"job continues from line {skip_to + 1}: {prog.name}")
        else:
            self.log("info", f"job started: {prog.name}")

        def flush():
            nonlocal buf
            if buf:
                self._job_packet(buf)
                buf = []

        def feed_ticks(ticks):
            nonlocal buf
            for t in ticks:
                buf.append(t)
                if len(buf) == 3:
                    self._job_packet(buf)
                    buf = []
                    if self._job_check():
                        pl.v = 0.0
                    self.job["elapsed"] = time.time() - t0

        def spin_up():
            self.spindle = True
            flush()
            feed_ticks(pl.dwell(self.s.spindle_spinup_s, True))

        # Progress and time left come from each move's estimated duration, corrected
        # by how fast the job is really going; time spent on hold does not count.
        cum = [0.0]
        x, y, z = self.mpos
        for mv in moves:
            if mv.kind in MOTION:
                s = self._segment(mv)
                cum.append(cum[-1] + pl.estimate_seconds([s], x, y, z))
                x, y, z = s.x, s.y, s.z
            else:
                cum.append(cum[-1] + (mv.seconds if mv.kind is Kind.DWELL else 0.0))
        total = max(cum[-1], 1e-6)
        self._hold_seconds = 0.0
        try:
            n = len(moves)
            for i, mv in enumerate(moves):
                if self._job_check():
                    pl.v = 0.0
                self.job["line"] = mv.line
                self.job["progress"] = (skipped_s + cum[i]) / (skipped_s + total)
                running = time.time() - t0 - self._hold_seconds
                ratio = running / cum[i] if cum[i] > 20 else 1.0
                self.job["eta"] = (total - cum[i]) * ratio
                if mv.kind in MOTION:
                    cut_started = cut_started or mv.kind is Kind.FEED
                    nxt = moves[i + 1] if i + 1 < n and moves[i + 1].kind in MOTION else None
                    feed_ticks(pl.ticks(self._segment(mv), self._segment(nxt) if nxt else None, self.spindle))
                elif mv.kind is Kind.SPINDLE_ON:
                    if not self.spindle:
                        spin_up()
                elif mv.kind is Kind.SPINDLE_OFF:
                    self.spindle = False
                    flush()
                    self._job_packet([P.Tick(0, 0, 0, False)] * 3)
                elif mv.kind is Kind.DWELL:
                    feed_ticks(pl.dwell(mv.seconds, self.spindle))
                elif mv.kind is Kind.WCS:
                    if mv.text != self.active_wcs:
                        self.log("info", f"program selects {mv.text}")
                    with self._lock:
                        self._sync_map()
                        self.active_wcs = mv.text
                        self.wco = self.wcs[mv.text]
                        self._sync_map()
                elif mv.kind is Kind.TOOL_CHANGE and not cut_started and self.s.skip_first_tool_change:
                    self.log("info", f"{mv.text} before the first cut: assuming it is already in")
                elif mv.kind in (Kind.PAUSE, Kind.TOOL_CHANGE):
                    flush()
                    self._wait_queue()
                    was_on = self.spindle
                    if was_on:
                        self.spindle = False
                        self._job_packet([P.Tick(0, 0, 0, False)] * 3)
                    msg = mv.text
                    if mv.kind is Kind.TOOL_CHANGE:
                        msg += ". Change the tool, touch off Z, then resume."
                    self._hold(msg, allows_motion=True)
                    pl.set_position(*self.mpos)
                    if was_on:
                        spin_up()
                elif mv.kind is Kind.END:
                    break
            flush()
            self._wait_queue()
            self.spindle = False
            self._job_packet([P.Tick(0, 0, 0, False)] * 3)
            self.job["progress"] = 1.0
            self.job["eta"] = 0.0
            self.log("info", f"job finished in {(time.time() - t0) / 60:.1f} min")
        except Stopped:
            self.log("warn", "job stopped")
            self._after_stop()
        except MachineError as e:
            self.log("error", f"job: {e}")
            with self._lock:
                self.state = State.ALARM
                self.message = str(e)
            return
        except Exception as e:
            self.log("error", f"job failed: {e}\n{traceback.format_exc()}")
            self._after_stop()
        finally:
            self.job["elapsed"] = time.time() - t0
        with self._lock:
            if self.state is not State.ALARM:
                self.state = State.IDLE
                self.message = ""

    def _after_stop(self) -> None:
        try:
            self._wait_queue()
            self.spindle = False
            self._packet([P.Tick(0, 0, 0, False)] * 3, armed=False)
            if self.s.lift_on_stop > 0:
                self._stop.clear()
                self._move_rel(0, 0, self.s.lift_on_stop, P.MAX_STEPS, armed=False)
                self._wait_queue()
        except Exception as e:
            self.log("error", f"after stop: {e}")

    def set_override(self, percent: float) -> None:
        self.feed_override = max(0.1, min(2.0, percent / 100.0))

    # ---------------------------------------------------------------- probing

    def contact_test(self) -> bool:
        """Is the touch circuit closed right now? Dips Z one step (0.004 mm)
        and back, because the firmware checks contact only while Z moves down."""
        with self._lock:
            if self.machine is None:
                raise UserError("not connected")
            if self._op_alive() or self.state not in (State.IDLE, State.HOLD, State.ALARM):
                raise UserError(f"not possible while {self.op or self.state.value}")
            closed = self._dip_contact()
        value = self.last_touch["value"] if closed and self.last_touch else None
        self.last_contact_test = {"closed": closed, "value": value, "t": time.time()}
        self.log("info", f"contact test: circuit {'CLOSED (touching)' if closed else 'open (not touching)'}"
                 + (f", touch value {value}" if closed else ""))
        return closed

    def probe_z(self) -> None:
        """Touch off: fast touch, retract, slow touch; work Z0 = surface."""
        def run():
            ans = self._move_rel(0, 0, -self.s.probe_max_travel, self.s.probe_fast)
            if ans.reply is not Reply.TOUCH:
                self._move_rel(0, 0, self.s.probe_max_travel, P.MAX_STEPS)
                raise UserError(f"no touch within {self.s.probe_max_travel} mm; is the touch clip on?")
            self._move_rel(0, 0, self.s.probe_retract, self.s.probe_fast)
            ans = self._move_rel(0, 0, -(self.s.probe_retract + 0.5), self.s.probe_slow)
            if ans.reply is not Reply.TOUCH:
                raise UserError("no touch on the slow pass")
            contact = self.mpos[2]
            with self._lock:
                self.wco[2] = contact - round(self.s.probe_plate * self.spm[2])
                w = self.work_mm()
                if self.map:
                    self.map.ref_x, self.map.ref_y = w[0], w[1]
                    self.map_version += 1
            self.log("info", f"Z touched off at X{w[0]:.3f} Y{w[1]:.3f} (touch value {ans.value}); work Z0 set")
            self._move_rel(0, 0, 1.0, self.s.probe_fast)

        self._start("touch-off", run, State.PROBE)

    def probe_map(self, x0: float, y0: float, x1: float, y1: float, spacing: float | None = None,
                  mode: str = "grid") -> None:
        """Probes a height map on a grid of `spacing`.

        "grid": every node. "cuts": for each node the nearest point on a cut of
        the loaded job; nodes with no cut within a cell are skipped and filled.
        "adaptive": a coarse grid first (map_coarse_spacing), then one check
        point in the middle of each coarse cell. Where the check differs from
        what the cell's corners predict by more than map_tolerance, the cell is
        probed at the full spacing (near cuts only, if a job is loaded).
        Elsewhere the cell is filled from its corners, which the check showed is
        accurate. Every pass visits its points in a short route."""
        spacing = spacing or self.s.map_spacing
        if x1 < x0 or y1 < y0:
            raise UserError("empty probe area")
        if mode not in ("grid", "cuts", "adaptive"):
            raise UserError(f"unknown probing mode {mode}")
        hm = HeightMap.grid(x0, y0, x1, y1, spacing)
        from .heightmap import short_route
        segs = self.probe_segments()
        reach = 0.5 * math.hypot(hm.dx, hm.dy)
        near = [True] * (hm.nx * hm.ny)          # adaptive: may this node be refined?
        if mode == "cuts":
            if not segs:
                raise UserError("probing along cuts needs a job or extra G-code files with cuts below Z 0")
            n = hm.place_on_cuts(segs, reach)
            self.log("info", f"probing along cuts: {n} of {hm.nx * hm.ny} grid points have a cut nearby")
        elif mode == "adaptive":
            if segs:
                tmp = HeightMap.grid(x0, y0, x1, y1, spacing)
                tmp.place_on_cuts(segs, reach)
                near = list(tmp.needed)
            k = max(2, round(self.s.map_coarse_spacing / spacing))
            ci = sorted(set(list(range(0, hm.nx, k)) + [hm.nx - 1]))
            cj = sorted(set(list(range(0, hm.ny, k)) + [hm.ny - 1]))
            hm.needed = [False] * (hm.nx * hm.ny)
        if sum(hm.needed) > 2000:
            raise UserError(f"{sum(hm.needed)} points is too many; use a larger spacing")
        sz = self.spm[2]
        st = {"first": None, "last": None, "first_node": None, "count": 0}
        cornered: set[int] = set()               # adaptive: nodes filled from their cell's corners

        def probe_at(i: int, j: int) -> None:
            clear = self.s.map_clearance
            k = hm.idx(i, j)
            x, y = hm.sx[k], hm.sy[k]
            if st["last"] is not None:
                up = st["last"] + round(clear * sz) - self.mpos[2]
                if up > 0:
                    self._move([self.mpos[0], self.mpos[1], self.mpos[2] + up], P.MAX_STEPS)
            tx, ty, _ = self.to_steps(x, y, 0)
            for _attempt in range(4):
                ans = self._move([tx, ty, self.mpos[2]], P.MAX_STEPS)
                if ans.reply is Reply.READY:
                    break
                self.log("warn", f"touch while travelling to ({x:.1f}, {y:.1f}); lifting {clear} mm")
                self._move_rel(0, 0, clear, P.MAX_STEPS)
            else:
                raise UserError(f"cannot reach ({x:.1f}, {y:.1f}) without touching")
            depth = self.s.probe_max_travel if st["last"] is None else clear + self.s.map_max_depth
            ans = self._move_rel(0, 0, -depth, self.s.map_speed)
            if ans.reply is not Reply.TOUCH:
                raise UserError(f"no touch at ({x:.1f}, {y:.1f}) within {depth:.2f} mm")
            st["last"] = self.mpos[2]
            if st["first"] is None:
                st["first"], st["first_node"] = st["last"], (i, j)
            st["count"] += 1
            with self._lock:
                hm.z[k] = (st["last"] - st["first"]) / sz
                hm.probed[k] = True
                hm.needed[k] = True
                self.map_version += 1

        def probe_list(nodes: list[tuple[int, int]], phase: str) -> None:
            nodes = [n for n in nodes if not hm.probed[hm.idx(*n)]]
            if not nodes:
                return
            w = self.work_mm()
            pts = [(hm.sx[hm.idx(i, j)], hm.sy[hm.idx(i, j)]) for i, j in nodes]
            nodes = [nodes[k] for k in short_route(pts, (w[0], w[1]))]
            for n, (i, j) in enumerate(nodes):
                self._check_stop()
                self.op_progress = {"done": n, "total": len(nodes), "phase": phase, "points": st["count"]}
                probe_at(i, j)

        def corner_value(i0, i1, j0, j1, i, j) -> float:
            u = (i - i0) / (i1 - i0) if i1 > i0 else 0.0
            t = (j - j0) / (j1 - j0) if j1 > j0 else 0.0
            z = lambda a, b: hm.z[hm.idx(a, b)]   # noqa: E731
            return (z(i0, j0) * (1 - u) * (1 - t) + z(i1, j0) * u * (1 - t)
                    + z(i0, j1) * (1 - u) * t + z(i1, j1) * u * t)

        def run():
            hm.source = "probing"
            with self._lock:
                self.map = hm
                self.map_version += 1
            # Rise to the safe height before the first sideways move: the tool may
            # still be down in a hole or a groove, and the firmware never stops a
            # sideways move on contact.
            w = self.work_mm()
            if w[2] < self.s.safe_z:
                if self._move(self.to_steps(w[0], w[1], self.s.safe_z), P.MAX_STEPS).reply is Reply.TOUCH:
                    raise UserError("touch while rising to the safe height")
            summary = ""
            if mode != "adaptive":
                probe_list([(i, j) for j in range(hm.ny) for i in range(hm.nx) if hm.needed[hm.idx(i, j)]], "points")
            else:
                probe_list([(i, j) for j in cj for i in ci], "coarse")
                cells = [(ci[a], ci[a + 1], cj[b], cj[b + 1]) for a in range(len(ci) - 1) for b in range(len(cj) - 1)]
                checks = {}
                for c in cells:
                    i0, i1, j0, j1 = c
                    inner = [(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)
                             if near[hm.idx(i, j)] and not hm.probed[hm.idx(i, j)]]
                    if not inner:
                        continue                    # nothing cuts here, or nothing between the corners
                    mid = ((i0 + i1) / 2, (j0 + j1) / 2)
                    checks[c] = min(inner, key=lambda n: (n[0] - mid[0]) ** 2 + (n[1] - mid[1]) ** 2)
                probe_list(list(checks.values()), "check")
                tol = self.s.map_tolerance
                rough = [c for c, n in checks.items()
                         if abs(hm.z[hm.idx(*n)] - corner_value(*c, *n)) > tol]
                refine = [(i, j) for (i0, i1, j0, j1) in rough for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)
                          if near[hm.idx(i, j)]]
                probe_list(sorted(set(refine)), "refine")
                with self._lock:
                    rough_set = set(rough)
                    for c in cells:
                        if c in rough_set:
                            continue
                        i0, i1, j0, j1 = c
                        for i in range(i0, i1 + 1):
                            for j in range(j0, j1 + 1):
                                if not hm.probed[hm.idx(i, j)]:
                                    hm.z[hm.idx(i, j)] = corner_value(i0, i1, j0, j1, i, j)
                                    cornered.add(hm.idx(i, j))
                    hm.needed = list(hm.probed)
                summary = (f" (adaptive: {len(ci) * len(cj)} coarse, {len(checks)} checks, "
                           f"{len(rough)} of {len(cells)} cells refined; a full grid would be {hm.nx * hm.ny})")
            self._move_rel(0, 0, self.s.map_clearance + 1.0, P.MAX_STEPS)
            with self._lock:
                k0 = hm.idx(*st["first_node"])
                hm.ref_x, hm.ref_y = hm.sx[k0], hm.sy[k0]
                if mode == "adaptive":
                    # cells that passed their check were filled from their corners above;
                    # what is left (between refined points) is filled from the samples
                    unfilled = {k for k in range(hm.nx * hm.ny) if not hm.probed[k] and k not in cornered}
                    hm.needed = list(hm.probed)
                    filled = hm.fill_missing(only=unfilled) if unfilled else 0
                else:
                    filled = hm.fill_missing()
                hm.source = time.strftime("probed %Y-%m-%d %H:%M") + {"cuts": " along cuts", "adaptive": " adaptively"}.get(mode, "")
                if self.s.map_sets_z0:
                    self.wco[2] = st["first"]
                self.map_applied = True
                self.map_version += 1
            fit = hm.plane_fit()
            self.log("info", f"height map done: {st['count']} points" + summary
                             + (f" ({filled} grid points filled in)" if filled and mode != "adaptive" else "")
                             + f", range {fit.get('range_mm', 0):.3f} mm, "
                             f"warp after removing tilt {fit.get('residual_max_mm', 0):.3f} mm"
                             + ("; work Z0 = surface at the first point" if self.s.map_sets_z0 else ""))
            for s in hm.suspects():
                self.log("warn", f"suspect point at X{s['x']:.2f} Y{s['y']:.2f}: {s['z'] * 1000:+.0f} µm against "
                                 f"{s['neighbours'] * 1000:+.0f} µm around it (groove, hole, dirt or board edge?)")
            self.op_progress = {"done": st["count"], "total": st["count"], "phase": "done", "points": st["count"]}

        self._start("height map", run, State.PROBE, allow_in_hold=False)

    # ------------------------------------------------------ edges, corners, holes
    #
    # The firmware checks contact only on ticks that move Z down (measured
    # 2026-10-30 with the clip on the tool), and sideways contact is contact
    # like any other. So the tool steps sideways and dips Z one step after every
    # step to check (_dip_contact). An earlier version checked with empty
    # packets, which the firmware never answers with a touch, and broke a tool.
    # Validated in the air and on a real copper edge (edge X 1.194 ±0.006 mm).

    def _require_edge_probing(self) -> None:
        if not self.s.edge_probe_unverified_enabled:
            raise UserError("edge probing is switched off (Settings → edge probe enabled)")

    @staticmethod
    def _search_limit(max_mm: float | None, default: float) -> float:
        """The user's limit for how far a probe may search, mm from its start."""
        if max_mm is None or max_mm <= 0:
            return default
        if max_mm > 20:
            raise UserError("search limit must be at most 20 mm")
        return max_mm

    def _edge_search(self, axis: int, sign: int, max_travel: float, final_backoff: float = 0.5,
                     coarse: int = 4) -> float:
        """Steps along one axis until the tool touches copper, then measures
        the contact with fine steps. Returns the tool-centre coordinate at
        contact (work mm, ±1.5 steps) and ends `final_backoff` mm back.
        Coarse moves are 12 steps (0.048 mm), fine moves 3 steps; each move is
        three equal sideways ticks, which the firmware never stops, so the step
        count stays exact and overshoot is at most one move."""
        def step(per_tick: int) -> None:
            d = [0, 0, 0]
            d[axis] = sign * per_tick
            target = list(self.mpos)
            target[axis] += 3 * d[axis]
            problem = self._limit_problem(target)
            if problem:
                raise UserError(f"probe stopped: {problem}")
            ans = self._packet([P.Tick(*d, self.spindle)] * 3, armed=True)
            if ans.reply is not Reply.READY:
                self._motion_reply(ans)
                raise MachineError(f"unexpected {ans.reply.value} during a sideways step")

        def back_off(mm: float) -> None:
            d = [0.0, 0.0, 0.0]
            d[axis] = -sign * mm
            self._move_rel(*d, 4, armed=False)     # in contact: plain header, then let it finish
            self._wait_queue()

        if self._dip_contact():
            raise UserError("the tool already touches copper; move it clear first")
        start = self.mpos[axis]
        # coarse: steps per tick in the finding pass, 4 = 12 per move (0.048 mm at
        # 250/mm). Holes use 1, so a thin tool is never pushed more than 0.012 mm.
        for _ in range(int(max_travel * self.spm[axis] / (3 * coarse)) + 1):
            self._check_stop()
            step(coarse)
            if self._dip_contact():
                break
        else:
            back_off(sign * (self.mpos[axis] - start) / self.spm[axis])
            raise UserError(f"no contact within {max_travel:g} mm")
        back_off(min(9 * coarse / self.spm[axis], abs(self.mpos[axis] - start) / self.spm[axis]))
        for _ in range(60):
            self._check_stop()
            step(1)
            if self._dip_contact():
                break
        else:
            back_off(final_backoff)
            raise UserError("lost the contact on the fine pass")
        found = self.work_mm()[axis] - sign * 1.5 / self.spm[axis]   # middle of the last fine move
        back_off(final_backoff)
        return found

    def probe_edge(self, direction: str, max_mm: float | None = None) -> None:
        """Finds one edge in X or Y and remembers it; 'set work zero at the
        edge' applies it."""
        self._require_edge_probing()
        direction = direction.upper()
        if direction not in ("X+", "X-", "Y+", "Y-"):
            raise UserError("direction must be X+, X-, Y+ or Y-")
        axis = 0 if direction[0] == "X" else 1
        sign = 1 if direction[1] == "+" else -1

        reach = self._search_limit(max_mm, self.s.edge_max_travel)

        def run():
            found = self._edge_search(axis, sign, reach)
            edge = found + sign * self.s.edge_tool_diameter / 2
            self.last_edge = {"kind": "edge", "axis": "XY"[axis], "direction": direction, "tool_center": found,
                              "edge": edge, "uncertainty_mm": 1.5 / self.spm[axis], "t": time.time()}
            self.log("info", f"edge {direction}: tool centre at {found:.3f}, edge at {edge:.3f} "
                             f"(± {1.5 / self.spm[axis]:.3f} mm)")

        self._start(f"edge {direction}", run, State.PROBE)

    def _lowered_at(self, x: float, y: float, z_probe: float, z_clear: float) -> None:
        """Travels at clearance height to (x, y) and lowers to the probing
        depth. The lowering is touch-armed: landing on copper means the start
        position was wrong, and everything stops."""
        w = self.work_mm()
        if w[2] < z_clear:
            self._move(self.to_steps(w[0], w[1], z_clear), P.MAX_STEPS)
        self._move(self.to_steps(x, y, z_clear), P.MAX_STEPS)
        ans = self._move(self.to_steps(x, y, z_probe), self.s.probe_fast)
        if ans.reply is Reply.TOUCH:
            self._move(self.to_steps(x, y, z_clear), P.MAX_STEPS)
            raise UserError(f"the tool landed on copper at X{x:.2f} Y{y:.2f}; start outside the board, "
                            f"diagonally off the corner, 1–2 mm from both edges")

    def probe_corner(self, corner: str, max_mm: float | None = None) -> None:
        """Finds a board corner and sets work X0 Y0 there.

        `corner` says where the board lies from the tool: "X+Y+" means the
        board is to the right and behind, i.e. its front-left corner. Start
        with the tool outside the board, diagonally off that corner, 1–2 mm
        from both edges, tip at probing depth below the copper surface."""
        self._require_edge_probing()
        corner = corner.upper().replace(" ", "")
        if corner not in ("X+Y+", "X-Y+", "X+Y-", "X-Y-"):
            raise UserError("corner must be X+Y+, X-Y+, X+Y- or X-Y-")
        sx = 1 if corner[1] == "+" else -1
        sy = 1 if corner[3] == "+" else -1
        r = self.s.edge_tool_diameter / 2
        reach = self._search_limit(max_mm, self.s.edge_max_travel + 1.0)   # per edge, from its probing position

        def run():
            if self._dip_contact():
                raise UserError("the tool already touches copper; start outside the board")
            x0, y0, zp = self.work_mm()
            zc = zp + self.s.corner_lift
            inset = self.s.corner_inset
            # X edge: from the start, move along Y into the board's side, probe in X
            self._lowered_at(x0, y0 + sy * inset, zp, zc)
            ex = self._edge_search(0, sx, reach) + sx * r
            # Y edge: back round the corner, move along X into the board's front, probe in Y
            self._lowered_at(ex + sx * inset, y0, zp, zc)
            ey = self._edge_search(1, sy, reach) + sy * r
            w = self.work_mm()
            self._move(self.to_steps(w[0], w[1], zc), P.MAX_STEPS)
            with self._lock:
                self._sync_map()
                self.wco[0] += round(ex * self.spm[0])
                self.wco[1] += round(ey * self.spm[1])
                self._sync_map()
            self._move(self.to_steps(0, 0, self.work_mm()[2]), P.MAX_STEPS)
            self.last_edge = {"kind": "corner", "corner": corner, "x": ex, "y": ey,
                              "uncertainty_mm": 1.5 / self.spm[0], "t": time.time()}
            self.log("info", f"corner {corner} found; work X0 Y0 set there "
                             f"({self.active_wcs}, ± {1.5 / self.spm[0]:.3f} mm), tool now above it")

        self._start(f"corner {corner}", run, State.PROBE)

    def _centre_axis(self, axis: int, reach: float) -> tuple[float, float]:
        """Finds both walls along one axis, moves to the midpoint, and returns
        (centre, width). The midpoint of two contacts does not depend on the
        tool radius; the width is wall to wall including the tool diameter.
        The first wall is searched up to `reach` from the start, the second up
        to twice that from the first."""
        a = self._edge_search(axis, -1, reach, final_backoff=0.05, coarse=1)
        b = self._edge_search(axis, +1, 2 * reach + 0.1, final_backoff=0.05, coarse=1)
        c = (a + b) / 2
        w = self.work_mm()
        w[axis] = c
        self._move(self.to_steps(*w), 4)
        return c, b - a + self.s.edge_tool_diameter

    def probe_hole(self, axes: str = "XY", set_x: float | None = None, set_y: float | None = None,
                   max_mm: float | None = None) -> None:
        """Centres the tool in a hole or slot with copper at its rim.

        axes "X": left and right walls only, moves to the X midpoint; Y is not
        touched. "Y": the same for front and back. Run one after the other for
        a rectangular hole or a slot. "XY" (round holes): X, then Y at that X,
        then X again through the centre, which gives the true diameter. Start
        with the tool inside the hole, tip just below the copper. set_x / set_y
        give the centre those work coordinates (only for the axes probed)."""
        self._require_edge_probing()
        axes = axes.upper()
        if axes not in ("X", "Y", "XY"):
            raise UserError("axes must be X, Y or XY")
        reach = self._search_limit(max_mm, self.s.hole_max_diameter)

        def run():
            res: dict[str, float] = {}
            if axes == "XY":
                self._centre_axis(0, reach)             # a chord at the starting Y: centres X only
                res["y"], res["width_y"] = self._centre_axis(1, reach)
                res["x"], res["width_x"] = self._centre_axis(0, reach)
            elif axes == "X":
                res["x"], res["width_x"] = self._centre_axis(0, reach)
            else:
                res["y"], res["width_y"] = self._centre_axis(1, reach)
            parts = [f"{a.upper()} centre {res[a]:.3f}, width {res['width_' + a]:.3f} mm"
                     for a in ("x", "y") if a in res]
            sets = []
            with self._lock:
                self._sync_map()
                if "x" in res and set_x is not None:
                    self.wco[0] = self.mpos[0] - round(set_x * self.spm[0])
                    sets.append(f"X{set_x:g}")
                if "y" in res and set_y is not None:
                    self.wco[1] = self.mpos[1] - round(set_y * self.spm[1])
                    sets.append(f"Y{set_y:g}")
                self._sync_map()
            self.last_edge = {"kind": "hole", "axes": axes, **res,
                              "uncertainty_mm": 1.5 / self.spm[0], "t": time.time()}
            self.log("info", "hole: " + "; ".join(parts) + " (widths include the tool diameter "
                     f"{self.s.edge_tool_diameter:g}); tool at the centre"
                     + (f"; centre set to {' '.join(sets)}" if sets else ""))

        self._start(f"centre {axes}", run, State.PROBE)

    def set_edge_zero(self) -> None:
        e = self.last_edge
        if not e or e.get("kind", "edge") != "edge":
            raise UserError("no single edge measured")
        axis = 0 if e["axis"] == "X" else 1
        with self._lock:
            self._sync_map()
            self.wco[axis] += round(e["edge"] * self.spm[axis])
            self._sync_map()
        self.log("info", f"work {e['axis']}0 set to the edge")

    # --------------------------------------------------------------- map file

    def load_map(self, text: str) -> None:
        hm = HeightMap.from_csv(text, self.s.map_spacing)
        with self._lock:
            self.map = hm
            self.map_applied = True
            self.map_version += 1
        self.log("info", f"height map loaded: {hm.nx}x{hm.ny}, {hm.source}")

    # ------------------------------------------- extra G-code for probing
    # Other jobs for the same board (drilling, outline, other layers) count
    # for where the height map is probed: their cuts join the loaded job's.

    def add_probe_file(self, name: str, text: str) -> dict:
        prog = parse(name, text, self.s.arc_tolerance)
        from .heightmap import cut_segments
        n = len(cut_segments(prog.moves))
        if n == 0:
            raise UserError(f"{name} has no cuts below Z 0")
        with self._lock:
            self.probe_files = [p for p in self.probe_files if p.name != name] + [prog]
            self.map_version += 1
        self.log("info", f"{name} added for probing ({n} cut segments and drill points)")
        return self.probe_files_info()

    def clear_probe_files(self) -> None:
        with self._lock:
            self.probe_files = []
            self.map_version += 1

    def probe_segments(self) -> list:
        from .heightmap import cut_segments
        segs = []
        for p in ([self.program] if self.program else []) + self.probe_files:
            segs += cut_segments(p.moves)
        return segs

    def probe_files_info(self) -> dict:
        bounds = [p.cut_bounds for p in ([self.program] if self.program else []) + self.probe_files if p.cut_bounds]
        union = None
        if bounds:
            union = [min(b[0] for b in bounds), min(b[1] for b in bounds),
                     max(b[2] for b in bounds), max(b[3] for b in bounds)]
        return {"files": [{"name": p.name, "cut_bounds": p.cut_bounds} for p in self.probe_files],
                "cut_bounds_all": union}

    def drop_map_point(self, i: int, j: int) -> None:
        with self._lock:
            if not self.map:
                raise UserError("no height map")
            if not (0 <= i < self.map.nx and 0 <= j < self.map.ny) or not self.map.probed[self.map.idx(i, j)]:
                raise UserError("no probed point there")
            self.map.drop(i, j)
            self.map_version += 1
        self.log("info", f"height map point ({i}, {j}) discarded and filled from its neighbours")

    def clear_map(self) -> None:
        with self._lock:
            self.map = None
            self.map_applied = False
            self.map_version += 1

    def apply_map(self, on: bool) -> None:
        if on and not self.map:
            raise UserError("no height map")
        self.map_applied = on

    # ----------------------------------------------------------------- status

    def status(self, log_since: int = 0) -> dict:
        with self._lock:
            w = self.work_mm()
            m = [self.mpos[i] / self.spm[i] for i in range(3)]
            hm = self.map
            lt = self.last_touch
            touch = None
            if lt:      # in current work coordinates, so it follows later zeroing
                touch = {"value": lt["value"], "t": lt["t"],
                         **{a: (lt["m"][i] - self.wco[i]) / self.spm[i] for i, a in enumerate("xyz")}}
            return {
                "state": self.state.value, "op": self.op, "op_progress": self.op_progress,
                "message": self.message, "port": self.port, "sim": self.sim is not None,
                "wpos": w, "mpos": m, "spindle": self.spindle,
                "feed_override": round(self.feed_override * 100),
                "hold_allows_motion": self.hold_allows_motion,
                "job": {**self.job, "loaded": self.program is not None,
                        "name": self.program.name if self.program else "",
                        "estimate": self.estimate_s},
                "map": {"exists": hm is not None, "applied": self.map_applied, "version": self.map_version,
                        "complete": hm.complete if hm else False, "coverage": self.map_coverage()},
                "last_touch": touch, "last_edge": self.last_edge,
                "contact_test": self.last_contact_test,
                "wcs": self.active_wcs,
                "wcs_offsets": {n: [v[i] / self.spm[i] for i in range(3)] for n, v in self.wcs.items()},
                "position_note": self.position_note,
                "limits": ({"x": [self.s.limit_x_min, self.s.limit_x_max], "y": [self.s.limit_y_min, self.s.limit_y_max],
                            "z": [self.s.limit_z_min, self.s.limit_z_max]} if self.s.limits_enabled else None),
                "max_feed": round(self._planner().max_feed()),
                "log": self.log_since(log_since),
            }
