import time

import pytest

from isomill.controller import Controller, State
from isomill.settings import Settings


def wait_idle(c: Controller, timeout=60.0, states=(State.IDLE,)):
    end = time.time() + timeout
    while time.time() < end:
        if c.state in states and not c._busy():
            return
        time.sleep(0.01)
    raise AssertionError(f"still {c.state} / {c.op}; log: {[e['text'] for e in c.log_since(0)][-5:]}")


@pytest.fixture
def c(tmp_path):
    ctl = Controller(Settings(), tmp_path, sim_tick_ms=0.5)
    ctl.connect("SIM")
    yield ctl
    ctl.disconnect()


def errors(c):
    return [e["text"] for e in c.log_since(0) if e["level"] == "error"]


def test_touch_off_sets_z0_at_surface(c):
    sim = c.sim
    c.probe_z()
    wait_idle(c)
    assert not errors(c)
    surface = sim.surface_mm(0, 0)
    # lifted 1 mm after the touch; work Z is relative to the surface
    assert c.work_mm()[2] == pytest.approx(1.0, abs=0.02)
    assert sim.z / sim.spm == pytest.approx(surface + 1.0, abs=0.02)
    # the first touch fixes the PC's Z count to within the packet that was in flight (8 steps/tick x 3)
    assert abs(c.mpos[2] - sim.z) <= 24


def test_height_map_matches_simulated_board(c):
    sim = c.sim
    c.probe_map(0, 0, 20, 10, 5)
    wait_idle(c)
    assert not errors(c), errors(c)
    hm = c.map
    assert hm.complete
    ref = sim.surface_mm(0, 0)
    for i, j, x, y in hm.points():
        assert hm.z[hm.idx(i, j)] == pytest.approx(sim.surface_mm(x, y) - ref, abs=0.015)
    assert c.mpos[:2] == [sim.x, sim.y] and abs(c.mpos[2] - sim.z) <= 24


def test_height_map_along_cuts_only(c):
    sim = c.sim
    # an L of cuts: along Y = 0 and up X = 20; nothing in the middle of the area
    c.load_program("l.nc", "G0 Z1\nG0 X0 Y0\nG1 Z-0.1 F150\nG1 X20\nG1 Y20\nG0 Z1\nM30")
    c.probe_map(0, 0, 20, 20, 5, mode="cuts")
    wait_idle(c)
    assert not errors(c), errors(c)
    hm = c.map
    assert hm.complete and 0 < sum(hm.probed) < hm.nx * hm.ny
    assert not hm.probed[hm.idx(1, 2)]                 # no cut near the middle
    ref = sim.surface_mm(hm.ref_x, hm.ref_y)
    for k in range(hm.nx * hm.ny):
        if hm.probed[k]:
            # every probe landed on a cut and measured the surface there
            assert abs(hm.sy[k]) < 1e-9 or abs(hm.sx[k] - 20) < 1e-9
            assert hm.z[k] == pytest.approx(sim.surface_mm(hm.sx[k], hm.sy[k]) - ref, abs=0.015)


def test_extra_gcode_files_count_for_probing(c):
    # the job cuts only along Y = 0; a drill file adds holes at Y = 20
    c.load_program("iso.nc", "G0 Z1\nG0 X0 Y0\nG1 Z-0.1 F150\nG1 X20\nG0 Z1\nM30")
    info = c.add_probe_file("drill.nc", "G0 Z2\nG81 X5 Y20 Z-1.6 R0.5 F60\nX15 Y20\nG80\nM30")
    assert info["cut_bounds_all"] == [0, 0, 20, 20]
    c.probe_map(0, 0, 20, 20, 5, mode="cuts")
    wait_idle(c, timeout=120)
    assert not errors(c), errors(c)
    hm = c.map
    top = [(hm.sx[k], hm.sy[k]) for k in range(hm.nx * hm.ny) if hm.probed[k] and hm.sy[k] > 10]
    assert (5, 20) in top and (15, 20) in top           # probed exactly at the drill holes
    assert not any(hm.probed[hm.idx(i, 2)] for i in range(hm.nx))   # nothing cuts at Y = 10
    c.clear_probe_files()
    assert c.probe_files_info()["files"] == []


