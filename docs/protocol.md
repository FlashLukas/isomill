# Wegstr 3.2.0 serial protocol — reverse-engineered notes

Notes on how the Wegstr software talks to the machine, written to make a
compatible program possible. The first sections (2026-10-29) come from reading
Wegstr 3.2.0 for Windows x64; class names in them are the obfuscated ones in that
release. The sections from *Measured on the machine* on are measurements, and
where they disagree with the reading of the code, the measurements win.

## Architecture in one paragraph

The controller is a step executor. The PC parses the G-code, does all
interpolation (lines, arcs, drilling cycles, acceleration, backlash, auto-level
correction) and sends the machine a stream of *ticks*: signed step counts for X,
Y and Z plus the spindle flag, three ticks per packet. The machine executes a
packet, answers with one byte, and only then does the PC compute and send the
next one. There is never more than one packet in flight. Everything the user
would call a feature lives on the PC, so a replacement program can add features
without touching the firmware.

## Link

USB serial through a CH340, **9600 baud, 8 data bits, 1 stop bit, no parity**
(`jssc.SerialPort.setParams(9600, 8, 1, 0)`, classes `b.a` and `b.d`). Events are
read on RXCHAR. On Linux the port search only looks at `/dev/tty*usb*`.

Port detection (`b.d`): open each port, send one empty motion packet (header
`0x3F`, three zero ticks), wait up to 500 ms. A reply whose first byte is `1`, `2`
or `3` identifies a Wegstr. `2` and `3` also latch the overload and released
flags straight away.

## PC → machine

### Motion packet, 7 bytes

```
byte 0      header: 0xFF = normal motion, 0x3F = touch-sensitive motion
byte 1,2    tick 1
byte 3,4    tick 2
byte 5,6    tick 3
```

Exactly three ticks, always; a short final packet is padded with zero ticks
(`i.a`, which throws if the list is not size 3). Each tick packs signed X, Y, Z
step counts and the spindle flag into two bytes:

```
byte A:  bit 0-3  |X|            byte B:  bit 0-3  |Y|
         bit 4    X negative              bit 4    Y negative
         bit 5-7  |Z| low 3 bits          bit 5    |Z| >= 8 (adds 8 to bits 5-7 of A)
                                          bit 6    Z negative
                                          bit 7    spindle on
```

