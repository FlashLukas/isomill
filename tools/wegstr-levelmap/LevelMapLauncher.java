package com.flajsman.wegstr;

import java.io.IOException;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Enumeration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.jar.JarEntry;
import java.util.jar.JarFile;
import java.util.prefs.Preferences;

/**
 * Auto-level map exporter for Wegstr CNC 3.2.0.
 *
 * Wegstr keeps the auto-level result only in memory, in ProjectManager
 * (obfuscated to com.cnc.wegstr.f.d) as two parallel maps keyed "cellX;cellY":
 *
 *   Map&lt;String,AutoLevelCommand&gt;    the probed point, X and Y in motor steps
 *   Map&lt;String,Integer&gt;             the measured Z offset, in motor steps
 *
 * This class starts a read-only poller and then hands control to Wegstr's own
 * main method, so it runs in the same JVM without touching the signed jar.
 * It is NOT a java agent: Wegstr's bundled runtime is a jlink image without the
 * java.instrument module, so -javaagent cannot be used.
 *
 * Install: put this jar next to wegstr.jar and edit app/Wegstr.cfg
 *
 *   [Application]
 *   app.classpath=$APPDIR\wegstr.jar
 *   app.classpath=$APPDIR\wegstr-levelmap.jar
 *   app.mainclass=com.flajsman.wegstr.LevelMapLauncher
 *
 * Options, as -D system properties (add them as java-options lines in the cfg,
 * or as -J-D... on the Wegstr.exe command line):
 *   -Dwegstr.levelmap.dir=C:\path\to\output      default: %USERPROFILE%\WegstrLevelMaps
 *   -Dwegstr.levelmap.poll=500                   poll period, ms
 *   -Dwegstr.levelmap.settle=1500                quiet time before writing, ms
 *   -Dwegstr.levelmap.verbose=true               chatter on stderr
 */
public final class LevelMapLauncher {

    private static final String PREFIX = "[levelmap] ";
    private static final String WEGSTR_MAIN = "com.cnc.wegstr.Wegstr";
    private static final String PM_GUESS = "com.cnc.wegstr.f.d";

    private static volatile boolean VERBOSE =
            Boolean.parseBoolean(System.getProperty("wegstr.levelmap.verbose", "false"));

    public static void main(String[] args) throws Exception {
        // Never let the exporter stop Wegstr from starting.
        try {
            Thread t = new Thread(LevelMapLauncher::run, "wegstrLevelMapExport");
            t.setDaemon(true);
            t.setPriority(Thread.MIN_PRIORITY);
            t.start();
            log("exporter thread started");
        } catch (Throwable th) {
            System.err.println(PREFIX + "could not start exporter: " + th);
        }
        Class<?> wegstr = Class.forName(WEGSTR_MAIN);
        Method main = wegstr.getMethod("main", String[].class);
        main.invoke(null, (Object) args);
    }

    // ---------------------------------------------------------------- main loop

    private static void run() {
        long poll   = longProp("wegstr.levelmap.poll", 500L);
        long settle = longProp("wegstr.levelmap.settle", 1500L);

        Object pm = null;
        Map<String, Integer> lastSnapshot = null;
        Map<String, Integer> lastWritten  = null;
        long lastChange = 0L;

        while (true) {
            try {
                Thread.sleep(poll);

                if (pm == null) {
                    pm = findProjectManager();
                    if (pm == null) continue;
                    log("found ProjectManager: " + pm.getClass().getName());
                }

                Map<String, Integer> offsets = readOffsets(pm);
                if (offsets == null) continue;

                if (offsets.isEmpty()) {
                    lastSnapshot = null;   // auto-level was reset; arm for the next run
                    lastWritten = null;
                    continue;
                }

                if (!offsets.equals(lastSnapshot)) {
                    lastSnapshot = offsets;
                    lastChange = System.currentTimeMillis();
                    continue;
                }

                if (System.currentTimeMillis() - lastChange >= settle
                        && !offsets.equals(lastWritten)) {
                    Path out = write(offsets, readCoords(pm));
                    lastWritten = offsets;
                    System.err.println(PREFIX + "wrote " + offsets.size() + " points to " + out);
                }
            } catch (InterruptedException ie) {
                return;
            } catch (Throwable th) {
                log("poll failed: " + th);
                pm = null;   // re-discover on the next tick
            }
        }
    }

