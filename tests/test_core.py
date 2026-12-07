import math

import pytest

from isomill import protocol as P
from isomill.gcode import Kind, parse
from isomill.heightmap import HeightMap
from isomill.planner import Planner, Segment


def test_tick_roundtrip_all_values():
    for x in range(-14, 15):
        for y in range(-14, 15):
            for z in range(-14, 15):
                for s in (False, True):
                    t = P.Tick(x, y, z, s)
                    a, b = P.encode(t)
                    assert P.decode(a, b) == t


def test_packet_and_touch_value():
    pk = P.packet(P.HEADER_TOUCH, (P.Tick(0, 0, -3), P.Tick(0, 0, -3), P.Tick(0, 0, -3)))
    assert pk.hex() == "3f604060406040"          # as captured from Wegstr
    assert P.touch_value(bytes((4, 0x03, 0xA7))) == 935
    assert P.touch_value(bytes((4, 0xFF, 0xF6))) == -10


def test_gcode_basics_and_bounds():
    prog = parse("t", "G21 G90\nG0 Z1\nG0 X10 Y5\nG1 Z-0.1 F60\nG1 X20\nM5\nM30\nG0 X99")
    kinds = [m.kind for m in prog.moves]
    assert kinds == [Kind.RAPID, Kind.RAPID, Kind.FEED, Kind.FEED, Kind.SPINDLE_OFF, Kind.END]
    assert prog.cut_bounds == (10, 5, 20, 5)
    assert prog.moves[3].feed == 60


def test_gcode_arc_ij_and_r_agree():
    a = parse("a", "G0 X0 Y0\nG2 X10 Y0 I5 J0 F100").moves
    b = parse("b", "G0 X0 Y0\nG2 X10 Y0 R5 F100").moves
    # clockwise from (0,0) to (10,0) around (5,0) passes through y = +5
    assert max(m.y for m in a) == pytest.approx(5, abs=0.01)
    assert max(m.y for m in b) == pytest.approx(5, abs=0.01)
    assert (a[-1].x, a[-1].y) == (10, 0)


def test_gcode_inches_and_relative():
    m = parse("i", "G20 G91\nG1 X1 F10").moves[0]
    assert m.x == pytest.approx(25.4) and m.feed == pytest.approx(254)


def test_gcode_peck_drill():
    prog = parse("d", "G0 Z2\nG83 X1 Y1 Z-1.5 R0.5 Q0.5 F50\nG80")
    feeds = [m for m in prog.moves if m.kind is Kind.FEED]
    assert [round(m.z, 3) for m in feeds] == [0.0, -0.5, -1.0, -1.5]
    assert prog.moves[-1].z == 2      # G98 default: back to the initial Z


def test_gcode_tool_change_and_warnings():
    prog = parse("tc", "T2 M6\nG18\nG1 X1 F10\nM99")
    assert prog.tools == [2]
    assert any("G18" in w or "plane" in w for w in prog.warnings)
    assert any("M99" in w for w in prog.warnings)


def run(planner, segs):
    ticks = []
    for i, s in enumerate(segs):
        ticks += list(planner.ticks(s, segs[i + 1] if i + 1 < len(segs) else None, False))
    return ticks


def test_planner_reaches_target_and_respects_limits():
    pl = Planner()
    segs = [Segment(1000, 333, -50, 120), Segment(1000, 2000, -50, rapid=True), Segment(-77, 5, 10, 30)]
    ticks = run(pl, segs)
    assert all(max(abs(t.x), abs(t.y), abs(t.z)) <= 14 for t in ticks)
    assert (sum(t.x for t in ticks), sum(t.y for t in ticks), sum(t.z for t in ticks)) == (-77, 5, 10)


def test_planner_feed_speed():
    pl = Planner(accel=100)
    ticks = list(pl.ticks(Segment(2500, 0, 0, feed=60), None, False))   # 10 mm at 60 mm/min = 10 s
    seconds = len(ticks) * P.TICK_MS / 1000
    assert seconds == pytest.approx(10, rel=0.03)
    assert pl.max_feed() == pytest.approx(170.6, abs=0.5)


