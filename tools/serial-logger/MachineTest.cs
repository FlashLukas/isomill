// Talks to the Wegstr machine directly on its CH340 port, without Wegstr, and
// runs the experiments that settle the open points in ..\wegstr-protocol.md.
// Every byte both ways goes to a CSV in the same format as SerialLogger.
//
// Safety model: the controller only moves while it is fed packets, so stopping
// means not sending the next one. Moves are short, slow and capped; any reply
// other than READY ends the experiment; any key aborts between packets; the
// spindle bit is never set.
//
// Build: build.ps1. Try it without hardware: MachineTest --sim

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Ports;
using System.Linq;
using System.Threading;

namespace WegstrSerial
{
    public interface ILink
    {
        void Write(byte[] b);
        int Read(byte[] buf);   // blocks; returns -1 once closed
        void Close();
    }

    public class SerialLink : ILink
    {
        readonly SerialPort p;

        public SerialLink(string name, bool dtrRts)
        {
            p = new SerialPort(name, 9600, Parity.None, 8, StopBits.One);
            p.Handshake = Handshake.None;
            p.DtrEnable = dtrRts;   // jssc's setParams raises DTR and RTS by default
            p.RtsEnable = dtrRts;
            p.ReadTimeout = 500;
            p.Open();
        }

        public void Write(byte[] b) { p.Write(b, 0, b.Length); }

        // The CH340 driver can abort a pending read (seen on the first run, 7 ms
        // after opening). Unread bytes stay in the driver, so just read again.
        public int Read(byte[] buf)
        {
            while (true)
            {
                if (!p.IsOpen) return -1;
                try { return p.Read(buf, 0, buf.Length); }
                catch (TimeoutException) { }
                catch (IOException) { if (!p.IsOpen) return -1; Thread.Sleep(1); }
                catch (InvalidOperationException) { return -1; }
            }
        }

        public void Close() { try { p.Close(); } catch { } }
    }

    // Stand-in machine for exercising this program without hardware. Its touch
    // behaviour is a guess, not a finding: level-triggered, armed only by header
    // 0x3F, stops mid-packet, and reports its own Z step count as the value.
    public class SimLink : ILink
    {
        readonly BlockingCollection<byte[]> outQ = new BlockingCollection<byte[]>();
        readonly List<byte> inBuf = new List<byte>();
        readonly int surfaceZ, edgeX;
        readonly bool xyTouch;
        int x, y, z;

        public SimLink(int surfaceZ, int edgeX, bool xyTouch)
        {
            this.surfaceZ = surfaceZ; this.edgeX = edgeX; this.xyTouch = xyTouch;
        }

        bool Contact() { return z <= surfaceZ || (xyTouch && x >= edgeX); }

        void Touch()
        {
            short v = (short)z;
            outQ.Add(new byte[] { 4, (byte)(v >> 8) });   // split like the real reads can be
            outQ.Add(new byte[] { (byte)v });
        }

        public void Write(byte[] b)
        {
            inBuf.AddRange(b);
            while (inBuf.Count > 0)
            {
                int need = Framer.LengthFor(true, inBuf[0]);
                if (inBuf.Count < need) return;
                byte[] f = inBuf.GetRange(0, need).ToArray();
                inBuf.RemoveRange(0, need);
                if (f.Length == 2) { Thread.Sleep(3); outQ.Add(new byte[] { 1 }); continue; }
                if (f.Length != 7) continue;
                bool armed = f[0] == Codec.HeaderTouch;
                if (armed && Contact()) { Touch(); continue; }
                bool touched = false;
                for (int k = 0; k < 3 && !touched; k++)
                {
                    Tick t = Codec.Decode(f[1 + 2 * k], f[2 + 2 * k]);
                    x += t.X; y += t.Y; z += t.Z;
                    Thread.Sleep(20);
                    if (armed && Contact()) { Touch(); touched = true; }
                }
                if (!touched) outQ.Add(new byte[] { 1 });
            }
        }