    // ------------------------------------------------------------- discovery

    /**
     * Find the ProjectManager singleton. Tries the known obfuscated name first,
     * then falls back to scanning wegstr.jar for a class that has a static
     * self-accessor and a Map&lt;String,Integer&gt; field, which in 3.2.0 is unique.
     */
    private static Object findProjectManager() throws Exception {
        Class<?> target = null;
        try {
            Class<?> c = Class.forName(PM_GUESS, false, LevelMapLauncher.class.getClassLoader());
            if (looksRight(c)) target = c;
        } catch (Throwable ignored) {
            // obfuscation changed; fall through to the scan
        }
        if (target == null) target = scanForProjectManager();
        if (target == null) return null;

        Method acc = selfAccessor(target);
        if (acc == null) return null;
        acc.setAccessible(true);
        return acc.invoke(null);
    }

    private static Class<?> scanForProjectManager() {
        ClassLoader cl = LevelMapLauncher.class.getClassLoader();
        for (String name : wegstrClassNames()) {
            if (name.indexOf('$') >= 0) continue;
            try {
                Class<?> c = Class.forName(name, false, cl);
                if (looksRight(c)) return c;
            } catch (Throwable ignored) {
                // not loadable, not interesting
            }
        }
        return null;
    }

    /** Class names under com/cnc/wegstr/ in the jar that Wegstr's main class came from. */
    private static List<String> wegstrClassNames() {
        List<String> out = new ArrayList<>();
        try {
            Class<?> w = Class.forName(WEGSTR_MAIN, false, LevelMapLauncher.class.getClassLoader());
            URI uri = w.getProtectionDomain().getCodeSource().getLocation().toURI();
            Path jar = Paths.get(uri);
            try (JarFile jf = new JarFile(jar.toFile())) {
                for (Enumeration<JarEntry> e = jf.entries(); e.hasMoreElements(); ) {
                    String n = e.nextElement().getName();
                    if (!n.startsWith("com/cnc/wegstr/") || !n.endsWith(".class")) continue;
                    out.add(n.substring(0, n.length() - 6).replace('/', '.'));
                }
            }
        } catch (Throwable th) {
            log("could not enumerate wegstr.jar: " + th);
        }
        return out;
    }

    private static boolean looksRight(Class<?> c) {
        return selfAccessor(c) != null && hasStringIntegerMap(c);
    }

    private static Method selfAccessor(Class<?> c) {
        for (Method m : c.getDeclaredMethods()) {
            if (!Modifier.isStatic(m.getModifiers())) continue;
            if (m.getParameterCount() != 0) continue;
            if (m.getReturnType() == c) return m;
        }
        return null;
    }

    /** The generic signature survives the obfuscation, and only ProjectManager has this. */
    private static boolean hasStringIntegerMap(Class<?> c) {
        for (Field f : c.getDeclaredFields()) {
            if (!Map.class.isAssignableFrom(f.getType())) continue;
            if (!(f.getGenericType() instanceof java.lang.reflect.ParameterizedType pt)) continue;
            java.lang.reflect.Type[] args = pt.getActualTypeArguments();
            if (args.length == 2 && args[0] == String.class && args[1] == Integer.class) return true;
        }
        return false;
    }

    // ------------------------------------------------------------- map reading

    /** The Map&lt;String,Integer&gt; field: measured offset per grid cell, in steps. */
    @SuppressWarnings("unchecked")
    private static Map<String, Integer> readOffsets(Object pm) throws Exception {
        Map<String, Integer> empty = null;
        for (Field f : pm.getClass().getDeclaredFields()) {
            if (!Map.class.isAssignableFrom(f.getType())) continue;
            f.setAccessible(true);
            Map<Object, Object> m = (Map<Object, Object>) f.get(pm);
            if (m == null) continue;
            Map<String, Integer> out = new TreeMap<>(LevelMapLauncher::compareCellKeys);
            boolean ok = true;
            for (Map.Entry<Object, Object> e : new LinkedHashMap<>(m).entrySet()) {
                if (!(e.getKey() instanceof String k) || !(e.getValue() instanceof Integer v)) {
                    ok = false;
                    break;
                }
                out.put(k, v);
            }
            if (!ok) continue;
            if (!out.isEmpty()) return out;      // the offset map, populated
            if (empty == null) empty = out;      // could be it, just not probed yet
        }
        return empty;
    }

