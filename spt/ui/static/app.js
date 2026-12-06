// SPT UI page: shows what the program sends (/events, /video/...) and sends commands
// (/api/...). All measuring happens in the program; this page only shows and sends.
"use strict";

const $ = (id) => document.getElementById(id);
let options = null;
let state = null;
let openViews = new Map(); // camera key -> view element
let chosenJob = "preview";

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children) e.append(c);
  return e;
}

function log(text) {
  const line = new Date().toLocaleTimeString() + "  " + text + "\n";
  const box = $("log");
  const atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
  box.append(line);
  if (atEnd) box.scrollTop = box.scrollHeight;
}

async function post(path, body = {}) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "same-origin",
  });
  let reply = {};
  try { reply = await r.json(); } catch (e) { reply = { error: r.status + " " + r.statusText }; }
  if (!r.ok) {
    log("error: " + (reply.error || r.status));
    throw new Error(reply.error || r.status);
  }
  return reply;
}

async function busy(button, fn) {
  button.disabled = true;
  try { await fn(); } catch (e) { /* already logged */ } finally { button.disabled = false; }
}

// -- options (what can be opened / shown / run) ---------------------------------------
async function loadOptions() {
  const r = await fetch("/api/options", { credentials: "same-origin" });
  options = await r.json();
  const keep = { what: $("open-what").value, monitor: $("monitor").value, layout: $("layout").value };

  const what = $("open-what");
  what.replaceChildren();
  const calGroup = el("optgroup", { label: "Calibrated cameras (for measuring)" });
  for (const c of options.calibrations) {
    calGroup.append(el("option", { value: JSON.stringify({ calib: c.path }) },
      `${c.name}  (${c.camera || "?"}, ${c.size[0]} x ${c.size[1]})`));
  }
  if (options.calibrations.length) what.append(calGroup);
  const camGroup = el("optgroup", { label: "Without calibration (preview only)" });
  for (const c of options.webcams) camGroup.append(el("option", { value: JSON.stringify({ camera: c.name }) }, c.name));
  for (const p of options.phone_lenses) camGroup.append(el("option", { value: JSON.stringify({ camera: p }) }, p));
  what.append(camGroup);

  const mon = $("monitor");
  mon.replaceChildren();
  for (const m of options.monitors) {
    mon.append(el("option", { value: m.index },
      `${m.index}: ${m.width} x ${m.height}${m.primary ? " (primary)" : ""}`));
  }
  // Default: the last monitor that was used for boards (it has a saved pitch), else the last one.
  const used = options.monitors.filter((m) => m.pitch_mm);
  const pick = used.length ? used[used.length - 1] : options.monitors[options.monitors.length - 1];
  if (keep.monitor) mon.value = keep.monitor;
  else if (pick) { mon.value = pick.index; fillPitch(); }
  mon.onchange = fillPitch;

  const lay = $("layout");
  lay.replaceChildren(...options.layouts.map((l) => el("option", { value: l }, l)));
  if (keep.layout) lay.value = keep.layout;
  if (keep.what) what.value = keep.what;

  // Jobs by group (camera calibration, wand calibration, general use), each with what it is for.
  const jobs = $("jobs");
  jobs.replaceChildren();
  for (const group of options.job_groups || []) {
    const members = options.jobs.filter((j) => j.group === group);
    if (!members.length) continue;
    jobs.append(el("h3", {}, group));
    for (const j of members) {
      const input = el("input", { type: "radio", name: "job", value: j.name, disabled: !j.ready, checked: j.name === chosenJob });
      input.addEventListener("change", () => { chosenJob = j.name; renderJobForm(); if (state) render(state); });
      jobs.append(el("label", { class: j.ready ? "" : "coming", "data-job": j.name }, input, " " + j.title
        + (j.ready ? "" : "  (coming)"), el("span", { class: "running-badge", hidden: true }, "running")));
      if (j.description) jobs.append(el("div", { class: "job-desc" }, j.description));
    }
  }
  renderJobForm();
}

// The chosen job's options, from its field list (values kept per job while the page is open).
const jobValues = {};
function renderJobForm() {
  const chosen = options.jobs.find((j) => j.name === chosenJob);
  $("job-heading").textContent = chosen ? `${chosen.title}: settings` : "Job settings";
  const job = options.jobs.find((j) => j.name === chosenJob);
  const form = $("job-form");
  form.replaceChildren();
  if (!job || !job.fields || !job.fields.length) { form.hidden = true; return; }
  form.hidden = false;
  const values = (jobValues[job.name] = jobValues[job.name] || {});
  // Fields whose choices follow another field (e.g. the tip note follows the probe).
  const leaders = new Set(job.fields.filter((f) => f.choices_by).map((f) => f.choices_by.field));
  for (const f of job.fields) {
    let input;
    if (f.type === "select" || f.type === "camera") {
      let choices = f.choices || [];
      if (f.type === "camera") {
        // The open (calibrated, unless the field takes any) cameras; empty = the first of them.
        const cams = ((state && state.sources) || []).filter((x) => f.any || x.calib);
        const what = f.any ? "open" : "calibrated";
        choices = [["", cams.length ? `first ${what} (${cams[0].label})` : `(open a ${what} camera)`]]
          .concat(cams.map((x) => [x.key, x.label]));
      }
      if (f.choices_by) {
        const lead = values[f.choices_by.field] ?? (job.fields.find((x) => x.name === f.choices_by.field) || {}).default;
        choices = f.choices_by.choices[lead] || choices;
      }
      input = el("select", {}, ...choices.map(([v, t]) => el("option", { value: v }, t)));
      if (!choices.length) input.append(el("option", { value: "" }, "(none)"));
    } else if (f.type === "text") {
      input = el("input", { type: "text", placeholder: f.placeholder || null });
    } else {
      input = el("input", { type: "number", step: f.step || "any", placeholder: f.placeholder || null });
    }
    input.value = values[f.name] !== undefined ? values[f.name] : (f.default ?? "");
    if (input.tagName === "SELECT" && input.selectedIndex < 0) input.selectedIndex = 0;
    input.addEventListener("change", () => {
      values[f.name] = input.value;
      if (leaders.has(f.name)) renderJobForm();
    });
    values[f.name] = input.value;
    form.append(el("label", {}, el("span", {}, f.label), input));
  }
}

