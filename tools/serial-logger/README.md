# Wegstr serial tools

The small programs used to work out the protocol in
[`docs/protocol.md`](../../docs/protocol.md). Isomill does not need them. They
need only .NET Framework 4, which Windows 10 has. Build them with `.\build.ps1`,
which uses the C# compiler built into Windows; the `.exe` files are not in the
repository.

| file | what it is |
| --- | --- |
| `MachineTest.cs` | talks to the machine directly on its COM port, without Wegstr, and runs the experiments |
| `SerialLogger.cs` | pass-through logger between Wegstr and the machine; needs a virtual port pair (see the end) |
| `UsbCapture.cs` | turns a USBPcap capture of Wegstr's own traffic into the same CSV |
| `Protocol.cs` | packet encoding and decoding shared by the three |
| `build.ps1` | builds the three `.exe` files |

## MachineTest

The controller only moves while it is being sent packets, so the program stops
the machine simply by not sending the next one. It keeps every move short and
slow, never sets the spindle bit, and ends an experiment on any reply other than
"ready" or an expected touch. Pressing any key stops it between packets, which
is within about 60 ms. Still, stay at the machine with a hand near its stop
control while it runs.

### Running it

1. Set up the touch contact as you would for Wegstr's auto-level, and position
   the tool with Wegstr as each experiment below describes.
2. **Close Wegstr.** Only one program can hold the COM port.
3. From a terminal in this folder:

   ```
   .\MachineTest.exe --port COM4
   ```

   It first runs a link check that does not move anything, then shows a menu.
   Every experiment explains what it will do and waits for you to type `yes`.
4. Choose `q` when done. The CSV is in `captures\`.
5. Start Wegstr again and **re-zero**. The program moves the machine without
   Wegstr knowing, so Wegstr's zero no longer matches where the tool is.

If the link check gets no answer, try `--no-dtr`. To test whether the machine
needs the once-a-second settings packet that Wegstr sends, run once with
`--no-keepalive` and see whether anything changes. `--sim` runs the same menus
against a simulated machine without opening any port. The simulation's touch
behaviour is a guess, so it is only useful for trying out the menus.

### The experiments

**1 Link check** — no motion. Sends the empty packet that Wegstr's port search
uses, then the settings packet, then twenty empty packets, and reports the
replies and how long each took.

**2 Timing** — for settings values 4, 20 and 2, it times empty packets and
small moves. X moves 0.3 mm out and back, so leave 0.5 mm of free travel in X+.
It shows whether the "computer performance" setting changes the tick period. The
setting is put back to 4 afterwards.

**3 Z probe** — start with the tool 0.5–2 mm above copper (1.6 mm is fine). It
goes down at most 3 mm until touch, at 4 steps per tick (about 48 mm/min, slower
than Wegstr's own probing). While resting on the copper, it checks which packet
header sees the contact. It then probes three more times from 0.5, 1.0 and
0.25 mm above, the last one at 1 step per tick, and ends 2 mm above the surface.
The table compares the machine's touch value with the steps the program had sent.
Starting from different heights tells us whether the value is an absolute Z
count or the distance moved in that probe.

**4 XY probe** — **do not use it.** It assumes the machine reports contact
during sideways moves. Measurements on 2026-10-30 showed it does not: the
firmware checks contact only while Z moves down (see the protocol notes), so this
experiment pushes into the edge until its travel limit. Isomill's edge probe
dips Z after every sideways step instead. The original description, kept for
the record: use an old tool or a dowel, spindle off. Lower the tip below the
top of a conductive edge, about 1 mm away from it, with nothing else conductive
touching. A copper-clad offcut standing on its edge, connected to the touch clip,
works. Give the direction toward the edge. It approaches at 1 step per tick
(about 12 mm/min, at most 2 mm). On touch it backs off 0.3 mm and approaches
twice more, the last time at 3 steps per tick, then backs off 1 mm. If it
reaches the limit without a touch, it goes back to where it started.

### What the program's position numbers mean

Positions are in motor steps (0.004 mm each), counted from when the program
started. They only include packets the machine confirmed. When a touch arrives,
the packet in flight may have run partly or fully, so the true stop lies between
`confirmed` and `confirmed + in_flight`. That uncertainty carries into later
probes in the same run. It is one of the things the touch value should clear up.

## UsbCapture — recording Wegstr itself

USBPcap, which comes with Wireshark, records the
CH340's USB traffic while Wegstr runs normally, with nothing in between.
`UsbCapture.exe` turns that capture into the same CSV as the other tools.

1. Wireshark, gear icon next to **USBPcap1**. Untick "Capture from all devices
   connected" and "Capture from newly connected devices", keep "Inject already
   connected devices descriptors" ticked, and tick only **USB-SERIAL CH340**. That
   keeps keyboard and mouse traffic out of the file. Start.
2. Start Wegstr and do whatever is to be recorded. Stop, then save as pcapng in
   `captures\`.
3. Convert:

   ```
   .\UsbCapture.exe captures\NAME.pcapng
   ```

   It finds the CH340 by its USB descriptors. It needs `tshark.exe` from
   Wireshark in its default place, or give `--tshark PATH`.

The USBPcap driver only attaches at boot, so a fresh install needs a real
restart. Over Remote Desktop, a restart from the Start menu may not happen; use
`shutdown /r /t 0`.

## SerialLogger

Copies bytes between Wegstr and the machine and logs them, so Wegstr's own
behaviour can be recorded. It needs a virtual null-modem pair:

```
Wegstr ── COM10 ═ virtual pair ═ COM11 ── SerialLogger ── COM4 ── machine
.\SerialLogger.exe --machine COM4 --wegstr COM11 --out captures
```

com0com 3.0 may not work on Windows 10: Windows refused its driver (Device
Manager error 52) because the driver's signing certificate expired in 2018. A
currently signed virtual serial port product would work in its place. Start the
logger before Wegstr; type a line and press Enter to put a note in the log, and
`q` to stop. `SerialLogger.exe --selftest` checks the decoder against Wegstr's
own encoder for every tick value.

## Reading the CSVs

```
t_ms,dir,kind,hex,detail
1532.41,PC>M,FRAME,3F 01 00 01 00 01 00,"MOVE_TOUCH [1,0,0] [1,0,0] [1,0,0] sum=3,0,0 sent_total=3,0,0"
1581.77,M>PC,FRAME,01,"READY after_send_ms=49.4"
```

`t_ms` is milliseconds since start, and the `START` row has the wall-clock
time. `dir` is `PC>M`, `M>PC`, or `--` for the program's own rows (notes,
results, errors). `RAW` rows are machine bytes exactly as each read delivered
them. `FRAME` rows are whole messages, decoded. Ticks print as `[x,y,z]` in
steps, with `,S` when the spindle bit is set.

## Tested so far

All three build and the decoder self-test passes. MachineTest experiments 1–3
and UsbCapture were used on a real machine on 2026-10-29; their results are in
the protocol notes. SerialLogger was never used on the machine, because the
virtual port driver would not install.
