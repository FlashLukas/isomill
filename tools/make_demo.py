"""Writes a made-up demo board (isolation + drilling) for the Isomill docs.

python tools/make_demo.py examples"""
import math
import sys
from pathlib import Path

out = Path(sys.argv[1])
TOOL = 0.2          # V-bit tip width at depth, mm
DEPTH = -0.08
FEED = 120

pads = {  # name: (x, y, radius)
    "J1a": (4, 6, 0.9), "J1b": (4, 10, 0.9), "J1c": (4, 14, 0.9), "J1d": (4, 18, 0.9),
    "U1a": (16, 8, 0.6), "U1b": (16, 11, 0.6), "U1c": (16, 14, 0.6), "U1d": (16, 17, 0.6),
    "U1e": (24, 8, 0.6), "U1f": (24, 11, 0.6), "U1g": (24, 14, 0.6), "U1h": (24, 17, 0.6),
    "R1a": (32, 6, 0.8), "R1b": (32, 13, 0.8), "C1a": (32, 18, 0.8), "C1b": (38, 18, 0.8),
    "J2a": (38, 6, 0.9), "J2b": (38, 10, 0.9),
}
traces = [  # polylines through points, 0.5 mm wide
    [(4, 6), (10, 6), (12, 8), (16, 8)],
    [(4, 10), (12, 10), (13, 11), (16, 11)],
    [(4, 14), (16, 14)],
    [(4, 18), (10, 18), (11, 17), (16, 17)],
    [(24, 8), (28, 8), (30, 6), (32, 6)],
    [(24, 11), (30, 11), (32, 13)],
    [(24, 14), (28, 14), (28, 18), (32, 18)],
    [(32, 6), (38, 6)],
    [(32, 13), (36, 13), (38, 10)],
    [(24, 17), (26, 20), (36, 20), (38, 18)],
]
W = 0.5

lines = ["(Isomill demo board: isolation, made up for the documentation)", "G21 G90", "G0 Z2", "M3"]


def path(points):
    x, y = points[0]
    lines.append(f"G0 X{x:.3f} Y{y:.3f}")
    lines.append(f"G1 Z{DEPTH} F60")
    first = True
    for x, y in points[1:]:
        lines.append(f"G1 X{x:.3f} Y{y:.3f}" + (f" F{FEED}" if first else ""))
        first = False
    lines.append("G0 Z0.5")


for name, (x, y, r) in pads.items():
    rr = r + TOOL / 2
    lines.append(f"({name})")
    lines.append(f"G0 X{x + rr:.3f} Y{y:.3f}")
    lines.append(f"G1 Z{DEPTH} F60")
    lines.append(f"G2 X{x + rr:.3f} Y{y:.3f} I{-rr:.3f} J0 F{FEED}")
    lines.append("G0 Z0.5")

for t in traces:
    for (x0, y0), (x1, y1) in zip(t, t[1:]):
        dx, dy = x1 - x0, y1 - y0
        L = math.hypot(dx, dy)
        nx, ny = -dy / L * (W / 2 + TOOL / 2), dx / L * (W / 2 + TOOL / 2)
        path([(x0 + nx, y0 + ny), (x1 + nx, y1 + ny)])
        path([(x0 - nx, y0 - ny), (x1 - nx, y1 - ny)])

lines += ["G0 Z5", "M5", "G0 X0 Y0", "M30"]
(out / "demo_isolation.nc").write_text("\n".join(lines) + "\n")

drill = ["(Isomill demo board: drilling)", "G21 G90", "G0 Z2", "M3", "G98"]
first = True
for name, (x, y, r) in pads.items():
    if r >= 0.8:
        drill.append(f"G81 X{x} Y{y} Z-1.8 R0.5 F60" if first else f"X{x} Y{y}")
        first = False
drill += ["G80", "G0 Z5", "M5", "M30"]
(out / "demo_drill.nc").write_text("\n".join(drill) + "\n")
print("written")
