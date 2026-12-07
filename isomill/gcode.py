"""G-code to a flat list of moves in work coordinates (mm).

Covers what PCB CAM tools emit: G0-G3 (I/J or R), G4, G17, G20/G21,
G90/G91, G80-G83, G73, G98/G99, M0/M1, M2/M30, M3-M6. Arcs become line
segments within a chord tolerance. Pecking drill cycles really peck, unlike
Wegstr 3.2.0, which runs G73/G83 as plain G81.
"""
from __future__ import annotations

import enum
import math
import re
from dataclasses import dataclass, field, replace


class Kind(str, enum.Enum):
    RAPID = "rapid"
    FEED = "feed"
    DWELL = "dwell"
    SPINDLE_ON = "spindle_on"
    SPINDLE_OFF = "spindle_off"
    PAUSE = "pause"
    TOOL_CHANGE = "tool_change"
    WCS = "wcs"             # G54-G59: text holds the name
    END = "end"


MOTION = (Kind.RAPID, Kind.FEED)


@dataclass
class Move:
    kind: Kind
    x: float
    y: float
    z: float
    feed: float = 0.0
    seconds: float = 0.0
    tool: int = 0
    line: int = 0           # 0-based source line
    text: str = ""

    def copy(self, **kw) -> "Move":
        return replace(self, **kw)


@dataclass
class Program:
    name: str
    lines: list[str]
    moves: list[Move] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tools: list[int] = field(default_factory=list)
    wcs_used: list[str] = field(default_factory=list)
    bounds: tuple[float, float, float, float, float, float] | None = None   # all motion
    cut_bounds: tuple[float, float, float, float] | None = None              # feed moves, XY
    cut_length: float = 0.0
    rapid_length: float = 0.0

    def summary(self) -> dict:
        return {
            "name": self.name, "lines": len(self.lines), "moves": len(self.moves),
            "warnings": self.warnings[:50], "warning_count": len(self.warnings),
            "tools": self.tools, "wcs_used": self.wcs_used, "bounds": self.bounds, "cut_bounds": self.cut_bounds,
            "cut_length_mm": round(self.cut_length, 1), "rapid_length_mm": round(self.rapid_length, 1),
        }


_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
_COMMENT = re.compile(r"\([^)]*\)|;.*$")


class _State:
    def __init__(self):
        self.x = self.y = self.z = 0.0
        self.absolute = True
        self.inches = False
        self.motion = 0              # 0,1,2,3,73,81,82,83 or -1
        self.feed = 100.0
        self.plane = 17
        self.tool = 0
        self.retract_initial = True  # G98
        self.r = self.zb = self.q = self.p = 0.0
        self.initial_z = 0.0
        self.ended = False


