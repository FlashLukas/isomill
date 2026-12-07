#!/usr/bin/env python3
"""
check_levelmap.py - inspect a Wegstr auto-level CSV written by wegstr-levelmap.jar.

Standard library only; no numpy, no install. Python 3.8+.

    python check_levelmap.py levelmap_latest.csv
    python check_levelmap.py levelmap_latest.csv --plane

What it reports:
  * how many points, the grid extent, and whether the grid is complete
  * the Z offset range, and the same in motor steps
  * the worst jump between neighbouring cells, which is what the stepped
    compensation turns into a visible terrace in the cut
  * the measured XY pitch, so you can confirm AUTO_LEVEL_RASTER took effect
  * an ASCII map of the surface, in micrometres
  * with --plane, a least-squares plane fit and the residuals: the plane part
    is pure board tilt and can be fixed by shimming or re-clamping, the
    residual is real warp that only compensation can deal with
"""

import argparse
import csv
import math
import sys
from collections import OrderedDict


def read_csv(path):
    """Return (header_comments, rows). Rows are dicts with floats/ints."""
    comments = []
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        data_lines = []
        for line in fh:
            if line.startswith("#"):
                comments.append(line.rstrip("\n"))
            elif line.strip():
                data_lines.append(line)
    if not data_lines:
        raise SystemExit(f"{path}: no data rows")
    for r in csv.DictReader(data_lines):
        try:
            rows.append({
                "i": int(r["cell_i"]),
                "j": int(r["cell_j"]),
                "x_mm": float(r["x_mm"]) if r.get("x_mm") else None,
                "y_mm": float(r["y_mm"]) if r.get("y_mm") else None,
                "z_steps": int(r["z_offset_steps"]),
                "z_mm": float(r["z_offset_mm"]),
            })
        except (KeyError, ValueError) as e:
            raise SystemExit(f"{path}: cannot parse row {r!r}: {e}")
    return comments, rows