function jobOptions() {
  const job = options.jobs.find((j) => j.name === chosenJob);
  const out = {};
  for (const f of (job && job.fields) || []) {
    const v = (jobValues[job.name] || {})[f.name];
    out[f.name] = f.type === "number" && v !== "" ? Number(v) : v;
  }
  return out;
}

function fillPitch() {
  const m = options.monitors.find((x) => String(x.index) === $("monitor").value);
  if (m && m.pitch_mm) $("pitch").value = m.pitch_mm;
}

// -- state from the program -------------------------------------------------------------
function fmt(x, digits = 1) { return x === null || x === undefined ? "-" : Number(x).toFixed(digits); }

function render(s) {
  state = s;
  // Camera chips
  const chips = $("chips");
  chips.replaceChildren();
  for (const src of s.sources) {
    const text = `${src.label}  ${fmt(src.fps)} fps` + (src.calib ? "" : "  (no calibration)");
    const close = el("button", { title: "close " + src.label, onclick: (ev) => busy(ev.target, () => post("/api/camera/close", { key: src.key })) }, "x");
    chips.append(el("span", { class: "chip" + (src.error ? " bad" : "") , title: src.error || "" }, text, close));
  }

  // Phone line
  const p = s.phone;
  if (!p) {
    $("phone").textContent = "not open";
    $("phone").className = "muted";
  } else {
    const t = p.thermal || {};
    const parts = [`app ${p.version || "?"}`, `lens ${p.lens}`];
    if (t.battery_c !== undefined) parts.push(`${fmt(t.battery_c)} C`);
    if (t.status) parts.push(`thermal ${t.status}`);
    if (t.headroom !== undefined && t.headroom !== null) parts.push(`headroom ${fmt(t.headroom, 2)}`);
    if (t.level_pct !== undefined && t.level_pct !== null) parts.push(`battery ${t.level_pct} %`);
    if (t.current_ma !== undefined && t.current_ma !== null && t.voltage_mv) {
      parts.push(`${(-t.current_ma * t.voltage_mv / 1e6).toFixed(2)} W from battery`);
    }
    if (t.charging) parts.push("plugged in");
    if (p.camera_fps) parts.push(`camera ${fmt(p.camera_fps)} fps`);
    $("phone").textContent = parts.join(",  ");
    const hot = ["severe", "critical", "emergency", "shutdown"].includes(t.status);
    $("phone").className = hot ? "bad" : t.status === "moderate" || t.status === "light" ? "warn" : "";
  }

  // Board screen
  const sc = s.screen;
  $("screen-state").textContent = !sc ? "hidden" :
    `showing ${sc.layout} on monitor ${sc.monitor}` + (sc.size_ok === false ? "  - " + sc.error : sc.size_ok ? ", size ok" : "");
  $("screen-state").className = sc && sc.size_ok === false ? "bad" : "muted";

  // Live views: one per open camera
  const keys = new Set(s.sources.map((x) => x.key));
  for (const [key, view] of openViews) {
    if (!keys.has(key)) { view.querySelector("img").src = ""; view.remove(); openViews.delete(key); }
  }
  for (const src of s.sources) {
    if (!openViews.has(src.key)) {
      const img = el("img", { alt: src.label, src: `/video/${encodeURIComponent(src.key)}?t=${Date.now()}` });
      // Shown as the camera sees it; "mirror" flips a view like a selfie (remembered per camera).
      const mirrorKey = "spt-mirror-v2-" + src.key;
      if (localStorage.getItem(mirrorKey) === "1") img.classList.add("mirrored");
      const mirror = el("button", { class: "mirror", title: "mirror this view" }, "mirror");
      mirror.addEventListener("click", (ev) => {
        ev.stopPropagation();
        localStorage.setItem(mirrorKey, img.classList.toggle("mirrored") ? "1" : "0");
      });
      const view = el("div", { class: "view" }, img, el("span", { class: "caption" }, src.label, " ", mirror));
      view.addEventListener("click", () => { bigView = bigView === src.key ? null : src.key; fitViews(); });
      img.addEventListener("load", fitViews, { once: true });
      $("views").append(view);
      openViews.set(src.key, view);
    }
    openViews.get(src.key).dataset.aspect = src.size && src.size[1] ? src.size[0] / src.size[1] : "";
  }
  $("no-views").hidden = s.sources.length > 0;
  fitViews();
  if (s.sources.length === 0 && lastSourceCount > 0) loadSettings().then(() => renderReopen(state.sources));
  lastSourceCount = s.sources.length;
  renderReopen(s.sources);

  // Job
  // Which job runs, always plain: a badge in the list, a line in the settings, and Start
  // naming the job it starts.
  const job = s.job;
  const chosen = options && options.jobs.find((j) => j.name === chosenJob);
  for (const label of document.querySelectorAll("#jobs label[data-job]")) {
    label.querySelector(".running-badge").hidden = !job || label.dataset.job !== job.name;
  }
  const same = job && chosen && job.name === chosen.name;
  let status = "no job running";
  if (job && same) status = `${job.title} is running`;
  else if (job && !job.can_stop) status = `${job.title} is running (the live view). ` + (chosen ? `Start runs ${chosen.title} instead.` : "");
  else if (job) status = `${job.title} is running: stop it before starting ${chosen ? chosen.title : "another job"}.`;
  $("job-title").textContent = status;
  $("job-title").className = same ? "good" : job && job.can_stop ? "warn" : "muted";
  $("job-pane").classList.toggle("running", !!same); // its settings can't change while it runs
  $("start-btn").textContent = chosen ? `Start ${chosen.title}` : "Start";
  $("hint").textContent = job ? (job.hint || " ") : " ";
  const nums = $("numbers");
  nums.replaceChildren();
  if (job) {
    for (const [k, v] of Object.entries(job.numbers || {})) {
      const label = (s.sources.find((x) => x.key === k) || {}).label || k;
      nums.append(el("dt", {}, label), el("dd", {}, String(v)));
    }
  }
  $("start-btn").disabled = !chosen || !!same || !!(job && job.can_stop);
  $("save-btn").disabled = !job || !job.can_stop;
  $("save-btn").classList.toggle("ready", !!(job && job.done));
  $("stop-btn").disabled = !job || !job.can_stop;
  $("save-btn").textContent = job && job.can_stop ? `${job.save_label || "Save"} ${job.title}` : "Save";
  $("save-btn").title = job && job.save_label === "Finish" ? "end the session (its points are already saved)" : "";
  $("stop-btn").textContent = job && job.can_stop ? `Stop ${job.title}` : "Stop";

  // The job's own buttons (e.g. Undo last point), only while it runs.
  const actions = (job && job.actions) || [];
  const box = $("job-actions");
  const sig = actions.map((a) => a.name + ":" + a.label + ":" + !!a.disabled).join(",");
  if (box.dataset.sig !== sig) {
    box.dataset.sig = sig;
    box.replaceChildren(...actions.map((a) => el("button", {
      class: a.pressed ? "ready" : "", disabled: !!a.disabled,
      onclick: (ev) => busy(ev.target, () => post("/api/job/action", { action: a.name })),
    }, a.label)));
  }
  renderBoardLine(s);

  renderProject(s.project);
  renderOverlay(s.overlay);

  // Camera pickers follow the open cameras.
  const camSig = s.sources.map((x) => x.key + (x.calib ? "+" : "")).join(",");
  if (camSig !== lastCamSig) { lastCamSig = camSig; if (options) renderJobForm(); }
}
let lastCamSig = null;
let lastSourceCount = 0;