class _Parser:
    def __init__(self, prog: Program, tol: float):
        self.p = prog
        self.tol = tol
        self.st = _State()
        self.mn = [math.inf] * 3
        self.mx = [-math.inf] * 3
        self.cut = [math.inf, math.inf, -math.inf, -math.inf]

    def warn(self, ln: int, msg: str) -> None:
        if len(self.p.warnings) < 500:
            self.p.warnings.append(f"line {ln + 1}: {msg}")

    def add(self, kind: Kind, ln: int, **kw) -> None:
        s = self.st
        self.p.moves.append(Move(kind, s.x, s.y, s.z, line=ln, **kw))

    def linear(self, kind: Kind, x: float, y: float, z: float, ln: int) -> None:
        s = self.st
        length = math.dist((s.x, s.y, s.z), (x, y, z))
        if length < 1e-9:
            return
        if kind is Kind.FEED:
            self.p.cut_length += length
            self.cut = [min(self.cut[0], x, s.x), min(self.cut[1], y, s.y),
                        max(self.cut[2], x, s.x), max(self.cut[3], y, s.y)]
        else:
            self.p.rapid_length += length
        self.p.moves.append(Move(kind, x, y, z, feed=s.feed, line=ln))
        for i, v in enumerate((x, y, z)):
            self.mn[i] = min(self.mn[i], v)
            self.mx[i] = max(self.mx[i], v)
        s.x, s.y, s.z = x, y, z

    def arc(self, cw: bool, x: float, y: float, z: float, w: dict, k: float, ln: int) -> None:
        s = self.st
        if s.plane != 17:
            self.linear(Kind.FEED, x, y, z, ln)
            return
        if "R" in w:
            r = w["R"] * k
            mx, my = (s.x + x) / 2, (s.y + y) / 2
            dx, dy = x - s.x, y - s.y
            d = math.hypot(dx, dy)
            if d < 1e-9:
                self.warn(ln, "R arc with no length")
                return
            h = math.sqrt(max(0.0, r * r - d * d / 4))
            sgn = (-1 if cw else 1) * (-1 if r < 0 else 1)
            cx, cy = mx - sgn * h * dy / d, my + sgn * h * dx / d
        elif "I" in w or "J" in w:
            cx, cy = s.x + w.get("I", 0) * k, s.y + w.get("J", 0) * k
        else:
            self.warn(ln, "arc without I/J or R, cut as a straight line")
            self.linear(Kind.FEED, x, y, z, ln)
            return
        r0, r1 = math.hypot(s.x - cx, s.y - cy), math.hypot(x - cx, y - cy)
        if abs(r0 - r1) > 0.01:
            self.warn(ln, f"arc radius mismatch {r0 - r1:.3f} mm")
        a0, a1 = math.atan2(s.y - cy, s.x - cx), math.atan2(y - cy, x - cx)
        sweep = a1 - a0
        if cw and sweep >= -1e-9:
            sweep -= 2 * math.pi
        elif not cw and sweep <= 1e-9:
            sweep += 2 * math.pi
        r = (r0 + r1) / 2
        step = min(math.pi / 8, 2 * math.acos(1 - self.tol / r) if r > self.tol else math.pi / 4)
        n = max(1, math.ceil(abs(sweep) / step))
        z0 = s.z
        for i in range(1, n + 1):
            a = a0 + sweep * i / n
            px, py = (x, y) if i == n else (cx + r * math.cos(a), cy + r * math.sin(a))
            self.linear(Kind.FEED, px, py, z0 + (z - z0) * i / n, ln)

    def canned(self, x: float, y: float, w: dict, k: float, ln: int) -> None:
        s = self.st
        if "R" in w:
            s.r = w["R"] * k if s.absolute else s.initial_z + w["R"] * k
        if "Z" in w:
            s.zb = w["Z"] * k if s.absolute else s.r + w["Z"] * k
        if "Q" in w:
            s.q = abs(w["Q"] * k)
        if "P" in w:
            s.p = w["P"]
        r, zb = s.r, s.zb
        clear = max(s.z, r)
        self.linear(Kind.RAPID, s.x, s.y, clear, ln)
        self.linear(Kind.RAPID, x, y, clear, ln)
        self.linear(Kind.RAPID, x, y, r, ln)
        if s.motion in (73, 83) and s.q > 0:
            depth = r
            while depth > zb + 1e-9:
                target = max(zb, depth - s.q)
                if depth < r:
                    self.linear(Kind.RAPID, x, y, depth + 0.1, ln)
                self.linear(Kind.FEED, x, y, target, ln)
                depth = target
                if depth > zb + 1e-9:
                    self.linear(Kind.RAPID, x, y, r if s.motion == 83 else depth + 0.2, ln)
        else:
            self.linear(Kind.FEED, x, y, zb, ln)
        if s.motion == 82 and s.p > 0:
            self.add(Kind.DWELL, ln, seconds=s.p / 1000 if s.p > 50 else s.p)
        self.linear(Kind.RAPID, x, y, max(s.initial_z, r) if s.retract_initial else r, ln)

    def line(self, ln: int, raw: str) -> None:
        s = self.st
        text = _COMMENT.sub(" ", raw.upper())
        if not text.strip() or text.lstrip().startswith("%"):
            return
        g: list[float] = []
        m: list[int] = []
        w: dict[str, float] = {}
        for letter, num in _WORD.findall(text):
            v = float(num)
            if letter == "G":
                g.append(v)
            elif letter == "M":
                m.append(int(v))
            elif letter not in "NO":
                w[letter] = v
        for gv in g:
            gi = round(gv * 10)
            if gi in (0, 10, 20, 30):
                s.motion = gi // 10
            elif gi == 40:
                pass
            elif gi == 170:
                s.plane = 17
            elif gi in (180, 190):
                s.plane = gi // 10
                self.warn(ln, "only the XY plane (G17) is supported")
            elif gi == 200:
                s.inches = True
            elif gi in (210, 710):          # G71 is an older way of saying millimetres
                s.inches = False
            elif gi == 430:                 # tool length offset: the touch-off takes care of tool length
                pass
            elif gi == 900:
                s.absolute = True
            elif gi == 910:
                s.absolute = False
            elif gi == 800:
                s.motion = -1
            elif gi in (730, 810, 820, 830):
                if s.motion < 73:
                    s.initial_z = s.z
                s.motion = gi // 10
            elif gi == 980:
                s.retract_initial = True
            elif gi == 990:
                s.retract_initial = False
            elif gi in (540, 550, 560, 570, 580, 590):
                self.add(Kind.WCS, ln, text=f"G{gi // 10}")
                if f"G{gi // 10}" not in self.p.wcs_used:
                    self.p.wcs_used.append(f"G{gi // 10}")
            elif gi == 530:
                self.warn(ln, "G53 (machine coordinates) ignored; the move on this line uses work coordinates")
            elif gi in (400, 490, 610, 640, 940, 911, 901, 150, 160):
                pass
            else:
                self.warn(ln, f"G{gv:g} ignored")
        k = 25.4 if s.inches else 1.0
        if "F" in w:
            s.feed = w["F"] * k
        if "T" in w:
            s.tool = int(w["T"])
        for mc in m:
            if mc in (3, 4):
                self.add(Kind.SPINDLE_ON, ln)
            elif mc == 6:
                if s.tool not in self.p.tools:
                    self.p.tools.append(s.tool)
                self.add(Kind.TOOL_CHANGE, ln, tool=s.tool, text=f"Change to tool T{s.tool}")
        if 4 in g:
            self.add(Kind.DWELL, ln, seconds=w.get("P", w.get("X", 0.0)))
        elif ("X" in w or "Y" in w or "Z" in w) and s.motion >= 0:
            tx, ty, tz = s.x, s.y, s.z
            if s.absolute:
                tx = w["X"] * k if "X" in w else tx
                ty = w["Y"] * k if "Y" in w else ty
                tz = w["Z"] * k if "Z" in w else tz
            else:
                tx += w.get("X", 0) * k
                ty += w.get("Y", 0) * k
                tz += w.get("Z", 0) * k
            if s.motion == 0:
                self.linear(Kind.RAPID, tx, ty, tz, ln)
            elif s.motion == 1:
                self.linear(Kind.FEED, tx, ty, tz, ln)
            elif s.motion in (2, 3):
                self.arc(s.motion == 2, tx, ty, tz, w, k, ln)
            else:
                self.canned(tx, ty, w, k, ln)
        for mc in m:
            if mc == 5:
                self.add(Kind.SPINDLE_OFF, ln)
            elif mc in (0, 1):
                self.add(Kind.PAUSE, ln, text=f"Program pause (M{mc})")
            elif mc in (2, 30):
                self.add(Kind.END, ln)
                s.ended = True
            elif mc not in (3, 4, 6, 7, 8, 9):
                self.warn(ln, f"M{mc} ignored")


def parse(name: str, text: str, arc_tolerance: float = 0.005) -> Program:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    prog = Program(name, lines)
    ps = _Parser(prog, arc_tolerance)
    for i, raw in enumerate(lines):
        try:
            ps.line(i, raw)
        except Exception as e:          # keep going; a bad line is reported, not fatal
            ps.warn(i, str(e))
        if ps.st.ended:
            break
    if ps.mn[0] != math.inf:
        prog.bounds = (ps.mn[0], ps.mn[1], ps.mn[2], ps.mx[0], ps.mx[1], ps.mx[2])
    if ps.cut[0] != math.inf:
        prog.cut_bounds = tuple(ps.cut)
    return prog