def test_heightmap_interpolation_and_plane():
    hm = HeightMap.grid(0, 0, 10, 10, 5)
    for i, j, x, y in hm.points():
        hm.z[hm.idx(i, j)] = 0.01 * x + 0.02 * y
        hm.probed[hm.idx(i, j)] = True
    assert hm.raw(2.5, 7.5) == pytest.approx(0.175)
    fit = hm.plane_fit()
    assert fit["tilt_x_mm_per_100"] == pytest.approx(1.0)
    assert fit["residual_max_mm"] == pytest.approx(0, abs=1e-9)
    hm.ref_x, hm.ref_y = 10, 10
    assert hm.offset(0, 0) == pytest.approx(-0.3)
    again = HeightMap.from_csv(hm.to_csv())
    assert again.z == pytest.approx(hm.z) and (again.ref_x, again.ref_y) == (10, 10)


def test_heightmap_on_cuts_fill_and_suspects():
    from isomill.heightmap import cut_segments

    prog = parse("c", "G0 X0 Y0 Z1\nG1 Z-0.1 F50\nG1 X20\nG1 Y1\nG0 Z1\nG0 X0 Y20\nG1 Z-0.1\nG1 X3")
    segs = cut_segments(prog.moves)
    # plunges count as points (drill holes), cuts as segments
    assert segs == [(0, 0, 0, 0), (0, 0, 20, 0), (20, 0, 20, 1), (0, 20, 0, 20), (0, 20, 3, 20)]
    drill = cut_segments(parse("d", "G0 Z2\nG81 X5 Y5 Z-1 R1 F50\nX9 Y5\nG80").moves)
    assert drill == [(5, 5, 5, 5), (9, 5, 9, 5)]
    hm = HeightMap.grid(0, 0, 20, 20, 5)
    n = hm.place_on_cuts(segs, 0.5 * math.hypot(hm.dx, hm.dy))
    # the bottom row sits on the X cut, two nodes at the top reach the short cut
    assert all(hm.needed[hm.idx(i, 0)] for i in range(hm.nx))
    assert hm.needed[hm.idx(0, 4)] and hm.needed[hm.idx(1, 4)] and not hm.needed[hm.idx(2, 2)]
    k = hm.idx(1, 4)
    assert (hm.sx[k], hm.sy[k]) == (3, 20)            # nearest point on the cut, not the node
    assert n == sum(hm.needed)
    for k in range(hm.nx * hm.ny):
        if hm.needed[k]:
            hm.z[k] = 0.001 * hm.sx[k]
            hm.probed[k] = True
    assert hm.fill_missing() == hm.nx * hm.ny - n
    assert hm.raw(10, 10) == pytest.approx(0.010, abs=0.004)
    hm.z[hm.idx(2, 0)] = -0.3                         # a groove under one point
    sus = hm.suspects()
    assert [(s["i"], s["j"]) for s in sus] == [(2, 0)]
    hm.drop(2, 0)
    assert not hm.suspects()
    again = HeightMap.from_csv(hm.to_csv())
    assert again.sx == pytest.approx(hm.sx) and again.needed == hm.probed


def test_short_route_beats_serpentine():
    import random

    from isomill.heightmap import short_route

    rnd = random.Random(1)
    pts = [(rnd.uniform(0, 60), rnd.uniform(0, 100)) for _ in range(300)]
    order = short_route(pts, (0, 0))
    assert sorted(order) == list(range(300))                  # every point exactly once
    route = [pts[k] for k in order]
    serp = sorted(pts, key=lambda p: (round(p[1] / 5), p[0] if round(p[1] / 5) % 2 == 0 else -p[0]))
    L = lambda p: sum(math.dist(p[i], p[i + 1]) for i in range(len(p) - 1))   # noqa: E731
    assert L(route) < 0.8 * L(serp)
    assert math.dist(route[0], (0, 0)) == min(math.dist(p, (0, 0)) for p in pts)


def test_heightmap_wegstr_import_and_apply():
    csv = ("cell_i,cell_j,x_steps,y_steps,x_mm,y_mm,z_offset_steps,z_offset_mm\n"
           "0,0,0,0,0,0,0,0\n1,0,0,0,10,0,25,0.1\n0,1,0,0,0,10,0,0\n1,1,0,0,10,10,25,0.1\n")
    hm = HeightMap.from_csv(csv, spacing=5)
    assert hm.raw(5, 5) == pytest.approx(0.05, abs=0.01)
    prog = parse("p", "G0 X0 Y0 Z1\nG1 Z-0.1 F50\nG1 X10")
    out = hm.apply(prog.moves, 1.0)
    cut = [m for m in out if m.kind is Kind.FEED]
    assert len(cut) == 11
    assert cut[-1].z == pytest.approx(-0.1 + 0.1, abs=0.01)