function connect() {
  const es = new EventSource("/events");
  es.onopen = () => { $("link").textContent = "connected"; $("link").className = "good"; };
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    for (const line of msg.log) log(line.text);
    render(msg.state);
  };
  es.addEventListener("bye", () => {
    es.close();
    $("link").textContent = "the program has stopped";
    $("link").className = "bad";
  });
  es.onerror = () => { $("link").textContent = "connection lost, retrying..."; $("link").className = "warn"; };
}

// -- buttons ---------------------------------------------------------------------------
function wire() {
  $("reopen-btn").onclick = (ev) => busy(ev.target, () => reopen(ev));
  $("open-btn").onclick = (ev) => {
    const v = $("open-what").value;
    if (!v) return;
    log("opening... (a phone lens takes a few seconds)");
    busy(ev.target, () => post("/api/camera/open", JSON.parse(v)));
  };
  $("show-btn").onclick = (ev) => busy(ev.target, () => post("/api/screen/show", {
    monitor: Number($("monitor").value), layout: $("layout").value, pitch_mm: Number($("pitch").value),
  }));
  $("hide-btn").onclick = (ev) => busy(ev.target, () => post("/api/screen/hide"));
  $("start-btn").onclick = (ev) => busy(ev.target, () => post("/api/job/start", { name: chosenJob, options: jobOptions() }));
  $("save-btn").onclick = (ev) => busy(ev.target, async () => { await post("/api/job/stop", { save: true }); await loadOptions(); });
  $("stop-btn").onclick = (ev) => busy(ev.target, () => post("/api/job/stop", { save: false }));
  $("quit-btn").onclick = (ev) => {
    if (confirm("Quit SPT? Cameras and the board screen close.")) busy(ev.target, () => post("/api/shutdown"));
  };
}

