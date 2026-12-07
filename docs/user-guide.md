# Isomill user guide

This guide goes through a board from start to finish. Then it covers XY probing,
the G-code panel and the settings. Screenshots come from the built-in simulator
with a made-up demo board (`examples/demo_isolation.nc` and `demo_drill.nc`).

- [The screen](#the-screen)
- [Starting and connecting](#starting-and-connecting)
- [Machine zero and work coordinates](#machine-zero-and-work-coordinates)
- [Jogging](#jogging)
- [Touch-off](#touch-off)
- [Height map](#height-map)
- [Running a job](#running-a-job)
- [Tool changes](#tool-changes)
- [Continue from line](#continue-from-line)
- [G-code viewer and editor](#g-code-viewer-and-editor)
- [Edge, corner and hole probing](#edge-corner-and-hole-probing)
- [Supported G-code](#supported-g-code)
- [Settings](#settings)
- [Files and troubleshooting](#files-and-troubleshooting)

## The screen

![The main screen](images/overview-light.png)

- **Top bar:** port, Connect / Disconnect, the machine state, and **STOP**.
  Esc also stops.
- **Left:** position, jogging and touch-off.
- **Centre:** the toolpath seen from above, with the height map underneath it.
  Drag to pan, scroll to zoom, *Fit* to see everything. The bottom line shows
  the current line, the time elapsed and the time left. The cursor position and
  the map value under it are shown top right.
- **Right:** the job, the height map, and edge/corner/hole probing.
- **Bottom:** the G-code of the loaded job, and the log.

The GUI follows the system's light or dark theme.

![Dark theme](images/overview-dark.png)

## Starting and connecting

Close Wegstr first: only one program can use the COM port. Start `run.bat`.
Isomill searches the serial ports for a Wegstr machine, connects, and opens the
GUI in the browser. If the search picks the wrong port, choose it in the top bar
and press *Connect*. The state badge then shows **idle**.

`run.bat --sim` starts with a simulated machine instead: a board with a gentle
dome and tilt that answers like the real machine. Use it to try things out.

## Machine zero and work coordinates

![Position](images/position.png)

The machine has no home switches and cannot report where it is. Isomill counts
every step it sends, saves the position every second, and continues from it
when it connects again.

**Machine zero** is a place you choose: a mark or a stop on the bed that you
can return to. Go there and press *Machine coordinates → Set machine zero
here*. If the machine was switched off or moved by hand, go back to the mark
and set machine zero again. A note under the position reminds you when the
position was restored from the last session.

**Work coordinates** G54–G59 are chosen next to *Position*. Each keeps its zero
relative to machine zero, between sessions too, so a jig can have its own.

- **X0 / Y0 / Z0** set that axis to zero where the tool is. *Zero XY* does both.
- **Click a number and type** to make the current position read that value,
  then press Enter. Use it, for example, to set X 57.41 Y 106.61 over a hole whose
  position you know from the design.
- **Go to X0 Y0** rises to safe Z and travels to the work zero.
- **Go to X … Y … Z …** moves to typed coordinates (press the button or Enter).
  An empty field keeps that axis. Moving in X or Y first rises to safe Z and
  travels at that height; without a Z it stays there. A Z move down stops if
  the tool touches copper (with the clip on), and the last 0.5 mm above Z0 is
  taken slowly. Tick **machine** to give machine coordinates instead of work
  coordinates. **Double-click** the toolpath view to fill in X and Y from that
  spot.

A program that contains G54–G59 switches to that system while it runs.

**Soft limits** are off until machine zero means something. Then enter the
travel area in Settings (machine mm) and switch them on. Jogs stop at the edge,
and a job that would leave the area refuses to start, naming the line.

## Jogging

![Jog](images/jog.png)

- **hold:** the axis moves as long as the button or key is held.
- **0.01 / 0.1 / 1 / 10:** each press moves that many mm.
- **Keys:** arrows for X and Y, two arrows together for a diagonal,
  PgUp/PgDn for Z. **Shift** makes it slow; **Esc** stops.
- **Speed** sets the jog feed from 2 to 171 mm/min, the machine's maximum.

Z jogs downward stop when the tool touches copper (with the touch clip on).
**Sideways jogs never stop on copper.** The firmware does not check contact
while X or Y move, so watch the tool when it is below the surface.

## Touch-off

Put the touch clip on, switch the spindle off and put the tool over the copper.
Press **Probe Z here**. The tool goes down fast until it touches, lifts 0.5 mm,
touches again slowly, and sets **work Z0 at the copper surface**. It then lifts
1 mm. Do this before every job and after every tool change.

With a touch plate, enter its thickness in Settings; Z0 is then the surface
under the plate.

**Contact test** shows whether the touch circuit is closed right now. It dips
Z by one step (0.004 mm) and back, because the machine only checks contact
while Z moves down. Use it to check the clip before probing.

## Height map

![Height map card](images/heightmap-card.png)

Copper-clad board is never flat: it is tilted, domed or warped by a tenth of a
millimetre or more, while isolation cuts are often under 0.1 mm deep. The height
map measures the surface and corrects every cut to follow it.

1. Load the job first (see *Running a job*), and touch off.
2. Press **from job** to fill in the area: the cut area plus a margin. Or type
   the area in work mm.
3. Choose the **spacing** and how to probe:
   - **adaptive** (the fastest): a coarse grid every 12 mm, then one check point
     in the middle of each coarse cell. Where the check is more than 0.01 mm off
     what the cell's corners predict, that cell is probed at the full spacing,
     near cuts only. Elsewhere the corners are trusted.
   - **only where the job cuts**: for each grid point, the nearest point on a
     cut, and nothing where there is no cut nearby. This never probes into old
     grooves, holes or off the board edge, which would give false low readings.
     The missing points are filled in from the ones around them.
   - **every grid point**: the whole grid.
4. **Also probe for → Add G-code…** adds the other files for the same board:
   drilling, outline, the other layers. Their cuts and drill points count for
   where the map is probed, and *from job* covers all of them. These files are
   only used for probing.
5. Press **Probe height map**. The points are visited in a short route.

![Height map over the toolpath](images/heightmap-view.png)

The map is drawn under the toolpath: blue is low, red is high, relative to the
point where Z0 was set. Dots are probed points; at a high zoom their values in µm
are shown. The card reports the height range, the tilt in X and Y (shimming fixes
that) and the warp left after removing the tilt (only levelling fixes that).

**Suspect points** are readings far (more than 0.05 mm) from their neighbours:
dirt, a burr, a groove, or the board edge. They are circled in red and listed
with a **discard** button, which drops the reading and fills it in from the
points around it.

**apply to the job** (the same switch as *level with the height map* in the Job
card) turns levelling on. Every cut is then corrected along its length in 1 mm
pieces by interpolating between map points.

**Save CSV / Load CSV…** keep the map in a file, so a board can be run again
later without probing. Wegstr's level-map CSV export loads too. The last map is
also kept between sessions; it comes back with levelling switched off, because
the board may have moved. **Clear** removes it.

### How the map stays valid

- **Loading another job** keeps the map and its levelling setting, so isolation,
  drilling and outline jobs on one board share it. A warning appears if a job
  cuts outside the probed area. Outside it, the values at the map's edge are used.
- **Setting Z** (Probe Z here, Z0, or typing a Z value) only moves the map's
  reference point to where the tool is. The shape of the map is unchanged. That
  is what makes tool changes work.
- **Changing the X/Y work zero** after probing moves the map with it. Zeroing,
  typing a coordinate, the corner or hole probe, and switching G54–G59 all count.
  The map stays on the same place of the board, and the log says so. Setting
  machine zero does not move it, because work coordinates stay where they are.

## Running a job

![Job](images/job-card.png)

1. **Open G-code…** loads a program. The card shows the cut area, Z range,
   cut length, the tools it uses and an estimated time. Anything in the program
   Isomill does not understand is listed as a warning.
2. Touch off, probe the map, and tick **level with the height map**.
3. Press **Start**.

![A running job](images/running.png)

While it runs:

- the cut part of the toolpath turns blue and the tool position is marked;
- the bottom line shows the current line, the time elapsed and the time left.
  The time left corrects itself after the first minutes as it learns the real
  speed.
- **Feed** overrides the programmed feed from 10 to 200 %. The machine's maximum
  is 171 mm/min; faster feeds are capped.
- **Pause** stops after the moves already sent to the machine (about a second).
  **Resume** continues.
- **STOP** (or Esc) stops at once, switches the spindle off and lifts the tool
  2 mm.

The job holds by itself, and waits for **Resume**, when:

- the **spindle is overloaded**, or the machine's own stop control is used. The
  packet that was refused is sent again on resume.
- the program has **M0 / M1** (pause) or **M6** (tool change).

## Tool changes

At an **M6** the job finishes the moves already sent, switches the spindle off
and holds with *Change the tool, touch off Z, then resume*. While it holds you
can jog.

1. Change the tool.
2. Put the touch clip on and press **Probe Z here**, anywhere on the board. This
   sets Z0 for the new tool and moves the map's reference point there, so
   levelling stays right with a tool of a different length.
3. Press **Resume**. The spindle comes back on, with its spin-up time, if it was
   on.

An M6 before the first cut is skipped (Settings: *skip an M6 before the first
cut*), on the assumption that the right tool is already in.

With **one file per tool**, as most PCB CAM programs write them, it is the same
without the hold: change the tool, Probe Z here, load the next file, Start. The
map stays loaded and valid.

## Continue from line

![Continue from line](images/continue-from-line.png)

To continue a job that stopped (a broken tool, a stop, a power cut), or to start
part way:

- **After a stop** the line the job was on is filled in by itself.
- Or **type a line number**, **click a cut** in the toolpath view, or **click a
  line** in the G-code panel.

The toolpath then shows everything before that line in blue, as already milled,
and the G-code panel marks the line. Press **Continue from line**. Isomill:

1. skips the lines before it, but still applies their work-zero (G54–G59) and
   spindle changes;
2. rises to safe Z, travels to where that line starts, and switches the spindle
   on if it should be;
3. rapids down to 0.5 mm above the surface and feeds the rest at the program's
   cutting feed.

Progress and the time left include the skipped part. Tool changes in the
skipped lines are not repeated, so put the right tool in and touch off first.

## G-code viewer and editor

![G-code panel following a running job](images/gcode-running.png)

The **G-code** panel next to the log shows the loaded program with line numbers.

- While a job runs, the current line is highlighted and the panel follows it.
  Untick **follow** to scroll freely.
- Lines already cut are grey.
- **Hover** over a line to highlight its moves in the toolpath view.
- **Click** a line to pick it for *Continue from line*.

![G-code editor](images/gcode-editor.png)

- **Edit** turns the panel into an editor.
- **Load edited** (or Ctrl+Enter) loads your changes as the program, under the
  same name. **Cancel** throws them away.
- **New** starts an empty program.
- **Save…** downloads the program as shown, edited or not.

Changes are refused while a job runs.

## Edge, corner and hole probing

![Edge, corner and hole](images/edge-corner-hole.png)

**Read this first.** The Wegstr firmware checks contact **only on steps that
move Z down**. A tool moving sideways into copper is never reported, however
hard it presses. Isomill's XY probes step sideways and, after every step, dip
Z by one step (0.004 mm) and back to check. Coarse steps (0.048 mm) find the
edge, then fine steps (0.012 mm) measure it to ±0.006 mm. An earlier version
that checked without the dip broke a tool, so these probes are **off until
switched on** in Settings (*edge, corner and hole probing enabled*).

For all of them:

- spindle off, touch clip on;
- the tool tip a little below the copper surface (0.2–0.5 mm), so its side
  meets the copper edge;
- check the clip with **Contact test** (it must say *open* before you start);
- **Search up to … mm** limits how far a probe travels from its start, at most
  20 mm. If nothing is found within it, the probe goes back and says so.
- Enter the tool's diameter in Settings (*edge probe tool diameter*) for edges
  and corners. Hole centres do not need it.

### Edge

Put the tool beside the edge and press the direction **toward the copper**
(X−, X+, Y−, Y+). The probe finds the edge and backs off 0.5 mm. It reports
where the edge is, corrected by the tool radius. **Set work zero at the edge**
makes that X0 or Y0.

### Corner (sets work X0 Y0)

Start outside the board, diagonally off the corner, 1–2 mm from both edges, at
probing depth. Each button names the corner of the board and points toward it.
For example, with the tool in front of and to the left of the board, use
**↗ front-left**. The probe:

1. moves 4 mm along one side and finds the X edge;
2. goes around the corner at 1.5 mm clearance and finds the Y edge 4 mm along
   the other side;
3. sets work X0 Y0 at the corner, corrected by the tool radius, and parks above
   it.

Every lowering is touch-armed, so a start above copper by mistake stops it.

### Hole or slot centre

Put the tool inside the hole, tip below the copper at its rim.

- **Centre X** finds the left and right walls, moves to the middle and reports
  the width. Y is left alone.
- **Centre Y** does the same for the front and back walls.
- Run both one after the other for rectangular holes and slots.
- **Centre XY** is for round holes: X, then Y, then X again through the centre,
  which gives the true diameter.

Tick **and set the centre to X … Y …** to give the centre those work
coordinates, for the axes probed. Use X0 Y0, or the hole's position from the
design to line up the second side of a board. Holes are approached in fine
steps only, so thin tools are not pushed hard. Measured: a 1 mm hole with a
0.6 mm tool centred with 6 µm repeatability.

## Supported G-code

| | |
| --- | --- |
| Motion | G0, G1, G2, G3 (I/J or R, XY plane) |
| Drilling | G81, G82 (dwell), G83 and G73 (real pecking), G80, G98/G99 |
| Units and modes | G20/G21 (G70/G71), G90/G91, G4 dwell |
| Work coordinates | G54–G59. G53 is not supported: the move is made in work coordinates, with a warning. |
| Machine | M3/M4 spindle on, M5 off, M0/M1 pause, M6 tool change, M2/M30 end |
| Ignored | G43 tool length offset (touch off instead), G17 |

Arcs become short lines within 0.005 mm. Lines that cannot be read are reported
and skipped, not fatal.

## Settings

![Settings](images/settings.png)

*Settings…* at the bottom of the right column. They are saved in
`%USERPROFILE%\.isomill\settings.json`.

| setting | default | what it does |
| --- | --- | --- |
| serial port | empty | empty = search for the machine |
| steps per mm X / Y / Z | 250 | Wegstr's default (0.004 mm per step) |
| tick period ms | 19.7 | measured on the machine; used for timing and feeds |
| acceleration, corner speed | 2, 4 | steps per tick: how fast the speed may change, and the speed through sharp corners |
| 0x7F keep-alive value | 4 | the value Wegstr sends once a second; its effect is unknown |
| jog feed | 170 | mm/min |
| jogs stop on touch | on | downward jogs stop at the copper, as in Wegstr |
| sideways jogs … dip-check contact | 0 (off) | slow sideways jogs check contact after every packet. Leave it off unless needed: it slows jogging |
| edge, corner and hole probing enabled | off | see *Edge, corner and hole probing* |
| corner: probe this far along each edge, travel this far above | 4, 1.5 mm | corner finder geometry |
| hole: search up to this diameter | 3 mm | default search for hole centring |
| safe Z | 2 mm | work Z for travel (go to zero, continue from line) |
| lift after stop | 2 mm | |
| spindle spin-up | 2 s | wait after switching the spindle on |
| skip an M6 before the first cut | on | |
| touch-off fast / slow / retract / max travel | 8, 2 steps per tick, 0.5 mm, 5 mm | the touch-off sequence |
| touch plate thickness | 0 | mm |
| map spacing, margin | 5, 1 mm | defaults for the height map card |
| map lift between points, max depth | 0.5, 1 mm | how far to lift between points, and how far below the last point to search |
| map probe speed | 10 steps/tick | contact is caught at the exact step, so it can be fast |
| map sets Z0 at first point | on | work Z0 = the surface at the first map point |
| adaptive map: coarse spacing, refine if off by more than | 12 mm, 0.01 mm | |
| levelling segment | 1 mm | cuts are split into pieces this long for levelling |
| arc tolerance | 0.005 mm | |
| edge probe tool diameter, max travel | 0, 2 mm | |
| restore machine position on connect | on | |
| soft limits, limit X/Y/Z min/max | off | in machine mm |

## Files and troubleshooting

Everything Isomill keeps is in `%USERPROFILE%\.isomill\`:

| file | |
| --- | --- |
| `settings.json` | the settings |
| `state.json` | machine position, work zeros G54–G59, the active system |
| `heightmap_last.csv` | the last height map |
| `logs\` | the log, one file per session |
| `traces\` | every byte sent to and received from the machine, timestamped |

The simulator keeps its own `state_sim.json` and `heightmap_last_sim.csv`, so
trying things with `--sim` never touches the real machine's saved position.

If the machine does something unexpected, the trace from that session shows
exactly what was sent and what came back.

- **"no Wegstr machine answered"**: Wegstr is still running, or the machine is
  off or on another port. Close Wegstr and choose the port.
- **Position looks wrong after a restart**: the machine was moved by hand or
  switched off. Go to your machine-zero mark and set machine zero again.
- **Touch-off finds nothing**: the clip is not on, or the tool is more than
  5 mm above the copper (Settings: *probe max travel*).
