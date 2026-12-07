"use strict";
// Surfacing tab: a flat end mill over one rectangle, zig-zag or rectangular
// spiral. Generates G-code in the browser and loads it as the job.
// Uses $, fmt, api, post, addLog, st, program, heightmap, showTab, tabHooks,
// dataHooks from app.js.

(() => {
  const FIELDS = ["sfX0", "sfY0", "sfW", "sfH", "sfEdge", "sfD", "sfOv", "sfZzDir", "sfFin", "sfSpDir",
                  "sfDepth", "sfMargin", "sfDpp", "sfSafe", "sfFeed", "sfPlunge", "sfRpm"];
  let pattern = "zigzag", result = null;
  const num = (v, n = 3) => { const s = (+v).toFixed(n).replace(/\.?0+$/, ""); return s === "-0" ? "0" : s; };
  const g = (id) => +$(id).value;

  function params() {
    return { x0: g("sfX0"), y0: g("sfY0"), w: g("sfW"), h: g("sfH"), edge: $("sfEdge").value, d: g("sfD"), ov: g("sfOv"),
             pattern, zzDir: $("sfZzDir").value, fin: $("sfFin").checked, spDir: $("sfSpDir").value,
             depth: g("sfDepth"), dpp: g("sfDpp"), safe: g("sfSafe"), feed: g("sfFeed"), plunge: g("sfPlunge"), rpm: g("sfRpm") };
  }

  // Tool-centre path for one depth level, rectangle at the origin; [x, y] pairs.
  function layerPath(p) {
    const r = p.d / 2;
    const off = p.edge === "inside" ? r : p.edge === "over" ? -r : 0;
    const x0 = off, y0 = off, x1 = p.w - off, y1 = p.h - off;
    if (x1 < x0 - 1e-9 || y1 < y0 - 1e-9) throw new Error("The tool is wider than the rectangle.");
    const s = p.d * (1 - p.ov / 100);
    const pts = [];
    let actual = s;                  // rows and loops are spread evenly, so the real step is at most s
    if (p.pattern === "zigzag") {
      const alongX = p.zzDir === "x";
      const [a0, a1, b0, b1] = alongX ? [x0, x1, y0, y1] : [y0, y1, x0, x1];
      const n = Math.ceil((b1 - b0) / s - 1e-9), st = n ? (b1 - b0) / n : 0;
      if (n) actual = st;
      for (let k = 0; k <= n; k++) {
        const b = b0 + k * st, [u, v] = k % 2 ? [a1, a0] : [a0, a1];
        pts.push(alongX ? [u, b] : [b, u], alongX ? [v, b] : [b, v]);
      }
      if (p.fin) {
        // once round the edge, from whichever corner the rows ended on
        const c = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], e = pts[pts.length - 1];
        const i0 = c.findIndex(q => Math.abs(q[0] - e[0]) < 1e-9 && Math.abs(q[1] - e[1]) < 1e-9);
        if (i0 >= 0) for (let k = 1; k <= 4; k++) pts.push(c[(i0 + k) % 4]);
      }
    } else {
      const cw = p.spDir.endsWith("-cw");
      const half = Math.min(x1 - x0, y1 - y0) / 2, n = Math.ceil(half / s - 1e-9), st = n ? half / n : 0;
      if (n) actual = st;
      for (let k = 0; k < n; k++) {
        const ax = x0 + k * st, ay = y0 + k * st, bx = x1 - k * st, by = y1 - k * st;
        pts.push(...(cw ? [[ax, ay], [ax, by], [bx, by], [bx, ay], [ax, ay]]
                        : [[ax, ay], [bx, ay], [bx, by], [ax, by], [ax, ay]]));
      }
      pts.push([x0 + n * st, y0 + n * st], [x1 - n * st, y1 - n * st]);   // the line (or point) left in the middle
      if (p.spDir.startsWith("in")) pts.reverse();
    }
    return { pts: pts.filter((q, i) => i === 0 || Math.hypot(q[0] - pts[i - 1][0], q[1] - pts[i - 1][1]) > 1e-9)
                     .map(([x, y]) => [x + p.x0, y + p.y0]),
             step: actual, box: [x0 + p.x0, y0 + p.y0, x1 + p.x0, y1 + p.y0] };
  }

  function build() {
    const p = params();
    const names = { w: "Width", h: "Height", d: "Diameter", depth: "Total depth", dpp: "Depth per pass", safe: "Safe Z", feed: "Feed", plunge: "Plunge" };
    for (const k of Object.keys(names)) if (!(p[k] > 0)) throw new Error(`${names[k]} must be above 0.`);
    if (!(p.ov >= 0 && p.ov <= 90)) throw new Error("Overlap must be between 0 and 90 %.");
    if (isNaN(p.x0) || isNaN(p.y0)) throw new Error("Enter the start X and Y.");
    if (p.dpp > p.depth) p.dpp = p.depth;
    const L = layerPath(p);
    const nz = Math.ceil(p.depth / p.dpp - 1e-9);
    const zs = Array.from({ length: nz }, (_, i) => -Math.min(p.depth, (i + 1) * p.dpp));
    const desc = p.pattern === "zigzag" ? `zig-zag, rows along ${p.zzDir.toUpperCase()}${p.fin ? ", finishing pass round the edge" : ""}`
                                        : `spiral ${$("sfSpDir").selectedOptions[0].textContent}`;
    const edgeTxt = { inside: "tool stays inside the rectangle", center: "tool centre runs on the edge", over: "tool overhangs the edge by its radius" }[p.edge];
    const out = [
      `(Isomill surfacing: X ${num(p.x0)}..${num(p.x0 + p.w)}, Y ${num(p.y0)}..${num(p.y0 + p.h)}, ${num(p.w)} x ${num(p.h)} mm, ${desc})`,
      `(tool: flat end mill dia ${num(p.d)} mm, overlap ${num(p.ov, 1)} %, stepover ${num(L.step)} mm, ${edgeTxt})`,
      `(Z0 top of the surface; depth ${num(p.depth)} mm in ${nz} pass${nz > 1 ? "es" : ""}: ${zs.map(z => num(z)).join(", ")})`,
      `(feed ${num(p.feed)} mm/min, plunge ${num(p.plunge)} mm/min)`,
      "G21", "G90", `G00 Z${num(p.safe)}`,
    ];
    if (p.rpm > 0) out.push(`S${Math.round(p.rpm)} M03`);
    let cut = 0, rapid = 0;
    const [sx, sy] = L.pts[0], end = L.pts[L.pts.length - 1];
    for (let i = 1; i < L.pts.length; i++) cut += Math.hypot(L.pts[i][0] - L.pts[i - 1][0], L.pts[i][1] - L.pts[i - 1][1]);
    for (const z of zs) {
      out.push(`G00 X${num(sx)} Y${num(sy)}`, `G01 Z${num(z)} F${num(p.plunge)}`, `G01 F${num(p.feed)}`);
      for (const [x, y] of L.pts.slice(1)) out.push(`G01 X${num(x)} Y${num(y)}`);
      out.push(`G00 Z${num(p.safe)}`);
      rapid += p.safe - z + Math.hypot(end[0] - sx, end[1] - sy);
    }
    if (p.rpm > 0) out.push("M05");
    out.push("M30");
    const maxFeed = (st && st.max_feed) || 170;
    const minutes = nz * cut / Math.min(p.feed, maxFeed) + nz * p.dpp / Math.min(p.plunge, maxFeed) + rapid / maxFeed;
    return { p, L, zs, code: out.join("\n") + "\n", stats: { cut: cut * nz, minutes, lines: out.length, maxFeed } };
  }

  const fileName = () => `surface_${num(result.p.w)}x${num(result.p.h)}_d${num(result.p.d)}_${result.p.pattern}.nc`;

  // ---------------------------------------------------------------- preview

  const cv = $("sfView"), ctx = cv.getContext("2d");
  function draw() {
    if (cv.offsetParent === null) return;          // tab hidden
    const r = cv.getBoundingClientRect(), dpr = devicePixelRatio || 1;
    cv.width = Math.max(1, Math.round(r.width * dpr)); cv.height = Math.max(1, Math.round(r.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, r.width, r.height);
    if (!result) return;
    const { p, L } = result, rad = p.d / 2;
    // the rectangle, the tool's reach and the work origin all stay in view
    const bx0 = Math.min(0, p.x0, L.box[0] - rad), by0 = Math.min(0, p.y0, L.box[1] - rad);
    const bx1 = Math.max(0, p.x0 + p.w, L.box[2] + rad), by1 = Math.max(0, p.y0 + p.h, L.box[3] + rad);
    const m = 40, s = Math.min((r.width - 2 * m) / (bx1 - bx0), (r.height - 2 * m) / (by1 - by0));
    const ox = (r.width - (bx1 - bx0) * s) / 2 - bx0 * s, oy = (r.height + (by1 - by0) * s) / 2 + by0 * s;
    const X = x => ox + x * s, Y = y => oy - y * s;
    view = { X, Y, s, ox, oy };

    // height map underneath, faint, if it overlaps
    if (heightmap) {
      const hm = heightmap;
      ctx.strokeStyle = css("--muted"); ctx.setLineDash([4, 3]); ctx.lineWidth = 1;
      ctx.strokeRect(X(hm.x0), Y(hm.y0 + hm.dy * (hm.ny - 1)), hm.dx * (hm.nx - 1) * s, hm.dy * (hm.ny - 1) * s);
      ctx.setLineDash([]);
    }
    ctx.fillStyle = css("--grid"); ctx.fillRect(X(p.x0), Y(p.y0 + p.h), p.w * s, p.h * s);
    ctx.strokeStyle = css("--muted"); ctx.lineWidth = 1; ctx.strokeRect(X(p.x0) + .5, Y(p.y0 + p.h) + .5, p.w * s, p.h * s);

    const path = new Path2D();
    L.pts.forEach(([x, y], i) => i ? path.lineTo(X(x), Y(y)) : path.moveTo(X(x), Y(y)));
    ctx.lineCap = ctx.lineJoin = "round";
    ctx.strokeStyle = "rgba(11,107,203,.28)"; ctx.lineWidth = p.d * s; ctx.stroke(path);
    ctx.strokeStyle = css("--text"); ctx.lineWidth = 1; ctx.stroke(path);
    const [sx0, sy0] = L.pts[0];
    ctx.fillStyle = css("--ok"); ctx.beginPath(); ctx.arc(X(sx0), Y(sy0), 5, 0, 7); ctx.fill();

    // work origin
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#c62828"; ctx.beginPath(); ctx.moveTo(X(0), Y(0)); ctx.lineTo(X(0) + 24, Y(0)); ctx.stroke();
    ctx.strokeStyle = "#1f8a4c"; ctx.beginPath(); ctx.moveTo(X(0), Y(0)); ctx.lineTo(X(0), Y(0) - 24); ctx.stroke();
    ctx.fillStyle = css("--muted"); ctx.font = "12px Segoe UI, system-ui, sans-serif";
    ctx.textAlign = "left"; ctx.textBaseline = "top"; ctx.fillText("X0 Y0", X(0) + 4, Y(0) + 4);
    ctx.textAlign = "center"; ctx.textBaseline = "bottom"; ctx.fillText(`${num(p.w)} mm`, X(p.x0 + p.w / 2), Y(p.y0 + p.h) - 4);
    ctx.save(); ctx.translate(X(p.x0 + p.w) + 6, Y(p.y0 + p.h / 2)); ctx.rotate(Math.PI / 2); ctx.fillText(`${num(p.h)} mm`, 0, 0); ctx.restore();
  }
  let view = null;
  cv.addEventListener("pointermove", (e) => {
    if (!view) return;
    const r = cv.getBoundingClientRect();
    $("sfCursor").textContent = `X ${fmt((e.clientX - r.left - view.ox) / view.s, 2)}  Y ${fmt((view.oy - (e.clientY - r.top)) / view.s, 2)}`;
  });

  // ---------------------------------------------------------------- wiring

  function update() {
    $("sfZzRow").hidden = $("sfFinRow").hidden = pattern !== "zigzag";
    $("sfSpRow").hidden = pattern !== "spiral";
    $("sfEdgeHint").textContent = {
      inside: "Cuts exactly the rectangle; the corners stay rounded by the tool radius.",
      center: "Cuts the rectangle plus a radius around it; the corners stay slightly rounded.",
      over: "The tool goes a full radius past the edge, so the whole rectangle, corners included, is cut.",
    }[$("sfEdge").value];
    try {
      result = build();
      const s = result.stats, p = result.p, m = Math.round(s.minutes);
      const warn = [];
      if (p.feed > s.maxFeed) warn.push(`Feed is above the machine maximum (${s.maxFeed} mm/min) and will be capped.`);
      if (heightmap) {
        const hx1 = heightmap.x0 + heightmap.dx * (heightmap.nx - 1), hy1 = heightmap.y0 + heightmap.dy * (heightmap.ny - 1);
        const [a, b, c, d] = result.L.box;
        if (a < heightmap.x0 - 1e-6 || b < heightmap.y0 - 1e-6 || c > hx1 + 1e-6 || d > hy1 + 1e-6)
          warn.push("The cut reaches outside the probed height map (dashed).");
      }
      $("sfErr").innerHTML = warn.join("<br>");
      $("sfStats").innerHTML = [
        ["stepover", num(result.L.step) + " mm (actual)"],
        ["passes", `${result.zs.length} × ${num(p.dpp)} mm`],
        ["cut length", (s.cut / 1000).toFixed(2) + " m"],
        ["time", "about " + (m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`)],
      ].map(r => `<b>${r[0]}</b><span>${r[1]}</span>`).join("");
      $("sfCode").value = result.code;
      $("sfLines").textContent = `${fileName()} · ${s.lines} lines`;
    } catch (e) {
      result = null; $("sfErr").textContent = e.message; $("sfStats").innerHTML = ""; $("sfCode").value = ""; $("sfLines").textContent = "";
    }
    $("sfLoad").disabled = !result || (st && (st.state === "run" || st.state === "hold"));
    draw();
    try {
      localStorage.setItem("isomill.surfacing", JSON.stringify({ pattern,
        ...Object.fromEntries(FIELDS.map(f => [f, $(f).type === "checkbox" ? $(f).checked : $(f).value])) }));
    } catch (e) {}
  }

  $("sfPat").onclick = (e) => {
    const b = e.target.closest("button"); if (!b) return;
    pattern = b.dataset.v;
    for (const x of $("sfPat").children) x.classList.toggle("on", x === b);
    update();
  };
  for (const f of FIELDS) $(f).addEventListener($(f).tagName === "SELECT" || $(f).type === "checkbox" ? "change" : "input", update);

  const say = (level, text) => addLog({ t: Date.now() / 1000, level, text });
  $("sfFromMap").onclick = () => {
    if (!heightmap) { say("error", "surfacing: no height map"); return; }
    const hm = heightmap;
    $("sfX0").value = num(hm.x0, 2); $("sfY0").value = num(hm.y0, 2);
    $("sfW").value = num(hm.dx * (hm.nx - 1), 2); $("sfH").value = num(hm.dy * (hm.ny - 1), 2);
    update();
  };
  $("sfFromJob").onclick = () => {
    const cb = program && program.cut_bounds;
    if (!cb) { say("error", "surfacing: no job with cuts loaded"); return; }
    $("sfX0").value = num(cb[0], 2); $("sfY0").value = num(cb[1], 2);
    $("sfW").value = num(cb[2] - cb[0], 2); $("sfH").value = num(cb[3] - cb[1], 2);
    update();
  };
  $("sfDepthFromMap").onclick = () => {
    if (!heightmap || !heightmap.z.length) { say("error", "surfacing: no height map"); return; }
    const hm = heightmap, ref = interp(hm, hm.ref_x, hm.ref_y);
    // lowest known point inside the rectangle (or anywhere, if none is inside)
    const p = params();
    let lo = Infinity, loAll = Infinity;
    hm.z.forEach((z, k) => {
      if (!(hm.probed[k] || hm.complete)) return;
      const x = hm.x0 + (k % hm.nx) * hm.dx, y = hm.y0 + Math.floor(k / hm.nx) * hm.dy;
      loAll = Math.min(loAll, z);
      if (x >= p.x0 - 1e-6 && x <= p.x0 + p.w + 1e-6 && y >= p.y0 - 1e-6 && y <= p.y0 + p.h + 1e-6) lo = Math.min(lo, z);
    });
    if (!isFinite(lo)) lo = loAll;
    const depth = Math.max(0, ref - lo) + (g("sfMargin") || 0);
    $("sfDepth").value = num(Math.max(0.001, depth), 3);
    say("info", `surfacing: lowest map point ${((lo - ref) * 1000).toFixed(0)} µm from Z0, depth set to ${num(depth, 3)} mm`);
    update();
  };
  $("sfLoad").onclick = async () => {
    if (!result) return;
    const r = await post("job/load", { name: fileName(), text: result.code });
    if (r === undefined) return;
    $("fromLine").value = "";
    if (st && st.map && st.map.applied) say("warn", "surfacing loaded: 'level with the height map' is on; switch it off to cut flat");
    showTab("control");
  };
  $("sfDownload").onclick = () => {
    if (!result) return;
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([result.code], { type: "text/plain" }));
    a.download = fileName(); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $("sfCopy").onclick = async () => {
    if (!result) return;
    try { await navigator.clipboard.writeText(result.code); } catch (e) { $("sfCode").select(); document.execCommand("copy"); }
    $("sfCopy").textContent = "Copied"; setTimeout(() => { $("sfCopy").textContent = "Copy"; }, 1200);
  };
  new ResizeObserver(draw).observe(cv);
  tabHooks.push((t) => { if (t === "surface") update(); });
  dataHooks.push(() => { if (currentTab === "surface") update(); });

  try {
    const saved = JSON.parse(localStorage.getItem("isomill.surfacing") || "null");
    if (saved) {
      for (const f of FIELDS) if (f in saved) { if ($(f).type === "checkbox") $(f).checked = saved[f]; else $(f).value = saved[f]; }
      if (saved.pattern) pattern = saved.pattern;
      for (const x of $("sfPat").children) x.classList.toggle("on", x.dataset.v === pattern);
    }
  } catch (e) {}
  update();
})();
