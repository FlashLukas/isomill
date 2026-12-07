// Pass-through logger for the Wegstr serial link.
//
// Wegstr talks to one end of a virtual null-modem pair; this program holds the
// other end and the real CH340 port, copies every byte both ways unchanged,
// and writes each chunk and each decoded frame to a CSV with a timestamp.
// Needs a working virtual port pair; com0com 3.0 does not load on this PC.
//
// Build: build.ps1 (uses the .NET Framework csc, no SDK needed).

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Ports;
using System.Threading;

namespace WegstrSerial
{
    public class SerialLoggerProgram
    {
        static CsvLog log;
        static volatile bool running = true;
        static readonly Interpreter interp = new Interpreter();

        static void Pump(SerialPort from, SerialPort to, bool fromPc)
        {
            var framer = new Framer(fromPc);
            var buf = new byte[256];
            string dir = fromPc ? "PC>M" : "M>PC";
            while (running)
            {
                int n;
                try { n = from.Read(buf, 0, buf.Length); }
                catch (TimeoutException) { continue; }
                catch (IOException)
                {
                    // The CH340 driver can abort a pending read; the bytes stay in the driver.
                    if (!from.IsOpen) break;
                    Thread.Sleep(1);
                    continue;
                }
                catch (Exception ex)
                {
                    if (running) log.Write(log.Now(), dir, "ERROR", "", "read failed: " + ex.Message, true);
                    break;
                }
                if (n <= 0) continue;
                double t = log.Now();
                // Forward first so logging never adds latency to the machine.
                try { to.Write(buf, 0, n); }
                catch (Exception ex) { log.Write(t, dir, "ERROR", CsvLog.Hex(buf, n), "forward failed: " + ex.Message, true); }
                log.Write(t, dir, "RAW", CsvLog.Hex(buf, n), "", false);
                foreach (Frame f in framer.Feed(buf, n, t))
                {
                    bool notable;
                    string d;
                    lock (interp) { d = interp.Describe(f, out notable); }
                    log.Write(f.TimeMs, dir, "FRAME", CsvLog.Hex(f.Bytes, f.Bytes.Length), d, notable);
                }
            }
        }

        static SerialPort Open(string name, bool dtrRts)
        {
            var p = new SerialPort(name, 9600, Parity.None, 8, StopBits.One);
            p.Handshake = Handshake.None;
            p.DtrEnable = dtrRts;   // jssc's setParams raises DTR and RTS by default
            p.RtsEnable = dtrRts;
            p.ReadTimeout = 500;
            p.Open();
            return p;
        }

        static int SelfTest()
        {
            int bad = 0;
            for (int x = -14; x <= 14; x++)
                for (int y = -14; y <= 14; y++)
                    for (int z = -14; z <= 14; z++)
                        for (int s = 0; s < 2; s++)
                        {
                            Tick t = new Tick { X = x, Y = y, Z = z, Spindle = s == 1 };
                            byte a, b; Codec.Encode(t, out a, out b);
                            Tick r = Codec.Decode(a, b);
                            if (r.X != x || r.Y != y || r.Z != z || r.Spindle != t.Spindle) bad++;
                        }
            Console.WriteLine("tick round trip, 48778 combinations: " + (bad == 0 ? "ok" : bad + " mismatches"));

            // PC stream: a touch-armed packet whose tick bytes contain 0xFF, 0x7F and 0x3F,
            // a settings packet, and a normal packet, delivered in awkward chunks.
            var stream = new List<byte>();
            stream.AddRange(Codec.Packet(Codec.HeaderTouch,
                new Tick { X = -14, Y = 14, Z = -14, Spindle = true },
                new Tick { X = 15, Y = 15, Z = 15 },
                new Tick { X = -1 }));
            stream.Add(Codec.HeaderSetting); stream.Add(4);
            stream.Add(Codec.HeaderMove); for (int i = 0; i < 6; i++) stream.Add(0);
            byte[] all = stream.ToArray();
            var fr = new Framer(true);
            var got = new List<Frame>();
            int[] chunks = { 1, 4, 3, 1, 5, 2 };
            int pos = 0;
            foreach (int c in chunks)
            {
                var part = new byte[c];
                Array.Copy(all, pos, part, 0, c); pos += c;
                got.AddRange(fr.Feed(part, c, pos));
            }
            bool framingOk = got.Count == 3 && got[0].Bytes.Length == 7 && got[1].Bytes.Length == 2 && got[2].Bytes.Length == 7;
            Console.WriteLine("PC framing across split reads: " + (framingOk ? "ok" : "FAILED, " + got.Count + " frames"));

            var it = new Interpreter();
            bool dummy;
            string d0 = framingOk ? it.Describe(got[0], out dummy) : "";
            Console.WriteLine("  " + d0);

            var mf = new Framer(false);
            var mg = new List<Frame>();
            mg.AddRange(mf.Feed(new byte[] { 1, 4, 0xFF }, 3, 0));
            mg.AddRange(mf.Feed(new byte[] { 0xF6, 2 }, 2, 1));
            bool mOk = mg.Count == 3 && mg[1].Bytes.Length == 3 && mg[2].Bytes[0] == 2;
            string touch = mOk ? it.Describe(mg[1], out dummy) : "";
            Console.WriteLine("machine framing with touch split as 4,hi / lo: " + (mOk ? "ok" : "FAILED"));
            Console.WriteLine("  " + touch);
            bool valueOk = touch.Contains("value=-10");
            Console.WriteLine("touch value decodes as signed big-endian: " + (valueOk ? "ok" : "FAILED"));

            return bad == 0 && framingOk && mOk && valueOk ? 0 : 1;
        }

