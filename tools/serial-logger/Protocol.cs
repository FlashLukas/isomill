// Wegstr serial protocol pieces shared by SerialLogger and MachineTest.
// Protocol as reverse-engineered in ..\wegstr-protocol.md.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;

namespace WegstrSerial
{
    public struct Tick
    {
        public int X, Y, Z;
        public bool Spindle;
        public override string ToString()
        {
            return string.Format(CultureInfo.InvariantCulture, "{0},{1},{2}{3}", X, Y, Z, Spindle ? ",S" : "");
        }
    }

    public static class Codec
    {
        public const byte HeaderMove = 0xFF;
        public const byte HeaderTouch = 0x3F;
        public const byte HeaderSetting = 0x7F;

        // Mirror of Wegstr's encoder (com.cnc.wegstr.i.a).
        public static void Encode(Tick t, out byte a, out byte b)
        {
            int n2 = Math.Abs(t.X), n3 = Math.Abs(t.Y);
            if (t.X < 0) n2 += 16;
            if (t.Y < 0) n3 += 16;
            if (t.Z < 0) n3 += 64;
            int n = Math.Abs(t.Z);
            if (n >= 8) { n2 += (n - 8) << 5; n3 += 32; } else { n2 += n << 5; }
            if (t.Spindle) n3 += 128;
            a = (byte)n2; b = (byte)n3;
        }

        public static Tick Decode(byte a, byte b)
        {
            Tick t;
            t.X = a & 0x0F; if ((a & 0x10) != 0) t.X = -t.X;
            t.Y = b & 0x0F; if ((b & 0x10) != 0) t.Y = -t.Y;
            t.Z = ((a >> 5) & 7) + ((b & 0x20) != 0 ? 8 : 0); if ((b & 0x40) != 0) t.Z = -t.Z;
            t.Spindle = (b & 0x80) != 0;
            return t;
        }

        public static byte[] Packet(byte header, Tick t1, Tick t2, Tick t3)
        {
            var p = new byte[7];
            p[0] = header;
            Encode(t1, out p[1], out p[2]);
            Encode(t2, out p[3], out p[4]);
            Encode(t3, out p[5], out p[6]);
            return p;
        }
    }

    // A complete protocol message reassembled from the byte stream.
    public class Frame
    {
        public bool FromPc;
        public byte[] Bytes;
        public double TimeMs;   // time the first byte arrived
    }

    // Splits one direction's byte stream into frames. Framing is by length,
    // decided by the first byte, because tick bytes can take any value.
    public class Framer
    {
        readonly bool fromPc;
        readonly List<byte> buf = new List<byte>();
        double startMs;
        int need;

        public Framer(bool fromPc) { this.fromPc = fromPc; }

        public static int LengthFor(bool fromPc, byte first)
        {
            if (fromPc)
            {
                if (first == Codec.HeaderMove || first == Codec.HeaderTouch) return 7;
                if (first == Codec.HeaderSetting) return 2;
                return 1;   // unknown, emitted on its own
            }
            if (first == 4) return 3;
            return 1;
        }

        public List<Frame> Feed(byte[] data, int count, double nowMs)
        {
            var frames = new List<Frame>();
            for (int i = 0; i < count; i++)
            {
                if (buf.Count == 0) { need = LengthFor(fromPc, data[i]); startMs = nowMs; }
                buf.Add(data[i]);
                if (buf.Count == need)
                {
                    frames.Add(new Frame { FromPc = fromPc, Bytes = buf.ToArray(), TimeMs = startMs });
                    buf.Clear();
                }
            }
            return frames;
        }
    }

    // Turns frames into readable detail and keeps the running step totals that
    // the open questions in the protocol notes need.
    public class Interpreter
    {
        public long SentX, SentY, SentZ;          // sum of every tick sent
        public long AckX, AckY, AckZ;             // sum of ticks in packets answered with 1
        int inFlightX, inFlightY, inFlightZ;
        bool inFlight;
        double lastSendMs = -1;
        byte lastHeader;
        int lastSetting = -1;