        public int Read(byte[] buf)
        {
            byte[] d;
            try { d = outQ.Take(); }
            catch (InvalidOperationException) { return -1; }
            Array.Copy(d, buf, d.Length);
            return d.Length;
        }

        public void Close() { outQ.CompleteAdding(); }
    }

    public enum Reply { Ready, Touch, Overload, Released, Timeout, Aborted, Other }

    public class MoveOutcome
    {
        public Reply Reply;
        public long StepsDone;      // signed steps in packets the machine answered with READY
        public int InFlight;        // signed steps of the packet that got a non-READY reply
        public short TouchValue;
        public List<double> Latencies = new List<double>();
    }

    public class Machine
    {
        readonly ILink link;
        readonly CsvLog log;
        readonly Interpreter interp = new Interpreter();
        readonly BlockingCollection<Frame> replies = new BlockingCollection<Frame>();
        readonly object sendLock = new object();
        volatile bool running = true;
        double lastSendMs;
        double queueEndMs;              // estimated time the machine's 0xFF queue runs empty

        // Measured 2026-10-29: 0xFF packets go into a queue on the machine (about 17
        // deep) and are answered on arrival; each takes 3 ticks of ~19.7 ms to run.
        // 0x3F packets wait for that queue, run, and only then answer.
        public const double PacketMs = 59;

        public long X, Y, Z;            // steps confirmed with READY since the program started
        public bool CanAbort;           // keyboard abort available
        public int Setting = 4;         // value repeated by the keep-alive
        public volatile bool KeepAlive;

        public Machine(ILink link, CsvLog log)
        {
            this.link = link; this.log = log;
            new Thread(ReadLoop) { IsBackground = true, Name = "reader" }.Start();
            new Thread(KeepAliveLoop) { IsBackground = true, Name = "keepalive" }.Start();
        }

        void ReadLoop()
        {
            var fr = new Framer(false);
            var buf = new byte[256];
            while (running)
            {
                int n;
                try { n = link.Read(buf); }
                catch (Exception ex)
                {
                    if (running) log.Write(log.Now(), "M>PC", "ERROR", "", "read failed: " + ex.Message, true);
                    break;
                }
                if (n < 0) break;
                if (n == 0) continue;
                double t = log.Now();
                log.Write(t, "M>PC", "RAW", CsvLog.Hex(buf, n), "", false);
                foreach (Frame f in fr.Feed(buf, n, t))
                {
                    bool notable; string d;
                    lock (interp) { d = interp.Describe(f, out notable); }
                    log.Write(f.TimeMs, "M>PC", "FRAME", CsvLog.Hex(f.Bytes, f.Bytes.Length), d, notable);
                    replies.Add(f);
                }
            }
        }

        // Wegstr sends the settings packet once a second whenever it is idle.
        void KeepAliveLoop()
        {
            while (running)
            {
                Thread.Sleep(250);
                if (!KeepAlive || log.Now() - lastSendMs < 1000) continue;
                if (!Monitor.TryEnter(sendLock)) continue;
                try { if (KeepAlive) Send(new byte[] { Codec.HeaderSetting, (byte)Setting }, 2000, false); }
                finally { Monitor.Exit(sendLock); }
            }
        }

        // Sends one frame and waits for the machine's answer, as Wegstr does:
        // never more than one frame in flight.
        public Frame Send(byte[] b, int timeoutMs, bool echo)
        {
            lock (sendLock)
            {
                Frame stale;
                while (replies.TryTake(out stale))
                    log.Note("unsolicited machine message before send: " + CsvLog.Hex(stale.Bytes, stale.Bytes.Length), true);
                double t = log.Now();
                var f = new Frame { FromPc = true, Bytes = b, TimeMs = t };
                bool notable; string d;
                lock (interp) { d = interp.Describe(f, out notable); }
                log.Write(t, "PC>M", "FRAME", CsvLog.Hex(b, b.Length), d, echo);
                lastSendMs = t;
                link.Write(b);
                Frame r;
                if (!replies.TryTake(out r, timeoutMs))
                {
                    log.Note("no reply within " + timeoutMs + " ms", true);
                    return null;
                }
                if (b.Length == 7)
                    queueEndMs = b[0] == Codec.HeaderMove ? Math.Max(t, queueEndMs) + PacketMs : log.Now();
                r.TimeMs -= t;   // callers get latency, the log already has absolute time
                return r;
            }
        }