def test_adaptive_map_is_accurate_with_fewer_points(c):
    sim = c.sim
    sim.warp = 0.25                                   # a stronger dome than usual
    c.s.map_coarse_spacing = 12
    c.s.map_tolerance = 0.01
    c.probe_map(0, -40, 48, 0, 4, mode="adaptive")    # 13 x 11 = 143 nodes
    wait_idle(c, timeout=300)
    assert not errors(c), errors(c)
    hm = c.map
    assert hm.complete
    probed = sum(hm.probed)
    assert probed < 0.7 * hm.nx * hm.ny, probed
    ref = sim.surface_mm(hm.ref_x, hm.ref_y)
    worst = max(abs(hm.raw(x, y) - (sim.surface_mm(x, y) - ref))
                for x in [i * 0.5 for i in range(97)] for y in [-40 + j * 0.5 for j in range(81)])
    assert worst < 0.02, worst                        # tolerance plus what the check cannot see
    assert any("adaptive:" in e["text"] for e in c.log_since(0))


def test_levelled_job_runs_with_pause_and_resume(c):
    sim = c.sim
    c.probe_map(0, 0, 30, 20, 10)
    wait_idle(c)
    gcode = "G21 G90\nM3\nG0 Z1\nG0 X0 Y0\nG1 Z-0.1 F150\nG1 X30 Y0\nG1 X30 Y20\nG1 X0 Y20\nG1 X0 Y0\nG0 Z1\nM5\nM30\n"
    c.load_program("square.nc", gcode)
    depths = []
    last = [None]

    def sample():
        # depth of the tool below the local surface while cutting sideways
        # (Z unchanged and X or Y moved since the last sample: no plunges or retracts)
        pos = (sim.x, sim.y, sim.z)
        prev, last[0] = last[0], pos
        if prev is None or not sim.spindle:
            return
        d = pos[2] / sim.spm - sim.surface_mm(pos[0] / sim.spm, pos[1] / sim.spm)
        if d < 0 and abs(pos[2] - prev[2]) <= 2 and (pos[0], pos[1]) != (prev[0], prev[1]):
            depths.append(d)

    c.start_job()
    paused = False
    end = time.time() + 60
    while time.time() < end and (c.state is not State.IDLE or c._busy()):
        sample()
        if not paused and c.job["progress"] > 0.4:
            c.pause()
            paused = True
            while c.state is not State.HOLD:
                time.sleep(0.005)
            x = sim.x
            time.sleep(0.2)
            assert sim.x == x                  # really stopped
            c.resume()
        time.sleep(0.002)
    wait_idle(c)
    assert paused and not errors(c), errors(c)
    assert c.job["progress"] == 1.0
    assert c.mpos[:2] == [sim.x, sim.y] and abs(c.mpos[2] - sim.z) <= 24
    assert depths, "no cutting samples"
    # with levelling the cut depth follows the warped, tilted board
    assert min(depths) == pytest.approx(-0.1, abs=0.03)
    assert max(depths) == pytest.approx(-0.1, abs=0.03)


def test_continue_from_line_skips_earlier_cuts(c):
    sim = c.sim
    gcode = ("G21 G90\nM3\nG0 Z1\nG0 X0 Y0\nG1 Z-0.1 F150\nG1 X10\nG0 Z1\n"
             "G0 X20 Y5\nG1 Z-0.1 F150\nG1 X30 Y5\nG0 Z1\nM5\nM30\n")
    c.probe_z()                                   # work Z0 on the surface
    wait_idle(c)
    c.load_program("two.nc", gcode)
    with pytest.raises(Exception, match="only 14 lines"):
        c.start_job(from_line=99)
    lowest_left = []
    spindle_when_low = []
    c.start_job(from_line=10)                     # G1 X30 Y5
    assert c.job["line"] in (8, 9)                # the view shows lines 1-9 as done at once
    end = time.time() + 60
    while time.time() < end and (c.state is not State.IDLE or c._busy()):
        x, z = sim.x / sim.spm, sim.z / sim.spm - sim.surface_mm(sim.x / sim.spm, sim.y / sim.spm)
        if z < 0.3:
            spindle_when_low.append(sim.spindle)
            if x < 19.9:
                lowest_left.append((x, z))
        time.sleep(0.002)
    wait_idle(c)
    assert not errors(c), errors(c)
    assert not lowest_left                        # the first cut and the travel were not repeated low
    assert spindle_when_low and all(spindle_when_low)   # M3 before the line was replayed
    assert c.work_mm()[:2] == pytest.approx([30, 5], abs=0.01)
    assert c.job["progress"] == 1.0
    assert any("continues from line 10" in e["text"] for e in c.log_since(0))