So |X|, |Y| and |Z| each fit in 0–15, and the planner clamps them to 14 (a
computed 15 is turned into 14, anything larger aborts the job with "More than 14
steps to the machine"). The spindle flag rides in every tick; switching the
spindle while idle is just a packet of three zero-step ticks with the bit set.

Which header is used where:

| header | used for |
| --- | --- |
| `0xFF` | running a job, and returning to the paused position |
| `0x3F` | manual jogging (`f.c`), spindle on/off while idle, port search, and the auto-level probe moves (status `AL_SLEPT` / `AL_RETURNING_SLEPT`) |

The obvious reading, consistent with the replies below, is that `0x3F` arms the
touch detector and `0xFF` ignores it, since a cutting tool is in contact with
copper all the time. This is the one bit that matters most for XY probing and it
needs confirming on the machine.

### Settings / keep-alive packet, 2 bytes

```
0x7F, n        n = COMPUTER_PERFORMANCE preference, 2..20, default 4
```

Sent by `f.b` once a second whenever the port is connected and neither a job nor
a jog is running. The settings dialog labels 2 as "high performance" and 20 as
"low performance". What the firmware does with it is not visible from the PC
side; a tick period or an internal buffer depth are the likely candidates.

## Machine → PC

The first byte of each read is a code:

| code | length | meaning (from how `f.a` reacts) |
| --- | --- | --- |
| `1` | 1 | packet done, send the next one. Also clears the overload and released flags. |
| `2` | 1 | spindle overloaded. Running job, jog or spindle is stopped. |
| `3` | 1 | machine released (the hardware stop/release control). Everything stops. |
| `4` | 3 | surface touch, followed by a big-endian signed 16-bit value. |

The `4` reply may arrive split across two reads (`4, hi` then `lo`); `f.a` keeps
the first part and joins it to the next read.

On a touch during auto-level the 16-bit value is taken as the **new Z position in
steps** (`f.d$a.a(int)` sets both the displayed Z and the planner's Z to it), so
the firmware appears to count Z itself during the probe move. On a touch during a
jog the value is ignored: the jog is stopped, a "touched" flag is set in `f.c`,
and the Z jog speed ramp is reset.

Flow control: the PC sets a busy flag on send and clears it on any reply. Packets
issued while busy go into a queue that is drained one per `1` reply. A 100 ms
timer counts up while busy, and after 2 s with no reply it reports "Machine
didn't send the signal", clears the queue and disconnects.

## Timing and feed

`i.g.a(feed, overridePercent)` gives the steps per tick for a programmed feed:

```
steps_per_tick = feed_mm_per_min * override / 100 / 12.142857      clamped to 0.1 .. 14
```

12.142857 is 170 / 14, so **14 steps per tick corresponds to 170 mm/min**, which
is also the planner's default feed (`f.d$a.i = 170.0`). With the default
`FINE_CORRECTION` of 2500 steps per 10 mm (0.004 mm per step) that gives a tick
of 0.056 mm / (170/60 mm/s) ≈ **19.8 ms**, matching the ~20 ms tick noted
earlier. Feeds above 170 mm/min (at 100 % override) are clamped. G00 moves use
the same 14-step ceiling, scaled so the dominant axis gets 14 steps.

A packet of three ticks is therefore about 60 ms of motion. Seven bytes at 9600
baud take about 7.3 ms, so the link is nowhere near its limit.

## Planner details worth keeping

Lines and rapids (`f.d$a.a(boolean, g.d)`) are split into ticks along the
straight line, rounding the running position so error never accumulates. There
is a small acceleration rule (`f.d$a.a(int, int)`): if a tick reverses an axis or
changes it by more than 10 steps compared with the previous tick, the step
length for that tick is reduced by 1 or 0.5 steps and recomputed.

Arcs (G02/G03) take I and J only (no R), XY plane only, and are stepped by
angle with the same 14-step limit. Z along an arc is spread linearly over the
arc length.

Drilling cycles G73, G81, G82, G83 are all expanded by `e.a` into the same simple
G81 pattern: rapid to XY, rapid to R, feed to Z, rapid back to the previous Z.
There is no pecking for G73/G83 and no dwell for G82. M3/M4 set the spindle flag,
M5 clears it, M0 pauses (with a tool-change message if the previous code was M6),
and M47 restarts the program from its first line.

Backlash: Z backlash (`AUTO_LEVEL_Z_BACKLASH`, default 4 steps) is added on every
Z direction reversal, tracked per axis with a `MovementDirection` variable.

Auto-level probing sequence (`i.d`): raise Z by 2 mm, go to X0 Y0, descend
towards Z −10 mm with touch armed (the command with id 1001); then for every
probe point raise to the safe Z (at least 2 mm if the hop is 10 mm or longer),
go to the point, and descend again. A touch that does not land during a 1001
command fails the run with "No touch detected or spindle was too high". In
offline mode the probe depth is −1 mm and every point records 0.

## What this means for XY probing

The pieces are all there. A jog with header `0x3F` already stops on touch
("Surface touch during moving" in `f.a`), and touch is just electrical contact,
so it should not care which axis is moving. With one packet in flight the stop
position is known to within the three ticks of that packet. At 1 step per tick
(about 12 mm/min) that is ±3 steps, 0.012 mm, before any correction from the
reported value. A replacement program would approach the edge fast, back off,
then approach again at 1 step per tick, which is the usual two-speed probe.

## Measured on the machine, 2026-10-29

With `MachineTest` from `tools/serial-logger` talking to the machine directly.
The captures (not in the repository) were `machine-test_20261029_213053.csv`,
`_213619.csv` and `_213907.csv`. Where this disagrees with the reading of the
code above, the measurement wins.

**The two headers are two modes, not just a touch switch.** `0xFF` packets go
into a queue on the machine about 17–18 packets deep (about 1 s of motion) and are
answered as soon as they arrive. Once the queue is full, replies come at the rate
it drains: 59 ms per packet, three ticks of 19.7 ms. Empty ticks take the same
time as moving ones. `0x3F` packets are not queued. The machine waits until the
`0xFF` queue is empty, runs the packet, and only then answers, so each takes 59 ms
plus whatever was queued ahead of it. A program that mixes the two has to wait
for the queue to drain before relying on an armed move.

**The settings packet is acknowledged with `1` like any other packet.** Values 2,
4, 10 and 20 made no difference to queue depth or tick period. Its purpose is
still unknown.

**Touch is reported based on contact during an armed packet.** With the tool
resting on copper, an empty `0xFF` packet gets `READY` and an empty `0x3F` packet
gets `TOUCH`. An armed move of 9 steps *upward* while in contact gets `READY` and
runs, which is how Wegstr can lift after each auto-level point with the header
still `0x3F`.

**The 16-bit touch value is the machine's own Z count, increasing downward, and is
exact as long as every move uses `0x3F`.** Probing one spot 14 times at 3 steps
per tick:

| lift between probes | touch values | change per cycle |
| --- | --- | --- |
| armed, 0.5 mm, ×5 | 935 935 935 935 935 935 | 0 |
| normal (queued), 0.5 mm, ×5 | 906 880 854 824 798 | −26 to −30 |
| armed, 1.0 mm, ×3 | 798 798 798 | 0 |

So the touch height repeats to the single step (0.004 mm) in armed cycles, which
is why Wegstr's auto-level maps are trustworthy: Wegstr arms every auto-level
move. A queued `0xFF` move in between shifts the machine's Z count by about 0.11 mm
per 0.5 mm lift, although the tool returns to the same surface. How the count
treats queued moves is not understood yet, but the rule for a replacement program
is simple: probe and lift with `0x3F` only.

In the armed cycles the PC had to send 10 more steps down than it had lifted
(135 down for every 125 up, and 261 for 250), plus up to 9 more in the packet that
reported the touch. Those 10–19 steps per cycle are not explained. Two candidates
are that the machine backs the tool off by itself after a touch, or Z backlash. It
does not affect the touch value, which stayed constant.

**Touch timing.** A touch reply arrives 40–61 ms after the armed packet was sent,
so contact is caught within the packet's three ticks. At 3 steps per tick that
bounds the stop to 9 steps, before using the touch value at all.

## Wegstr's own traffic, captured over USB

`wegstr-al.pcapng` (not in the repository) is a USBPcap capture of Wegstr 3.2.0
limited to the CH340, converted with `UsbCapture.exe` to
`usb-wegstr-session1_20261029_221746.csv`. The session covers connecting, jogging
in Z, a jog down into the copper until touch, a 1 mm lift, X and Y jogs in the
air, go-to-zero, and a three-point probe run.

**Wegstr sends nothing but `0x3F` motion packets outside a job.** Jogging, going
to zero and probing are all touch-armed. Idle traffic is the settings packet
`0x7F 4`, once a second, always answered with `1`. On connect it sends one
empty `0x3F` packet, the same one its port search uses.

**Jog ramp:** each packet's ticks are 3 steps larger than the previous packet's,
up to 14 steps per tick (170 mm/min). A jog that hits copper is stopped by the
touch reply like any armed move.

**Probing speed:** Wegstr descends at the full 14 steps per tick, so each touch
packet is 42 steps (0.17 mm), against the 9 steps used by `MachineTest`. The
three probe points read 2475, 2468 and 2471. Touching one spot twice, 90 s and
several moves apart, gave 773 and 772.

**The drift per touch scales with the packet.** Between consecutive touches, the
Z steps in packets the machine acknowledged run 42–56 steps further down than
the change in the touch value. In `MachineTest` at 9-step packets that excess
was 10 steps. So each touch costs roughly one touch-packet of the PC's step
count. Wegstr is immune because it sets its own Z from the touch value at every
touch (`f.d.a(int)`). A replacement must do the same: treat the touch value as
the truth and re-base the PC's Z count on it. The mechanism, whether the machine
backs off or discards part of the motion, is still not known, and the rule above
does not depend on it.

## Still open

1. Whether touch is detected while moving in X or Y. **Tested 2026-10-30 with
   Isomill: not reported.** A touch-armed Z jog stopped on touch (value 2484).
   Ten seconds later the tool was lowered 1.65 mm beside the board and jogged
   slowly in X (2 steps per packet) for about 0.9 mm while visibly in contact with
   the copper edge. Every packet was answered "ready", while the machine's own
   contact LED on the tool lit. **So the contact was electrical and the firmware
   ignores it during sideways moves.** A second run the same morning showed the
   rule is per packet. Slow jog packets that mix moving and still ticks, such as
   `X+1, 0, X+1`, were also answered "ready" while in contact. Only a packet with
   no X/Y motion at all reports contact. Continuous XY touch-probing is therefore
   impossible. **The step-and-check workaround also failed, and broke a tool**
   (09:31, 2026-10-30). In that run 96 empty armed packets sent between sideways
   steps were all answered "ready" while the tool pressed against copper. So an
   empty armed packet reports contact only in the situation where that was first
   measured: the tool resting on copper right after a downward touch. Untested
   hypothesis: a downward Z move arms detection and a sideways move (or a lift)
   disarms it. Edge probing is disabled in Isomill. Further tests close the
   circuit by hand (a wire from the clip touched to the tool), so nothing can
   break.

   **Resolved the same morning, with the clip on the tool** (circuit steadily
   closed, tool in the air, `trace_20261030_093644.csv`). **The firmware checks
   contact only on ticks that move Z down**, and it does not matter where the
   tool touches.
   - Empty armed packets, sideways moves and lifts never report contact.
   - A one-step dip `3f 20 40 00 00 00 00` (Z−1, then two still ticks) is
     answered "ready" after 10 ms, before that tick runs. Its touch is held and
     reported with the **next** answer: an empty armed packet sent straight
     after it got `04` plus the value, 5 times out of 5 (values 283, 282, 281,
     280, 279). In an earlier run the held touch came back on a keep-alive
     `7f 04` instead.
   - Packets whose last tick moves are answered after they run, with the touch
     in their own answer. That is why ordinary probing never showed the delay.
   - The "empty packet reports touch" result of 2026-10-29 was this held
     report, coming from the probe packet just before it.

   Consequences, all implemented in Isomill: after any armed packet with a
   downward tick followed by still ticks, collect at once with an empty armed
   packet. Check for contact by dipping Z one step and back. Find edges by
   stepping sideways and dip-checking after each step.

   **Validated in the air, 09:55–09:56 on 2026-10-30** (`trace_20261030_095341.csv`):
   - The dip contact test said "closed" 3 of 3 times with the clip on, and
     "open" 3 of 3 times with it off.
   - The edge probe ran X+ in the air, and the clip was put on after about a
     second. The probe stopped at the dip check after the 8th coarse step
     (+0.384 mm), then ran its fine pass, reported the edge and backed off
     0.5 mm.
   - **Real copper edge, 10:04 on 2026-10-30**, scrap tool, tip 0.46 mm below the
     copper surface, spindle off. The probe started 1.28 mm from the edge. The
     coarse pass saw contact between X 1.164 and 1.212, the fine pass between
     1.188 and 1.200, so the two agree. It reported the edge at **X 1.194
     ±0.006 mm**, then backed off. No damage.
   - **Hole centre, 10:25–10:26 on 2026-10-30.** 1 mm hole, 0.6 mm tool, fine
     steps only, search limit 0.5 mm. Two Centre X runs gave 57.336 and 57.342,
     so 6 µm repeatability. The tool-centre widths were X 0.420–0.432 mm and
     Y 0.324 mm (hole ≈ 1.02 × 0.92 mm with the tool added). The centre was then
     set to the design coordinates X 57.41 Y 106.61. No damage.
2. Whether the touch value says anything about X and Y, or only Z. It is a single
   16-bit number, so probably only Z, and an XY probe would then rely on the PC's
   own count plus the packet uncertainty.
3. What the extra steps per touch are (about one touch-packet: 10 steps at
   9-step packets, 42–56 at 42-step packets).
4. What the settings value does, and whether the machine times out without it.

## Original list of things to confirm with a serial capture

1. That `0xFF` really disables touch detection and `0x3F` enables it, and that
   touch works while moving in X or Y, not only Z.
2. What the 16-bit value after `4` is: absolute Z steps, steps executed in the
   probe move, or steps left unexecuted. And whether it is meaningful when the
   touch happens during an XY move.
3. Whether the machine stops part-way through a packet on touch, and how many
   ticks of it ran.
4. What `0x7F n` changes, by timing a fixed move at two different values.
5. How long the machine waits before deciding the PC has gone quiet, if at all.

The cheapest way is a pass-through logger: a second program that sits between
Wegstr and the real port (for example com0com plus a small relay script) and
writes every byte with a timestamp. Wegstr itself also writes `Data read: …` to
`diagnostics1.txt` when full diagnostics are enabled, which covers the receive
side without any extra software.