        public static Reply Classify(Frame r)
        {
            if (r == null) return Reply.Timeout;
            switch (r.Bytes[0])
            {
                case 1: return Reply.Ready;
                case 2: return Reply.Overload;
                case 3: return Reply.Released;
                case 4: return Reply.Touch;
                default: return Reply.Other;
            }
        }

        public Reply SendSetting(int n, out double latencyMs)
        {
            Setting = n;
            Frame r = Send(new byte[] { Codec.HeaderSetting, (byte)n }, 1000, true);
            latencyMs = r == null ? double.NaN : r.TimeMs;
            return Classify(r);
        }

        public Reply SendZero(bool armed, out double latencyMs)
        {
            Tick z = new Tick();
            Frame r = Send(Codec.Packet(armed ? Codec.HeaderTouch : Codec.HeaderMove, z, z, z), 2000, false);
            latencyMs = r == null ? double.NaN : r.TimeMs;
            return Classify(r);
        }

        // Waits until queued 0xFF motion has finished, plus a margin.
        public void Drain()
        {
            double wait = queueEndMs - log.Now() + 250;
            if (wait > 0) Thread.Sleep((int)wait);
            log.Note("waited for the move queue to empty", false);
        }

        bool AbortRequested()
        {
            if (!CanAbort || !Console.KeyAvailable) return false;
            Console.ReadKey(true);
            log.Note("aborted by key press", true);
            return true;
        }

        // Moves one axis by a signed number of steps, perTick steps per tick.
        public MoveOutcome Move(char axis, long steps, int perTick, bool touchArmed)
        {
            var o = new MoveOutcome();
            int sign = steps < 0 ? -1 : 1;
            long remaining = Math.Abs(steps);
            perTick = Math.Max(1, Math.Min(perTick, 14));
            while (remaining > 0)
            {
                if (AbortRequested()) { o.Reply = Reply.Aborted; return o; }
                var t = new Tick[3];
                int packet = 0;
                for (int k = 0; k < 3; k++)
                {
                    int s = (int)Math.Min(perTick, remaining - packet) * sign;
                    if (axis == 'X') t[k].X = s; else if (axis == 'Y') t[k].Y = s; else t[k].Z = s;
                    packet += Math.Abs(s);
                }
                Frame r = Send(Codec.Packet(touchArmed ? Codec.HeaderTouch : Codec.HeaderMove, t[0], t[1], t[2]), 2000, false);
                Reply rep = Classify(r);
                if (r != null) o.Latencies.Add(r.TimeMs);
                if (rep == Reply.Ready)
                {
                    long d = (long)packet * sign;
                    if (axis == 'X') X += d; else if (axis == 'Y') Y += d; else Z += d;
                    o.StepsDone += d;
                    remaining -= packet;
                    continue;
                }
                o.Reply = rep;
                o.InFlight = packet * sign;
                if (rep == Reply.Touch && r.Bytes.Length == 3) o.TouchValue = (short)((r.Bytes[1] << 8) | r.Bytes[2]);
                return o;
            }
            o.Reply = Reply.Ready;
            return o;
        }

        public void Close()
        {
            running = false;
            KeepAlive = false;
            link.Close();
        }
    }

    public class MachineTestProgram
    {
        static CsvLog log;
        static Machine m;
        static double stepMm = 0.004;
        static bool settingsAnswered;

        static long Steps(double mm) { return (long)Math.Round(mm / stepMm); }
        static string Mm(long steps) { return (steps * stepMm).ToString("F3", CultureInfo.InvariantCulture); }
        static string Ms(double v) { return double.IsNaN(v) ? "-" : v.ToString("F1", CultureInfo.InvariantCulture); }
        static string Mean(List<double> v) { return v.Count == 0 ? "-" : Ms(v.Average()); }