def test_height_map_stays_on_the_board_when_xy_zero_moves(c):
    c.probe_map(0, 0, 20, 10, 5)
    wait_idle(c)
    hm = c.map

    def at_machine(mx, my):
        # map height at a physical place (machine mm), through the current work zero
        return hm.raw(mx - c.wco[0] / c.spm[0], my - c.wco[1] / c.spm[1])

    places = [(3, 2), (12, 7), (18, 9)]             # machine mm (work zero is at machine zero so far)
    before = [at_machine(x, y) for x, y in places]
    c.jog_step(7, 4, 0)
    wait_idle(c)
    wx, wy, _ = c.work_mm()
    c.zero(True, True, False)                       # new X0 Y0 here
    assert c.map.x0 == pytest.approx(-wx) and c.map.y0 == pytest.approx(-wy)
    c.set_work_coordinate("x", 100)
    assert c.map.x0 == pytest.approx(100 - wx)
    c.wcs["G55"][:2] = [0, 0]
    c.select_wcs("G55")                             # work zero back at machine zero
    assert [at_machine(x, y) for x, y in places] == pytest.approx(before, abs=1e-9)
    x0 = c.map.x0
    c.set_machine_zero(True, True, False)           # work coordinates unchanged: the map must not move
    assert c.map.x0 == x0
    c.select_wcs("G54")
    c.select_wcs("G55")
    assert c.map.x0 == pytest.approx(x0)
    assert any("height map moved with the work zero" in e["text"] for e in c.log_since(0))


def test_go_to_rises_travels_and_stops_on_copper(c):
    sim = c.sim
    c.probe_z()                                   # work Z0 on the surface, tool 1 mm above
    wait_idle(c)
    lowest = []
    c.go_to(10, 5, None)
    while c.op or c.state is not State.IDLE:
        lowest.append(c.work_mm()[2])
        time.sleep(0.002)
    wait_idle(c)
    assert c.work_mm() == pytest.approx([10, 5, c.s.safe_z], abs=0.005)   # no Z given: stays at safe Z
    assert min(lowest) >= 1.0 - 0.005                                   # never went down on the way
    c.go_to(None, None, 0.3)
    wait_idle(c)
    assert c.work_mm() == pytest.approx([10, 5, 0.3], abs=0.005)
    c.go_to(None, None, -1.0)                     # into the copper: the touch stops it
    wait_idle(c)
    assert c.work_mm()[2] > -0.1
    assert any("touched copper above the target" in e["text"] for e in c.log_since(0))
    c.go_to(2, 3, 1.5, machine=True)              # machine mm
    wait_idle(c)
    assert [v / c.spm[i] for i, v in enumerate(c.mpos)] == pytest.approx([2, 3, 1.5], abs=0.005)
    assert not errors(c), errors(c)
    with pytest.raises(Exception, match="at least one"):
        c.go_to(None, None, None)


def test_stop_lifts_and_spindle_off(c):
    sim = c.sim
    c.load_program("long.nc", "M3\nG0 Z0.5\nG1 X40 F100\nG1 X0\nM5")
    c.start_job()
    time.sleep(0.5)
    c.stop()
    wait_idle(c)
    assert not sim.spindle
    assert c.mpos == [sim.x, sim.y, sim.z]
    assert c.work_mm()[0] < 40


def test_edge_probe_is_refused(c):
    # 2026-10-30: the machine reported no sideways contact, not even to a check
    # between steps, and the edge probe broke a tool. It must refuse to run.
    with pytest.raises(Exception, match="edge probing is switched off"):
        c.probe_edge("X+")
    assert c.mpos == [0, 0, 0] and c.op is None          # refused before anything moved