        static void Usage()
        {
            Console.WriteLine("SerialLogger --machine COM4 --wegstr COM11 [--out DIR] [--echo-all] [--no-dtr]");
            Console.WriteLine("SerialLogger --selftest");
            Console.WriteLine();
            Console.WriteLine("--machine  the real CH340 port of the Wegstr");
            Console.WriteLine("--wegstr   this program's end of the virtual pair; Wegstr itself uses the other end");
            Console.WriteLine("While running, type a line and press Enter to put a NOTE in the log. Ctrl+C or 'q' quits.");
        }

        public static int Main(string[] args)
        {
            string machine = null, wegstr = null, outDir = ".";
            bool dtr = true, echoAll = false;
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i].ToLowerInvariant();
                if (a == "--selftest") return SelfTest();
                else if (a == "--machine" && i + 1 < args.Length) machine = args[++i];
                else if (a == "--wegstr" && i + 1 < args.Length) wegstr = args[++i];
                else if (a == "--out" && i + 1 < args.Length) outDir = args[++i];
                else if (a == "--echo-all") echoAll = true;
                else if (a == "--no-dtr") dtr = false;
                else { Usage(); return 2; }
            }
            if (machine == null || wegstr == null)
            {
                Usage();
                Console.WriteLine();
                Console.WriteLine("Ports on this PC: " + string.Join(", ", SerialPort.GetPortNames()));
                return 2;
            }

            SerialPort pm, pw;
            try { pm = Open(machine, dtr); }
            catch (Exception ex) { Console.WriteLine("Cannot open machine port " + machine + ": " + ex.Message); return 1; }
            try { pw = Open(wegstr, false); }
            catch (Exception ex) { Console.WriteLine("Cannot open virtual port " + wegstr + ": " + ex.Message); pm.Close(); return 1; }

            log = new CsvLog(outDir, "wegstr-serial");
            log.EchoAll = echoAll;
            log.Write(0, "--", "START", "", "started " + DateTime.Now.ToString("o") + " machine=" + machine + " wegstr_side=" + wegstr + " dtr_rts=" + dtr, true);

            Console.CancelKeyPress += (s, e) => { e.Cancel = true; running = false; };
            var t1 = new Thread(() => Pump(pw, pm, true)) { IsBackground = true, Name = "pc-to-machine" };
            var t2 = new Thread(() => Pump(pm, pw, false)) { IsBackground = true, Name = "machine-to-pc" };
            t1.Start(); t2.Start();

            Console.WriteLine("Logging to " + log.FilePath);
            Console.WriteLine("Type a note and press Enter to mark the log; 'q' or Ctrl+C to stop.");
            while (running)
            {
                if (!Console.KeyAvailable) { Thread.Sleep(50); continue; }
                string line = Console.ReadLine();
                if (line == null || line.Trim().ToLowerInvariant() == "q") break;
                lock (interp)
                {
                    log.Note(line + string.Format(CultureInfo.InvariantCulture,
                        " | sent_total={0},{1},{2} acked_total={3},{4},{5}",
                        interp.SentX, interp.SentY, interp.SentZ, interp.AckX, interp.AckY, interp.AckZ), true);
                }
            }

            running = false;
            log.Write(log.Now(), "--", "STOP", "", "stopped", true);
            try { pw.Close(); } catch { }
            try { pm.Close(); } catch { }
            log.Close();
            Console.WriteLine("Saved " + log.FilePath);
            return 0;
        }
    }
}