        static void Say(string s) { Console.WriteLine(s); log.Note(s, false); }

        static string Ask(string q, string def)
        {
            Console.Write(q + (def.Length > 0 ? " [" + def + "]" : "") + ": ");
            string s = Console.ReadLine();
            if (s == null) throw new OperationCanceledException("input closed");
            s = s.Trim();
            if (Console.IsInputRedirected) Console.WriteLine(s);
            return s.Length == 0 ? def : s;
        }

        static double AskMm(string q, double def, double max)
        {
            while (true)
            {
                double v;
                string s = Ask(q, def.ToString(CultureInfo.InvariantCulture)).Replace(',', '.');
                if (double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out v) && v > 0 && v <= max) return v;
                Console.WriteLine("  enter a number above 0 and at most " + max.ToString(CultureInfo.InvariantCulture));
            }
        }

        static bool Confirm(string what)
        {
            Console.WriteLine();
            Console.WriteLine(what);
            if (m.CanAbort) Console.WriteLine("Press any key during the moves to stop at once.");
            return Ask("Type yes to start", "").ToLowerInvariant() == "yes";
        }

        // Ends an experiment on anything but READY or an expected touch.
        static bool Fatal(MoveOutcome o, string during)
        {
            if (o.Reply == Reply.Ready || o.Reply == Reply.Touch) return false;
            Say("STOPPED during " + during + ": " + o.Reply + ". No further moves in this experiment.");
            return true;
        }

        // 1 — no motion at all.
        static bool LinkCheck()
        {
            Say("== Link check (no motion)");
            Reply r = Reply.Timeout; double lat = double.NaN;
            for (int i = 0; i < 3 && r == Reply.Timeout; i++) r = m.SendZero(true, out lat);
            Say("empty touch-armed packet, as Wegstr's port search sends: " + r + ", " + Ms(lat) + " ms");
            if (r == Reply.Timeout) return false;
            r = m.SendSetting(4, out lat);
            Say("settings packet 0x7F 4: " + r + ", " + Ms(lat) + " ms");
            settingsAnswered = r != Reply.Timeout;
            if (!settingsAnswered) Say("no answer to the settings packet, so the once-a-second keep-alive stays off");
            var a = new List<double>(); var b = new List<double>();
            for (int i = 0; i < 10; i++) { m.SendZero(false, out lat); a.Add(lat); }
            for (int i = 0; i < 10; i++) { m.SendZero(true, out lat); b.Add(lat); }
            Say("10 empty packets: header 0xFF mean " + Mean(a) + " ms, header 0x3F mean " + Mean(b) + " ms");
            return true;
        }

        // 2 — queue depth and tick period for several settings values. Empty
        // packets only, so nothing moves.
        static void Timing()
        {
            Say("== Queue and settings (no motion)");
            var rows = new List<string>();
            foreach (int n in new[] { 4, 20, 2, 10 })
            {
                double lat;
                m.Drain();
                Thread.Sleep(1500);
                Reply rs = m.SendSetting(n, out lat);
                var lats = new List<double>();
                for (int i = 0; i < 30; i++)
                {
                    Reply r = m.SendZero(false, out lat);
                    if (r != Reply.Ready) { Say("STOPPED: " + r); return; }
                    lats.Add(lat);
                }
                int quick = lats.TakeWhile(v => v < 30).Count();
                rows.Add(string.Format(CultureInfo.InvariantCulture, "{0,3}  {1,-8} {2,14} {3,16}",
                    n, rs, quick, Mean(lats.Skip(20).ToList())));
            }
            double l2;
            m.SendSetting(4, out l2);
            m.Drain();
            Say("setting  reply   answered_at_once  paced_ms_per_packet   (30 empty 0xFF packets, queue empty at start)");
            foreach (string r in rows) Say(r);
            Say("setting restored to 4");
        }

