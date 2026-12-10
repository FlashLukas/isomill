# Isomill

PCB isolation milling for **Wegstr CNC machines**: a replacement for the Wegstr
control program, with a Python backend and a browser GUI. It talks to the
machine's own controller over USB serial, as Wegstr does, with no firmware
changes.

![Isomill main screen: job, height map over the toolpath, G-code and log](docs/images/overview-light.png)

On top of what Wegstr does, it adds what PCB work needs:

- **Height maps that follow the job.** Probe only along the cuts (and drill
  holes) of one or several G-code files, or adaptively: a coarse grid, then
  extra points only where the board is not flat. Points are visited in a short
  route. Suspect readings are flagged and can be dropped with one click.
- **Smooth levelling.** Every cut is corrected along its length by bilinear
  interpolation, not in steps per grid cell.
- **XY probing** that works with the Wegstr firmware: edge finding, a corner
  finder that sets work X0 Y0, and hole or slot centring with X and Y separately.
- **Continue from line**, with the already-milled part shown in the toolpath.
- **A G-code viewer and editor** next to the log, following the running line.
- **Work coordinates G54–G59**, a saved machine position, soft limits, typed
  coordinates.
- **Jogging** while a key is held, diagonally with two arrow keys, with a speed
  slider.
- **Tool changes** that keep the height map valid: touch off the new tool
  anywhere on the board and resume.
- **Real peck drilling** for G73/G83, a time estimate and time left, and a feed
  override.
- **Surfacing tab**: zig-zag or spiral surfacing G-code for a flat end mill,
  sized from the height map or the job, deep enough for the lowest map point,
  loaded straight as the job.
- **Height map tab**: smooth, cell or point view with contours, tilt removal
  to show the warp alone, a rotatable 3D surface, sections along X and Y,
  statistics and a histogram.

Everything else built for the Wegstr (the level-map exporter for the original
program, the offline viewers, the protocol tools) is listed in
[docs/features.md](docs/features.md). A short illustrated overview is in
[docs/showcase](docs/showcase).

| | |
| --- | --- |
| ![Toolpath with the height map](docs/images/heightmap-view.png) | ![Running job with the cut part highlighted](docs/images/running.png) |
| Height map over the toolpath, with the probed points | A job running: the cut part in blue, the G-code following |
| ![Continue from line](docs/images/continue-from-line.png) | ![Edge, corner and hole probing](docs/images/edge-corner-hole.png) |
| After a stop: continue from the line it was on | Edge, corner and hole probing |

## Status

Used on a real Wegstr machine since 2026-10-30. Validated on the machine so far:

- connecting and jogging;
- touch-off and height maps along cuts;
- a full isolation job with levelling (82 min);
- the edge probe on a copper edge (±0.006 mm);
- hole centring (6 µm repeatability).

Tested so far only against the built-in simulator:

- the corner finder and adaptive probing;
- probing for several files;
- continue from line, the G-code editor and moving the map with the XY zero.

Only the Windows build of Wegstr 3.2.0 and one machine have been looked at.
Steps per mm, tick period and the like are settings, but other Wegstr models
may differ in ways that are not.

> **Safety.** Keep a hand near the machine's stop control when trying anything
> new. The Wegstr firmware checks contact **only while Z moves down**. A tool
> moving sideways into copper is never stopped by the machine. Isomill's XY
> probes work around this by dipping Z one step after every sideways step. An
> earlier attempt without the dip broke a tool. The XY probes are therefore off
> until switched on in Settings. See [the protocol notes](docs/protocol.md).

## Getting started

Isomill runs on Windows.

### Download

1. Download `isomill-<version>-windows-x64.zip` from the
   [latest release](https://github.com/FlashLukas/isomill/releases/latest) and
   unzip it anywhere. It needs no Python and no installation.
2. Close Wegstr: only one program can use the machine's COM port.
3. Run `isomill\isomill.exe`. It finds the machine and opens the GUI at
   http://127.0.0.1:8765/. The console window shows the log; closing it stops
   Isomill.

The exe is not code-signed, so Windows SmartScreen may say it is from an
unknown publisher the first time: choose *More info*, then *Run anyway*. To try
it without a machine, run `isomill.exe --sim` from a terminal in that folder;
the demo jobs are in `isomill\examples\`.

### From source

This needs Python 3.11 or newer.

1. Install Python from [python.org](https://www.python.org/downloads/), or with
   `winget install Python.Python.3.12`.
2. Download or clone this repository.
3. Close Wegstr: only one program can use the machine's COM port.
4. Double-click `run.bat`. The first run sets up a Python environment in `.venv`.
   Then it finds the machine and opens the GUI at http://127.0.0.1:8765/.

To try it without a machine:

```
run.bat --sim
```

That starts it with a simulated machine. Load `examples\demo_isolation.nc`
and try everything. Add `--sim-speed 10` to make the simulated machine faster.

From a terminal, the same as `run.bat`:

```
.venv\Scripts\python.exe -m isomill [--sim] [--port COM4] [--http 8765] [--no-browser]
```

Settings, the saved machine position, the last height map, logs and byte-level
traces of the serial link are kept in `%USERPROFILE%\.isomill\`.

## Documentation

- [User guide](docs/user-guide.md): setting up, touching off, height maps,
  running jobs, tool changes, continuing, XY probing, the settings.
- [Wegstr protocol notes](docs/protocol.md): how the Wegstr program and the
  machine talk, and what was measured.
- [Development](docs/development.md): how the code is organised, the
  simulator, tests, screenshots.

## License

[MIT](LICENSE).

## Not affiliated with Wegstr

Isomill is an independent project, not made or supported by Wegstr. "Wegstr" is
used only to say which machines it works with. Using it is at your own risk: it
moves a machine with a spinning tool.