def pitch(rows, index_key, coord_key):
    """
    Median spacing between neighbouring cell indices, measured on the mean
    coordinate of each index. Probe points are jittered inside their cell, so
    averaging per index first is the only way to recover the real pitch.
    """
    groups = {}
    for r in rows:
        if r[coord_key] is None:
            continue
        groups.setdefault(r[index_key], []).append(r[coord_key])
    if len(groups) < 2:
        return None
    means = [(k, sum(v) / len(v)) for k, v in sorted(groups.items())]
    gaps = [(b[1] - a[1]) / (b[0] - a[0])
            for a, b in zip(means, means[1:]) if b[0] != a[0]]
    if not gaps:
        return None
    gaps.sort()
    return abs(gaps[len(gaps) // 2])


def plane_fit(rows):
    """Least squares z = a*x + b*y + c. Returns (a, b, c) or None."""
    pts = [(r["x_mm"], r["y_mm"], r["z_mm"]) for r in rows
           if r["x_mm"] is not None and r["y_mm"] is not None]
    if len(pts) < 3:
        return None
    n = len(pts)
    sx = sy = sz = sxx = syy = sxy = sxz = syz = 0.0
    for x, y, z in pts:
        sx += x; sy += y; sz += z
        sxx += x * x; syy += y * y; sxy += x * y
        sxz += x * z; syz += y * z
    # normal equations, 3x3 solved by Cramer
    m = [[sxx, sxy, sx], [sxy, syy, sy], [sx, sy, float(n)]]
    v = [sxz, syz, sz]

    def det3(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))

    d = det3(m)
    if abs(d) < 1e-12:
        return None
    out = []
    for col in range(3):
        mc = [row[:] for row in m]
        for r in range(3):
            mc[r][col] = v[r]
        out.append(det3(mc) / d)
    return tuple(out)


def ascii_map(rows, value_of, unit):
    """Grid picture, rows printed with increasing cell_j downward."""
    cells = {(r["i"], r["j"]): value_of(r) for r in rows}
    if not cells:
        return []
    imin = min(i for i, _ in cells); imax = max(i for i, _ in cells)
    jmin = min(j for _, j in cells); jmax = max(j for _, j in cells)
    width = 7
    out = ["", f"  surface, {unit} (columns = cell_i, rows = cell_j):", ""]
    head = "   j\\i " + "".join(f"{i:>{width}}" for i in range(imin, imax + 1))
    out.append(head)
    for j in range(jmin, jmax + 1):
        line = f"  {j:>4} "
        for i in range(imin, imax + 1):
            v = cells.get((i, j))
            line += f"{'    .':>{width}}" if v is None else f"{v:>{width}.0f}"
        out.append(line)
    return out


def main():
    ap = argparse.ArgumentParser(description="Inspect a Wegstr auto-level CSV.")
    ap.add_argument("csv", help="levelmap_*.csv written by wegstr-levelmap.jar")
    ap.add_argument("--plane", action="store_true",
                    help="fit and remove a plane, and report the residual warp")
    args = ap.parse_args()

    comments, rows = read_csv(args.csv)

    step_mm = 0.004
    raster_mm = None
    for c in comments:
        for tok in c.lstrip("# ").split():
            if tok.startswith("step_mm_z="):
                try:
                    step_mm = float(tok.split("=", 1)[1])
                except ValueError:
                    pass
            if tok.startswith("raster_mm="):
                try:
                    raster_mm = float(tok.split("=", 1)[1])
                except ValueError:
                    pass

    print(f"file          {args.csv}")
    for c in comments:
        print(f"  {c}")
    print()

    n = len(rows)
    imin = min(r["i"] for r in rows); imax = max(r["i"] for r in rows)
    jmin = min(r["j"] for r in rows); jmax = max(r["j"] for r in rows)
    expect = (imax - imin + 1) * (jmax - jmin + 1)
    print(f"points        {n}")
    print(f"grid          cell_i {imin}..{imax}, cell_j {jmin}..{jmax} "
          f"({expect} cells)")
    if n != expect:
        missing = expect - n
        print(f"  WARNING     {missing} cell(s) in that span were never probed.")
        print("              Normal when the toolpath does not reach every cell;")
        print("              a problem if it should have. Cells with no probe get")
        print("              no correction at all from Wegstr.")

    px = pitch(rows, "i", "x_mm")
    py = pitch(rows, "j", "y_mm")
    if px is not None and py is not None:
        print(f"probe pitch   x {px:.3f} mm, y {py:.3f} mm", end="")
        if raster_mm:
            print(f"   (AUTO_LEVEL_RASTER = {raster_mm:.3f} mm)")
            if max(abs(px - raster_mm), abs(py - raster_mm)) > 0.25 * raster_mm:
                print("  NOTE        measured pitch differs from the raster setting.")
                print("              Probe points sit on the first toolpath point in")
                print("              each cell rather than the cell centre, so some")
                print("              scatter is normal; a large mismatch means the")
                print("              raster you set is not the raster that ran.")
        else:
            print()

    zs = [r["z_mm"] for r in rows]
    zsteps = [r["z_steps"] for r in rows]
    print(f"z offset      {min(zs):+.4f} .. {max(zs):+.4f} mm "
          f"(span {max(zs) - min(zs):.4f} mm, "
          f"{min(zsteps)} .. {max(zsteps)} steps)")
    mean = sum(zs) / n
    print(f"              mean {mean:+.4f} mm, "
          f"rms {math.sqrt(sum((z - mean) ** 2 for z in zs) / n):.4f} mm")

    # worst neighbour-to-neighbour jump: this is the terrace height
    cells = {(r["i"], r["j"]): r["z_mm"] for r in rows}
    worst = None
    for (i, j), z in cells.items():
        for di, dj in ((1, 0), (0, 1)):
            nb = cells.get((i + di, j + dj))
            if nb is None:
                continue
            d = abs(nb - z)
            if worst is None or d > worst[0]:
                worst = (d, (i, j), (i + di, j + dj))
    if worst:
        d, a, b = worst
        print(f"worst step    {d:.4f} mm ({d / step_mm:.0f} steps) "
              f"between cell {a} and {b}")
        print(f"              Wegstr slews that at 1 step per command tick, so it")
        print(f"              spreads over roughly {d / step_mm * 0.056:.1f} mm of travel")
        print(f"              at full feed - that is the terrace you see.")

    for line in ascii_map(rows, lambda r: r["z_mm"] * 1000.0, "um"):
        print(line)

    if args.plane:
        fit = plane_fit(rows)
        if fit is None:
            print("\nplane fit     not enough distinct points")
        else:
            a, b, c = fit
            res = [r["z_mm"] - (a * r["x_mm"] + b * r["y_mm"] + c)
                   for r in rows if r["x_mm"] is not None]
            rms = math.sqrt(sum(v * v for v in res) / len(res))
            print(f"\nplane fit     z = {a:+.6f}*x {b:+.6f}*y {c:+.6f}  (mm)")
            print(f"              tilt {math.degrees(math.atan(a)):+.3f} deg in x, "
                  f"{math.degrees(math.atan(b)):+.3f} deg in y")
            print(f"              residual  {min(res):+.4f} .. {max(res):+.4f} mm, "
                  f"rms {rms:.4f} mm")
            if len(res) < 6:
                print("  WARNING     too few points to separate tilt from warp; the")
                print("              residual is near zero because the fit is almost")
                print("              exact, not because the board is flat.")
            else:
                print("              The plane part is board tilt: re-clamp or shim and")
                print("              it goes away. The residual is real warp.")
            byc = OrderedDict()
            for r, v in zip([r for r in rows if r["x_mm"] is not None], res):
                byc[(r["i"], r["j"])] = v
            for line in ascii_map(
                    [{"i": i, "j": j, "z_mm": v} for (i, j), v in byc.items()],
                    lambda r: r["z_mm"] * 1000.0, "um, plane removed"):
                print(line)

    return 0


if __name__ == "__main__":
    sys.exit(main())