        // 3 — Z probing: what the touch value is, whether 0xFF ignores contact.
        static void ZProbe()
        {
            Console.WriteLine();
            Console.WriteLine("Z probe. Set up the touch contact exactly as for Wegstr's auto-level. Spindle off.");
            Console.WriteLine("Jog the tool to 0.5-2 mm above copper in Wegstr first, then close Wegstr.");
            double max = AskMm("Maximum travel down in mm", 3, 5);
            int speed = (int)AskMm("Speed in steps per tick (1-6, 4 = about 48 mm/min)", 4, 6);
            if (!Confirm("The tool goes down at most " + max + " mm until touch, then probes three more times\n" +
                         "from 0.5 mm, 1.0 mm and 0.25 mm above, and ends 2 mm above the surface.")) return;
            Say("== Z probe, speed " + speed + " steps/tick, max " + max + " mm");

            var rows = new List<string>();
            double[] retract = { 0, 0.5, 1.0, 0.25 };
            int[] speeds = { speed, speed, speed, 1 };
            for (int i = 0; i < 4; i++)
            {
                if (i > 0)
                {
                    MoveOutcome up = m.Move('Z', Steps(retract[i]), 4, false);
                    if (Fatal(up, "retract")) break;
                    m.Drain();
                }
                long start = m.Z;
                long limit = i == 0 ? Steps(max) : Steps(retract[i] + 0.5);
                MoveOutcome o = m.Move('Z', -limit, speeds[i], true);
                if (Fatal(o, "probe " + (i + 1))) break;
                if (o.Reply != Reply.Touch)
                {
                    Say("probe " + (i + 1) + ": NO touch within " + Mm(limit) + " mm. Going back up.");
                    m.Move('Z', limit + Steps(1), 4, false);
                    m.Drain();
                    return;
                }
                rows.Add(string.Format(CultureInfo.InvariantCulture, "{0,5} {1,10} {2,6} {3,10} {4,12} {5,10}",
                    i + 1, start, speeds[i], o.TouchValue, m.Z, o.InFlight));

                if (i == 0)
                {
                    // Resting on the surface: does each header see the contact?
                    double lat;
                    Reply ff = m.SendZero(false, out lat);
                    Reply tf = m.SendZero(true, out lat);
                    Say("in contact, empty packet with 0xFF: " + ff + ", with 0x3F: " + tf);
                }
                if (i == 3)
                {
                    // Wegstr raises the tool after a touch with the 0x3F header still on.
                    // Does an upward armed move run while in contact?
                    MoveOutcome armedUp = m.Move('Z', 9, 3, true);
                    Say("in contact, armed move 9 steps UP: " + armedUp.Reply +
                        (armedUp.Reply == Reply.Touch ? " value=" + armedUp.TouchValue : ""));
                }
            }
            m.Move('Z', Steps(2), 4, false);
            m.Drain();
            Say("probe  start_Z  speed  touch_val  confirmed_Z  in_flight   (steps; Z counted from program start)");
            foreach (string r in rows) Say(r);
            Say("confirmed_Z leaves out the in-flight packet, so the true stop is between confirmed_Z and confirmed_Z + in_flight.");
        }