def test_sideways_motion_never_reports_but_a_dip_does(c):
    # 2026-10-30 on the machine: armed X jog into copper never reported; with the
    # clip on the tool, one-step Z dips reported the contact 5 of 5 times
    sim = c.sim
    sim.edge_x = 2.0
    c.jog_step(0, 0, -1.0)
    wait_idle(c)
    c.jog_step(3.0, 0, 0)                               # runs 1 mm into the block, not stopped
    wait_idle(c)
    assert sim.x / sim.spm == pytest.approx(3.0) and sim.contact()
    z = sim.z
    assert c.contact_test() is True                     # the one-step dip sees the side contact
    assert sim.z == z                                   # and Z is back where it was
    assert c.s.jog_side_check_feed == 0                 # side checks stay off until validated


def test_edge_probe_with_dip_checks(c):
    sim = c.sim
    sim.edge_x = 60.0
    c.s.edge_probe_unverified_enabled = True
    c.jog_step(58, 10, 0)
    wait_idle(c)
    c.jog_step(0, 0, -1.0)          # tip 1 mm down, below the block top, above the board
    wait_idle(c)
    c.probe_edge("X+")
    wait_idle(c, timeout=120)
    assert not errors(c), errors(c)
    assert c.last_edge["tool_center"] == pytest.approx(60.0, abs=0.008)
    assert c.mpos[:2] == [sim.x, sim.y]
    assert sim.x / sim.spm == pytest.approx(59.5, abs=0.01)   # backed off 0.5 mm
    assert not sim.contact()


def test_slow_sideways_jog_stops_with_dip_checks(c):
    sim = c.sim
    sim.edge_x = 2.0
    c.s.jog_side_check_feed = 60
    c.jog_step(0, 0, -1.0)
    wait_idle(c)
    c.jog_start(1, 0, 0, feed=40)
    wait_idle(c, timeout=60)
    assert any("sideways jog stopped" in e["text"] for e in c.log_since(0))
    assert 2.0 <= sim.x / sim.spm <= 2.0 + 0.03         # overshoot at most one packet

def test_tool_change_holds_except_before_first_cut(c):
    c.load_program("tc.nc", "T1 M6\nM3\nG0 Z1\nG1 Z0.5 F150\nG1 X2\nT2 M6\nM3\nG1 X4\nM5\nM30")
    c.start_job()
    end = time.time() + 30
    while c.state is not State.HOLD and time.time() < end:
        time.sleep(0.005)
    assert c.state is State.HOLD and "T2" in c.message
    assert c.hold_allows_motion and not c.sim.spindle
    assert c.work_mm()[0] == pytest.approx(2.0)
    c.probe_z()                      # the tool-change workflow: touch off during the hold
    end = time.time() + 30
    while (c.op is not None or c.state is not State.HOLD) and time.time() < end:
        time.sleep(0.01)
    assert c.work_mm()[2] == pytest.approx(1.0, abs=0.02)
    c.resume()
    wait_idle(c)
    assert not errors(c), errors(c)
    assert c.work_mm()[0] == pytest.approx(4.0)


def test_machine_zero_work_systems_and_typed_coordinates(c):
    c.jog_step(10, 5, 0)
    wait_idle(c)
    c.zero(True, True, False)                      # G54 X0 Y0 here
    c.jog_step(2, 0, 0)
    wait_idle(c)
    c.set_machine_zero(True, True, False)          # machine zero at a "reference mark"
    assert c.status()["mpos"][:2] == [0, 0]
    assert c.work_mm()[:2] == pytest.approx([2, 0])   # work zero kept its physical place
    c.select_wcs("G55")
    c.set_work_coordinate("x", 5.0)
    assert c.work_mm()[0] == pytest.approx(5.0)
    c.select_wcs("G54")
    assert c.work_mm()[0] == pytest.approx(2.0)
    # a program that selects G55 runs in G55
    c.load_program("g55.nc", "G55\nG0 X5 Y0\nM30")
    c.start_job()
    wait_idle(c)
    assert c.active_wcs == "G55" and c.work_mm()[0] == pytest.approx(5.0)
    assert c.status()["mpos"][0] == pytest.approx(0.0)


