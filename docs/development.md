# Development

## How it fits together

The Wegstr controller is a step executor: the PC does all the planning and sends
the machine a stream of *ticks*, signed X/Y/Z step counts for one 19.7 ms period
each, three per 7-byte packet. Everything a user would call a feature lives on
the PC. That is why a replacement program can add features with no firmware
changes. [protocol.md](protocol.md) has the details and the measurements.

```
browser GUI (www/)  ── REST + WebSocket ──  server.py (FastAPI)
                                               │
                                          controller.py   state machine: jog, job, holds, probing
                                         ╱     │      ╲
                              gcode.py   planner.py   heightmap.py
                              G-code →   moves →      grid, interpolation,
                              moves      ticks        probing routes, CSV
                                               │
                                           machine.py    one packet in flight, serial trace
                                               │
                                           link.py       serial port, or the simulated machine
                                               │
                                           protocol.py   packet format, constants
```

| file | what it is |
| --- | --- |
| `isomill/protocol.py` | tick and packet encoding, reply codes, measured constants |
| `isomill/link.py` | `SerialLink` (pyserial, with read retries for the CH340) and `SimMachine` |
| `isomill/machine.py` | sends one frame at a time, waits for the reply, writes the trace CSV |
| `isomill/gcode.py` | G-code parser: moves with their source line |
| `isomill/planner.py` | moves to ticks: feed, acceleration, look-ahead corner speed, time estimates |
| `isomill/heightmap.py` | the height map, levelling, sample placement on cuts, short routes, CSV |
| `isomill/controller.py` | everything stateful: connect, jog, touch-off, probing, the job, holds, coordinates |
| `isomill/server.py` | REST API and the 10 Hz WebSocket status |
| `isomill/settings.py` | the settings dataclass, JSON in `%USERPROFILE%\.isomill` |
| `isomill/www/` | the GUI: plain HTML, CSS and JavaScript, no build step |
| `tests/` | pytest: unit tests and whole-controller tests against the simulator |
| `tools/serial-logger/` | the C# tools used to work out the protocol |
| `tools/make_demo.py`, `tools/screenshots.py` | the demo board and the documentation screenshots |

## Rules the code depends on

These were measured on the machine (see the protocol notes). Breaking them
breaks probing, and in one case broke a tool.

- **Two packet headers.** `0xFF` packets are queued on the machine (about 17
  deep) and answered on arrival. `0x3F` packets are *touch-armed*: the machine
  waits for its queue to empty, runs the packet, then answers. After `0xFF`
  moves, wait for the queue to drain before relying on an armed move.
- **Contact is checked only on ticks that move Z down**, step by step, wherever
  the tool touches. Sideways moves, lifts and empty packets never report
  contact. A contact check is therefore a *dip*: Z−1, then Z+1.
- **A held touch.** An armed packet whose last moving tick comes before its
  third tick is answered early. Its touch is held and reported with the *next*
  answer (even a keep-alive). After such a packet, collect it at once with an
  empty armed packet.
- **Probe cycles use `0x3F` only, and Z is re-based on every touch value.** The
  touch value is the machine's own Z count. One `0xFF` move in a probe cycle
  shifts the result by about 0.1 mm.
- **Keep-alive** `0x7F 4` once a second while idle, as Wegstr does.

`SimMachine` in `link.py` reproduces all of these, including the queue, the
early answer and the held touch. The tests that drive the whole controller
against it are the main safety net.

## Setting up

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt pytest
```

`run.bat` does the first two steps without pytest.

## Running

```
.venv\Scripts\python.exe -m isomill --sim                    # simulated machine
.venv\Scripts\python.exe -m isomill --sim --sim-speed 15     # 15 times faster
.venv\Scripts\python.exe -m isomill --port COM4 --http 8765 --no-browser
```

To keep a test run away from your real settings and saved position, point
`USERPROFILE` at an empty folder first.

The REST API is what the GUI uses. FastAPI documents it at
http://127.0.0.1:8765/docs while Isomill runs.

## Tests

```
.venv\Scripts\python.exe -m pytest -q tests
```

About 2.5 minutes. The simulator tests run the real controller against
`SimMachine` with a short tick. They cover:

- touch-off, height maps in all three modes and probing for extra files;
- a levelled job with pause and resume, checking the cut depth against the
  simulated surface;
- stop and continue from a line;
- the edge, corner and hole probes;
- the contact rules above;
- moving the map with the work zero.

## Screenshots

The images in `docs/images` come from the simulator with the demo board in
`examples/`, which `tools/make_demo.py` writes. `tools/screenshots.py` takes
them with Playwright and Microsoft Edge; its docstring lists the setup steps.

## Data files

Everything is in `%USERPROFILE%\.isomill\`. On the first start after the
rename, the older `%USERPROFILE%\.pcbmill\` is copied there.

- `settings.json`
- `state.json`: machine position in steps from the user's machine zero, the
  work zeros G54–G59, and the active one.
- `heightmap_last.csv`: the map in work coordinates. The `# grid` line holds
  the grid and the Z0 reference point. The rows are `i,j,x_mm,y_mm,z_mm,probed,
  sample_x_mm,sample_y_mm`.
- `logs/session_*.log`
- `traces/trace_*.csv`: `t_ms,dir,hex`, one row per write or read. `dir` is
  `PC>M` or `M>PC`; decode the bytes with `protocol.decode` or the table in the
  protocol notes.

The `*_sim` variants belong to the simulator.

## Windows release

`packaging\build.ps1` builds `dist\isomill\` (the exe, with Python and the
packages inside, plus README, LICENSE and the examples) and
`dist\isomill-<version>-windows-x64.zip`. It uses PyInstaller with
`packaging\isomill.spec`; `packaging\launcher.py` is the exe's entry point and
keeps the console open after an error.

To publish one: set `__version__` in `isomill/__init__.py`, commit, then push
a matching tag:

```
git tag v0.1.0
git push origin v0.1.0
```

`.github/workflows/release.yml` then builds on GitHub's Windows runner, runs
the tests and a smoke test of the exe against the simulator, and creates the
release with the zip attached. Running the workflow by hand (Actions, *Run
workflow*) builds the zip as an artifact without publishing anything.