// -- settings remembered by the program (output/ui/settings.json) ------------------------
let settings = null;

async function loadSettings() {
  const r = await fetch("/api/settings", { credentials: "same-origin" });
  settings = await r.json();
}

function applySettings() {
  // Job: the last one started, with each job's last options (as text, like the form).
  const last = options.jobs.find((j) => j.name === settings.job && j.ready);
  if (last) chosenJob = last.name;
  for (const [name, opts] of Object.entries(settings.jobs || {})) {
    jobValues[name] = Object.fromEntries(Object.entries(opts).map(([k, v]) => [k, v === null ? "" : String(v)]));
  }
  for (const input of document.querySelectorAll('input[name="job"]')) input.checked = input.value === chosenJob;
  renderJobForm();
  // Board screen: monitor, layout and pitch last shown.
  const sc = settings.screen;
  if (sc && options.monitors.some((m) => m.index === sc.monitor)) {
    $("monitor").value = sc.monitor;
    $("layout").value = sc.layout;
    $("pitch").value = sc.pitch_mm;
  }
}

function cameraName(spec) {
  if (spec.calib) return spec.calib.split(/[\\/]/).pop().replace(".calib.json", "");
  return spec.camera;
}

function renderReopen(sources) {
  const btn = $("reopen-btn");
  const cams = (settings && settings.cameras) || [];
  btn.hidden = sources.length > 0 || cams.length === 0;
  btn.textContent = "Reopen " + cams.map(cameraName).join(" + ");
}

async function reopen(ev) {
  await loadSettings();  // what the program has now
  for (const spec of settings.cameras) {
    log(`opening ${cameraName(spec)}...`);
    try { await post("/api/camera/open", spec); } catch (e) { /* logged; go on with the others */ }
  }
}

// -- camera views: a grid that fits the area -----------------------------------------------
let bigView = null; // the view clicked to fill the area
let viewSig = "";

// Pick the number of columns that makes the pictures largest, so every view fits
// without scrolling (a clicked view fills the area alone).
function fitViews() {
  const box = $("views");
  const views = [...openViews.entries()];
  if (bigView && !openViews.has(bigView)) bigView = null;
  const shown = bigView ? views.filter(([k]) => k === bigView) : views;
  for (const [k, v] of views) {
    v.classList.toggle("hidden-by-big", !!bigView && k !== bigView);
    v.classList.toggle("big", k === bigView);
  }
  const n = shown.length;
  if (!n) return;
  const gap = 6;
  const W = box.clientWidth - 12, H = box.clientHeight - 12;
  const aspect = (v) => {
    const img = v.querySelector("img");
    return parseFloat(v.dataset.aspect) || (img.naturalWidth ? img.naturalWidth / img.naturalHeight : 16 / 9);
  };
  const a = shown.reduce((sum, [, v]) => sum + aspect(v), 0) / n;
  let best = 1, bestArea = -1;
  for (let cols = 1; cols <= n; cols++) {
    const rows = Math.ceil(n / cols);
    const w = (W - gap * (cols - 1)) / cols, h = (H - gap * (rows - 1)) / rows;
    const pw = Math.min(w, h * a);
    const area = pw * (pw / a);
    if (area > bestArea + 1) { best = cols; bestArea = area; }
  }
  const sig = `${best}|${Math.ceil(n / best)}`;
  if (sig !== viewSig) {
    viewSig = sig;
    box.style.gridTemplateColumns = `repeat(${best}, minmax(0, 1fr))`;
    box.style.gridTemplateRows = `repeat(${Math.ceil(n / best)}, minmax(0, 1fr))`;
  }
}

// -- resizable panes ------------------------------------------------------------------------
const LAYOUT_KEY = "spt-layout";
const PANE_LIMITS = { "jobs-pane": [140, 0.4], side: [240, 0.6], "job-pane": [80, 0.85], log: [30, 0.6] };

function paneEl(name) {
  return name === "log" ? $("log") : $(name);
}

function applyLayout() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}"); } catch (e) { saved = {}; }
  for (const [name, px] of Object.entries(saved)) {
    const pane = paneEl(name);
    if (!pane || typeof px !== "number") continue;
    if (name === "job-pane" || name === "log") pane.style.height = px + "px";
    else pane.style.width = px + "px";
  }
}