        // 5 — is the touch value repeatable on one spot, and does the kind of
        // lift matter? Wegstr lifts with 0x3F during auto-level; 0xFF lifts are queued.
        static void ZRepeat()
        {
            Console.WriteLine();
            Console.WriteLine("Z repeatability. Same setup as the Z probe: touch contact on, spindle off, tool 0.5-2.5 mm above copper.");
            double max = AskMm("Maximum travel down for the first probe in mm", 3, 5);
            if (!Confirm("Probes the same spot 14 times at 3 steps/tick: once from here, then 5 times after an armed\n" +
                         "0.5 mm lift, 5 times after a normal (queued) 0.5 mm lift, and 3 times after an armed 1.0 mm lift.\n" +
                         "Ends 2 mm above the surface.")) return;
            Say("== Z repeatability, 3 steps/tick");
            var rows = new List<string>();
            short first = 0;
            for (int i = 0; i < 14; i++)
            {
                string kind = i == 0 ? "first" : i <= 5 ? "armed 0.5" : i <= 10 ? "normal 0.5" : "armed 1.0";
                double lift = i > 10 ? 1.0 : 0.5;
                if (i > 0)
                {
                    MoveOutcome up = m.Move('Z', Steps(lift), 3, i <= 5 || i > 10);
                    if (Fatal(up, "lift")) break;
                    if (up.Reply == Reply.Touch) { Say("lift " + i + " ended with a touch report, stopping"); break; }
                    m.Drain();
                }
                long start = m.Z;
                long limit = i == 0 ? Steps(max) : Steps(lift + 0.3);
                MoveOutcome o = m.Move('Z', -limit, 3, true);
                if (Fatal(o, "probe " + i)) break;
                if (o.Reply != Reply.Touch)
                {
                    Say("probe " + i + ": NO touch within " + Mm(limit) + " mm. Going back up.");
                    m.Move('Z', limit + Steps(1), 4, false);
                    m.Drain();
                    return;
                }
                if (i == 0) first = o.TouchValue;
                rows.Add(string.Format(CultureInfo.InvariantCulture, "{0,3}  {1,-11} {2,6} {3,6} {4,8} {5,6} {6,10} {7,10}",
                    i, kind, start, -(start - m.Z), o.TouchValue, o.TouchValue - first, m.Z, o.InFlight));
            }
            m.Move('Z', Steps(2), 4, false);
            m.Drain();
            Say("  #  lift        start  moved    value  delta  confirmed  in_flight   (steps; delta = value - first value)");
            foreach (string r in rows) Say(r);
        }

        // 4 — does touch work while moving in X or Y.
        static void XyProbe()
        {
            Console.WriteLine();
            Console.WriteLine("XY probe. Use an old tool or a dowel, spindle off. The tool must touch nothing conductive");
            Console.WriteLine("except the edge you approach, and its tip must be below the top of that edge.");
            Console.WriteLine("Place it about 1 mm from the edge with Wegstr, then close Wegstr.");
            string dir = Ask("Direction toward the edge (X+, X-, Y+, Y-)", "X+").ToUpperInvariant();
            if (dir.Length != 2 || "XY".IndexOf(dir[0]) < 0 || "+-".IndexOf(dir[1]) < 0) { Console.WriteLine("  not a direction"); return; }
            char axis = dir[0];
            int sign = dir[1] == '+' ? 1 : -1;
            double max = AskMm("Maximum travel toward the edge in mm", 2, 5);
            if (!Confirm("The tool moves " + dir + " at 1 step/tick (about 12 mm/min), at most " + max + " mm.\n" +
                         "On touch it backs off 0.3 mm and approaches twice more, then backs off 1 mm.")) return;
            Say("== XY probe " + dir + ", max " + max + " mm");

            var rows = new List<string>();
            int[] speeds = { 1, 1, 3 };
            for (int i = 0; i < 3; i++)
            {
                long start = axis == 'X' ? m.X : m.Y;
                long limit = i == 0 ? Steps(max) : Steps(0.6);
                MoveOutcome o = m.Move(axis, sign * limit, speeds[i], true);
                if (Fatal(o, "approach " + (i + 1))) return;
                if (o.Reply != Reply.Touch)
                {
                    Say("approach " + (i + 1) + ": NO touch within " + Mm(limit) + " mm. Returning to where it started.");
                    m.Move(axis, -o.StepsDone, 2, false);
                    m.Drain();
                    Say("If the tool did reach the edge, touch is not detected while moving in " + axis + ".");
                    return;
                }
                long now = axis == 'X' ? m.X : m.Y;
                rows.Add(string.Format(CultureInfo.InvariantCulture, "{0,8} {1,10} {2,6} {3,10} {4,12} {5,10}",
                    i + 1, start, speeds[i], o.TouchValue, now, o.InFlight));
                MoveOutcome back = m.Move(axis, -sign * Steps(i == 2 ? 1.0 : 0.3), 2, false);
                if (Fatal(back, "back-off")) return;
                m.Drain();
            }
            Say("approach    start  speed  touch_val    confirmed   in_flight   (steps along " + axis + ")");
            foreach (string r in rows) Say(r);
        }

