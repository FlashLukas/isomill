"use strict";
// Isomill browser GUI. Status arrives over a WebSocket ten times a second;
// commands go to the REST API. No external libraries.

const $ = (id) => document.getElementById(id);
const fmt = (v, d = 3) => (v === null || v === undefined || isNaN(v)) ? "—" : Number(v).toFixed(d);
const mins = (s) => s === null || s === undefined ? "—" : (s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round(s % 3600 / 60)} min` : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);

let st = null;            // latest status
let program = null;       // toolpath from /api/job/program
let heightmap = null;     // from /api/map
let mapVersion = -1;
let programName = null;
let jobWasRunning = false;
let fromBeforeClick = null;   // the continue line before a click in the view picked a new one

// ------------------------------------------------------------------ API

async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch("/api/" + path, opts);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const msg = (data && data.detail) ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : r.statusText;
    addLog({ t: Date.now() / 1000, level: "error", text: msg });
    throw new Error(msg);
  }
  return data;
}
const post = (path, body = {}) => api(path, body).catch(() => {});

// ------------------------------------------------------------------ status

function connectWs() {
  const ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onmessage = (e) => update(JSON.parse(e.data));
  ws.onclose = () => { $("state").textContent = "no server"; $("state").className = "badge s-alarm"; setTimeout(connectWs, 1000); };
}

function update(s) {
  st = s;
  const busy = s.op !== null;
  const state = s.state;
  $("state").textContent = s.op ? `${state} · ${s.op}` : state;
  $("state").className = "badge s-" + state;
  $("message").textContent = s.message || "";
  // the readouts are inputs: not overwritten while someone is typing into one
  ["wx", "wy", "wz"].forEach((id, i) => { if (document.activeElement !== $(id)) $(id).value = fmt(s.wpos[i]); });
  for (const id of ["wx", "wy", "wz"]) $(id).readOnly = !(state === "idle" || state === "hold") || busy;
  $("mpos").textContent = s.mpos.map(v => fmt(v, 2)).join(", ");
  $("btnSpindle").classList.toggle("on", s.spindle);
  if (document.activeElement !== $("wcs")) $("wcs").value = s.wcs;
  $("posNote").textContent = s.position_note || "";
  $("wcsTable").innerHTML = Object.entries(s.wcs_offsets).map(([n, o]) =>
    `<b>${n === s.wcs ? "▶ " + n : n}</b><span>X ${fmt(o[0], 2)} Y ${fmt(o[1], 2)} Z ${fmt(o[2], 2)}</span>`).join("") +
    (s.limits ? `<b>limits</b><span>X ${s.limits.x.join("…")} Y ${s.limits.y.join("…")} Z ${s.limits.z.join("…")}</span>`
              : `<b>limits</b><span class="muted">off (Settings)</span>`);
  $("jobLevel").checked = s.map.applied;
  $("jobLevel").disabled = !s.map.exists || state === "run";
  $("jobLevelNote").textContent = !s.map.exists ? "(no map)" : s.map.coverage ? "⚠ " + s.map.coverage : "";

  const connected = state !== "disconnected";
  const idle = state === "idle";
  const holdMotion = state === "hold" && s.hold_allows_motion && !busy;
  const canMove = (idle || holdMotion) && !busy;
  $("btnConnect").disabled = busy || state === "run";
  $("btnDisconnect").disabled = !connected;
  for (const b of document.querySelectorAll("[data-jog], [data-zero]")) b.disabled = !canMove && !(b.dataset.jog && state === "jog");
  const probing = !!(settings && settings.edge_probe_unverified_enabled) && canMove;
  for (const b of document.querySelectorAll("[data-edge], [data-corner], [data-hole]")) b.disabled = !probing;
  $("btnZeroXY").disabled = !(idle || state === "hold");
  $("btnGoZero").disabled = !canMove;
  $("btnGoto").disabled = !canMove;
  $("btnSpindle").disabled = !(idle || state === "hold") || busy;
  $("btnTouchOff").disabled = !canMove;
  $("btnStart").disabled = !(idle && !busy && s.job.loaded);
  $("btnFromLine").disabled = $("btnStart").disabled;
  $("btnGApply").disabled = !(idle || !connected) || busy;
  $("btnPause").disabled = state !== "run";
  $("btnResume").disabled = state !== "hold" || busy;
  $("btnProbeMap").disabled = !(idle && !busy);
  $("btnEdgeZero").disabled = !s.last_edge || !(idle || state === "hold");
  $("btnClearAlarm").disabled = state !== "alarm";
  $("jogArmed").textContent = "Z stops on touch · sideways never stops";

  // job
  const j = s.job;
  $("progressBar").style.width = `${(j.progress || 0) * 100}%`;
  if (j.loaded) {
    const line = j.line >= 0 && program ? program.lines_text[j.line] || "" : "";
    $("jobLine").textContent = j.line >= 0 ? `${j.line + 1}: ${line.trim()}` : j.name;
    $("jobTime").textContent = state === "run" || state === "hold"
      ? `${mins(j.elapsed)} elapsed · ${mins(j.eta)} left` : `about ${mins(j.estimate)}`;
  }
  // A job that stopped part way offers to continue at the line it was on.
  const running = state === "run" || state === "hold";
  if (jobWasRunning && !running && j.loaded && (j.progress || 0) < 1 && j.line >= 0) {
    $("fromLine").value = j.line + 1;
    draw();
  }
  jobWasRunning = running;
  $("feedHint").textContent = `Machine maximum ${s.max_feed} mm/min; faster feeds are capped.`;
  if (s.op_progress && s.op === "height map") {
    const p = s.op_progress;
    $("mapState").textContent = p.phase && p.phase !== "points"
      ? `${p.phase} ${p.done}/${p.total} · ${p.points} probed` : `probing ${p.done}/${p.total}`;
  }

  // touch / edge
  const ct = s.contact_test;
  $("contactInfo").textContent = ct ? (ct.closed ? "closed: touching" : "open: not touching") + " (" + new Date(ct.t * 1000).toLocaleTimeString() + ")" : "";
  $("contactInfo").className = "contact " + (ct ? (ct.closed ? "closed" : "open") : "");
  $("btnContact").disabled = !(state === "idle" || state === "hold" || state === "alarm") || busy;
  if (s.last_touch) $("touchInfo").innerHTML = `<b>last touch</b><span>X ${fmt(s.last_touch.x, 2)} Y ${fmt(s.last_touch.y, 2)} Z ${fmt(s.last_touch.z)} (value ${s.last_touch.value})</span>`;
  const le = s.last_edge;
  if (le && (le.kind || "edge") === "edge") $("edgeInfo").innerHTML = `<b>${le.direction}</b><span>edge at ${le.axis} ${fmt(le.edge)} ± ${fmt(le.uncertainty_mm)}</span>`;
  else if (le && le.kind === "corner") $("edgeInfo").innerHTML = `<b>corner</b><span>${le.corner}: work X0 Y0 set there (± ${fmt(le.uncertainty_mm)})</span>`;
  else if (le && le.kind === "hole") $("edgeInfo").innerHTML = `<b>centre ${le.axes}</b><span>` +
    [["x", "X"], ["y", "Y"]].filter(([k]) => le[k] !== undefined).map(([k, a]) => `${a} width ${fmt(le["width_" + k])} mm`).join(", ") +
    `; tool at the centre</span>`;
  $("btnEdgeZero").disabled = $("btnEdgeZero").disabled || !(le && (le.kind || "edge") === "edge");

  if (j.name !== programName) { programName = j.name; loadProgram(); }
  if (s.map.version !== mapVersion) { mapVersion = s.map.version; loadMap(); refreshProbeFiles(); }
  for (const e of s.log) addLog(e);
  if (!$("port").dataset.filled) fillPorts();
  draw();
}

function addLog(e) {
  const div = document.createElement("div");
  div.className = e.level;
  const t = new Date(e.t * 1000).toLocaleTimeString();
  div.innerHTML = `<time>${t}</time>`;
  div.appendChild(document.createTextNode(e.text));
  const log = $("log");
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.appendChild(div);
  while (log.children.length > 500) log.firstChild.remove();
  if (atBottom) log.scrollTop = log.scrollHeight;
}

async function fillPorts() {
  $("port").dataset.filled = "1";
  const sel = $("port");
  sel.innerHTML = "";
  const opts = [["", "auto (search)"], ["SIM", "simulator"]];
  try { for (const p of await api("ports")) opts.push([p.port, `${p.port} – ${p.description}`]); } catch (e) {}
  for (const [v, t] of opts) { const o = document.createElement("option"); o.value = v; o.textContent = t; sel.appendChild(o); }
  if (st && st.port) sel.value = st.sim ? "SIM" : st.port;
}

// ------------------------------------------------------------------ program and map

async function loadProgram() {
  const p = await api("job/program").catch(() => null);
  if (!p || !p.loaded) { program = null; $("jobInfo").innerHTML = '<span class="muted">No program loaded</span>'; draw(); notifyData(); return; }
  program = p;
  program.lines_text = p.text.split("\n");
  const b = p.bounds, cb = p.cut_bounds;
  let html = `<b>file</b><span>${p.name}</span><b>lines</b><span>${p.lines}</span>`;
  if (cb) html += `<b>cut area</b><span>X ${fmt(cb[0], 1)}…${fmt(cb[2], 1)}, Y ${fmt(cb[1], 1)}…${fmt(cb[3], 1)} (${fmt(cb[2] - cb[0], 1)} × ${fmt(cb[3] - cb[1], 1)} mm)</span>`;
  if (b) html += `<b>Z range</b><span>${fmt(b[2], 2)} … ${fmt(b[5], 2)}</span>`;
  html += `<b>cut length</b><span>${p.cut_length_mm} mm</span><b>time</b><span>about ${mins(p.estimate)}</span>`;
  if (p.tools.length) html += `<b>tools</b><span>${p.tools.map(t => "T" + t).join(", ")} (pauses for each change)</span>`;
  if (p.warning_count) html += `<div class="warnings">${p.warning_count} warnings:<br>${p.warnings.map(w => w.replace(/</g, "&lt;")).join("<br>")}</div>`;
  $("jobInfo").innerHTML = html;
  if (cb && $("mx0").value === "") areaFromJob();
  renderGcode();
  fit();
  notifyData();
}

// ------------------------------------------------------------------ G-code viewer and editor

let gDone = -1, gCur = -1, gFrom = -1;
let hoverLine = -1;            // a line under the mouse in the viewer, drawn in the toolpath view

function renderGcode() {
  const v = $("gview");
  v.innerHTML = "";
  gDone = gCur = gFrom = -1;
  $("gName").textContent = program ? `${program.name} · ${program.lines_text.length} lines` : "no program";
  if (!program) return;
  const frag = document.createDocumentFragment();
  program.lines_text.forEach((t, k) => {
    const d = document.createElement("div");
    const n = document.createElement("i");
    n.textContent = k + 1;
    d.appendChild(n);
    d.appendChild(document.createTextNode(t));
    frag.appendChild(d);
  });
  v.appendChild(frag);
  gMark();
}

// Lines up to `done` are cut, `cur` is running, `from` is where Continue starts.
function gMark() {
  const rows = $("gview").children;
  if (!program || !rows.length) return;
  const running = st && (st.state === "run" || st.state === "hold");
  const from = parseInt($("fromLine").value, 10) - 1;
  const cur = running ? st.job.line : -1;
  const done = running ? st.job.line - 1 : from > 0 ? from - 1 : -1;
  if (done !== gDone) {
    const [a, b] = [Math.min(done, gDone), Math.max(done, gDone)];
    for (let k = Math.max(0, a + 1); k <= b && k < rows.length; k++) rows[k].classList.toggle("done", k <= done);
    gDone = done;
  }
  const one = (old, now, cls) => {
    if (old === now) return now;
    if (old >= 0 && rows[old]) rows[old].classList.remove(cls);
    if (now >= 0 && rows[now]) rows[now].classList.add(cls);
    return now;
  };
  const moved = cur !== gCur, fromMoved = (isNaN(from) ? -1 : from) !== gFrom;
  gCur = one(gCur, cur, "cur");
  gFrom = one(gFrom, isNaN(from) ? -1 : from, "from");
  const show = moved && cur >= 0 ? cur : fromMoved && gFrom >= 0 && !running ? gFrom : -1;
  if (show >= 0 && $("gFollow").checked && rows[show]) {
    const v = $("gview"), r = rows[show];
    if (r.offsetTop < v.scrollTop || r.offsetTop + r.offsetHeight > v.scrollTop + v.clientHeight)
      v.scrollTop = r.offsetTop - v.clientHeight / 3;
  }
}

function gLineAt(e) {
  const row = e.target.closest("#gview > div");
  return row ? Array.prototype.indexOf.call($("gview").children, row) : -1;
}
$("gview").onclick = (e) => {
  const k = gLineAt(e);
  if (k < 0 || !st || st.state !== "idle") return;
  $("fromLine").value = k + 1;
  gMark(); draw();
};
$("gview").onmousemove = (e) => { const k = gLineAt(e); if (k !== hoverLine) { hoverLine = k; draw(); } };
$("gview").onmouseleave = () => { hoverLine = -1; draw(); };

function gEditing(on) {
  $("gview").hidden = on; $("gedit").hidden = !on;
  $("btnGApply").hidden = $("btnGCancel").hidden = !on;
  $("btnGEdit").hidden = $("btnGNew").hidden = on;
  if (on) $("gedit").focus();
}
let gEditName = null;
$("btnGEdit").onclick = () => {
  gEditName = program ? program.name : "untitled.nc";
  $("gedit").value = program ? program.lines_text.join("\n") : "";
  gEditing(true);
};
$("btnGNew").onclick = () => {
  gEditName = "untitled.nc";
  $("gedit").value = "G21 G90\nG0 Z2\n";
  gEditing(true);
};
$("btnGCancel").onclick = () => gEditing(false);
$("btnGApply").onclick = async () => {
  const r = await post("job/load", { name: gEditName, text: $("gedit").value });
  if (r === undefined) return;         // refused (a job is running); the log says why
  $("fromLine").value = "";
  gEditing(false);
  programName = gEditName;
  await loadProgram();
};
$("btnGSave").onclick = () => {
  const editing = !$("gedit").hidden;
  const text = editing ? $("gedit").value : program ? program.lines_text.join("\n") : "";
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
  a.download = (editing ? gEditName : program && program.name) || "untitled.nc";
  a.click();
  URL.revokeObjectURL(a.href);
};
$("gedit").addEventListener("keydown", (e) => {
  if (e.key === "Tab") {             // tab inserts, it does not leave the editor
    e.preventDefault();
    const t = e.target, s = t.selectionStart;
    t.setRangeText("\t", s, t.selectionEnd, "end");
  } else if (e.key === "Enter" && e.ctrlKey) { e.preventDefault(); $("btnGApply").click(); }
});

let probeAll = null;   // union of the cut areas of the job and the extra probing files
async function refreshProbeFiles() {
  probeAll = await api("map/files").catch(() => null);
  const list = probeAll && probeAll.files.length ? probeAll.files.map(f => f.name).join(", ") : "";
  $("probeFileList").textContent = list ? "+ " + list : "";
}
function areaFromJob() {
  const cb = (probeAll && probeAll.cut_bounds_all) || (program && program.cut_bounds);
  if (!cb) return;
  const m = settings ? settings.map_margin : 1;
  $("mx0").value = (cb[0] - m).toFixed(1); $("my0").value = (cb[1] - m).toFixed(1);
  $("mx1").value = (cb[2] + m).toFixed(1); $("my1").value = (cb[3] + m).toFixed(1);
}

async function loadMap() {
  const m = await api("map").catch(() => null);
  heightmap = m && m.exists ? m : null;
  if (!heightmap) { $("mapInfo").innerHTML = ""; $("mapState").textContent = "none"; $("mapApply").checked = false; draw(); notifyData(); return; }
  $("mapApply").checked = heightmap.applied;
  $("mapState").textContent = heightmap.complete ? `${heightmap.nx} × ${heightmap.ny}` : "incomplete";
  const f = heightmap.fit || {};
  let html = `<b>source</b><span>${heightmap.source}</span>`;
  if (f.range_mm !== undefined) {
    html += `<b>range</b><span>${fmt(f.range_mm)} mm</span>`;
    html += `<b>tilt</b><span>X ${fmt(f.tilt_x_mm_per_100)} / Y ${fmt(f.tilt_y_mm_per_100)} mm per 100 mm</span>`;
    html += `<b>warp</b><span>${fmt(f.residual_max_mm)} mm max after removing tilt</span>`;
  }
  const probed = heightmap.probed.filter(Boolean).length;
  const needed = heightmap.needed ? heightmap.needed.filter(Boolean).length : heightmap.probed.length;
  const filled = heightmap.probed.length - probed;
  html += heightmap.complete
    ? `<b>points</b><span>${probed} probed` + (filled ? `, ${filled} without cuts filled in` : "") + `</span>`
    : `<b>points</b><span>${probed} of ${needed} probed</span>`;
  html += `<b>Z0 reference</b><span>X ${fmt(heightmap.ref_x, 2)} Y ${fmt(heightmap.ref_y, 2)}</span>`;
  const sus = heightmap.suspects || [];
  if (sus.length) {
    html += `<div class="suspects">${sus.length} suspect point${sus.length > 1 ? "s" : ""} (far from their neighbours):` +
      sus.map(s => `<div><span>X ${fmt(s.x, 2)} Y ${fmt(s.y, 2)}: ${((s.z - s.neighbours) * 1000).toFixed(0)} µm</span>` +
        `<button data-drop="${s.i},${s.j}">discard</button></div>`).join("") + `</div>`;
  }
  $("mapInfo").innerHTML = html;
  for (const b of $("mapInfo").querySelectorAll("[data-drop]")) {
    const [i, j] = b.dataset.drop.split(",").map(Number);
    b.onclick = () => post("map/drop", { i, j });
  }
  draw();
  notifyData();
}

// ------------------------------------------------------------------ drawing

const canvas = $("view");
const ctx = canvas.getContext("2d");
let view = { scale: 4, ox: 40, oy: 40 };   // screen = ox + x*scale, oy - y*scale (from bottom)
let drag = null;

function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

function resize() {
  const r = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, r.width * dpr); canvas.height = Math.max(1, r.height * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw();
}

const sx = (x) => view.ox + x * view.scale;
const sy = (y) => canvas.clientHeight - (view.oy + y * view.scale);
const wx = (px) => (px - view.ox) / view.scale;
const wy = (py) => (canvas.clientHeight - py - view.oy) / view.scale;

function fit() {
  let b = [0, 0, 10, 10];
  const grow = (x0, y0, x1, y1) => { b = [Math.min(b[0], x0), Math.min(b[1], y0), Math.max(b[2], x1), Math.max(b[3], y1)]; };
  let first = true;
  const take = (x0, y0, x1, y1) => { if (first) { b = [x0, y0, x1, y1]; first = false; } else grow(x0, y0, x1, y1); };
  if (program && program.bounds) take(program.bounds[0], program.bounds[1], program.bounds[3], program.bounds[4]);
  // map cells are drawn half a spacing beyond the outer nodes
  if (heightmap) take(heightmap.x0 - heightmap.dx / 2, heightmap.y0 - heightmap.dy / 2,
                      heightmap.x0 + heightmap.dx * (heightmap.nx - 0.5), heightmap.y0 + heightmap.dy * (heightmap.ny - 0.5));
  if (st) grow(st.wpos[0], st.wpos[1], st.wpos[0], st.wpos[1]);
  grow(0, 0, 0, 0);
  const w = canvas.clientWidth, h = canvas.clientHeight, pad = 30;
  const scale = Math.min((w - 2 * pad) / Math.max(1, b[2] - b[0]), (h - 2 * pad) / Math.max(1, b[3] - b[1]));
  view.scale = scale;
  view.ox = pad - b[0] * scale + ((w - 2 * pad) - (b[2] - b[0]) * scale) / 2;
  view.oy = pad - b[1] * scale + ((h - 2 * pad) - (b[3] - b[1]) * scale) / 2;
  draw();
}

function mapColor(t) {
  // t in [-1, 1]: blue (low) - neutral - red (high)
  const a = Math.min(1, Math.abs(t));
  return t < 0 ? `rgba(40,110,220,${0.15 + 0.55 * a})` : `rgba(220,60,40,${0.15 + 0.55 * a})`;
}

function draw() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  ctx.clearRect(0, 0, w, h);
  // grid every 10 mm (or 1 mm when zoomed in)
  const stepMm = view.scale > 25 ? 1 : view.scale > 2 ? 10 : 50;
  ctx.strokeStyle = css("--grid"); ctx.lineWidth = 1; ctx.beginPath();
  for (let x = Math.floor(wx(0) / stepMm) * stepMm; x <= wx(w); x += stepMm) { ctx.moveTo(sx(x), 0); ctx.lineTo(sx(x), h); }
  for (let y = Math.floor(wy(h) / stepMm) * stepMm; y <= wy(0); y += stepMm) { ctx.moveTo(0, sy(y)); ctx.lineTo(w, sy(y)); }
  ctx.stroke();
  ctx.strokeStyle = css("--path"); ctx.beginPath();
  ctx.moveTo(sx(0), 0); ctx.lineTo(sx(0), h); ctx.moveTo(0, sy(0)); ctx.lineTo(w, sy(0)); ctx.stroke();

  // height map
  if (heightmap && $("showMap").checked) {
    const hm = heightmap;
    const ref = hm.z.length ? interp(hm, hm.ref_x, hm.ref_y) : 0;
    let span = 0;
    hm.z.forEach((z, k) => { if (hm.probed[k]) span = Math.max(span, Math.abs(z - ref)); });
    span = Math.max(span, 0.01);
    for (let j = 0; j < hm.ny; j++) for (let i = 0; i < hm.nx; i++) {
      const k = j * hm.nx + i;
      const x = hm.x0 + i * hm.dx, y = hm.y0 + j * hm.dy;
      const known = hm.probed[k] || hm.complete;      // filled-in nodes have values once probing is done
      if (known) {
        ctx.fillStyle = mapColor((hm.z[k] - ref) / span);
        ctx.fillRect(sx(x - hm.dx / 2), sy(y + hm.dy / 2), hm.dx * view.scale, hm.dy * view.scale);
      }
      // the sample is drawn where it was really probed (on a cut when probing along cuts)
      const px = hm.sx ? hm.sx[k] : x, py = hm.sy ? hm.sy[k] : y;
      if (hm.probed[k] || (hm.needed && hm.needed[k])) {
        ctx.fillStyle = hm.probed[k] ? css("--text") : css("--muted");
        ctx.beginPath(); ctx.arc(sx(px), sy(py), hm.probed[k] ? 2.2 : 1.5, 0, Math.PI * 2); ctx.fill();
      } else {
        ctx.strokeStyle = css("--muted"); ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(sx(x), sy(y), 2, 0, Math.PI * 2); ctx.stroke();
      }
      if (hm.probed[k] && view.scale * hm.dx > 45) {
        ctx.fillStyle = css("--text");
        ctx.font = "10px Consolas, monospace"; ctx.fillText(((hm.z[k] - ref) * 1000).toFixed(0), sx(px) + 3, sy(py) - 3);
      }
    }
    for (const s of hm.suspects || []) {
      ctx.strokeStyle = css("--bad"); ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(sx(s.x), sy(s.y), 7, 0, Math.PI * 2); ctx.stroke();
    }
    $("legend").innerHTML = `<i style="background:linear-gradient(90deg,${mapColor(-1)},${mapColor(0)},${mapColor(1)})"></i> ±${(span * 1000).toFixed(0)} µm`;
  } else $("legend").innerHTML = "";

  // toolpath
  if (program) {
    // While running: what has been cut. When idle with a continue line: what is
    // already cut before it.
    const from = parseInt($("fromLine").value, 10);
    const done = st && (st.state === "run" || st.state === "hold") ? st.job.line : from > 1 ? from - 2 : -1;
    const showR = $("showRapids").checked;
    for (const pass of [0, 1]) {   // rapids first, then cuts
      ctx.beginPath();
      for (const s of program.segments) {
        if (s[4] !== (pass === 0 ? 1 : 0)) continue;
        if (pass === 0 && !showR) continue;
        ctx.moveTo(sx(s[0]), sy(s[1])); ctx.lineTo(sx(s[2]), sy(s[3]));
      }
      ctx.strokeStyle = pass === 0 ? css("--rapid") : css("--path");
      ctx.setLineDash(pass === 0 ? [3, 3] : []);
      ctx.lineWidth = pass === 0 ? 1 : 1.2;
      ctx.stroke();
    }
    ctx.setLineDash([]);
    if (done >= 0) {
      ctx.beginPath();
      for (const s of program.segments) if (s[4] === 0 && s[5] <= done) { ctx.moveTo(sx(s[0]), sy(s[1])); ctx.lineTo(sx(s[2]), sy(s[3])); }
      ctx.strokeStyle = css("--done"); ctx.lineWidth = 2; ctx.stroke();
    }
    if (hoverLine >= 0) {
      ctx.beginPath();
      for (const s of program.segments) if (s[5] === hoverLine) { ctx.moveTo(sx(s[0]), sy(s[1])); ctx.lineTo(sx(s[2]), sy(s[3])); }
      ctx.strokeStyle = css("--warn"); ctx.lineWidth = 3; ctx.stroke();
    }
  }
  gMark();

  // tool
  if (st && st.state !== "disconnected") {
    const x = sx(st.wpos[0]), y = sy(st.wpos[1]);
    ctx.strokeStyle = css("--tool"); ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(x, y, 6, 0, Math.PI * 2); ctx.moveTo(x - 10, y); ctx.lineTo(x + 10, y); ctx.moveTo(x, y - 10); ctx.lineTo(x, y + 10); ctx.stroke();
  }
}

function interp(hm, x, y) {
  let fx = Math.min(Math.max((x - hm.x0) / hm.dx, 0), hm.nx - 1), fy = Math.min(Math.max((y - hm.y0) / hm.dy, 0), hm.ny - 1);
  const i = Math.min(hm.nx - 2, Math.floor(fx)), j = Math.min(hm.ny - 2, Math.floor(fy));
  const u = fx - i, t = fy - j, z = (a, b) => hm.z[b * hm.nx + a];
  return z(i, j) * (1 - u) * (1 - t) + z(i + 1, j) * u * (1 - t) + z(i, j + 1) * (1 - u) * t + z(i + 1, j + 1) * u * t;
}

canvas.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY, ox: view.ox, oy: view.oy }; canvas.setPointerCapture(e.pointerId); canvas.style.cursor = "grabbing"; });
canvas.addEventListener("pointermove", (e) => {
  const r = canvas.getBoundingClientRect();
  $("cursor").textContent = `X ${fmt(wx(e.clientX - r.left), 2)}  Y ${fmt(wy(e.clientY - r.top), 2)}` +
    (heightmap ? `  map ${fmt((interp(heightmap, wx(e.clientX - r.left), wy(e.clientY - r.top)) - interp(heightmap, heightmap.ref_x, heightmap.ref_y)) * 1000, 0)} µm` : "");
  if (!drag) return;
  view.ox = drag.ox + (e.clientX - drag.x); view.oy = drag.oy - (e.clientY - drag.y); draw();
});
canvas.addEventListener("pointerup", (e) => {
  // A click without dragging on a cut picks its line to continue from.
  const click = drag && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 4;
  drag = null; canvas.style.cursor = "grab";
  if (!click || !program || (st && st.state !== "idle")) return;
  const r = canvas.getBoundingClientRect();
  const px = e.clientX - r.left, py = e.clientY - r.top;
  let best = null, bestD = 8;              // pixels
  for (const s of program.segments) {
    if (s[4] !== 0) continue;
    const ax = sx(s[0]), ay = sy(s[1]), bx = sx(s[2]), by = sy(s[3]);
    const L = (bx - ax) ** 2 + (by - ay) ** 2;
    const t = L ? Math.max(0, Math.min(1, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / L)) : 0;
    const d = Math.hypot(px - ax - t * (bx - ax), py - ay - t * (by - ay));
    if (d < bestD) { bestD = d; best = s; }
  }
  if (best && e.detail < 2) {
    fromBeforeClick = $("fromLine").value;
    setTimeout(() => { fromBeforeClick = null; }, 600);
    $("fromLine").value = best[5] + 1; draw();
  }
});
canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  const r = canvas.getBoundingClientRect();
  const px = e.clientX - r.left, py = e.clientY - r.top, mx = wx(px), my = wy(py);
  view.scale *= e.deltaY < 0 ? 1.2 : 1 / 1.2;
  view.ox = px - mx * view.scale; view.oy = canvas.clientHeight - py - my * view.scale; draw();
}, { passive: false });
$("btnFit").onclick = fit;
$("showMap").onchange = draw; $("showRapids").onchange = draw;
new ResizeObserver(resize).observe(canvas);

// ------------------------------------------------------------------ controls

$("btnConnect").onclick = () => post("connect", { port: $("port").value });
$("btnDisconnect").onclick = () => post("disconnect");
$("btnStop").onclick = () => post("stop");
$("btnClearAlarm").onclick = () => post("alarm/clear");
for (const b of document.querySelectorAll("[data-zero]")) b.onclick = () => post("zero", { [b.dataset.zero]: true });
$("btnZeroXY").onclick = () => post("zero", { x: true, y: true });
$("btnGoZero").onclick = () => post("goto-zero");
$("btnSpindle").onclick = () => post("spindle", { on: !(st && st.spindle) });
$("btnTouchOff").onclick = () => post("probe/z");
$("btnContact").onclick = () => post("contact-test");
$("wcs").onchange = () => post("wcs", { name: $("wcs").value });
for (const inp of document.querySelectorAll(".dro-val")) {
  inp.addEventListener("focus", () => { if (!inp.readOnly) inp.select(); });
  inp.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const v = parseFloat(inp.value.replace(",", "."));
      if (!isNaN(v)) post("set-coordinate", { axis: inp.dataset.axis, value: v });
      inp.blur();
    } else if (e.key === "Escape") { inp.blur(); }
  });
}
$("btnMachineZero").onclick = () => {
  if (confirm("Set machine zero X, Y and Z at the current position?\nWork zeros (G54–G59) keep their physical place.")) post("machine-zero", { x: true, y: true, z: true });
};
$("btnMachineZeroXY").onclick = () => {
  if (confirm("Set machine zero X and Y at the current position?")) post("machine-zero", { x: true, y: true });
};
$("jobLevel").onchange = () => post("map/apply", { on: $("jobLevel").checked });

const stepSize = () => parseFloat(document.querySelector('input[name="step"]:checked').value);

// Jog speed: logarithmic slider, 2 … 171 mm/min, remembered in this browser.
const JOG_MIN = 2, JOG_MAX = 171;
const sliderToFeed = (t) => Math.round(JOG_MIN * Math.pow(JOG_MAX / JOG_MIN, t / 100));
const feedToSlider = (f) => Math.round(100 * Math.log(f / JOG_MIN) / Math.log(JOG_MAX / JOG_MIN));
let slowKey = false;
function jogFeed() { const f = sliderToFeed(Number($("jogSpeed").value)); return slowKey ? Math.max(JOG_MIN, Math.round(f / 10)) : f; }
function showJogFeed() { $("jogSpeedVal").textContent = jogFeed(); }
try { const saved = Number(localStorage.getItem("isomill.jogFeed")); if (saved) $("jogSpeed").value = feedToSlider(saved); } catch (e) {}
showJogFeed();

// Every held button or key adds its direction; the sum is the jog direction,
// so X and Y together move diagonally and releasing one key steers back.
const held = new Map();          // source -> [x, y, z]
let jogActive = false;
// Jog requests go out strictly in order, so a stop can never overtake a start.
let jogChain = Promise.resolve();
const jogPost = (path, body) => { jogChain = jogChain.then(() => post(path, body)); return jogChain; };
function jogVector() {
  const v = [0, 0, 0];
  for (const d of held.values()) for (let i = 0; i < 3; i++) v[i] += d[i];
  return v.map(a => Math.sign(a));
}
function jogUpdate() {
  const [x, y, z] = jogVector();
  if (x || y || z) { jogActive = true; jogPost("jog/start", { x, y, z, feed: jogFeed() }); }
  else if (jogActive) { jogActive = false; jogPost("jog/stop"); }
}
function jogPress(source, dir) {
  const step = stepSize();
  if (step > 0) { jogPost("jog/step", { x: dir[0] * step, y: dir[1] * step, z: dir[2] * step, feed: jogFeed() }); return; }
  held.set(source, dir);
  jogUpdate();
}
function jogRelease(source) {
  if (!held.delete(source)) return;
  jogUpdate();
}
function jogReleaseAll() {
  held.clear();
  for (const b of document.querySelectorAll("[data-jog].active")) b.classList.remove("active");
  jogUpdate();
}
for (const b of document.querySelectorAll("[data-jog]")) {
  const dir = b.dataset.jog.split(",").map(Number);
  const up = () => { b.classList.remove("active"); jogRelease(b); };
  b.addEventListener("pointerdown", (e) => {
    e.preventDefault(); b.setPointerCapture(e.pointerId);
    if (stepSize() === 0) b.classList.add("active");
    jogPress(b, dir);
  });
  b.addEventListener("pointerup", up);
  b.addEventListener("pointercancel", up);
  b.addEventListener("lostpointercapture", up);
}
window.addEventListener("blur", jogReleaseAll);

function goTo() {
  const v = (id) => { const s = $(id).value.trim(); return s === "" ? null : Number(s); };
  const t = { x: v("gx"), y: v("gy"), z: v("gz"), machine: $("gMachine").checked };
  if (t.x === null && t.y === null && t.z === null) {
    addLog({ t: Date.now() / 1000, level: "error", text: "go to: enter at least one coordinate" });
    return;
  }
  post("goto", t);
}
$("btnGoto").onclick = goTo;
for (const id of ["gx", "gy", "gz"]) $(id).addEventListener("keydown", (e) => { if (e.key === "Enter" && !$("btnGoto").disabled) goTo(); });
canvas.addEventListener("dblclick", (e) => {
  const r = canvas.getBoundingClientRect();
  if (fromBeforeClick !== null) { $("fromLine").value = fromBeforeClick; fromBeforeClick = null; draw(); }   // undo the first click's pick
  $("gMachine").checked = false;
  $("gx").value = wx(e.clientX - r.left).toFixed(2);
  $("gy").value = wy(e.clientY - r.top).toFixed(2);
});
$("jogSpeed").oninput = () => {
  showJogFeed();
  try { localStorage.setItem("isomill.jogFeed", String(sliderToFeed(Number($("jogSpeed").value)))); } catch (e) {}
  if (held.size) jogUpdate();          // change speed while jogging
};
const keyDirs = { ArrowLeft: [-1, 0, 0], ArrowRight: [1, 0, 0], ArrowUp: [0, 1, 0], ArrowDown: [0, -1, 0], PageUp: [0, 0, 1], PageDown: [0, 0, -1] };
document.addEventListener("keydown", (e) => {
  if (e.key === "Shift" && !slowKey) { slowKey = true; showJogFeed(); if (held.size) jogUpdate(); }
  if (e.target.matches("input:not([type=range]):not([type=radio]), select, textarea") || document.querySelector("dialog[open]")) return;
  if (e.key === "Escape") { jogReleaseAll(); post("stop"); return; }
  if (currentTab !== "control") return;   // the machine is jogged only from the Control tab, where it can be seen
  const d = keyDirs[e.key];
  if (d) { e.preventDefault(); if (!e.repeat) jogPress("key:" + e.key, d); }
});
document.addEventListener("keyup", (e) => {
  if (e.key === "Shift") { slowKey = false; showJogFeed(); if (held.size) jogUpdate(); }
  if (keyDirs[e.key]) jogRelease("key:" + e.key);
});

$("file").onchange = async () => {
  const f = $("file").files[0];
  if (!f) return;
  const text = await f.text();
  $("mx0").value = "";
  $("fromLine").value = "";
  await post("job/load", { name: f.name, text });
  $("file").value = "";
};
$("btnStart").onclick = () => { $("fromLine").value = ""; post("job/start"); };
$("btnFromLine").onclick = () => {
  const n = parseInt($("fromLine").value, 10);
  if (!(n >= 1)) { addLog({ t: Date.now() / 1000, level: "error", text: "enter the line to continue from, or click a cut in the view" }); return; }
  post("job/start", { from_line: n });
};
$("fromLine").oninput = () => draw();
$("btnPause").onclick = () => post("job/pause");
$("btnResume").onclick = () => post("job/resume");
$("override").oninput = () => { $("overrideVal").textContent = $("override").value + "%"; post("override", { percent: Number($("override").value) }); };

$("btnAreaFromJob").onclick = async () => { await refreshProbeFiles(); areaFromJob(); };
$("probeFiles").onchange = async () => {
  for (const f of $("probeFiles").files) await post("map/files/add", { name: f.name, text: await f.text() });
  $("probeFiles").value = "";
  await refreshProbeFiles();
  areaFromJob();
};
$("btnProbeFilesClear").onclick = async () => { await post("map/files/clear"); await refreshProbeFiles(); areaFromJob(); };
$("btnProbeMap").onclick = () => {
  const v = (id) => parseFloat($(id).value);
  if ([v("mx0"), v("my0"), v("mx1"), v("my1")].some(isNaN)) { addLog({ t: Date.now() / 1000, level: "error", text: "enter the probe area first (or load a job and press 'from job')" }); return; }
  post("map/probe", { x0: v("mx0"), y0: v("my0"), x1: v("mx1"), y1: v("my1"), spacing: v("mspacing") || 0, mode: $("mmode").value });
};
$("mapApply").onchange = () => post("map/apply", { on: $("mapApply").checked });
$("btnMapClear").onclick = () => post("map/clear");
$("btnMapSave").onclick = async () => {
  const text = await api("map/csv").catch(() => null);
  if (!text) return;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  a.download = `heightmap_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "")}.csv`;
  a.click();
};
$("mapFile").onchange = async () => {
  const f = $("mapFile").files[0];
  if (!f) return;
  await post("map/load", { text: await f.text() });
  $("mapFile").value = "";
};
const searchLimit = () => Number($("searchMax").value) || 0;
for (const b of document.querySelectorAll("[data-edge]")) b.onclick = () => post("probe/edge", { direction: b.dataset.edge, max_mm: searchLimit() });
for (const b of document.querySelectorAll("[data-corner]")) b.onclick = () => post("probe/corner", { corner: b.dataset.corner, max_mm: searchLimit() });
for (const b of document.querySelectorAll("[data-hole]")) b.onclick = () =>
  post("probe/hole", { axes: b.dataset.hole, set: $("holeSet").checked, x: Number($("holeX").value) || 0, y: Number($("holeY").value) || 0, max_mm: searchLimit() });
$("btnEdgeZero").onclick = () => post("probe/edge/zero");

// ------------------------------------------------------------------ settings

let settings = null;
const settingHelp = {
  port: "serial port, empty = search", steps_per_mm_x: "steps per mm X", steps_per_mm_y: "steps per mm Y", steps_per_mm_z: "steps per mm Z",
  tick_ms: "tick period ms (measured 19.7)", accel: "acceleration, steps/tick²", corner_speed: "corner speed, steps/tick",
  setting_byte: "0x7F keep-alive value", jog_feed: "jog feed mm/min", jog_armed: "jogs stop on touch",
  jog_side_check_feed: "sideways jogs at or below this mm/min dip-check contact (0 = off)",
  edge_probe_unverified_enabled: "edge, corner and hole probing enabled",
  corner_inset: "corner: probe this far along each edge (mm)", corner_lift: "corner: travel this far above probing depth (mm)",
  hole_max_diameter: "hole: search up to this diameter (mm)",
  map_coarse_spacing: "adaptive map: coarse spacing (mm)", map_tolerance: "adaptive map: refine if off by more than (mm)",
  safe_z: "safe Z mm", lift_on_stop: "lift after stop mm", spindle_spinup_s: "spindle spin-up s",
  skip_first_tool_change: "skip an M6 before the first cut",
  probe_fast: "touch-off fast, steps/tick", probe_slow: "touch-off slow, steps/tick", probe_max_travel: "probe max travel mm",
  probe_retract: "touch-off retract mm", probe_plate: "touch plate thickness mm",
  map_spacing: "map spacing mm", map_margin: "map margin mm", map_clearance: "map lift between points mm",
  map_max_depth: "map max depth below last point mm", map_speed: "map probe speed, steps/tick", map_sets_z0: "map sets Z0 at first point",
  level_segment: "levelling segment mm", arc_tolerance: "arc tolerance mm", edge_tool_diameter: "edge probe tool diameter mm",
  edge_max_travel: "edge probe max travel mm",
  restore_position: "restore machine position on connect", limits_enabled: "soft limits on",
  limit_x_min: "limit X min (machine mm)", limit_x_max: "limit X max", limit_y_min: "limit Y min",
  limit_y_max: "limit Y max", limit_z_min: "limit Z min", limit_z_max: "limit Z max",
};
async function loadSettings() {
  settings = await api("settings").catch(() => null);
  if (settings && !$("mspacing").value) $("mspacing").value = settings.map_spacing;
  if (settings && !$("searchMax").value) $("searchMax").value = settings.edge_max_travel;
}
$("btnSettings").onclick = async () => {
  await loadSettings();
  const box = $("settingsFields");
  box.innerHTML = "";
  for (const [k, v] of Object.entries(settings)) {
    const l = document.createElement("label");
    l.textContent = settingHelp[k] || k;
    const i = document.createElement("input");
    i.name = k;
    if (typeof v === "boolean") { i.type = "checkbox"; i.checked = v; } else { i.type = typeof v === "number" ? "number" : "text"; i.value = v; i.step = "any"; }
    l.appendChild(i); box.appendChild(l);
  }
  $("settings").showModal();
};
$("btnSaveSettings").onclick = async (e) => {
  e.preventDefault();
  const data = {};
  for (const i of $("settingsFields").querySelectorAll("input")) data[i.name] = i.type === "checkbox" ? i.checked : (i.type === "number" ? Number(i.value) : i.value);
  await post("settings", data);
  await loadSettings();
  $("settings").close();
};

// ------------------------------------------------------------------ tabs

let currentTab = "control";
function showTab(name) {
  if (name !== "control") jogReleaseAll();
  currentTab = name;
  for (const b of $("tabs").children) b.classList.toggle("on", b.dataset.tab === name);
  for (const p of document.querySelectorAll("[data-pane]")) p.hidden = p.dataset.pane !== name;
  document.body.classList.toggle("tab-other", name !== "control");
  for (const fn of tabHooks) fn(name);
}
const tabHooks = [];       // surfacing.js and mapview.js redraw when their tab opens
$("tabs").onclick = (e) => { const b = e.target.closest("button"); if (b) showTab(b.dataset.tab); };
// Other scripts are told when the map or the program changes.
const dataHooks = [];
const notifyData = () => { for (const fn of dataHooks) fn(); };

loadSettings();
connectWs();