function wireSplitters() {
  applyLayout();
  for (const bar of document.querySelectorAll(".splitter")) {
    const name = bar.dataset.size, vertical = bar.dataset.axis === "y", sign = Number(bar.dataset.sign);
    bar.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      const pane = paneEl(name);
      const start = vertical ? ev.clientY : ev.clientX;
      const size0 = vertical ? pane.getBoundingClientRect().height : pane.getBoundingClientRect().width;
      const [min, maxFrac] = PANE_LIMITS[name];
      const room = vertical ? (name === "log" ? window.innerHeight : $("side").clientHeight) : window.innerWidth;
      bar.setPointerCapture(ev.pointerId);
      bar.classList.add("dragging");
      document.body.classList.add("resizing");
      const move = (e) => {
        const d = ((vertical ? e.clientY : e.clientX) - start) * sign;
        const px = Math.round(Math.max(min, Math.min(room * maxFrac, size0 + d)));
        pane.style[vertical ? "height" : "width"] = px + "px";
        fitViews();
      };
      const up = () => {
        bar.removeEventListener("pointermove", move);
        bar.classList.remove("dragging");
        document.body.classList.remove("resizing");
        let saved = {};
        try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}"); } catch (e) { saved = {}; }
        const r = pane.getBoundingClientRect();
        saved[name] = Math.round(vertical ? r.height : r.width);
        localStorage.setItem(LAYOUT_KEY, JSON.stringify(saved));
      };
      bar.addEventListener("pointermove", move);
      bar.addEventListener("pointerup", up, { once: true });
      bar.addEventListener("pointercancel", up, { once: true });
    });
    bar.addEventListener("dblclick", () => {
      paneEl(name).style[vertical ? "height" : "width"] = "";
      let saved = {};
      try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}"); } catch (e) { saved = {}; }
      delete saved[name];
      localStorage.setItem(LAYOUT_KEY, JSON.stringify(saved));
      fitViews();
    });
  }
  new ResizeObserver(() => fitViews()).observe($("views"));
}

// -- eyes: what is drawn on the views (like Blender's) --------------------------------------
const SVG = "http://www.w3.org/2000/svg";
function eyeIcon(open) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "eye" + (open ? "" : " closed"));
  const path = (d, fill) => {
    const p = document.createElementNS(SVG, "path");
    p.setAttribute("d", d);
    p.setAttribute("fill", fill ? "currentColor" : "none");
    p.setAttribute("stroke", "currentColor");
    p.setAttribute("stroke-width", "2");
    p.setAttribute("stroke-linecap", "round");
    svg.append(p);
  };
  if (open) {
    path("M2 12 C5 6.5 8.5 5 12 5 C15.5 5 19 6.5 22 12 C19 17.5 15.5 19 12 19 C8.5 19 5 17.5 2 12 Z");
    path("M12 9.2 A2.8 2.8 0 1 1 11.99 9.2 Z", true);
  } else {
    path("M2 10 C5 15 8.5 16.5 12 16.5 C15.5 16.5 19 15 22 10");
    path("M5.5 13.8 L4 16.5 M9.5 16 L9 19 M14.5 16 L15 19 M18.5 13.8 L20 16.5");
  }
  return svg;
}

// One eye button showing `open` (left alone when unchanged, so a click is never lost).
function setEye(button, open, what, text) {
  const sig = (open ? "1" : "0") + what + (text || "");
  if (button.dataset.eye === sig) return;
  button.dataset.eye = sig;
  button.replaceChildren(eyeIcon(open));
  if (text) button.append(" " + text);
  button.setAttribute("aria-pressed", open ? "true" : "false");
  button.title = (open ? "hide " : "show ") + what;
  button.classList.toggle("off", !open);
}

const VIEW_KEYS = ["size_mode", "ball_mm", "fixed_px", "min_px", "max_px", "labels", "label_scale"];

function renderOverlay(o) {
  if (!o) return;
  setEye($("eye-tip"), o.tip, "the wand's tip", o.tip ? "tip" : "tip hidden");
  setEye($("eye-points"), o.points, "all points", o.points ? "points" : "points hidden");
  for (const k of VIEW_KEYS) {  // the View menu (not the field being typed in)
    const input = $("v-" + k);
    if (!input || input === document.activeElement || o[k] === undefined) continue;
    if (input.type === "checkbox") input.checked = !!o[k];
    else if (String(input.value) !== String(o[k])) input.value = o[k];
  }
  const fixed = o.size_mode === "fixed";
  $("v-ball_mm").disabled = fixed;
  $("v-fixed_px").disabled = !fixed;
}

// Which reference board the chosen job will use (its real size matters), and the board
// screen layout it suggests, with a button to show it.
function renderBoardLine(s) {
  const box = $("job-board");
  const job = options && options.jobs.find((j) => j.name === chosenJob);
  const field = job && (job.fields || []).find((f) => f.name === "scene");
  const sc = s.screen;
  const parts = [];
  if (field) {
    const v = (jobValues[job.name] || {}).scene ?? field.default ?? "";
    const scenes = options.scenes || {};
    const maps = options.ref_maps || [];
    const isMap = (f) => f && f.endsWith(".refmap.json");
    let file = v === "printed" ? null : v || (sc && sc.scene) || (maps.length ? maps[0].path : null);
    const info = file ? scenes[file] || Object.entries(scenes).find(([k]) => k.endsWith(file.split(/[\\/]/).pop()))?.[1] : null;
    const m = isMap(file) ? maps.find((x) => x.path === file) : null;
    if (m) parts.push(`Reference: map ${m.name}${v ? "" : " (automatic: the newest)"}, ${m.pieces} pieces: ${m.list}` +
      (sc ? " - hide the board screen: its reference board has the same markers as the printed one" : ""));
    else if (file && info) parts.push(`Reference board: the board screen's ${info.layout} layout, squares ${info.ref_square_mm} mm`);
    else if (file) parts.push("Reference board: the board screen's");
    else parts.push("Reference board: printed, 30 mm squares" + (sc ? ` (the board screen shows ${sc.layout}: pick automatic if that is the board in view)` : ""));
  }
  const want = job && job.screen_layout;
  const key = parts.join("|") + "|" + (want && (!sc || sc.layout !== want) ? want : "");
  if (box.dataset.sig === key) return;
  box.dataset.sig = key;
  box.replaceChildren(...parts.map((t) => el("div", { class: "muted" }, t)));
  if (want && (!sc || sc.layout !== want)) {
    const btn = el("button", {}, `Show the ${want} layout`);
    btn.addEventListener("click", () => { $("layout").value = want; $("show-btn").click(); });
    box.append(el("div", { class: "warn suggest" }, `Suggested: the ${want} layout on the board screen `, btn));
  }
}

