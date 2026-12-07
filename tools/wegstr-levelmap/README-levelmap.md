# Wegstr auto-level map export — install and run

Everything needed to get the height map off a real Wegstr CNC. No network access
required at any point; this is a file copy plus three lines in a text file.

Contents of this folder:

| file | what it is |
| --- | --- |
| `wegstr-levelmap.jar` | the exporter, 9 kB, needs nothing but Wegstr's own bundled Java |
| `Wegstr.cfg` | a ready-made replacement config for Wegstr 3.2.0 Windows x64 |
| `LevelMapLauncher.java` | the full source of the jar, for reference or rebuilding |
| `check_levelmap.py` | reads an exported CSV and tells you whether it looks sane |
| `README-levelmap.md` | this file |

## Why it is built this way

Wegstr probes the surface onto a grid and keeps the result **only in memory** —
nothing is ever written to disk, and resetting auto-level in the GUI clears it.
The exporter therefore has to run inside Wegstr's own JVM.

It is not a Java agent. Wegstr ships a trimmed jlink runtime whose module list
has no `java.instrument`, so passing `-javaagent:` makes the JVM refuse to start
with *"Could not find agent library instrument on the library path"*. Instead the
jar goes on the classpath and becomes the main class: it starts a read-only
poller thread and then calls `com.cnc.wegstr.Wegstr.main(args)`. Wegstr's own
signed `wegstr.jar` is never modified.

The poller only reads fields. It cannot interfere with a running job, and if
anything goes wrong it logs and hands over to Wegstr regardless.

## Install

1. Find the folder that holds `wegstr.jar` and `Wegstr.cfg`. For the portable
   distribution that is `Wegstr\Windows x64\app\`; for an installed copy it is
   usually `C:\Program Files\Wegstr\app\`, which needs administrator rights to
   write to.
2. Copy `Wegstr.cfg` to `Wegstr.cfg.bak` if no backup exists yet.
3. Copy `wegstr-levelmap.jar` into that folder.
4. Replace `Wegstr.cfg` with the one from this kit, or edit the existing file so
   its `[Application]` section reads:

   ```
   [Application]
   app.classpath=$APPDIR\wegstr.jar
   app.classpath=$APPDIR\wegstr-levelmap.jar
   app.mainclass=com.flajsman.wegstr.LevelMapLauncher
   ```

   Leave `[JavaOptions]` exactly as it was. `$APPDIR` is already used in that
   file for `app.classpath`, so the substitution is known to work there.
5. Start `Wegstr.exe` from that same folder. If it opens normally, you are done.

If Wegstr does **not** start, there is exactly one thing to undo. First try
folding the two classpath entries into one line:

```
app.classpath=$APPDIR\wegstr.jar;$APPDIR\wegstr-levelmap.jar
```

and if it still refuses, restore `Wegstr.cfg.bak` over `Wegstr.cfg` and you are
back to stock Wegstr with nothing else changed.

## Run the height map

1. Set the raster before probing: **Settings → Auto level**, `AUTO_LEVEL_RASTER`
   in mm. This is the single biggest lever on quality — the plateau error is
   roughly half the local slope times the raster, so 2–3 mm is a different
   machine from 8 mm. Probing time grows as the square of the point count, so
   start coarse on a new board, then go finer once you know the warp.
2. Load the job and zero the machine as usual.
3. Run auto level and let it finish all points.
4. Look in `%USERPROFILE%\WegstrLevelMaps` — type that into the Explorer address
   bar. You get `levelmap_latest.csv` plus a timestamped copy of the same data.

The file is written about 1.5 s after the last probe point lands, so give it a
moment. Clearing auto-level in the GUI re-arms the exporter, so a second probe
run in the same session produces a second file.

### If no CSV appears

Run Wegstr once from a terminal in the app folder with logging on:

```
Wegstr.exe -J-Dwegstr.levelmap.verbose=true
```

You should see `[levelmap] exporter thread started` immediately and
`[levelmap] found ProjectManager: com.cnc.wegstr.f.d` within a second or two.

* Neither line — the cfg edit did not take effect; check you edited the cfg in
  the folder you are actually launching from.
* First line but not the second — the obfuscated class layout changed in a newer
  Wegstr release. The jar falls back to scanning `wegstr.jar` for the right class
  shape, so this should be rare, but it means the exporter needs updating.
* Both lines, no file — check the output directory is writable, or point it
  somewhere else with `-J-Dwegstr.levelmap.dir=D:\maps`.

## What the CSV means

```
cell_i,cell_j,x_steps,y_steps,x_mm,y_mm,z_offset_steps,z_offset_mm
0,0,1037,4909,4.1480,19.6360,0,0.0000
1,0,3037,4909,12.1480,19.6360,-30,-0.1200
```

* `cell_i`, `cell_j` — Wegstr's grid index. `cell_i` rises with X; `cell_j`
  rises as Y **falls**, so printed as a table the map reads top-down in Y.
* `x_mm`, `y_mm` — where the probe actually touched, relative to the job zero.
  These are **not** cell centres: Wegstr probes the first toolpath point that
  falls inside each cell, so the sample positions are irregular. Treat the data
  as scattered points, not as a regular grid, when interpolating.
* `z_offset_mm` — the correction Wegstr adds to the programmed Z. Positive means
  the tool rises. One motor step is 0.004 mm with the default
  `FINE_CORRECTION_Z` of 2500, and the header records the value actually in use.
* The first probed point is the reference, so its offset is 0 by construction and
  the whole map is relative to it.

Sanity-check a run with:

```
python check_levelmap.py "%USERPROFILE%\WegstrLevelMaps\levelmap_latest.csv" --plane
```

It reports the grid extent and any unprobed cells, the offset range, the measured
probe pitch against the raster you set, the worst jump between neighbouring
cells, an ASCII picture of the surface, and with `--plane` a least-squares plane
fit. That last one matters: the plane part is board tilt, which shimming or
re-clamping removes outright, and only the residual is warp that compensation has
to handle. Standard library only, so any Python 3.8+ runs it.

## Two cautions

Wegstr's own compensation is piecewise constant per cell — flat plateaus joined
by slews of one step per command tick. The export does not change that; it only
tells you what the machine measured.

If you later bake interpolated Z into the G-code yourself, **turn Wegstr's auto
level off for that job**, or the correction is applied twice. With the map
cleared, Wegstr's lookup finds nothing and adds no offset at all, which is the
behaviour you want.

## Rebuilding the jar

Only needed if you change the source. Any JDK 17 or newer:

```
javac --release 17 -d out LevelMapLauncher.java
jar --create --file wegstr-levelmap.jar --main-class com.flajsman.wegstr.LevelMapLauncher -C out .
```

The jar must stay compiled for Java 21 or lower, since that is what Wegstr
bundles.