def test_position_work_zeros_and_map_survive_restart(tmp_path):
    a = Controller(Settings(), tmp_path, sim_tick_ms=0.5)
    a.connect("SIM")
    a.load_program("l.nc", "G0 Z1\nG0 X0 Y0\nG1 Z-0.1 F150\nG1 X10\nG0 Z1\nM30")
    a.probe_map(0, 0, 10, 5, 5)
    wait_idle(a)
    a.jog_step(3, 4, 0)
    wait_idle(a)
    a.select_wcs("G56")
    a.zero(True, True, False)
    mpos, wco = list(a.mpos), list(a.wco)
    a.load_program("other.nc", "G0 X1\nM30")       # a new program keeps the map
    assert a.map is not None and a.map_applied
    time.sleep(1.5)                                 # let the keep-alive save the map
    a.disconnect()

    b = Controller(Settings(), tmp_path, sim_tick_ms=0.5)
    b.connect("SIM")
    try:
        assert b.mpos == mpos and b.active_wcs == "G56" and b.wco == wco
        assert [b.sim.x, b.sim.y, b.sim.z] == mpos
        assert b.work_mm()[:2] == pytest.approx([0, 0])
        assert b.map is not None and b.map.complete and not b.map_applied
        assert "restored" in b.position_note
        assert not (tmp_path / "state.json").exists()   # the real machine's file is untouched
    finally:
        b.disconnect()


def test_soft_limits(c):
    c.s.limits_enabled = True
    c.s.limit_x_min, c.s.limit_x_max = -1, 20
    c.jog_step(25, 0, 0)
    wait_idle(c)
    assert any("soft limits" in e for e in errors(c))
    assert c.mpos[0] == 0
    c.load_program("far.nc", "G0 X30\nM30")
    with pytest.raises(Exception, match="soft limits"):
        c.start_job()
    c.jog_start(1, 0, 0)
    wait_idle(c, timeout=30)
    assert c.status()["mpos"][0] <= 20 + 0.2


def test_jog_speed_diagonal_and_steering(c):
    sim = c.sim
    c.jog_start(1, 0, 0, feed=30)             # X only, slowly
    time.sleep(0.4)
    t = c._op_thread
    x1, y1 = sim.x, sim.y
    assert x1 > 0 and y1 == 0
    c.jog_start(1, 1, 0, feed=30)             # second key pressed: X and Y together, same jog
    time.sleep(0.4)
    assert c._op_thread is t                  # steered, not restarted
    dx, dy = sim.x - x1, sim.y - y1
    assert dy > 0 and abs(dx - dy) <= 12      # diagonal (X runs on alone for the packet in flight)
    c.jog_start(1, 1, 0, feed=170)            # speed changed while jogging
    time.sleep(0.3)
    c.jog_stop()
    wait_idle(c)
    assert c.mpos == [sim.x, sim.y, sim.z]
    # a step at the jog speed: 0.5 mm at 30 mm/min takes about 1 s of machine time
    ticks_before = sim.x
    c.jog_step(0.5, 0, 0, feed=30)
    wait_idle(c)
    assert sim.x - ticks_before == 125
    assert c._jog_speed(30) == pytest.approx(30 / 60000 * 19.7 * 250, rel=0.01)


def test_contact_test_reports_circuit_state(c):
    assert c.contact_test() is False            # tool 1.5 mm above the board
    c.jog_start(0, 0, -1)
    wait_idle(c, timeout=30)
    assert c.contact_test() is True             # resting on copper
    assert c.status()["contact_test"]["closed"]


def test_jog_stops_on_touch(c):
    c.jog_start(0, 0, -1)
    wait_idle(c, timeout=30)
    assert c.last_touch is not None
    assert c.sim.contact()


def test_corner_finder_sets_xy_zero(c):
    sim = c.sim
    sim.edge_x, sim.edge_y = 60.0, 10.0              # block corner at (60, 10), board towards +X +Y
    c.s.edge_probe_unverified_enabled = True
    c.s.corner_lift = 2.0
    c.jog_step(58.5, 8.5, 0)                         # outside, diagonally off the corner
    wait_idle(c)
    c.probe_corner("X+Y+")
    wait_idle(c, timeout=180)
    assert not errors(c), errors(c)
    assert sim.x / sim.spm == pytest.approx(60.0, abs=0.01)   # parked above the corner
    assert sim.y / sim.spm == pytest.approx(10.0, abs=0.01)
    assert c.work_mm()[:2] == pytest.approx([0, 0], abs=0.005)