    /** The Map&lt;String,AutoLevelCommand&gt; field: probed X,Y per grid cell, in steps. */
    @SuppressWarnings("unchecked")
    private static Map<String, int[]> readCoords(Object pm) throws Exception {
        for (Field f : pm.getClass().getDeclaredFields()) {
            if (!Map.class.isAssignableFrom(f.getType())) continue;
            f.setAccessible(true);
            Map<Object, Object> m = (Map<Object, Object>) f.get(pm);
            if (m == null || m.isEmpty()) continue;

            Map<String, int[]> raw = new LinkedHashMap<>();
            boolean ok = true;
            for (Map.Entry<Object, Object> e : new LinkedHashMap<>(m).entrySet()) {
                if (!(e.getKey() instanceof String k) || e.getValue() == null
                        || e.getValue() instanceof Integer || e.getValue() instanceof String) {
                    ok = false;
                    break;
                }
                int[] xy = twoInts(e.getValue());
                if (xy == null) { ok = false; break; }
                raw.put(k, xy);
            }
            if (ok && !raw.isEmpty()) return orientXY(raw);
        }
        return Collections.emptyMap();
    }

    /** Pull the two no-arg int getters off an AutoLevelCommand-like object. */
    private static int[] twoInts(Object o) {
        List<Method> getters = new ArrayList<>();
        for (Method m : o.getClass().getDeclaredMethods()) {
            if (m.getParameterCount() != 0) continue;
            if (m.getReturnType() != int.class) continue;
            if (Modifier.isStatic(m.getModifiers())) continue;
            getters.add(m);
        }
        if (getters.size() != 2) return null;
        getters.sort(Comparator.comparing(Method::getName));
        try {
            getters.get(0).setAccessible(true);
            getters.get(1).setAccessible(true);
            return new int[] { (Integer) getters.get(0).invoke(o), (Integer) getters.get(1).invoke(o) };
        } catch (Exception e) {
            return null;
        }
    }

    /**
     * Decide which of the two ints is X. Wegstr's cell key is
     *   i = (Xsteps - originX) / raster,  j = (originY - Ysteps) / raster
     * so X rises with i and Y falls with j. Use that to orient the pair; if the
     * map is a single row or column the test is degenerate and we keep the
     * declaration order, which is (X, Y) in Wegstr 3.2.0.
     */
    private static Map<String, int[]> orientXY(Map<String, int[]> raw) {
        double c0i = 0, c1i = 0, c0j = 0, c1j = 0;
        double mi = 0, mj = 0, m0 = 0, m1 = 0;
        int n = 0;
        for (Map.Entry<String, int[]> e : raw.entrySet()) {
            int[] ij = cell(e.getKey());
            if (ij == null) continue;
            mi += ij[0]; mj += ij[1]; m0 += e.getValue()[0]; m1 += e.getValue()[1];
            n++;
        }
        if (n < 2) return raw;
        mi /= n; mj /= n; m0 /= n; m1 /= n;
        for (Map.Entry<String, int[]> e : raw.entrySet()) {
            int[] ij = cell(e.getKey());
            if (ij == null) continue;
            double di = ij[0] - mi, dj = ij[1] - mj;
            double d0 = e.getValue()[0] - m0, d1 = e.getValue()[1] - m1;
            c0i += di * d0; c1i += di * d1;
            c0j += dj * d0; c1j += dj * d1;
        }
        boolean swap = Math.abs(c1i) > Math.abs(c0i) && Math.abs(c0j) > Math.abs(c1j);
        if (!swap) return raw;
        log("swapping X/Y: the second getter tracks the column index");
        Map<String, int[]> out = new LinkedHashMap<>();
        for (Map.Entry<String, int[]> e : raw.entrySet()) {
            out.put(e.getKey(), new int[] { e.getValue()[1], e.getValue()[0] });
        }
        return out;
    }

