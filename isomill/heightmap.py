"""Surface height map: regular grid, bilinear interpolation, plane fit, CSV
save/load, import of the Wegstr level-map exporter's CSV, and applying the
map to a program by splitting cuts into short pieces and adding the local
surface offset to Z.

Each grid node has a sample position where it was actually probed. For a
plain grid that is the node itself. When probing only where the job cuts,
it is the nearest point on a cut, and nodes with no cut nearby are skipped
and filled afterwards from the probed ones, so interpolation works
everywhere.

Offsets are taken relative to the map at (ref_x, ref_y), the point where
work Z0 was set. After a tool change, touching off again at any point moves
the reference there, so the map stays valid with a tool of different length.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .gcode import Kind, Move


@dataclass
class HeightMap:
    x0: float
    y0: float
    dx: float
    dy: float
    nx: int
    ny: int
    z: list[float] = field(default_factory=list)          # surface height, mm
    probed: list[bool] = field(default_factory=list)
    ref_x: float = 0.0
    ref_y: float = 0.0
    source: str = ""
    sx: list[float] = field(default_factory=list)         # where each node was (or will be) probed
    sy: list[float] = field(default_factory=list)
    needed: list[bool] = field(default_factory=list)      # False: skipped, value filled from neighbours

    def __post_init__(self):
        n = self.nx * self.ny
        if len(self.z) != n:
            self.z = [0.0] * n
        if len(self.probed) != n:
            self.probed = [False] * n
        if len(self.sx) != n:
            self.sx = [self.px(k % self.nx) for k in range(n)]
            self.sy = [self.py(k // self.nx) for k in range(n)]
        if len(self.needed) != n:
            self.needed = [True] * n

    @staticmethod
    def grid(x0: float, y0: float, x1: float, y1: float, spacing: float) -> "HeightMap":
        nx = max(2, math.ceil((x1 - x0) / spacing - 1e-9) + 1)
        ny = max(2, math.ceil((y1 - y0) / spacing - 1e-9) + 1)
        dx = (x1 - x0) / (nx - 1) if x1 > x0 else spacing
        dy = (y1 - y0) / (ny - 1) if y1 > y0 else spacing
        return HeightMap(x0, y0, dx, dy, nx, ny, ref_x=x0, ref_y=y0)

    def idx(self, i: int, j: int) -> int:
        return j * self.nx + i

    def px(self, i: int) -> float:
        return self.x0 + i * self.dx

    def py(self, j: int) -> float:
        return self.y0 + j * self.dy

    @property
    def complete(self) -> bool:
        return all(p or not n for p, n in zip(self.probed, self.needed))

    def raw(self, x: float, y: float) -> float:
        fx = min(max((x - self.x0) / self.dx, 0.0), self.nx - 1)
        fy = min(max((y - self.y0) / self.dy, 0.0), self.ny - 1)
        i, j = min(self.nx - 2, int(fx)), min(self.ny - 2, int(fy))
        u, t = fx - i, fy - j
        a, b = self.z[self.idx(i, j)], self.z[self.idx(i + 1, j)]
        c, d = self.z[self.idx(i, j + 1)], self.z[self.idx(i + 1, j + 1)]
        return a * (1 - u) * (1 - t) + b * u * (1 - t) + c * (1 - u) * t + d * u * t

    def shift(self, dx: float, dy: float) -> None:
        """Moves the map by (dx, dy) work mm: used when the X/Y work zero
        changes, so the map stays on the same place of the board."""
        self.x0 += dx
        self.y0 += dy
        self.ref_x += dx
        self.ref_y += dy
        self.sx = [v + dx for v in self.sx]
        self.sy = [v + dy for v in self.sy]

    def offset(self, x: float, y: float) -> float:
        return self.raw(x, y) - self.raw(self.ref_x, self.ref_y)

    def points(self):
        for j in range(self.ny):
            for i in range(self.nx):
                yield i, j, self.px(i), self.py(j)

    def samples(self):
        """(x, y, z) of every probed node at the place it was actually probed."""
        return [(self.sx[k], self.sy[k], self.z[k]) for k in range(self.nx * self.ny) if self.probed[k]]

    # --------------------------------------------------------- probing along cuts

    def place_on_cuts(self, segments: list[tuple[float, float, float, float]], reach: float) -> int:
        """Moves each node's sample to the nearest point on a cut within
        `reach` mm and marks nodes with no cut that close as not needed.
        Returns how many nodes will be probed."""
        cell = max(self.dx, self.dy)
        buckets: dict[tuple[int, int], list[int]] = {}
        for n, (x0, y0, x1, y1) in enumerate(segments):
            for bi in range(math.floor((min(x0, x1) - reach) / cell), math.floor((max(x0, x1) + reach) / cell) + 1):
                for bj in range(math.floor((min(y0, y1) - reach) / cell), math.floor((max(y0, y1) + reach) / cell) + 1):
                    buckets.setdefault((bi, bj), []).append(n)
        count = 0
        for i, j, x, y in self.points():
            k = self.idx(i, j)
            best, bx, by = reach, None, None
            for n in buckets.get((math.floor(x / cell), math.floor(y / cell)), ()):
                d, qx, qy = _nearest_on_segment(x, y, *segments[n])
                if d <= best:
                    best, bx, by = d, qx, qy
            if bx is None:
                self.needed[k] = False
            else:
                self.sx[k], self.sy[k] = bx, by
                self.needed[k] = True
                count += 1
        return count

    def fill_missing(self, only: set[int] | None = None) -> int:
        """Gives every node that was not probed (or only the nodes in `only`)
        a value from the probed samples (inverse distance, nearest six).
        Returns how many were filled."""
        pts = self.samples()
        if not pts:
            return 0
        filled = 0
        for i, j, x, y in self.points():
            k = self.idx(i, j)
            if self.probed[k] or (only is not None and k not in only):
                continue
            near = sorted(pts, key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2)[:6]
            wsum = zsum = 0.0
            for p in near:
                d2 = (p[0] - x) ** 2 + (p[1] - y) ** 2
                if d2 < 1e-12:
                    wsum, zsum = 1.0, p[2]
                    break
                wsum += 1 / d2
                zsum += p[2] / d2
            self.z[k] = zsum / wsum
            filled += 1
        return filled

    def suspects(self, threshold: float = 0.05) -> list[dict]:
        """Probed points that differ from the median of their probed
        neighbours by more than `threshold` mm: a groove, a hole, dirt on the
        copper or the board edge, rather than warp."""
        # Greedy: flag the worst point, leave it out, look again. Otherwise one
        # bad point drags its neighbours' medians and they get flagged too.
        out = []
        excluded: set[int] = set()
        while True:
            worst = None
            for i, j, _, _ in self.points():
                k = self.idx(i, j)
                if not self.probed[k] or k in excluded:
                    continue
                nb = sorted(self.z[self.idx(a, b)] for a in range(i - 1, i + 2) for b in range(j - 1, j + 2)
                            if (a, b) != (i, j) and 0 <= a < self.nx and 0 <= b < self.ny
                            and self.probed[self.idx(a, b)] and self.idx(a, b) not in excluded)
                if len(nb) < 2:
                    continue
                med = nb[len(nb) // 2] if len(nb) % 2 else (nb[len(nb) // 2 - 1] + nb[len(nb) // 2]) / 2
                dev = abs(self.z[k] - med)
                if dev > threshold and (worst is None or dev > worst[0]):
                    worst = (dev, i, j, k, med)
            if worst is None:
                return out
            _, i, j, k, med = worst
            excluded.add(k)
            out.append({"i": i, "j": j, "x": round(self.sx[k], 3), "y": round(self.sy[k], 3),
                        "z": round(self.z[k], 4), "neighbours": round(med, 4)})

    def drop(self, i: int, j: int) -> None:
        """Discards one probed point; its value is refilled from the others."""
        k = self.idx(i, j)
        self.probed[k] = False
        self.needed[k] = False
        self.fill_missing()

    # --------------------------------------------------------------- analysis

    def plane_fit(self) -> dict:
        """z = a + b x + c y. The plane is tilt, which shimming removes; the
        residual is warp, which only compensation handles."""
        pts = self.samples()
        if len(pts) < 3:
            return {}
        n = len(pts)
        sx = sum(p[0] for p in pts); sy = sum(p[1] for p in pts); sz = sum(p[2] for p in pts)
        sxx = sum(p[0] ** 2 for p in pts); syy = sum(p[1] ** 2 for p in pts); sxy = sum(p[0] * p[1] for p in pts)
        sxz = sum(p[0] * p[2] for p in pts); syz = sum(p[1] * p[2] for p in pts)
        m = [[n, sx, sy], [sx, sxx, sxy], [sy, sxy, syy]]
        r = [sz, sxz, syz]
        det = _det(m)
        if abs(det) < 1e-12:
            a, b, c = sz / n, 0.0, 0.0
        else:
            a, b, c = (_det(_col(m, k, r)) / det for k in range(3))
        res = [p[2] - (a + b * p[0] + c * p[1]) for p in pts]
        zs = [p[2] for p in pts]
        return {"a": a, "b": b, "c": c,
                "tilt_x_mm_per_100": b * 100, "tilt_y_mm_per_100": c * 100,
                "range_mm": max(zs) - min(zs),
                "residual_rms_mm": math.sqrt(sum(v * v for v in res) / n),
                "residual_max_mm": max(abs(v) for v in res)}

    # ------------------------------------------------------------------ files

    def to_csv(self) -> str:
        out = ["# isomill height map; z_mm is surface height, offsets are relative to the map at ref",
               f"# grid x0={self.x0} y0={self.y0} dx={self.dx} dy={self.dy} nx={self.nx} ny={self.ny} "
               f"refx={self.ref_x} refy={self.ref_y}",
               "i,j,x_mm,y_mm,z_mm,probed,sample_x_mm,sample_y_mm"]
        for i, j, x, y in self.points():
            k = self.idx(i, j)
            out.append(f"{i},{j},{x:.4f},{y:.4f},{self.z[k]:.4f},{int(self.probed[k])},{self.sx[k]:.4f},{self.sy[k]:.4f}")
        return "\n".join(out) + "\n"

    @staticmethod
    def from_csv(text: str, spacing: float = 5.0) -> "HeightMap":
        """Reads this program's CSV, or the Wegstr exporter's CSV (scattered
        points; z_offset_mm positive = surface higher), resampled to a grid."""
        lines = [l.strip() for l in text.replace("\r", "").split("\n") if l.strip()]
        grid_line = next((l for l in lines if l.startswith("# grid")), None)
        if grid_line:
            kv = dict(p.split("=") for p in grid_line[6:].split())
            hm = HeightMap(float(kv["x0"]), float(kv["y0"]), float(kv["dx"]), float(kv["dy"]),
                           int(kv["nx"]), int(kv["ny"]), ref_x=float(kv["refx"]), ref_y=float(kv["refy"]),
                           source="isomill csv")
            for l in lines:
                if l.startswith("#") or l.startswith("i,"):
                    continue
                f = l.split(",")
                k = hm.idx(int(f[0]), int(f[1]))
                hm.z[k] = float(f[4])
                hm.probed[k] = len(f) < 6 or f[5] == "1"
                hm.needed[k] = hm.probed[k]
                if len(f) >= 8:
                    hm.sx[k], hm.sy[k] = float(f[6]), float(f[7])
            return hm
        rows = [l for l in lines if not l.startswith("#")]
        if not rows:
            raise ValueError("empty file")
        cols = [c.strip() for c in rows[0].split(",")]
        try:
            cx, cy = cols.index("x_mm"), cols.index("y_mm")
            cz = cols.index("z_offset_mm") if "z_offset_mm" in cols else cols.index("z_mm")
        except ValueError:
            raise ValueError("unrecognised CSV: expected x_mm, y_mm and z_offset_mm or z_mm columns")
        pts = [(float(f[cx]), float(f[cy]), float(f[cz])) for f in (r.split(",") for r in rows[1:])]
        if len(pts) < 2:
            raise ValueError("need at least two points")
        hm = HeightMap.grid(min(p[0] for p in pts), min(p[1] for p in pts),
                            max(p[0] for p in pts), max(p[1] for p in pts), spacing)
        for i, j, x, y in hm.points():
            near = sorted(pts, key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2)[:4]
            wsum = zsum = 0.0
            for p in near:
                d2 = (p[0] - x) ** 2 + (p[1] - y) ** 2
                if d2 < 1e-12:
                    wsum, zsum = 1.0, p[2]
                    break
                wsum += 1 / d2
                zsum += p[2] / d2
            hm.z[hm.idx(i, j)] = zsum / wsum
            hm.probed[hm.idx(i, j)] = True
        hm.ref_x, hm.ref_y = pts[0][0], pts[0][1]
        hm.source = f"imported {len(pts)} scattered points"
        return hm

    # -------------------------------------------------------------- levelling

    def apply(self, moves: list[Move], max_seg_mm: float = 1.0) -> list[Move]:
        out: list[Move] = []
        cx = cy = cz = 0.0
        first = True
        for m in moves:
            if m.kind is Kind.FEED and not first:
                n = max(1, math.ceil(math.hypot(m.x - cx, m.y - cy) / max_seg_mm))
                for k in range(1, n + 1):
                    x = cx + (m.x - cx) * k / n
                    y = cy + (m.y - cy) * k / n
                    z = cz + (m.z - cz) * k / n + self.offset(x, y)
                    out.append(m.copy(x=x, y=y, z=z))
            elif m.kind in (Kind.FEED, Kind.RAPID):
                out.append(m.copy(z=m.z + self.offset(m.x, m.y)))
            else:
                out.append(m)
            if m.kind in (Kind.FEED, Kind.RAPID):
                cx, cy, cz, first = m.x, m.y, m.z, False
        return out

    def to_dict(self) -> dict:
        return {"x0": self.x0, "y0": self.y0, "dx": self.dx, "dy": self.dy, "nx": self.nx, "ny": self.ny,
                "z": self.z, "probed": self.probed, "needed": self.needed, "sx": self.sx, "sy": self.sy,
                "ref_x": self.ref_x, "ref_y": self.ref_y, "source": self.source, "complete": self.complete,
                "fit": self.plane_fit(), "suspects": self.suspects()}


def short_route(points: list[tuple[float, float]], start: tuple[float, float],
                time_limit: float = 2.0) -> list[int]:
    """An order to visit the points with little travel: nearest neighbour from
    the point closest to `start`, then 2-opt (reversing stretches that cross)
    until nothing improves or the time limit is reached. The machine moves at
    most 170 mm/min, so travel dominates the time of a height map."""
    import time as _time

    n = len(points)
    if n < 3:
        return list(range(n))
    left = set(range(n))
    cur = min(left, key=lambda k: math.dist(points[k], start))
    order = [cur]
    left.remove(cur)
    while left:
        cur = min(left, key=lambda k: math.dist(points[k], points[cur]))
        order.append(cur)
        left.remove(cur)
    d = lambda a, b: math.dist(points[a], points[b])   # noqa: E731
    deadline = _time.perf_counter() + time_limit
    improved = True
    while improved and _time.perf_counter() < deadline:
        improved = False
        for i in range(0, n - 2):
            a, b = order[i], order[i + 1]
            for j in range(i + 2, n - 1):
                c, e = order[j], order[j + 1]
                if d(a, c) + d(b, e) < d(a, b) + d(c, e) - 1e-9:
                    order[i + 1:j + 1] = reversed(order[i + 1:j + 1])
                    b = order[i + 1]
                    improved = True
            # an open route: the last stretch can also be reversed in place
            last = order[-1]
            if d(a, last) < d(a, b) - 1e-9:
                order[i + 1:] = reversed(order[i + 1:])
                improved = True
            if _time.perf_counter() > deadline:
                break
    return order


def cut_segments(moves: list[Move]) -> list[tuple[float, float, float, float]]:
    """XY segments of the moves that cut: feed moves below Z 0. A plunge (a
    drill hole) has no XY length and is kept as a point, once per position."""
    segs = []
    seen_points = set()
    cx = cy = cz = 0.0
    first = True
    for m in moves:
        if m.kind in (Kind.FEED, Kind.RAPID):
            if not first and m.kind is Kind.FEED and min(m.z, cz) < 0:
                if m.x != cx or m.y != cy:
                    segs.append((cx, cy, m.x, m.y))
                elif (round(m.x, 4), round(m.y, 4)) not in seen_points:
                    seen_points.add((round(m.x, 4), round(m.y, 4)))
                    segs.append((m.x, m.y, m.x, m.y))
            cx, cy, cz, first = m.x, m.y, m.z, False
    return segs


def _nearest_on_segment(px: float, py: float, x0: float, y0: float, x1: float, y1: float):
    vx, vy = x1 - x0, y1 - y0
    l2 = vx * vx + vy * vy
    t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((px - x0) * vx + (py - y0) * vy) / l2))
    qx, qy = x0 + t * vx, y0 + t * vy
    return math.hypot(px - qx, py - qy), qx, qy


def _det(m) -> float:
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def _col(m, k, v):
    return [[v[r] if c == k else m[r][c] for c in range(3)] for r in range(3)]