def test_corner_finder_refuses_a_start_above_the_board(c):
    sim = c.sim
    sim.edge_x, sim.edge_y = 60.0, 10.0
    c.s.edge_probe_unverified_enabled = True
    c.s.corner_lift = 2.0
    c.jog_step(61, 11, 0)                            # wrongly placed: above the block
    wait_idle(c)
    c.jog_step(0, 0, 2.0)                            # tip above the block top for the start
    wait_idle(c)
    c.jog_step(0, 0, -1.0)                           # probing depth 1 mm, still above the block top? no: below
    wait_idle(c)
    c.probe_corner("X+Y+")
    wait_idle(c, timeout=60)
    assert any("landed on copper" in e or "already touches" in e for e in errors(c)), errors(c)


def test_hole_centre(c):
    sim = c.sim
    sim.hole = (20.0, 15.0, 0.8)                    # 1.6 mm hole in a copper plate
    c.s.edge_probe_unverified_enabled = True
    c.jog_step(20.3, 14.7, 0)                        # roughly in the hole, off-centre
    wait_idle(c)
    c.probe_hole(set_x=0.0, set_y=0.0)
    wait_idle(c, timeout=180)
    assert not errors(c), errors(c)
    assert sim.x / sim.spm == pytest.approx(20.0, abs=0.01)
    assert sim.y / sim.spm == pytest.approx(15.0, abs=0.01)
    assert c.work_mm()[:2] == pytest.approx([0, 0], abs=0.01)
    assert c.last_edge["width_x"] == pytest.approx(1.6, abs=0.02)
    assert c.last_edge["width_y"] == pytest.approx(1.6, abs=0.02)


def test_rectangular_hole_x_and_y_separately(c):
    sim = c.sim
    sim.hole = (20.0, 15.0, 2.4, 1.2)                # 2.4 x 1.2 mm rectangular hole
    c.s.edge_probe_unverified_enabled = True
    c.jog_step(20.5, 15.2, 0)
    wait_idle(c)
    c.probe_hole("X", set_x=0.0, set_y=7.0)          # set_y must be ignored: Y is not probed
    wait_idle(c, timeout=120)
    assert not errors(c), errors(c)
    assert sim.x / sim.spm == pytest.approx(20.0, abs=0.01)
    assert sim.y / sim.spm == pytest.approx(15.2, abs=0.001)    # Y untouched
    assert c.last_edge["width_x"] == pytest.approx(2.4, abs=0.02) and "y" not in c.last_edge
    assert c.work_mm()[0] == pytest.approx(0.0, abs=0.01)
    assert c.work_mm()[1] == pytest.approx(15.2, abs=0.01)      # Y zero unchanged
    c.probe_hole("Y")
    wait_idle(c, timeout=120)
    assert not errors(c), errors(c)
    assert sim.y / sim.spm == pytest.approx(15.0, abs=0.01)
    assert sim.x / sim.spm == pytest.approx(20.0, abs=0.01)
    assert c.last_edge["width_y"] == pytest.approx(1.2, abs=0.02)


def test_search_limit_is_respected(c):
    sim = c.sim
    sim.edge_x = 60.0
    c.s.edge_probe_unverified_enabled = True
    c.jog_step(58, 10, 0)                            # edge 2 mm away
    wait_idle(c)
    x0 = sim.x
    c.probe_edge("X+", max_mm=0.5)                   # limit too short to reach it
    wait_idle(c, timeout=60)
    assert any("no contact within 0.5 mm" in e for e in errors(c)), errors(c)
    assert sim.x == x0                               # back where it started
    c.probe_edge("X+", max_mm=3.0)
    wait_idle(c, timeout=120)
    assert c.last_edge["tool_center"] == pytest.approx(60.0, abs=0.008)
    with pytest.raises(Exception, match="at most 20 mm"):
        c.probe_hole("X", max_mm=50)
