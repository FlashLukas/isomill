"use strict";
// Height map tab: a detailed look at the probed surface. 2D colour map with
// contours, or a rotatable 3D surface; sections along X and Y; statistics
// and a histogram; tilt removal to show the warp alone. Uses globals from
// app.js: $, fmt, css, api, post, heightmap, program, st, tabHooks, dataHooks.

(() => {
  const cv = $("mvView"), ctx = cv.getContext("2d");
  let mode = "2d";
  let D = null;                     // derived data for the current map and options
  let view2 = null;                 // {scale, ox, oy} for 2D
  let view3 = { yaw: -35, elev: 40, zoom: 1, panX: 0, panY: 0 };
  let pin = null;                   // [x, y] of the sections
  let hover = null;                 // [x, y] under the mouse
  let drag = null;
  const isDark = () => matchMedia("(prefers-color-scheme: dark)").matches;

  // ------------------------------------------------------------ data

  // Node values in µm, relative to Z0 (the map at the reference point), or to
  // the best-fit plane when the tilt is removed. Bilinear between nodes, which
  // is how the map is applied to a job.
  function derive() {
    const hm = heightmap;
    if (!hm || !hm.z.length) { D = null; return; }
    const N = hm.nx * hm.ny;
    const known = Array.from({ length: N }, (_, k) => !!(hm.probed[k] || hm.complete));
    const nodeX = (k) => hm.x0 + (k % hm.nx) * hm.dx, nodeY = (k) => hm.y0 + Math.floor(k / hm.nx) * hm.dy;
    const ref = interp(hm, hm.ref_x, hm.ref_y);
    // least-squares plane z = a + b x + c y over the known nodes
    let plane = null;
    {
      let n = 0, sx = 0, sy = 0, sz = 0, sxx = 0, syy = 0, sxy = 0, sxz = 0, syz = 0;
      for (let k = 0; k < N; k++) if (known[k]) {
        const x = nodeX(k), y = nodeY(k), z = hm.z[k];
        n++; sx += x; sy += y; sz += z; sxx += x * x; syy += y * y; sxy += x * y; sxz += x * z; syz += y * z;
      }
      if (n >= 3) {
        // solve the 3x3 normal equations by Cramer's rule
        const M = [[n, sx, sy], [sx, sxx, sxy], [sy, sxy, syy]], v = [sz, sxz, syz];
        const det3 = (m) => m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
        const d = det3(M);
        if (Math.abs(d) > 1e-12) {
          const col = (i) => M.map((r, j) => r.map((x, c) => c === i ? v[j] : x));
          plane = { a: det3(col(0)) / d, b: det3(col(1)) / d, c: det3(col(2)) / d };
        }
      }
    }
    const detilt = $("mvDetilt").checked && plane;
    const val = new Float64Array(N);
    for (let k = 0; k < N; k++)
      val[k] = 1000 * (hm.z[k] - (detilt ? plane.a + plane.b * nodeX(k) + plane.c * nodeY(k) : ref));
    const kv = [];
    for (let k = 0; k < N; k++) if (known[k]) kv.push(val[k]);
    let lo = Math.min(...kv), hi = Math.max(...kv);
    if (!kv.length) lo = hi = 0;
    const autoSpan = Math.max(Math.abs(lo), Math.abs(hi), 5);
    const span = +$("mvSpan").value > 0 ? +$("mvSpan").value : spanCeil(autoSpan);
    D = { hm, N, known, val, ref, plane, detilt, lo, hi, span, kv, nodeX, nodeY,
          x1: hm.x0 + hm.dx * (hm.nx - 1), y1: hm.y0 + hm.dy * (hm.ny - 1) };
    if (!pin || pin[0] < hm.x0 || pin[0] > D.x1 || pin[1] < hm.y0 || pin[1] > D.y1) pin = [(hm.x0 + D.x1) / 2, (hm.y0 + D.y1) / 2];
  }

  function niceCeil(v) {
    const p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
  }
  function niceStep(range, n) { return niceCeil(range / n); }
  // colour span: the next 1-1.5-2-3-4-5-6-8 step, so the colours use most of the scale
  function spanCeil(v) {
    const p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
    return [1, 1.5, 2, 3, 4, 5, 6, 8, 10].find(s => m <= s + 1e-9) * p;
  }

  // value in µm at (x, y); null outside the map or where corners are unknown
  function valueAt(x, y) {
    const hm = D.hm;
    const fx = (x - hm.x0) / hm.dx, fy = (y - hm.y0) / hm.dy;
    if (fx < -1e-9 || fy < -1e-9 || fx > hm.nx - 1 + 1e-9 || fy > hm.ny - 1 + 1e-9) return null;
    if (hm.nx === 1 || hm.ny === 1) {
      const k = Math.round(Math.min(fy, hm.ny - 1)) * hm.nx + Math.round(Math.min(fx, hm.nx - 1));
      return D.known[k] ? D.val[k] : null;
    }
    const i = Math.min(hm.nx - 2, Math.max(0, Math.floor(fx))), j = Math.min(hm.ny - 2, Math.max(0, Math.floor(fy)));
    const u = fx - i, t = fy - j;
    const k00 = j * hm.nx + i, k10 = k00 + 1, k01 = k00 + hm.nx, k11 = k01 + 1;
    if (!(D.known[k00] && D.known[k10] && D.known[k01] && D.known[k11])) return null;
    return D.val[k00] * (1 - u) * (1 - t) + D.val[k10] * u * (1 - t) + D.val[k01] * (1 - u) * t + D.val[k11] * u * t;
  }
  function nearestNode(x, y) {
    const hm = D.hm;
    const i = Math.round((x - hm.x0) / hm.dx), j = Math.round((y - hm.y0) / hm.dy);
    if (i < 0 || j < 0 || i >= hm.nx || j >= hm.ny) return -1;
    return j * hm.nx + i;
  }

  // Diverging: blue (low) – grey – red (high).
  function rgb(t) {
    const mid = isDark() ? [56, 56, 53] : [240, 239, 236];
    const lowP = isDark() ? [92, 156, 245] : [31, 95, 191];
    const highP = isDark() ? [240, 110, 96] : [200, 53, 43];
    const a = Math.max(-1, Math.min(1, t)), pole = a < 0 ? lowP : highP, f = Math.abs(a);
    return mid.map((m, i) => Math.round(m + (pole[i] - m) * f));
  }
  const rgbStr = (t, alpha = 1) => { const c = rgb(t); return `rgba(${c[0]},${c[1]},${c[2]},${alpha})`; };

  // ------------------------------------------------------------ 2D

  const sx = (x) => view2.ox + x * view2.scale;
  const sy = (y) => cv.clientHeight - (view2.oy + y * view2.scale);
  const wx = (px) => (px - view2.ox) / view2.scale;
  const wy = (py) => (cv.clientHeight - py - view2.oy) / view2.scale;

  function fit() {
    if (!D) return;
    const w = cv.clientWidth, h = cv.clientHeight, pad = 40;
    const bw = Math.max(1, D.x1 - D.hm.x0), bh = Math.max(1, D.y1 - D.hm.y0);
    const scale = Math.min((w - 2 * pad) / bw, (h - 2 * pad) / bh);
    view2 = { scale, ox: pad - D.hm.x0 * scale + ((w - 2 * pad) - bw * scale) / 2,
                     oy: pad - D.hm.y0 * scale + ((h - 2 * pad) - bh * scale) / 2 };
    view3 = { yaw: view3.yaw, elev: view3.elev, zoom: 1, panX: 0, panY: 0 };
    draw();
  }

  let heatCache = null;     // offscreen image of the colour field, rebuilt when D changes
  function heatImage() {
    if (heatCache && heatCache.D === D && heatCache.surf === $("mvSurf").value) return heatCache;
    const hm = D.hm, surf = $("mvSurf").value;
    const off = document.createElement("canvas");
    let R = 1;
    if (surf === "smooth") R = Math.max(2, Math.min(24, Math.floor(900 / Math.max(hm.nx, hm.ny))));
    const W = surf === "cells" ? hm.nx : (hm.nx - 1) * R + 1, H = surf === "cells" ? hm.ny : (hm.ny - 1) * R + 1;
    off.width = Math.max(1, W); off.height = Math.max(1, H);
    const c = off.getContext("2d"), img = c.createImageData(off.width, off.height);
    for (let py = 0; py < off.height; py++) for (let px = 0; px < off.width; px++) {
      let v;
      if (surf === "cells") { const k = (off.height - 1 - py) * hm.nx + px; v = D.known[k] ? D.val[k] : null; }
      else v = valueAt(hm.x0 + px / R * hm.dx, hm.y0 + (off.height - 1 - py) / R * hm.dy);
      const o = (py * off.width + px) * 4;
      if (v === null) { img.data[o + 3] = 0; continue; }
      const col = rgb(v / D.span);
      img.data[o] = col[0]; img.data[o + 1] = col[1]; img.data[o + 2] = col[2]; img.data[o + 3] = 255;
    }
    c.putImageData(img, 0, 0);
    heatCache = { D, surf, off, R };
    return heatCache;
  }

  // marching squares over the bilinear field sampled R times per cell
  let contourCache = null;
  function contours(step) {
    if (contourCache && contourCache.D === D && contourCache.step === step) return contourCache.segs;
    const hm = D.hm, R = Math.max(2, Math.min(8, Math.floor(240 / Math.max(hm.nx, hm.ny))));
    const W = (hm.nx - 1) * R + 1, H = (hm.ny - 1) * R + 1;
    const f = new Array(W * H);
    for (let j = 0; j < H; j++) for (let i = 0; i < W; i++) f[j * W + i] = valueAt(hm.x0 + i / R * hm.dx, hm.y0 + j / R * hm.dy);
    const segs = [];   // [x0, y0, x1, y1, level]
    const lvMin = Math.ceil(D.lo / step) * step, lvMax = Math.floor(D.hi / step) * step;
    for (let lv = lvMin; lv <= lvMax + 1e-9; lv += step) {
      for (let j = 0; j < H - 1; j++) for (let i = 0; i < W - 1; i++) {
        const a = f[j * W + i], b = f[j * W + i + 1], c = f[(j + 1) * W + i + 1], d = f[(j + 1) * W + i];
        if (a === null || b === null || c === null || d === null) continue;
        const X = (ii) => hm.x0 + ii / R * hm.dx, Y = (jj) => hm.y0 + jj / R * hm.dy;
        const pts = [];
        const edge = (v0, v1, x0, y0, x1, y1) => {
          if ((v0 < lv) !== (v1 < lv)) { const t = (lv - v0) / (v1 - v0); pts.push([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t]); }
        };
        edge(a, b, X(i), Y(j), X(i + 1), Y(j));
        edge(b, c, X(i + 1), Y(j), X(i + 1), Y(j + 1));
        edge(c, d, X(i + 1), Y(j + 1), X(i), Y(j + 1));
        edge(d, a, X(i), Y(j + 1), X(i), Y(j));
        if (pts.length >= 2) segs.push([pts[0][0], pts[0][1], pts[1][0], pts[1][1], lv]);
        if (pts.length === 4) segs.push([pts[2][0], pts[2][1], pts[3][0], pts[3][1], lv]);
      }
    }
    contourCache = { D, step, segs };
    return segs;
  }
  const contourStep = () => +$("mvContourStep").value > 0 ? +$("mvContourStep").value : niceStep(Math.max(D.hi - D.lo, 2), 10);

  function draw2d(w, h) {
    const hm = D.hm;
    // grid
    const stepMm = view2.scale > 25 ? 1 : view2.scale > 2 ? 10 : 50;
    ctx.strokeStyle = css("--grid"); ctx.lineWidth = 1; ctx.beginPath();
    for (let x = Math.floor(wx(0) / stepMm) * stepMm; x <= wx(w); x += stepMm) { ctx.moveTo(sx(x), 0); ctx.lineTo(sx(x), h); }
    for (let y = Math.floor(wy(h) / stepMm) * stepMm; y <= wy(0); y += stepMm) { ctx.moveTo(0, sy(y)); ctx.lineTo(w, sy(y)); }
    ctx.stroke();
    // colour field
    const surf = $("mvSurf").value;
    if (surf !== "points") {
      const hc = heatImage();
      ctx.imageSmoothingEnabled = surf === "smooth";
      if (surf === "cells") ctx.drawImage(hc.off, sx(hm.x0 - hm.dx / 2), sy(D.y1 + hm.dy / 2), hm.nx * hm.dx * view2.scale, hm.ny * hm.dy * view2.scale);
      else ctx.drawImage(hc.off, sx(hm.x0), sy(D.y1), (D.x1 - hm.x0) * view2.scale, (D.y1 - hm.y0) * view2.scale);
      ctx.imageSmoothingEnabled = true;
    }
    ctx.strokeStyle = css("--muted"); ctx.lineWidth = 1;
    ctx.strokeRect(sx(hm.x0), sy(D.y1), (D.x1 - hm.x0) * view2.scale, (D.y1 - hm.y0) * view2.scale);
    // contours
    if ($("mvContours").checked && hm.nx > 1 && hm.ny > 1) {
      const step = contourStep();
      ctx.strokeStyle = isDark() ? "rgba(255,255,255,.45)" : "rgba(0,0,0,.40)";
      for (const zero of [false, true]) {
        ctx.beginPath();
        for (const s of contours(step)) if ((Math.abs(s[4]) < 1e-9) === zero) { ctx.moveTo(sx(s[0]), sy(s[1])); ctx.lineTo(sx(s[2]), sy(s[3])); }
        ctx.lineWidth = zero ? 2 : 0.8; ctx.stroke();
      }
    }
    // toolpath
    if ($("mvPath").checked && program) {
      ctx.beginPath();
      for (const s of program.segments) if (s[4] === 0) { ctx.moveTo(sx(s[0]), sy(s[1])); ctx.lineTo(sx(s[2]), sy(s[3])); }
      ctx.strokeStyle = isDark() ? "rgba(255,255,255,.35)" : "rgba(30,34,41,.35)"; ctx.lineWidth = 1; ctx.stroke();
    }
    // points and values
    const showLabels = $("mvLabels").checked && view2.scale * Math.min(hm.dx, hm.dy) > 38;
    ctx.font = "10px Consolas, monospace"; ctx.textAlign = "left"; ctx.textBaseline = "bottom";
    for (let k = 0; k < D.N; k++) {
      const px = hm.sx ? hm.sx[k] : D.nodeX(k), py = hm.sy ? hm.sy[k] : D.nodeY(k);
      if ($("mvPoints").checked || surf === "points") {
        if (hm.probed[k]) {
          const r = surf === "points" ? 5 : 2.5;
          ctx.fillStyle = surf === "points" ? rgbStr(D.val[k] / D.span) : css("--text");
          ctx.beginPath(); ctx.arc(sx(px), sy(py), r, 0, 7); ctx.fill();
          if (surf === "points") { ctx.strokeStyle = css("--text"); ctx.lineWidth = 0.8; ctx.stroke(); }
        } else if (D.known[k]) {
          ctx.strokeStyle = css("--muted"); ctx.lineWidth = 1;
          ctx.beginPath(); ctx.arc(sx(D.nodeX(k)), sy(D.nodeY(k)), 2, 0, 7); ctx.stroke();
        }
      }
      if (showLabels && D.known[k]) {
        ctx.fillStyle = hm.probed[k] ? css("--text") : css("--muted");
        ctx.fillText(D.val[k].toFixed(0), sx(px) + 4, sy(py) - 3);
      }
    }
    for (const s of hm.suspects || []) {
      ctx.strokeStyle = css("--bad"); ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(sx(s.x), sy(s.y), 8, 0, 7); ctx.stroke();
    }
    // Z0 reference
    if (!D.detilt) {
      const rx = sx(hm.ref_x), ry = sy(hm.ref_y);
      ctx.strokeStyle = css("--text"); ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(rx - 7, ry - 7); ctx.lineTo(rx + 7, ry + 7); ctx.moveTo(rx - 7, ry + 7); ctx.lineTo(rx + 7, ry - 7); ctx.stroke();
      ctx.fillStyle = css("--text"); ctx.fillText("Z0", rx + 8, ry - 6);
    }
    // section lines
    if (pin) {
      ctx.setLineDash([5, 4]); ctx.strokeStyle = css("--accent"); ctx.lineWidth = 1.2; ctx.beginPath();
      ctx.moveTo(sx(hm.x0), sy(pin[1])); ctx.lineTo(sx(D.x1), sy(pin[1]));
      ctx.moveTo(sx(pin[0]), sy(hm.y0)); ctx.lineTo(sx(pin[0]), sy(D.y1));
      ctx.stroke(); ctx.setLineDash([]);
    }
    // tool
    if (st && st.state !== "disconnected") {
      const x = sx(st.wpos[0]), y = sy(st.wpos[1]);
      ctx.strokeStyle = css("--tool"); ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x, y, 6, 0, 7); ctx.stroke();
    }
  }

  // ------------------------------------------------------------ 3D

  function zScale() {
    // automatic: the full colour span stands 20 % of the board's larger side
    const size = Math.max(D.x1 - D.hm.x0, D.y1 - D.hm.y0, 1);
    return 0.2 * size / (D.span / 1000) * Math.pow(2, +$("mvEx").value);
  }
  function projector(w, h) {
    const hm = D.hm, cx = (hm.x0 + D.x1) / 2, cy = (hm.y0 + D.y1) / 2;
    const yaw = view3.yaw * Math.PI / 180, el = view3.elev * Math.PI / 180;
    const cyw = Math.cos(yaw), syw = Math.sin(yaw), ce = Math.cos(el), se = Math.sin(el);
    const size = Math.max(D.x1 - hm.x0, D.y1 - hm.y0, 1);
    const s = Math.min(w, h) / size * 0.75 * view3.zoom, zs = zScale();
    return (x, y, vUm) => {
      const X = x - cx, Y = y - cy, Z = (vUm / 1000) * zs;
      const xr = X * cyw - Y * syw, yr = X * syw + Y * cyw;
      const up = yr * se + Z * ce, depth = yr * ce - Z * se;
      return [w / 2 + view3.panX + xr * s, h / 2 + view3.panY - up * s, depth];
    };
  }

  function draw3d(w, h) {
    const hm = D.hm, P = projector(w, h);
    const R = Math.max(1, Math.min(6, Math.floor(60 / Math.max(hm.nx - 1, hm.ny - 1, 1))));
    const NX = (hm.nx - 1) * R + 1, NY = (hm.ny - 1) * R + 1;
    const gx = (i) => hm.x0 + i / R * hm.dx, gy = (j) => hm.y0 + j / R * hm.dy;
    const V = [], Q = [];
    for (let j = 0; j < NY; j++) for (let i = 0; i < NX; i++) {
      const v = valueAt(gx(i), gy(j));
      V.push(v === null ? null : { v, p: P(gx(i), gy(j), v) });
    }
    // base outline at the lowest level, for depth
    const base = Math.min(D.lo, -D.span);
    const corners = [[hm.x0, hm.y0], [D.x1, hm.y0], [D.x1, D.y1], [hm.x0, D.y1]].map(([x, y]) => P(x, y, base));
    ctx.strokeStyle = css("--grid"); ctx.lineWidth = 1; ctx.beginPath();
    corners.forEach((c, i) => i ? ctx.lineTo(c[0], c[1]) : ctx.moveTo(c[0], c[1])); ctx.closePath(); ctx.stroke();
    for (let j = 0; j < NY - 1; j++) for (let i = 0; i < NX - 1; i++) {
      const a = V[j * NX + i], b = V[j * NX + i + 1], c = V[(j + 1) * NX + i + 1], d = V[(j + 1) * NX + i];
      if (!a || !b || !c || !d) continue;
      // shade by slope: brighter facing the light at the upper left
      const zs = zScale() / 1000;
      const nx_ = -((b.v - a.v) + (c.v - d.v)) / 2 * zs / (hm.dx / R), ny_ = -((d.v - a.v) + (c.v - b.v)) / 2 * zs / (hm.dy / R);
      const nl = Math.hypot(nx_, ny_, 1), shade = 0.75 + 0.25 * ((-0.5 * nx_ + 0.5 * ny_ + 0.7) / nl);
      Q.push({ depth: (a.p[2] + b.p[2] + c.p[2] + d.p[2]) / 4, pts: [a.p, b.p, c.p, d.p], t: (a.v + b.v + c.v + d.v) / 4 / D.span, shade });
    }
    Q.sort((p, q) => q.depth - p.depth);
    const grid = Q.length < 2500;
    for (const q of Q) {
      const c = rgb(q.t).map(x => Math.round(Math.min(255, x * q.shade)));
      ctx.fillStyle = `rgb(${c[0]},${c[1]},${c[2]})`;
      ctx.beginPath(); q.pts.forEach((p, i) => i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])); ctx.closePath(); ctx.fill();
      ctx.strokeStyle = grid ? (isDark() ? "rgba(0,0,0,.25)" : "rgba(255,255,255,.35)") : ctx.fillStyle;
      ctx.lineWidth = 0.6; ctx.stroke();
    }
    if ($("mvPoints").checked) {
      ctx.fillStyle = css("--text");
      for (let k = 0; k < D.N; k++) if (hm.probed[k]) {
        const p = P(D.nodeX(k), D.nodeY(k), D.val[k]);
        ctx.beginPath(); ctx.arc(p[0], p[1], 2, 0, 7); ctx.fill();
      }
    }
    // axis labels at the base corners
    ctx.fillStyle = css("--muted"); ctx.font = "11px Segoe UI, system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    const lab = (x, y, t) => { const p = P(x, y, base); ctx.fillText(t, p[0], p[1] + 12); };
    lab(hm.x0, hm.y0, `${fmt(hm.x0, 0)}, ${fmt(hm.y0, 0)}`);
    lab(D.x1, hm.y0, `X ${fmt(D.x1, 0)}`);
    lab(hm.x0, D.y1, `Y ${fmt(D.y1, 0)}`);
    ctx.textAlign = "left";
    ctx.fillText(`height × ${Math.round(zScale())}  ·  drag to turn, Shift+drag to move, wheel to zoom`, 10, h - 12);
  }

  // ------------------------------------------------------------ main draw

  function draw() {
    if (cv.offsetParent === null) return;
    const r = cv.getBoundingClientRect(), dpr = devicePixelRatio || 1;
    cv.width = Math.max(1, Math.round(r.width * dpr)); cv.height = Math.max(1, Math.round(r.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const w = r.width, h = r.height;
    ctx.clearRect(0, 0, w, h);
    if (!D) {
      ctx.fillStyle = css("--muted"); ctx.font = "14px Segoe UI, system-ui, sans-serif"; ctx.textAlign = "center";
      ctx.fillText("No height map. Probe one on the Control tab, or load a CSV there.", w / 2, h / 2);
      $("mvLegend").innerHTML = "";
      return;
    }
    if (!view2) { fit(); return; }
    if (mode === "2d") draw2d(w, h); else draw3d(w, h);
    $("mvLegend").innerHTML =
      `<span>${-D.span} µm</span><i style="background:linear-gradient(90deg,${rgbStr(-1)},${rgbStr(0)},${rgbStr(1)})"></i><span>+${D.span} µm</span>` +
      ($("mvContours").checked && mode === "2d" ? `<span>· contours ${contourStep()} µm</span>` : "");
    drawProfiles();
  }

  // ------------------------------------------------------------ sections

  function drawProfile(canvas, along, hoverPos) {
    const r = canvas.getBoundingClientRect(), dpr = devicePixelRatio || 1;
    if (!r.width) return;
    canvas.width = Math.round(r.width * dpr); canvas.height = Math.round(r.height * dpr);
    const c = canvas.getContext("2d"); c.setTransform(dpr, 0, 0, dpr, 0, 0);
    const w = r.width, h = r.height; c.clearRect(0, 0, w, h);
    if (!D || !pin) return;
    const hm = D.hm, ml = 42, mr = 8, mt = 8, mb = 20;
    const a0 = along === "x" ? hm.x0 : hm.y0, a1 = along === "x" ? D.x1 : D.y1;
    const fixed = along === "x" ? pin[1] : pin[0];
    const n = 240, pts = [];
    for (let s = 0; s <= n; s++) {
      const a = a0 + (a1 - a0) * s / n;
      pts.push([a, along === "x" ? valueAt(a, fixed) : valueAt(fixed, a)]);
    }
    // the nodes of the nearest grid line, drawn as points
    const nodes = [];
    if (along === "x") { const j = Math.round((fixed - hm.y0) / hm.dy); for (let i = 0; i < hm.nx; i++) { const k = j * hm.nx + i; if (D.known[k]) nodes.push([D.nodeX(k), D.val[k], hm.probed[k]]); } }
    else { const i = Math.round((fixed - hm.x0) / hm.dx); for (let j = 0; j < hm.ny; j++) { const k = j * hm.nx + i; if (D.known[k]) nodes.push([D.nodeY(k), D.val[k], hm.probed[k]]); } }
    const vs = pts.map(p => p[1]).filter(v => v !== null).concat(nodes.map(p => p[1]), [0]);
    let lo = Math.min(...vs), hi = Math.max(...vs);
    const step = niceStep(Math.max(hi - lo, 4), 4);
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    if (hi - lo < step) hi = lo + step;
    const X = (a) => ml + (a - a0) / Math.max(1e-9, a1 - a0) * (w - ml - mr);
    const Y = (v) => mt + (hi - v) / (hi - lo) * (h - mt - mb);
    c.font = "10px Segoe UI, system-ui, sans-serif"; c.fillStyle = css("--muted");
    c.strokeStyle = css("--grid"); c.lineWidth = 1;
    c.textAlign = "right"; c.textBaseline = "middle";
    for (let v = lo; v <= hi + 1e-9; v += step) {
      c.beginPath(); c.moveTo(ml, Y(v)); c.lineTo(w - mr, Y(v)); c.stroke();
      c.fillText(`${+v.toFixed(1)}`, ml - 4, Y(v));
    }
    c.strokeStyle = css("--muted"); c.beginPath(); c.moveTo(ml, Y(0)); c.lineTo(w - mr, Y(0)); c.stroke();
    c.textAlign = "center"; c.textBaseline = "top";
    const ast = niceStep(a1 - a0, 5);
    for (let a = Math.ceil(a0 / ast) * ast; a <= a1 + 1e-9; a += ast) c.fillText(`${+a.toFixed(1)}`, X(a), h - mb + 4);
    c.save(); c.translate(10, (h - mb) / 2); c.rotate(-Math.PI / 2); c.textAlign = "center"; c.fillText("µm", 0, 0); c.restore();
    // curve
    c.strokeStyle = css("--accent"); c.lineWidth = 2; c.beginPath();
    let pen = false;
    for (const [a, v] of pts) { if (v === null) { pen = false; continue; } pen ? c.lineTo(X(a), Y(v)) : c.moveTo(X(a), Y(v)); pen = true; }
    c.stroke();
    for (const [a, v, probed] of nodes) {
      c.beginPath(); c.arc(X(a), Y(v), 4, 0, 7);
      c.fillStyle = probed ? css("--text") : css("--panel"); c.fill();
      c.strokeStyle = css("--panel"); c.lineWidth = 2; c.stroke();
      if (!probed) { c.strokeStyle = css("--muted"); c.lineWidth = 1; c.stroke(); }
    }
    // hover crosshair and value
    if (hoverPos !== null && hoverPos >= a0 && hoverPos <= a1) {
      const v = along === "x" ? valueAt(hoverPos, fixed) : valueAt(fixed, hoverPos);
      c.strokeStyle = css("--muted"); c.lineWidth = 1; c.setLineDash([3, 3]);
      c.beginPath(); c.moveTo(X(hoverPos), mt); c.lineTo(X(hoverPos), h - mb); c.stroke(); c.setLineDash([]);
      if (v !== null) {
        const txt = `${along.toUpperCase()} ${hoverPos.toFixed(2)}: ${v.toFixed(1)} µm`;
        c.font = "11px Segoe UI, system-ui, sans-serif";
        const tw = c.measureText(txt).width + 10, tx = Math.min(w - mr - tw, Math.max(ml, X(hoverPos) + 6));
        c.fillStyle = css("--panel"); c.strokeStyle = css("--line");
        c.fillRect(tx, mt, tw, 18); c.strokeRect(tx + .5, mt + .5, tw, 18);
        c.fillStyle = css("--text"); c.textAlign = "left"; c.textBaseline = "middle"; c.fillText(txt, tx + 5, mt + 9);
        c.beginPath(); c.arc(X(hoverPos), Y(v), 3.5, 0, 7); c.fillStyle = css("--accent"); c.fill();
      }
    }
  }
  const profHover = { x: null, y: null };
  function drawProfiles() {
    $("mvPxLabel").textContent = D && pin ? `at Y ${pin[1].toFixed(2)}` : "";
    $("mvPyLabel").textContent = D && pin ? `at X ${pin[0].toFixed(2)}` : "";
    drawProfile($("mvProfX"), "x", profHover.x ?? (hover && mode === "2d" ? hover[0] : null));
    drawProfile($("mvProfY"), "y", profHover.y ?? (hover && mode === "2d" ? hover[1] : null));
  }
  for (const [id, ax] of [["mvProfX", "x"], ["mvProfY", "y"]]) {
    const c = $(id);
    c.addEventListener("pointermove", (e) => {
      if (!D) return;
      const r = c.getBoundingClientRect(), a0 = ax === "x" ? D.hm.x0 : D.hm.y0, a1 = ax === "x" ? D.x1 : D.y1;
      profHover[ax] = a0 + (e.clientX - r.left - 42) / (r.width - 50) * (a1 - a0);
      drawProfiles();
    });
    c.addEventListener("pointerleave", () => { profHover[ax] = null; drawProfiles(); });
  }

  // ------------------------------------------------------------ statistics

  function stats() {
    if (!D) {
      $("mvStats").innerHTML = '<span class="muted">No height map</span>'; $("mvRel").textContent = "";
      $("mvSuspects").innerHTML = '<span class="muted">none</span>'; drawHist(); return;
    }
    const hm = D.hm, kv = D.kv, n = kv.length;
    const mean = kv.reduce((a, b) => a + b, 0) / Math.max(1, n);
    const sd = Math.sqrt(kv.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, n));
    const probed = hm.probed.filter(Boolean).length;
    const um = (v) => `${v.toFixed(1)} µm`;
    $("mvRel").textContent = D.detilt ? "µm from the best-fit plane" : "µm from Z0";
    let res = null;
    if (D.plane) {
      const r = [];
      for (let k = 0; k < D.N; k++) if (D.known[k]) r.push(1000 * (hm.z[k] - (D.plane.a + D.plane.b * D.nodeX(k) + D.plane.c * D.nodeY(k))));
      res = { rms: Math.sqrt(r.reduce((a, b) => a + b * b, 0) / r.length), max: Math.max(...r.map(Math.abs)), pv: Math.max(...r) - Math.min(...r) };
    }
    const rows = [
      ["source", hm.source],
      ["grid", `${hm.nx} × ${hm.ny} nodes, ${fmt(hm.dx, 2)} × ${fmt(hm.dy, 2)} mm`],
      ["area", `X ${fmt(hm.x0, 1)}…${fmt(D.x1, 1)}, Y ${fmt(hm.y0, 1)}…${fmt(D.y1, 1)}`],
      ["points", `${probed} probed` + (n > probed ? `, ${n - probed} filled in` : "") + (n < D.N ? `, ${D.N - n} missing` : "")],
      ["Z0 at", `X ${fmt(hm.ref_x, 2)} Y ${fmt(hm.ref_y, 2)}`],
      ["lowest", um(D.lo)], ["highest", um(D.hi)], ["range", um(D.hi - D.lo)],
      ["mean", um(mean)], ["std dev", um(sd)],
    ];
    if (D.plane) rows.push(
      ["tilt X", `${(D.plane.b * 100 * 1000).toFixed(1)} µm per 100 mm`],
      ["tilt Y", `${(D.plane.c * 100 * 1000).toFixed(1)} µm per 100 mm`],
      ["warp", `${res.pv.toFixed(1)} µm peak to valley after tilt, rms ${res.rms.toFixed(1)}`]);
    $("mvStats").innerHTML = rows.map(([k, v]) => `<b>${k}</b><span>${v}</span>`).join("");
    const sus = hm.suspects || [];
    $("mvSuspects").innerHTML = sus.length
      ? sus.map(s => `<b>X ${fmt(s.x, 2)} Y ${fmt(s.y, 2)}</b><span>${((s.z - s.neighbours) * 1000).toFixed(0)} µm off its neighbours <button data-drop="${s.i},${s.j}">discard</button></span>`).join("")
      : '<span class="muted">none</span>';
    for (const b of $("mvSuspects").querySelectorAll("[data-drop]")) {
      const [i, j] = b.dataset.drop.split(",").map(Number);
      b.onclick = () => post("map/drop", { i, j });
    }
    drawHist();
  }

  function drawHist() {
    const canvas = $("mvHist"), r = canvas.getBoundingClientRect(), dpr = devicePixelRatio || 1;
    if (!r.width) return;
    canvas.width = Math.round(r.width * dpr); canvas.height = Math.round(r.height * dpr);
    const c = canvas.getContext("2d"); c.setTransform(dpr, 0, 0, dpr, 0, 0);
    const w = r.width, h = r.height; c.clearRect(0, 0, w, h);
    if (!D || !D.kv.length) return;
    const nb = 20, lo = D.lo, hi = Math.max(D.hi, lo + 1e-6), bins = new Array(nb).fill(0);
    for (const v of D.kv) bins[Math.min(nb - 1, Math.floor((v - lo) / (hi - lo) * nb))]++;
    const top = Math.max(...bins), bw = w / nb, mb = 14;
    bins.forEach((b, i) => {
      if (!b) return;
      const bh = b / top * (h - mb - 4), x = i * bw;
      c.fillStyle = rgbStr((lo + (i + 0.5) * (hi - lo) / nb) / D.span);
      c.beginPath(); c.roundRect ? c.roundRect(x + 1, h - mb - bh, bw - 2, bh, [3, 3, 0, 0]) : c.rect(x + 1, h - mb - bh, bw - 2, bh); c.fill();
    });
    c.fillStyle = css("--muted"); c.font = "10px Segoe UI, system-ui, sans-serif"; c.textBaseline = "bottom";
    c.textAlign = "left"; c.fillText(`${lo.toFixed(0)} µm`, 0, h);
    c.textAlign = "right"; c.fillText(`${hi.toFixed(0)} µm`, w, h);
    c.textAlign = "center"; c.fillText(`${D.kv.length} nodes`, w / 2, h);
  }

  // ------------------------------------------------------------ interaction

  cv.addEventListener("pointerdown", (e) => {
    drag = { x: e.clientX, y: e.clientY, v2: view2 && { ...view2 }, v3: { ...view3 }, shift: e.shiftKey };
    cv.setPointerCapture(e.pointerId); cv.style.cursor = "grabbing";
  });
  cv.addEventListener("pointermove", (e) => {
    if (!D) return;
    const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
    if (drag) {
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (mode === "2d") { view2.ox = drag.v2.ox + dx; view2.oy = drag.v2.oy - dy; }
      else if (drag.shift) { view3.panX = drag.v3.panX + dx; view3.panY = drag.v3.panY + dy; }
      else { view3.yaw = drag.v3.yaw + dx * 0.4; view3.elev = Math.max(5, Math.min(90, drag.v3.elev + dy * 0.3)); }
      draw(); return;
    }
    if (mode !== "2d") { $("mvCursor").textContent = ""; return; }
    const x = wx(px), y = wy(py), v = valueAt(x, y), k = nearestNode(x, y);
    hover = [x, y];
    let txt = `X ${fmt(x, 2)}  Y ${fmt(y, 2)}`;
    if (v !== null) txt += `  ${v.toFixed(1)} µm`;
    if (k >= 0 && D.known[k] && Math.hypot(D.nodeX(k) - x, D.nodeY(k) - y) * view2.scale < 10)
      txt += `  ·  node ${k % D.hm.nx},${Math.floor(k / D.hm.nx)}: ${D.val[k].toFixed(1)} µm ${D.hm.probed[k] ? "probed" : "filled in"}`;
    $("mvCursor").textContent = txt;
    drawProfiles();
  });
  cv.addEventListener("pointerleave", () => { hover = null; $("mvCursor").textContent = ""; drawProfiles(); });
  cv.addEventListener("pointerup", (e) => {
    const click = drag && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 4;
    drag = null; cv.style.cursor = "grab";
    if (click && D && mode === "2d") {
      const r = cv.getBoundingClientRect(), x = wx(e.clientX - r.left), y = wy(e.clientY - r.top);
      if (x >= D.hm.x0 && x <= D.x1 && y >= D.hm.y0 && y <= D.y1) { pin = [x, y]; draw(); }
    }
  });
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    if (!D) return;
    const f = e.deltaY < 0 ? 1.2 : 1 / 1.2;
    if (mode === "2d") {
      const r = cv.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top, mx = wx(px), my = wy(py);
      view2.scale *= f; view2.ox = px - mx * view2.scale; view2.oy = cv.clientHeight - py - my * view2.scale;
    } else view3.zoom *= f;
    draw();
  }, { passive: false });

  function rebuild() { derive(); heatCache = contourCache = null; stats(); draw(); }
  $("mvMode").onclick = (e) => {
    const b = e.target.closest("button"); if (!b) return;
    mode = b.dataset.v;
    for (const x of $("mvMode").children) x.classList.toggle("on", x === b);
    $("mvHint").textContent = mode === "2d" ? "Drag to pan, wheel to zoom, click to place the sections." : "Drag to turn, Shift+drag to move, wheel to zoom.";
    savePrefs(); draw();
  };
  for (const id of ["mvSurf", "mvDetilt", "mvContours", "mvLabels", "mvPoints", "mvPath"]) $(id).addEventListener("change", () => { savePrefs(); rebuild(); });
  for (const id of ["mvContourStep", "mvSpan"]) $(id).addEventListener("input", () => { savePrefs(); rebuild(); });
  const showEx = () => { $("mvExVal").textContent = `${Math.pow(2, +$("mvEx").value).toFixed(1)}×`; };
  $("mvEx").addEventListener("input", () => { showEx(); savePrefs(); draw(); });
  $("mvFit").onclick = fit;
  $("mvPng").onclick = () => {
    cv.toBlob((b) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(b);
      a.download = `heightmap_${mode}_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "")}.png`;
      a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    });
  };
  $("mvCsv").onclick = () => $("btnMapSave").click();

  const PREFS = ["mvSurf", "mvDetilt", "mvContours", "mvLabels", "mvPoints", "mvPath", "mvContourStep", "mvSpan", "mvEx"];
  function savePrefs() {
    try {
      localStorage.setItem("isomill.mapview", JSON.stringify({ mode,
        ...Object.fromEntries(PREFS.map(f => [f, $(f).type === "checkbox" ? $(f).checked : $(f).value])) }));
    } catch (e) {}
  }
  try {
    const p = JSON.parse(localStorage.getItem("isomill.mapview") || "null");
    if (p) {
      for (const f of PREFS) if (f in p) { if ($(f).type === "checkbox") $(f).checked = p[f]; else $(f).value = p[f]; }
      if (p.mode) { mode = p.mode; for (const x of $("mvMode").children) x.classList.toggle("on", x.dataset.v === mode); }
    }
  } catch (e) {}
  showEx();

  let lastHm = null;
  dataHooks.push(() => {
    const fresh = heightmap !== lastHm;
    lastHm = heightmap;
    derive(); heatCache = contourCache = null;
    if (fresh) view2 = null;            // a new map: fit it when next drawn
    if (currentTab === "mapview") { stats(); draw(); }
  });
  tabHooks.push((t) => { if (t === "mapview") { derive(); stats(); draw(); } });
  new ResizeObserver(() => { draw(); drawHist(); }).observe(cv);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", rebuild);
})();
