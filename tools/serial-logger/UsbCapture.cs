// Converts a USBPcap/Wireshark capture of the Wegstr's CH340 into the same CSV
// as SerialLogger and MachineTest, using tshark to read the capture.
//
// The serial bytes ride in the CH340's bulk transfers: OUT is PC -> machine,
// IN is machine -> PC. Interrupt and control traffic is ignored.
//
// Build: build.ps1.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;

namespace WegstrSerial
{
    public class UsbCaptureProgram
    {
        static string tshark = @"C:\Program Files\Wireshark\tshark.exe";

        static List<string[]> Tshark(string capture, string filter, params string[] fields)
        {
            var args = "-r \"" + capture + "\" -Y \"" + filter + "\" -T fields -E separator=/t";
            foreach (string f in fields) args += " -e " + f;
            var psi = new ProcessStartInfo(tshark, args)
            {
                UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true
            };
            var rows = new List<string[]>();
            using (var p = Process.Start(psi))
            {
                string line;
                while ((line = p.StandardOutput.ReadLine()) != null)
                    if (line.Length > 0) rows.Add(line.Split('\t'));
                string err = p.StandardError.ReadToEnd();
                p.WaitForExit();
                if (p.ExitCode != 0) throw new Exception("tshark failed: " + err.Trim());
            }
            return rows;
        }

        static byte[] ParseHex(string s)
        {
            s = s.Replace(":", "").Trim();
            var b = new byte[s.Length / 2];
            for (int i = 0; i < b.Length; i++) b[i] = byte.Parse(s.Substring(2 * i, 2), NumberStyles.HexNumber);
            return b;
        }

        public static int Main(string[] args)
        {
            string capture = null, outDir = "captures", device = null;
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i].ToLowerInvariant();
                if (a == "--out" && i + 1 < args.Length) outDir = args[++i];
                else if (a == "--device" && i + 1 < args.Length) device = args[++i];
                else if (a == "--tshark" && i + 1 < args.Length) tshark = args[++i];
                else if (!a.StartsWith("--") && capture == null) capture = args[i];
                else capture = null;
            }
            if (capture == null || !File.Exists(capture))
            {
                Console.WriteLine("UsbCapture <capture.pcapng> [--out DIR] [--device BUS.ADDRESS] [--tshark PATH]");
                Console.WriteLine("Finds the CH340 (vendor 1a86) by its descriptors, or use --device as shown by the listing.");
                return 2;
            }

            // Every bulk transfer that carries data, from every device.
            var rows = Tshark(capture, "usb.transfer_type == 0x03 && usb.capdata",
                "frame.time_relative", "usb.bus_id", "usb.device_address", "usb.endpoint_address.direction", "usb.capdata");

            if (device == null)
            {
                var ids = Tshark(capture, "usb.idVendor == 0x1a86", "usb.bus_id", "usb.device_address");
                if (ids.Count > 0) device = ids[0][0] + "." + ids[0][1];
            }
            if (device == null)
            {
                // No descriptors in the capture: take the device whose OUT transfers look most like Wegstr packets.
                device = rows.Where(r => r[3] == "0")
                    .GroupBy(r => r[1] + "." + r[2])
                    .OrderByDescending(g => g.Count(r => { byte[] d = ParseHex(r[4]); return d.Length > 0 && (d[0] == 0xFF || d[0] == 0x3F || d[0] == 0x7F); }))
                    .Select(g => g.Key).FirstOrDefault();
            }
            Console.WriteLine("Bulk traffic per device (bus.address: OUT/IN transfers):");
            foreach (var g in rows.GroupBy(r => r[1] + "." + r[2]))
                Console.WriteLine("  " + g.Key + ": " + g.Count(r => r[3] == "0") + "/" + g.Count(r => r[3] == "1") + (g.Key == device ? "   <- used" : ""));
            if (device == null) { Console.WriteLine("No bulk data found in the capture."); return 1; }

            var log = new CsvLog(outDir, "usb-" + Path.GetFileNameWithoutExtension(capture));
            log.Write(0, "--", "START", "", "converted from " + Path.GetFullPath(capture) + ", device " + device + "; t_ms is capture time", false);
            var interp = new Interpreter();
            var pcFramer = new Framer(true);
            var mFramer = new Framer(false);
            int frames = 0;
            foreach (var r in rows)
            {
                if (r[1] + "." + r[2] != device) continue;
                double t = double.Parse(r[0], CultureInfo.InvariantCulture) * 1000.0;
                bool fromPc = r[3] == "0";
                string dir = fromPc ? "PC>M" : "M>PC";
                byte[] data = ParseHex(r[4]);
                log.Write(t, dir, "RAW", CsvLog.Hex(data, data.Length), "", false);
                foreach (Frame f in (fromPc ? pcFramer : mFramer).Feed(data, data.Length, t))
                {
                    bool notable;
                    string d = interp.Describe(f, out notable);
                    log.Write(f.TimeMs, dir, "FRAME", CsvLog.Hex(f.Bytes, f.Bytes.Length), d, false);
                    frames++;
                }
            }
            log.Close();
            Console.WriteLine(frames + " frames written to " + log.FilePath);
            return 0;
        }
    }
}