// -- project -------------------------------------------------------------------------------
let projectSig = null;
let frameSig = null;
let renaming = null; // the point whose name or coordinate is being edited in the table
const selected = new Set(); // ticked points (Delete selected)
let tableSig = null; // the table is rebuilt only when what it shows changes (keeps clicks)

function fillProjectPick(current) {
  const pick = $("project-pick");
  const names = options.projects || [];
  if (current && !names.includes(current)) names.push(current);
  pick.replaceChildren(el("option", { value: "" }, "(no project)"), ...names.map((n) => el("option", { value: n }, n)));
  pick.value = current || "";
}

function renderProject(p) {
  const sig = p ? p.name : "";
  if (sig !== projectSig) { projectSig = sig; fillProjectPick(p && p.name); }
  $("project-body").hidden = !p;
  if (!p) return;
  $("project-frame").textContent = "frame: " + p.frame_text + (p.frame_error ? "  - " + p.frame_error : "");
  $("project-frame").className = p.frame_error ? "warn" : "muted";
  const capturing = $("project-capturing");
  capturing.textContent = !p.capturing ? "" : p.auto_capture
    ? `Digitize is capturing: touch ${p.current || "a new point"} and hold still.`
    : "Digitize is running: press Add point to record a point where the tip is.";
  if (!p.capturing) capturing.textContent = "Start Digitize (with the wand in view) to capture points.";
  capturing.className = p.capturing ? "good" : "warn";

  // 3-point frame pickers: rebuilt only when the point names change (keeps a choice being made).
  const names = p.points.map((x) => x.name);
  const fsig = names.join("|") + JSON.stringify(p.frame);
  if (fsig !== frameSig) {
    frameSig = fsig;
    const f = p.frame || {};
    for (const [id, key] of [["frame-origin", "origin"], ["frame-x", "x"], ["frame-xy", "xy"]]) {
      $(id).replaceChildren(...names.map((n) => el("option", { value: n }, n)));
      if (f[key]) $(id).value = f[key];
    }
  }

  if (renaming) return; // keep the name being typed
  const allOn = !state || !state.overlay || state.overlay.points;
  let allEye = $("eye-all-cell").firstChild;
  if (!allEye) {
    allEye = el("button", { class: "eye-btn bare" });
    allEye.addEventListener("click", () => post("/api/overlay", { points: !state.overlay.points }).catch(() => {}));
    $("eye-all-cell").append(allEye);
  }
  setEye(allEye, allOn, "all points");
  const have = new Set(p.points.map((x) => x.name));
  for (const n of [...selected]) if (!have.has(n)) selected.delete(n);
  $("sel-all").checked = selected.size > 0 && selected.size === have.size;
  $("point-delete").disabled = selected.size === 0;
  $("point-delete").textContent = selected.size ? `Delete selected (${selected.size})` : "Delete selected";
  renderPieces(p.reference);
  const tsig = JSON.stringify([p.points, p.current, allOn, [...selected]]);
  if (tsig === tableSig) return;
  tableSig = tsig;
  const body = $("points").querySelector("tbody");
  const rows = [];
  let group = null;
  for (const pt of p.points) {
    if (pt.group && pt.group !== group) {
      group = pt.group;
      rows.push(el("tr", { class: "group" }, el("td", { colspan: "8" }, group)));
    }
    const waiting = !pt.xyz && pt.waiting_xyz;
    const xyz = pt.xyz || pt.waiting_xyz || [null, null, null];
    const nameCell = el("td", { class: "name-cell", title: "double-click to rename" }, pt.name);
    nameCell.addEventListener("dblclick", (ev) => {
      ev.stopPropagation();
      startEdit(nameCell, pt.name, (v) => post("/api/project/rename", { name: pt.name, new: v }));
    });
    const coordCells = xyz.map((v, i) => {
      const td = el("td", { class: "coord" + (waiting ? " waiting" : ""),
        title: waiting ? "camera coordinates: waiting for the board (join it in Digitize)" : "double-click to type a value" },
        v === null ? "" : v.toFixed(1));
      if (!waiting) {
        td.addEventListener("dblclick", (ev) => {
          ev.stopPropagation();
          startEdit(td, v === null ? "" : v.toFixed(3),
            (val) => post("/api/project/set", { name: pt.name, axis: "xyz"[i], value: val }));
        });
      }
      return td;
    });
    const c = pt.confidence;
    const confCell = waiting
      ? el("td", { class: "conf waiting", title: "taken without the board: don't move the camera, then join it" }, "waiting")
      : el("td", { class: "conf " + (c ? "lvl-" + c.level : ""), title: c ? c.detail : "" },
        c ? el("span", { class: "dot" }) : "", c ? " " + c.text : "");
    const box = el("input", { type: "checkbox", "aria-label": "select " + pt.name });
    box.checked = selected.has(pt.name);
    box.addEventListener("click", (ev) => ev.stopPropagation());
    box.addEventListener("change", () => {
      if (box.checked) selected.add(pt.name); else selected.delete(pt.name);
      if (state) renderProject(state.project);
    });
    const del = el("button", { class: "row-x", title: "remove " + pt.name }, "\u2715");
    del.addEventListener("click", (ev) => {
      ev.stopPropagation();
      post("/api/project/remove", { name: pt.name }).catch(() => {});
    });
    const eye = el("button", { class: "eye-btn bare" });
    setEye(eye, !pt.hidden, pt.name);
    eye.addEventListener("click", (ev) => {
      ev.stopPropagation();
      post("/api/project/visible", { name: pt.name, visible: !!pt.hidden }).catch(() => {});
    });
    const tr = el("tr", { class: (pt.name === p.current ? "current " : "") + (pt.captures ? "done" : "")
                          + (pt.hidden || !allOn ? " hidden-pt" : "") },
      el("td", { class: "sel-cell" }, box), el("td", { class: "eye-cell" }, eye), nameCell, ...coordCells, confCell,
      el("td", { class: "x-cell" }, del));
    tr.addEventListener("click", () => post("/api/project/select", { name: pt.name }).catch(() => {}));
    rows.push(tr);
  }
  body.replaceChildren(...rows);
}

