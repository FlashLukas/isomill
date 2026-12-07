# Wegstr control features: what we have

Everything built so far to run, measure and extend a Wegstr CNC machine,
in one place. Status: **machine** = used on the real machine,
**sim** = tested only against the simulator, **offline** = no machine involved.

## Isomill (this program, `isomill/`)

The replacement for the Wegstr control program. Python backend, browser GUI
with three tabs: **Control**, **Surfacing**, **Height map**.

### Machine link

| feature | status |
| --- | --- |
| Finds the CH340 port, connects, keep-alive like Wegstr (`0x7F 4` once a second) | machine |
| Tick streaming: `0xFF` queued job packets, `0x3F` touch-armed packets, ≤ 14 steps per tick | machine |
| Stops and holds on spindle overload or "machine released" | sim |
| Byte-level trace of every packet, `%USERPROFILE%\.isomill\traces\` | machine |
| Built-in simulated machine reproducing the measured queue, early answer and held touch | offline |

### Position and manual control (Control tab)

| feature | status |
| --- | --- |
| Work and machine position; zero X, Y, Z, XY; type a coordinate to set it | machine |
| Work coordinate systems G54–G59, kept between sessions | sim |
| User-defined machine zero (no home switches), position saved every second | machine |
| Soft limits | sim |
| Jog while held (buttons or keys, diagonals with two arrows), steps 0.01–10 mm, speed slider, Shift = slow | machine |
| Z jogs stop on touch; arrow keys jog only on the Control tab | machine |
| Go to X Y Z (work or machine), via safe Z; double-click the view to fill in | sim |
| Go to X0 Y0 at safe Z, spindle on/off | machine |

### Probing

| feature | status |
| --- | --- |
| Touch-off: Z0 at the copper, re-based on the machine's touch value | machine |
| Contact test (dip Z one step and back) | machine |
| Height map: every grid point, only where the job cuts, or adaptive (coarse, refine where needed) | machine (cuts), sim (adaptive) |
| Probe for several G-code files at once (layers, drills, outline) | sim |
| Suspect points flagged and discardable | machine |
| Height map CSV save/load; loads the Wegstr level-map exporter's CSV too | machine |
| Map follows the XY work zero when it changes | sim |
| Edge probe X±/Y± with dip checks (±0.006 mm) | machine |
| Corner finder → work X0 Y0 | sim |
| Hole/slot centre X, Y, XY (6 µm repeatability) | machine |

### Jobs

| feature | status |
| --- | --- |
| G0–G3, G73/G81–G83 (real peck drilling), G4, M0/M1, M3/M5, M6, M30, G54–G59 | machine (isolation job) |
| Bilinear levelling along every cut in 1 mm pieces | machine (82 min job) |
| Pause, resume, stop, feed override 10–200 % | machine |
| Tool change at M6 with touch-off anywhere on the board, map stays valid | sim |
| Continue from line (typed, clicked in the view or in the G-code) | sim |
| Time estimate and time left | machine |
| G-code viewer following the running line; editor; new / save | sim |
| Toolpath view: done part, height map overlay, live tool, pan/zoom | machine |

### Surfacing tab (new)

Generates surfacing G-code and loads it as the job.

- Rectangle by start X/Y and size, or taken from the height map area or the job's cut area.
- Flat end mill, overlap %, tool inside / centred on / overhanging the edge.
- Zig-zag (rows along X or Y, optional finishing pass) or rectangular spiral (in/out, CW/CCW).
- Total depth in passes; **depth to the lowest map point** sets the depth so the whole
  area is reached, plus a margin.
- Preview with the area swept by the tool, the start, the work origin and the probed map area.
- Stats: actual stepover, passes, cut length, time at the machine's capped feed.
- Load as job, download `.nc`, copy.
- Warns when the feed is above the machine maximum, the cut leaves the probed map, or
  levelling is still switched on (surfacing should cut flat, not follow the warp).

### Height map tab (new)

A detailed viewer for the map in memory.

- **Map view**: smooth (bilinear, as applied to the job), cells (one value per node),
  or points only; diverging blue–grey–red scale, automatic or a fixed ± µm.
- Contour lines with automatic or chosen spacing; the zero contour drawn heavier.
- Values in µm at each node when zoomed in; probed vs filled-in nodes; suspect points;
  the Z0 reference; the job's toolpath on top; the live tool position.
- **Remove tilt**: subtracts the least-squares plane to show the warp alone
  (what shimming cannot fix).
- **3D view**: shaded surface, drag to turn, Shift+drag to move, wheel to zoom,
  adjustable height exaggeration.
- **Sections** along X and Y through a point you click, with the grid nodes and a
  hover readout.
- **Statistics**: grid, area, probed/filled/missing points, lowest, highest, range,
  mean, standard deviation, tilt in X and Y (µm per 100 mm), warp after tilt
  (peak-to-valley and rms), and a histogram.
- Discard suspect points, save the view as PNG, save the map as CSV.

## Tools in `tools/`

| tool | what it does | status |
| --- | --- | --- |
| `serial-logger/MachineTest` | drives the machine directly on its COM port and runs protocol experiments | machine |
| `serial-logger/SerialLogger` | pass-through logger between Wegstr and the machine (needs a virtual port pair; com0com fails on the lab PC) | — |
| `serial-logger/UsbCapture` | turns a USBPcap capture of Wegstr's traffic into the trace CSV | machine |
| `wegstr-levelmap/` | exporter that runs inside the original Wegstr 3.2.0 and writes its in-memory auto-level map to CSV every few seconds; `check_levelmap.py` checks a CSV | machine |
| `web/levelmap-view.html` | offline viewer for the Wegstr exporter's CSV over G-code: smooth / Wegstr-cells / points, plane removal, neighbour-jump and outlier flags, map shift, time estimate and time left, **levelled G-code export** for use in the original Wegstr, and a **depth-test** ladder generator for V-bits | offline |
| `web/wegstr-surfacing.html` | the standalone surfacing generator the Surfacing tab is based on | offline |
| `make_demo.py`, `screenshots.py` | the demo board and the documentation screenshots | offline |

## Knowledge

- [protocol.md](protocol.md): the serial protocol, reverse-engineered from Wegstr 3.2.0
  and measured on the machine.
- The measured rules every probing feature depends on are in
  [development.md](development.md#rules-the-code-depends-on).

## Not carried over from Wegstr

Rotation axis, update checks, translations.

## Ideas not done yet

- Levelled G-code export and the depth-test generator from `levelmap-view.html`
  inside Isomill.
- Run the corner finder and adaptive probing on the machine.