        static void Usage()
        {
            Console.WriteLine("MachineTest --port COM4 [--out DIR] [--no-dtr] [--no-keepalive] [--step-mm 0.004] [--echo-all]");
            Console.WriteLine("MachineTest --sim        same menus against a simulated machine, nothing is opened");
        }

        public static int Main(string[] args)
        {
            string port = null, outDir = "captures";
            bool dtr = true, keepAlive = true, sim = false, echoAll = false;
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i].ToLowerInvariant();
                if (a == "--port" && i + 1 < args.Length) port = args[++i];
                else if (a == "--out" && i + 1 < args.Length) outDir = args[++i];
                else if (a == "--no-dtr") dtr = false;
                else if (a == "--no-keepalive") keepAlive = false;
                else if (a == "--sim") sim = true;
                else if (a == "--echo-all") echoAll = true;
                else if (a == "--step-mm" && i + 1 < args.Length) stepMm = double.Parse(args[++i].Replace(',', '.'), CultureInfo.InvariantCulture);
                else { Usage(); return 2; }
            }
            if (port == null && !sim)
            {
                Usage();
                Console.WriteLine("Ports on this PC: " + string.Join(", ", SerialPort.GetPortNames()));
                return 2;
            }

            ILink link;
            try { link = sim ? (ILink)new SimLink(-300, 250, true) : new SerialLink(port, dtr); }
            catch (Exception ex)
            {
                Console.WriteLine("Cannot open " + port + ": " + ex.Message);
                Console.WriteLine("Is Wegstr still running? It has to be closed first.");
                return 1;
            }

            log = new CsvLog(outDir, sim ? "machine-test-SIM" : "machine-test");
            log.EchoAll = echoAll;
            log.Write(0, "--", "START", "", "started " + DateTime.Now.ToString("o") + (sim ? " SIMULATED machine" : " port=" + port) +
                " dtr_rts=" + dtr + " keepalive=" + keepAlive + " step_mm=" + stepMm.ToString(CultureInfo.InvariantCulture), true);
            m = new Machine(link, log);
            m.CanAbort = !Console.IsInputRedirected;
            Console.WriteLine("Logging to " + log.FilePath);
            if (sim) Console.WriteLine("SIMULATED machine: the results below say nothing about the real one.");

            int code = 0;
            try
            {
                if (!LinkCheck())
                {
                    Say("The machine does not answer. Check the port, close Wegstr, or try --no-dtr.");
                    code = 1;
                }
                else
                {
                    m.KeepAlive = keepAlive && settingsAnswered;
                    while (true)
                    {
                        Console.WriteLine();
                        Console.WriteLine("1  link check again (no motion)");
                        Console.WriteLine("2  queue depth and the settings value (no motion)");
                        Console.WriteLine("3  Z touch probe");
                        Console.WriteLine("4  XY touch probe");
                        Console.WriteLine("5  Z repeatability (same spot, 14 probes)");
                        Console.WriteLine("q  quit");
                        string c = Ask("Choice", "q");
                        if (c == "1") LinkCheck();
                        else if (c == "2") Timing();
                        else if (c == "3") ZProbe();
                        else if (c == "4") XyProbe();
                        else if (c == "5") ZRepeat();
                        else if (c.ToLowerInvariant() == "q") break;
                    }
                }
            }
            catch (OperationCanceledException) { }
            m.KeepAlive = false;
            log.Write(log.Now(), "--", "STOP", "", "stopped", true);
            m.Close();
            log.Close();
            Console.WriteLine("Saved " + log.FilePath);
            return code;
        }
    }
}