// The project's reference pieces (its map): what is in use, so a piece isn't placed twice.
let piecesSig = null;
const pieceSel = new Set(); // markers ticked, to group
function renderPieces(r) {
  const sig = JSON.stringify([r, [...pieceSel]]);
  if (sig === piecesSig) return;
  piecesSig = sig;
  const pieces = (r && r.pieces) || [];
  const inUse = pieces.filter((x) => !x.removed).length;
  $("ref-pieces").querySelector("summary").textContent = `Reference pieces (${pieces.length ? inUse : "board only"})`;
  let line = "The reference board only (no map yet): pieces placed while digitizing join it.";
  if (r && r.missing) line = `Map ${r.map} not found.`;
  else if (r) {
    line = (r.map ? `Map ${r.map}` : "Not saved yet") +
      (r.source === "board screen" ? " (on the board screen's board: loose markers only)" : "") +
      (r.live ? (r.learning ? " - Digitize is learning new pieces" : " - in use by Digitize") : "");
  }
  $("ref-map-line").textContent = line;
  const groupable = new Set(pieces.filter((x) => x.kind === "marker" && !x.removed).map((x) => x.key));
  for (const k of [...pieceSel]) if (!groupable.has(k)) pieceSel.delete(k);
  const rows = [];
  for (const x of pieces) {
    let del;
    if (x.origin) del = el("span", { class: "muted small", title: "the origin: points are measured in its frame" }, "origin");
    else if (x.removed) {
      del = el("button", { class: "small", title: `put ${x.name} back where it was measured` }, "add back");
      del.addEventListener("click", () => post("/api/project/piece_restore", { key: x.key }).catch(() => {}));
    } else {
      del = el("button", { class: "row-x", title: `remove ${x.name} from the reference` }, "✕");
      del.addEventListener("click", () => post("/api/project/piece_remove", { key: x.key }).catch(() => {}));
    }
    let pick = "";
    if (groupable.has(x.key)) {
      pick = el("input", { type: "checkbox", "aria-label": "select " + x.name + " to group" });
      pick.checked = pieceSel.has(x.key);
      pick.addEventListener("change", () => {
        if (pick.checked) pieceSel.add(x.key); else pieceSel.delete(x.key);
        renderPieces(r);
      });
    }
    let org = "";
    if (!x.origin && !x.removed && (x.kind === "board" || x.kind === "group")) {
      org = el("button", { class: "small", title: `measure from ${x.name}: its frame becomes the points' frame ` +
        "(the points move with it, staying where they are); the current origin becomes an ordinary piece" }, "make origin");
      org.addEventListener("click", () => post("/api/project/piece_origin", { key: x.key }).catch(() => {}));
    }
    rows.push(el("tr", { class: x.removed ? "removed" : "", title: x.removed ?
      "removed: ignored while it stays here; place it somewhere else to use it there, or add it back" : "" },
      el("td", { class: "sel-cell" }, pick),
      el("td", {}, x.name + (x.removed ? " (removed)" : "")), el("td", { class: "muted small" }, x.size),
      el("td", { class: "muted small", title: "centre, mm, in the origin's frame" },
        x.xyz.map((v) => v.toFixed(0)).join(", ")), el("td", {}, org), el("td", { class: "x-cell" }, del)));
    if (x.members && !x.removed) {
      // A group's markers: each can be taken out (and added back); ungroup splits it.
      const chips = x.members.map((mb) => {
        const chip = el("span", { class: "member" + (mb.out ? " out" : ""),
          title: mb.out ? `${mb.name} is out of the group (listed below as removed)` : "" }, mb.name);
        if (!mb.out) {
          const bx = el("button", { class: "row-x", title: `take ${mb.name} out of the group` }, "✕");
          bx.addEventListener("click", () => post("/api/project/piece_remove", { key: mb.key }).catch(() => {}));
          chip.append(bx);
        }
        return chip;
      });
      const ug = el("button", { class: "small", title: "back to single markers, where the group puts them" }, "ungroup");
      ug.addEventListener("click", () => post("/api/project/piece_ungroup", { key: x.key }).catch(() => {}));
      rows.push(el("tr", { class: "group-members" }, el("td", {}),
        el("td", { colspan: "4" }, el("div", { class: "members" }, ...chips)), el("td", { class: "x-cell" }, ug)));
    }
  }
  for (const s of (r && r.seen) || []) {
    rows.push(el("tr", { class: "seen" }, el("td", {}), el("td", {}, s), el("td", { class: "muted small", colspan: "4" },
      "seen, not joined yet: keep it in view with the reference, the camera still")));
  }
  $("pieces").querySelector("tbody").replaceChildren(...rows);
  const gb = $("pieces-group");
  gb.disabled = pieceSel.size < 2;
  gb.textContent = pieceSel.size >= 2 ? `Group selected (${pieceSel.size})` : "Group selected";
}