    private static int[] cell(String key) {
        int semi = key.indexOf(';');
        if (semi < 0) return null;
        try {
            return new int[] { Integer.parseInt(key.substring(0, semi).trim()),
                               Integer.parseInt(key.substring(semi + 1).trim()) };
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static int compareCellKeys(String a, String b) {
        int[] ca = cell(a), cb = cell(b);
        if (ca == null || cb == null) return a.compareTo(b);
        if (ca[1] != cb[1]) return Integer.compare(ca[1], cb[1]);
        return Integer.compare(ca[0], cb[0]);
    }

    // ------------------------------------------------------------------ output

    private static Path write(Map<String, Integer> offsets, Map<String, int[]> coords)
            throws IOException {
        Preferences p = Preferences.userRoot();
        int fcx = pref(p, "FINE_CORRECTION_X", 2500);
        int fcy = pref(p, "FINE_CORRECTION_Y", 2500);
        int fcz = pref(p, "FINE_CORRECTION_Z", 2500);
        double sx = 10.0 / fcx, sy = 10.0 / fcy, sz = 10.0 / fcz;
        double raster = p.getDouble("AUTO_LEVEL_RASTER", -1.0);
        if (raster == -1.0) raster = 1.0;

        String dir = System.getProperty("wegstr.levelmap.dir");
        Path outDir = (dir == null || dir.isBlank())
                ? Paths.get(System.getProperty("user.home"), "WegstrLevelMaps")
                : Paths.get(dir);
        Files.createDirectories(outDir);

        String stamp = LocalDateTime.now()
                .format(DateTimeFormatter.ofPattern("yyyyMMdd_HHmmss", Locale.ROOT));
        Path stamped = outDir.resolve("levelmap_" + stamp + ".csv");

        StringBuilder sb = new StringBuilder();
        sb.append("# Wegstr auto-level map, exported ").append(LocalDateTime.now()).append('\n');
        sb.append("# app_version=")
          .append(System.getProperty("jpackage.app-version", "unknown")).append('\n');
        sb.append("# raster_mm=").append(fmt(raster, 3))
          .append("  step_mm_x=").append(fmt(sx, 6))
          .append("  step_mm_y=").append(fmt(sy, 6))
          .append("  step_mm_z=").append(fmt(sz, 6)).append('\n');
        sb.append("# z_offset is the correction Wegstr ADDS to the programmed Z ")
          .append("(positive = tool goes up)\n");
        sb.append("# x_mm,y_mm are machine coordinates of the probed point, ")
          .append("relative to the job zero\n");
        sb.append("cell_i,cell_j,x_steps,y_steps,x_mm,y_mm,z_offset_steps,z_offset_mm\n");

        for (Map.Entry<String, Integer> e : offsets.entrySet()) {
            int[] ij = cell(e.getKey());
            int[] xy = coords.get(e.getKey());
            int zs = e.getValue();
            sb.append(ij == null ? "" : ij[0]).append(',')
              .append(ij == null ? "" : ij[1]).append(',')
              .append(xy == null ? "" : String.valueOf(xy[0])).append(',')
              .append(xy == null ? "" : String.valueOf(xy[1])).append(',')
              .append(xy == null ? "" : fmt(xy[0] * sx, 4)).append(',')
              .append(xy == null ? "" : fmt(xy[1] * sy, 4)).append(',')
              .append(zs).append(',')
              .append(fmt(zs * sz, 4)).append('\n');
        }

        byte[] bytes = sb.toString().getBytes(StandardCharsets.UTF_8);
        Files.write(stamped, bytes);
        try {
            Files.write(outDir.resolve("levelmap_latest.csv"), bytes);
        } catch (IOException ignored) {
            // the stamped file is the one that matters
        }
        return stamped;
    }

    private static int pref(Preferences p, String key, int fallback) {
        int v = p.getInt(key, -1);
        return v == -1 ? fallback : v;
    }

    private static String fmt(double v, int decimals) {
        return String.format(Locale.ROOT, "%." + decimals + "f", v);
    }

    private static long longProp(String key, long fallback) {
        try {
            return Long.parseLong(System.getProperty(key, Long.toString(fallback)));
        } catch (NumberFormatException e) {
            return fallback;
        }
    }

    private static void log(String msg) {
        if (VERBOSE) System.err.println(PREFIX + msg);
    }

    private LevelMapLauncher() { }
}