        public string Describe(Frame f, out bool notable)
        {
            notable = false;
            byte[] b = f.Bytes;
            var sb = new StringBuilder();
            if (f.FromPc)
            {
                if (b.Length == 7)
                {
                    sb.Append(b[0] == Codec.HeaderMove ? "MOVE" : "MOVE_TOUCH");
                    int px = 0, py = 0, pz = 0;
                    for (int k = 0; k < 3; k++)
                    {
                        Tick t = Codec.Decode(b[1 + 2 * k], b[2 + 2 * k]);
                        sb.Append(" [").Append(t.ToString()).Append(']');
                        px += t.X; py += t.Y; pz += t.Z;
                    }
                    SentX += px; SentY += py; SentZ += pz;
                    inFlightX = px; inFlightY = py; inFlightZ = pz; inFlight = true;
                    lastSendMs = f.TimeMs;
                    sb.AppendFormat(CultureInfo.InvariantCulture, " sum={0},{1},{2} sent_total={3},{4},{5}", px, py, pz, SentX, SentY, SentZ);
                    if (b[0] != lastHeader) { notable = true; sb.Append(" (header changed)"); }
                    lastHeader = b[0];
                }
                else if (b.Length == 2)
                {
                    sb.Append("SETTING n=").Append(b[1]);
                    lastSendMs = f.TimeMs;
                    if (b[1] != lastSetting) { notable = true; lastSetting = b[1]; }
                }
                else { sb.Append("UNKNOWN_PC_BYTE"); notable = true; }
            }
            else
            {
                string lat = lastSendMs >= 0 ? string.Format(CultureInfo.InvariantCulture, " after_send_ms={0:F1}", f.TimeMs - lastSendMs) : "";
                switch (b[0])
                {
                    case 1:
                        sb.Append("READY").Append(lat);
                        if (inFlight) { AckX += inFlightX; AckY += inFlightY; AckZ += inFlightZ; inFlight = false; }
                        break;
                    case 2: sb.Append("SPINDLE_OVERLOAD").Append(lat); notable = true; inFlight = false; break;
                    case 3: sb.Append("RELEASED").Append(lat); notable = true; inFlight = false; break;
                    case 4:
                        if (b.Length == 3)
                        {
                            short v = (short)((b[1] << 8) | b[2]);
                            sb.AppendFormat(CultureInfo.InvariantCulture,
                                "TOUCH value={0}{1} sent_total={2},{3},{4} acked_total={5},{6},{7} in_flight={8},{9},{10}",
                                v, lat, SentX, SentY, SentZ, AckX, AckY, AckZ,
                                inFlight ? inFlightX : 0, inFlight ? inFlightY : 0, inFlight ? inFlightZ : 0);
                        }
                        else sb.Append("TOUCH (truncated)");
                        notable = true;
                        inFlight = false;
                        break;
                    default: sb.Append("UNKNOWN_MACHINE_BYTE"); notable = true; break;
                }
            }
            return sb.ToString();
        }
    }

    // Timestamped CSV shared by both tools: t_ms,dir,kind,hex,detail.
    public class CsvLog
    {
        readonly object sync = new object();
        readonly StreamWriter w;
        readonly Stopwatch clock;
        public readonly string FilePath;
        public bool EchoAll;

        public CsvLog(string dir, string prefix)
        {
            Directory.CreateDirectory(dir);
            FilePath = Path.GetFullPath(Path.Combine(dir, prefix + "_" + DateTime.Now.ToString("yyyyMMdd_HHmmss") + ".csv"));
            w = new StreamWriter(FilePath, false, new UTF8Encoding(false));
            w.AutoFlush = true;
            w.WriteLine("t_ms,dir,kind,hex,detail");
            clock = Stopwatch.StartNew();
        }

        public double Now() { return clock.Elapsed.TotalMilliseconds; }

        public static string Hex(byte[] b, int n)
        {
            var sb = new StringBuilder(n * 3);
            for (int i = 0; i < n; i++) { if (i > 0) sb.Append(' '); sb.Append(b[i].ToString("X2")); }
            return sb.ToString();
        }

        static string Quote(string s) { return "\"" + s.Replace("\"", "\"\"") + "\""; }

        public void Write(double t, string dir, string kind, string hex, string detail, bool echo)
        {
            string line = string.Format(CultureInfo.InvariantCulture, "{0:F2},{1},{2},{3},{4}", t, dir, kind, hex, Quote(detail));
            lock (sync)
            {
                w.WriteLine(line);
                if (echo || EchoAll)
                    Console.WriteLine(string.Format(CultureInfo.InvariantCulture, "{0,10:F1} {1} {2} {3}", t, dir, kind, detail));
            }
        }

        public void Note(string text, bool echo)
        {
            Write(Now(), "--", "NOTE", "", text, echo);
        }

        public void Close()
        {
            lock (sync) { w.Flush(); w.Close(); }
        }
    }
}