// Edit a cell in place (a name or a coordinate): Enter or leaving it saves, Esc cancels.
function startEdit(cell, value, save) {
  renaming = { value }; // truthy even for an empty coordinate
  const input = el("input", { type: "text", value, class: "rename", "aria-label": "new value" });
  let done = false;
  const finish = async (keep) => {
    if (done) return;
    done = true;
    const nw = input.value.trim();
    try {
      if (keep && nw && nw !== value) await save(nw);
    } catch (e) { /* logged */ }
    renaming = null;
    tableSig = null;
    if (state) renderProject(state.project);
  };
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") finish(true);
    if (ev.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
  input.addEventListener("click", (ev) => ev.stopPropagation());
  cell.replaceChildren(input);
  input.focus();
  input.select();
}

function wireProject() {
  $("eye-tip").onclick = () => post("/api/overlay", { tip: !state.overlay.tip }).catch(() => {});
  $("eye-points").onclick = () => post("/api/overlay", { points: !state.overlay.points }).catch(() => {});
  for (const k of VIEW_KEYS) {
    const input = $("v-" + k);
    input.addEventListener("change", () => {
      const v = input.type === "checkbox" ? input.checked : input.type === "number" ? Number(input.value) : input.value;
      post("/api/overlay", { [k]: v }).then((r) => renderOverlay(r.overlay)).catch(() => {});
    });
  }
  $("v-reset").onclick = () => post("/api/overlay", { reset_style: true }).then((r) => renderOverlay(r.overlay)).catch(() => {});
  $("project-pick").onchange = async (ev) => {
    const name = ev.target.value;
    try { await post(name ? "/api/project/open" : "/api/project/close", { name }); } catch (e) { projectSig = null; }
  };
  $("project-new").onclick = (ev) => {
    const name = prompt("New project name:");
    if (name) busy(ev.target, async () => { await post("/api/project/new", { name }); await loadOptions(); projectSig = null; });
  };
  $("project-import").onclick = () => $("project-file").click();
  $("project-file").onchange = async (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (file) await post("/api/project/import", { csv: await file.text() }).catch(() => {});
  };
  $("project-export").onclick = (ev) => busy(ev.target, async () => {
    const r = await post("/api/project/export");
    log("exported " + r.path);
  });
  $("frame-set").onclick = (ev) => busy(ev.target, () => post("/api/project/frame", {
    origin: $("frame-origin").value, x: $("frame-x").value, xy: $("frame-xy").value }));
  $("frame-ref").onclick = (ev) => busy(ev.target, () => post("/api/project/frame", { origin: null }));
  $("point-add").onclick = (ev) => busy(ev.target, () => post("/api/project/add", {}));
  $("pieces-group").onclick = (ev) => {
    const keys = [...pieceSel];
    if (keys.length < 2) return;
    busy(ev.target, async () => { await post("/api/project/piece_group", { keys }); pieceSel.clear(); });
  };
  $("point-delete").onclick = (ev) => {
    const names = [...selected];
    if (!names.length) return;
    busy(ev.target, async () => { await post("/api/project/remove", { names }); selected.clear(); });
  };
  $("sel-all").addEventListener("change", (ev) => {
    const pts = (state && state.project && state.project.points) || [];
    selected.clear();
    if (ev.target.checked) for (const x of pts) selected.add(x.name);
    if (state) renderProject(state.project);
  });
}

window.addEventListener("DOMContentLoaded", async () => {
  wireSplitters();
  wireProject();
  wire();
  await loadOptions();
  await loadSettings();
  applySettings();
  connect();
});
