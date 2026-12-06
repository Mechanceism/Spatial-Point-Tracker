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
  for (const p of options.phone_lenses) {
    camGroup.append(el("option", { value: JSON.stringify({ camera: p }) }, `Phone, ${p.split(":")[1]} lens`));
  }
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
  fillCurve();
  renderPrints();

  const lay = $("layout");
  lay.replaceChildren(...options.layouts.map((l) => el("option", { value: l }, l)));
  if (keep.layout) lay.value = keep.layout;
  if (keep.what) what.value = keep.what;

  // The main jobs (General use: Preview, Digitize) on the top bar; the calibrations, by
  // group (camera, wand, reference map), in the Calibrations window, each with what it is for.
  const bar = $("main-jobs");
  bar.replaceChildren();
  const jobs = $("jobs");
  jobs.replaceChildren();
  for (const group of options.job_groups || []) {
    const members = options.jobs.filter((j) => j.group === group && j.ready);
    if (!members.length) continue;
    if (group === MAIN_GROUP) {
      for (const j of members) {
        bar.append(el("button", { class: "tool-btn", "data-job": j.name, title: j.description,
          onclick: () => chooseJob(j.name) }, j.title));
      }
      continue;
    }
    jobs.append(el("h3", {}, group));
    for (const j of members) {
      jobs.append(el("button", { class: "job-pick", "data-job": j.name, onclick: () => { chooseJob(j.name); closeWindow("calib-win"); } },
        el("strong", {}, j.title), el("span", { class: "running-badge", hidden: true }, "running"),
        el("span", { class: "job-desc" }, j.description || "")));
    }
  }
  renderJobForm();
}

const MAIN_GROUP = "General use";

function chooseJob(name) {
  chosenJob = name;
  renderJobForm();
  showPane("settings", true);
  if (state) render(state);
}

// The chosen job's options, from its field list (values kept per job while the page is open).
const jobValues = {};
function renderJobForm() {
  const chosen = options.jobs.find((j) => j.name === chosenJob);
  $("job-heading").textContent = chosen ? `${chosen.title}: settings` : "Settings";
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
  sizeFrom("pitch");
  fillCurve();
}

// The screen's size three ways: pixel pitch (mm), diagonal (inches), pixels per inch.
// The one typed sets the other two from the monitor's resolution; the pitch is what is sent.
function sizeFrom(which) {
  const m = options && options.monitors.find((x) => String(x.index) === $("monitor").value);
  const diagPx = m ? Math.hypot(m.width, m.height) : 0;
  const v = Number($(which).value);
  if (!(v > 0)) return;
  const pitch = which === "pitch" ? v : which === "ppi" ? 25.4 / v : diagPx ? v * 25.4 / diagPx : 0;
  if (!(pitch > 0)) return;
  if (which !== "pitch") $("pitch").value = pitch.toFixed(4);
  if (which !== "ppi") $("ppi").value = (25.4 / pitch).toFixed(1);
  if (which !== "diag") $("diag").value = diagPx ? (pitch * diagPx / 25.4).toFixed(2) : "";
}

function fillCurve() {
  const m = options.monitors.find((x) => String(x.index) === $("monitor").value);
  if ($("curve") !== document.activeElement) $("curve").value = m ? m.curve_mm || 0 : 0;
}

// -- Boards window: the board screen's bend on a curved monitor, prints to download / make --------
const FLAT_ENOUGH_MM = 0.05;
function bendLine(sc) {
  if (!sc || !sc.bend) return null;
  const level = sc.bend.some((b) => b.level === "bad") ? "bad" : sc.bend.some((b) => b.level === "warn") ? "warn" : "good";
  return { cls: level === "good" ? "good" : "warn", text: `curved (radius ${sc.curve_mm} mm): `
    + sc.bend.map((b) => `${b.board} ${b.width_mm} mm wide bends ${b.sag_mm.toFixed(2)} mm`).join(";  ")
    + (level === "good" ? "  (flat enough)" : "  - measured bent, where they are: keep the radius right "
      + "(calibrate cameras on a flat screen)") };
}

// The screens showing (one per monitor), each with its own Hide; and, for the monitor
// picked, how wide a board stays flat on its curve.
let screensSig = null;
function renderScreens(screens, main) {
  const sig = JSON.stringify([screens, main && main.monitor]);
  if (sig !== screensSig) {
    screensSig = sig;
    const rows = screens.map((sc) => {
      const mon = (options.monitors || []).find((m) => m.index === sc.monitor);
      const size = mon ? ` (${mon.width} x ${mon.height})` : "";
      const isMain = main && main.monitor === sc.monitor && screens.length > 1;
      const hide = el("button", { class: "small", title: `hide the board screen on monitor ${sc.monitor}`,
        onclick: (ev) => busy(ev.target, () => post("/api/screen/hide", { monitor: sc.monitor })) }, "Hide");
      const lines = [el("div", {}, `monitor ${sc.monitor}${size}: ${sc.layout}`
        + (sc.boards && sc.boards.length ? ` (${sc.boards.join(" + ")} board${sc.boards.length > 1 ? "s" : ""})` : "")
        + (isMain ? "  - the jobs' board screen" : ""))];
      if (sc.size_ok === false) lines.push(el("div", { class: "bad small" }, sc.error || "the window is the wrong size"));
      else if (sc.size_ok) lines.push(el("div", { class: "muted small" }, "size ok"));
      const bend = bendLine(sc);
      if (bend) lines.push(el("div", { class: "small " + bend.cls }, bend.text));
      const others = screens.filter((o) => o.monitor !== sc.monitor && (o.boards || []).some((b) => (sc.boards || []).includes(b)));
      if (others.length) {
        lines.push(el("div", { class: "small warn" }, "same board as " + others.map((o) => `monitor ${o.monitor}`).join(", ")
          + ": fine while each camera sees only one of these screens"));
      }
      return el("tr", {}, el("td", {}, ...lines), el("td", { class: "x-cell" }, hide));
    });
    $("screen-list").querySelector("tbody").replaceChildren(...rows);
    $("screen-none").hidden = screens.length > 0;
    $("hide-btn").disabled = screens.length === 0;
  }
  const m = options && options.monitors.find((x) => String(x.index) === $("monitor").value);
  const r = (m && m.curve_mm) || 0;
  const text = r > 0 ? `monitor ${m.index} is curved, radius ${r} mm: its boards are shown and measured bent `
    + `(flat enough without that: up to ${(2 * r * Math.acos(1 - FLAT_ENOUGH_MM / r)).toFixed(0)} mm wide). `
    + "Camera calibration needs a flat screen." : "";
  if ($("screen-bend").textContent !== text) { $("screen-bend").textContent = text; $("screen-bend").className = "small warn"; }
}

function kb(n) { return n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1e3)) + " kB"; }

function renderPrints() {
  const groups = { all: "Preset: all in one file", boards: "Preset boards", markers: "Preset loose markers (IDs 100-177)",
    templates: "Preset wand templates", phone: "Phone screens: the S23's wand board (for its screen, not to print)", custom: "Made here: boards of another size (new boards and markers: sets, above)" };
  const rows = [];
  for (const [g, title] of Object.entries(groups)) {
    const files = (options.prints || []).filter((f) => f.group === g && !f.set);
    if (!files.length) continue;
    rows.push(el("tr", { class: "grp" }, el("td", { colspan: "3" }, title)));
    for (const f of files) {
      rows.push(el("tr", {}, el("td", {}, f.name), el("td", { class: "muted small" }, f.about || ""),
        el("td", { class: "dl" }, el("a", { href: "/api/download?path=" + encodeURIComponent(f.path), download: f.name },
          `Download (${kb(f.bytes)})`))));
    }
  }
  if (!rows.length) rows.push(el("tr", {}, el("td", { class: "muted" }, "Nothing printed yet (python -m spt make-boards, marker-sheets).")));
  $("prints").querySelector("tbody").replaceChildren(...rows);
  for (const id of ["mk-board-paper", "mk-mk-paper"]) {
    const keep = $(id).value || "letter";
    $(id).replaceChildren(...(options.papers || []).map((x) => el("option", { value: x }, x)));
    $(id).value = keep;
  }
  renderSets();
  boardForm();
  $("mk-mk-note").textContent = `IDs from ${options.next_marker_id} (the first free one; the last is 249). A set, `
    + "included at once: Digitize learns them like the printed ones.";
}

// Sets (boards and markers made here): included or not, recent first; PDF and JSON to download.
function setAction(url, body, button) {
  const run = async () => { await post(url, body); await loadOptions(); };
  return button ? busy(button, run) : run().catch(() => {});
}
function renderSets() {
  const sets = (options && options.sets) || [];
  const dl = (path, text) => path ? el("a", { href: "/api/download?path=" + encodeURIComponent(path),
    download: path.split("/").pop() }, text) : "";
  const rows = sets.map((x) => {
    if (x.error) return el("tr", { class: "off" }, el("td", {}, x.name), el("td", { class: "small bad" }, x.error), el("td"));
    const toggle = el("button", { class: "small", title: x.included ? "leave it out: its IDs are free for other sets"
      : "use its pieces (Digitize, reference maps)" }, x.included ? "leave out" : "include");
    toggle.addEventListener("click", () => setAction(x.included ? "/api/sets/leave" : "/api/sets/include", { name: x.name }, toggle));
    const again = x.renumber ? el("button", { class: "small", title: "make it again on IDs free now (a new PDF to print; "
      + "this one keeps its IDs)" }, "renumber") : "";
    if (again) again.addEventListener("click", () => setAction("/api/sets/renumber", { name: x.name }, again));
    return el("tr", { class: x.included ? "" : "off" },
      el("td", {}, x.name, x.included ? el("div", { class: "inc" }, "● included") : ""),
      el("td", { class: "muted small" }, x.about || `IDs ${x.ids}`),
      el("td", { class: "dl" }, toggle, again, dl(x.pdf, "PDF"), dl(x.json, "JSON")));
  });
  if (!rows.length) rows.push(el("tr", {}, el("td", { class: "muted" }, "None yet: make a new board or loose markers below.")));
  $("sets").querySelector("tbody").replaceChildren(...rows);
  const out = sets.filter((x) => !x.included && !x.error);
  const keep = $("set-recent").value;
  $("set-recent").replaceChildren(...(out.length ? out.map((x) => el("option", { value: x.name }, `${x.name} (IDs ${x.ids})`))
    : [el("option", { value: "" }, "(no set left out)")]));
  if (out.some((x) => x.name === keep)) $("set-recent").value = keep;
  $("set-include").disabled = !out.length;
  $("file-set-list").replaceChildren(...(out.length ? out.slice(0, 12).map((x) => el("button", { role: "menuitem",
    title: x.about || "", onclick: () => { closeMenus(); setAction("/api/sets/include", { name: x.name }); } },
    `${x.name} (IDs ${x.ids})`)) : [el("button", { disabled: true }, "(no set left out)")]));
}

function wireSets() {
  $("set-include").onclick = (ev) => { if ($("set-recent").value) setAction("/api/sets/include", { name: $("set-recent").value }, ev.target); };
  const pick = () => $("set-file").click();
  $("set-import").onclick = pick;
  $("file-set-import").onclick = () => { closeMenus(); pick(); };
  $("set-file").onchange = async (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (!file) return;
    try { await post("/api/sets/import", { text: await file.text(), filename: file.name }); } catch (e) { /* logged */ }
    await loadOptions();
  };
}

// The make-a-board form: the grid is the board's own unless it is a new board; the size
// line says how big it is, its markers, and whether it fits the paper (as the server checks).
const GRIDS = { reference: [7, 5], target: [5, 4], probe: [4, 8] };
const PRESET = { reference: { square: 30, marker: 22 / 30, ids: "IDs 0-16" }, target: { square: 25, marker: 0.72, ids: "IDs 20-29" },
  probe: { square: 15, marker: 10.5 / 15, ids: "IDs 40-55" } };
function boardFits(w, h, paper) {
  const p = ((options && options.paper_mm) || {})[paper];
  if (!p) return true;
  const [pw, ph] = [Math.max(...p), Math.min(...p)];  // landscape
  return 18 + w + 12 + 22 <= pw && 38 + h + 8 + 8 <= ph;
}

// What does fit (as the server says it): the largest square for this grid; with this
// square, the most columns at these rows and the most rows at these columns.
function fitHint(cols, rows, sq, paper, isNew) {
  let best = 0;
  for (let x = 5; x <= 200; x += 0.5) if (boardFits(cols * x, rows * x, paper)) best = x;
  let out = best ? `${cols} x ${rows} fits with squares up to ${best} mm` : `${cols} x ${rows} doesn't fit at any size`;
  if (isNew) {
    let c = 0, r = 0;
    for (let k = 3; k <= 40; k++) { if (boardFits(k * sq, rows * sq, paper)) c = k; if (boardFits(cols * sq, k * sq, paper)) r = k; }
    const more = [c ? `${c} columns (at ${rows} rows)` : "", r ? `${r} rows (at ${cols} columns)` : ""].filter(Boolean);
    if (more.length) out += `; with ${sq} mm squares: up to ${more.join(" or ")}`;
  }
  return out + "; or larger paper.";
}

function boardForm() {
  const lay = $("mk-board-layout").value;
  const isNew = lay === "new";
  if (!isNew) [$("mk-board-cols").value, $("mk-board-rows").value] = GRIDS[lay];
  $("mk-board-cols").disabled = $("mk-board-rows").disabled = $("mk-board-marker").disabled = !isNew;
  const cols = Number($("mk-board-cols").value), rows = Number($("mk-board-rows").value);
  const sq = Number($("mk-board-square").value);
  const marker = isNew ? Number($("mk-board-marker").value) || 0.72 * sq : sq * PRESET[lay].marker;
  if (!isNew) $("mk-board-marker").value = "";
  $("mk-board-marker").placeholder = isNew ? "72 % of the square" : `${marker.toFixed(1)} (as printed)`;
  const w = cols * sq, h = rows * sq, n = Math.floor(cols * rows / 2);
  const fits = cols >= 3 && rows >= 3 && sq > 0 && boardFits(w, h, $("mk-board-paper").value);
  const first = options ? options.next_marker_id : "?";
  const ids = isNew ? `IDs ${first}-${first + n - 1}` : PRESET[lay].ids;
  const line = $("mk-board-size");
  line.textContent = `${w.toFixed(0)} x ${h.toFixed(0)} mm, ${n} markers of ${marker.toFixed(1)} mm, ${ids}: `
    + (fits ? `fits on ${$("mk-board-paper").value}` : `too big for ${$("mk-board-paper").value} paper (with its scale bars). `
      + fitHint(cols, rows, sq, $("mk-board-paper").value, isNew));
  line.className = "small " + (fits ? "good" : "bad");
  $("mk-board").disabled = !fits;
  $("mk-board-note").textContent = isNew
    ? "A board of its own: new marker IDs (taken from the same pool as new loose markers, up to 249), recorded so "
      + "Digitize learns it as a reference piece. The marker sits in its square with a white border (half to 85 % of the square)."
    : "The same marker IDs as the printed board of that layout: use one of them at a time, and give its square size "
      + "in the job's settings.";
}

function wireBoards() {
  $("curve-set").onclick = (ev) => busy(ev.target, async () => {
    await post("/api/screen/curve", { monitor: Number($("monitor").value), radius_mm: Number($("curve").value) || 0 });
    await loadOptions();
  });
  $("mk-board-layout").onchange = () => {
    const lay = $("mk-board-layout").value;
    if (lay !== "new") $("mk-board-square").value = PRESET[lay].square;
    boardForm();
  };
  for (const id of ["mk-board-cols", "mk-board-rows", "mk-board-square", "mk-board-marker", "mk-board-paper"]) {
    $(id).addEventListener("input", boardForm);
  }
  $("mk-board").onclick = (ev) => busy(ev.target, async () => {
    const isNew = $("mk-board-layout").value === "new";
    await post("/api/prints/board", { layout: $("mk-board-layout").value, square_mm: Number($("mk-board-square").value),
      paper: $("mk-board-paper").value,
      ...(isNew ? { columns: Number($("mk-board-cols").value), rows: Number($("mk-board-rows").value),
        marker_mm: Number($("mk-board-marker").value) || null } : {}) });
    await loadOptions();
  });
  $("mk-markers").onclick = (ev) => busy(ev.target, async () => {
    const sizes = $("mk-mk-sizes").value.split(/[ ,;]+/).filter(Boolean).map(Number);
    await post("/api/prints/markers", { sizes, pages: Number($("mk-mk-pages").value) || 1, paper: $("mk-mk-paper").value });
    await loadOptions();
  });
}

// -- state from the program -------------------------------------------------------------
function fmt(x, digits = 1) { return x === null || x === undefined ? "-" : Number(x).toFixed(digits); }

function render(s) {
  state = s;
  renderCameras(s);

  // Board screens
  const sc = s.screen;
  if (options) renderScreens(s.screens || (sc ? [sc] : []), sc);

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
      const view = el("div", { class: "view" }, img,
        el("span", { class: "caption" }, el("span", { class: "cap-text" }, src.label), " ", mirror));
      // A point clicked acts like its row clicked (Ctrl / Shift: select several); right-click: its menu.
      // Anywhere else, a click shows the view alone (again: back).
      view.addEventListener("click", (ev) => {
        const hit = pointAt(src.key, img, ev);
        if (hit) { clickPoint(hit, ev, true); return; }
        if (!(ev.ctrlKey || ev.metaKey || ev.shiftKey) && clearSelection()) return;  // first: deselect
        bigView = bigView === src.key ? null : src.key;
        fitViews();
      });
      view.addEventListener("contextmenu", (ev) => {
        const hit = pointAt(src.key, img, ev);
        if (!hit) return;
        ev.preventDefault();
        showPointMenu(hit, ev.clientX, ev.clientY);
      });
      view.addEventListener("mousemove", (ev) => {
        const over = !!pointAt(src.key, img, ev);
        if (view.classList.contains("over-point") !== over) view.classList.toggle("over-point", over);
      });
      img.addEventListener("load", fitViews, { once: true });
      $("views").append(view);
      openViews.set(src.key, view);
    }
    const view = openViews.get(src.key);
    view.dataset.aspect = src.size && src.size[1] ? src.size[0] / src.size[1] : "";
    const cap = view.querySelector(".cap-text");
    const phone = src.phone ? phoneText(s.phone, true) : null;
    const capText = `${src.label}  ${fmt(src.fps)} fps` + (src.calib ? "" : "  (no calibration)") + (phone ? "  " + phone.text : "");
    if (cap.textContent !== capText) cap.textContent = capText;
    cap.className = "cap-text " + (src.error ? "bad" : phone ? phone.cls : "");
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
  for (const b of document.querySelectorAll("#jobs .job-pick")) {
    b.querySelector(".running-badge").hidden = !job || b.dataset.job !== job.name;
    b.classList.toggle("on", b.dataset.job === chosenJob);
  }
  for (const b of document.querySelectorAll("#main-jobs .tool-btn")) {
    b.classList.toggle("on", b.dataset.job === chosenJob);
    const runs = !!job && b.dataset.job === job.name;
    if (!!b.querySelector(".dot") !== runs) {
      if (runs) b.append(el("span", { class: "dot", title: "running" })); else b.querySelector(".dot").remove();
    }
  }
  const calibChosen = chosen && chosen.group !== MAIN_GROUP;
  const calibRuns = job && (options.jobs.find((j) => j.name === job.name) || {}).group !== MAIN_GROUP;
  $("calib-btn").classList.toggle("on", !!calibChosen);
  $("calib-btn").textContent = calibRuns ? `Calibrations: ${job.title} running` : "Calibrations";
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
  $("save-btn").title = job && job.save_label === "Finish"
    ? "end the session (its points are already saved); pieces learned: the reference map is adjusted from the views kept" : "";
  $("stop-btn").title = job && job.save_label === "Finish"
    ? "end the session (its points are already saved); the reference map is left as learned (not adjusted)" : "";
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
  renderUndo(s.project);

  // Camera pickers follow the open cameras.
  const camSig = s.sources.map((x) => x.key + (x.calib ? "+" : "")).join(",");
  if (camSig !== lastCamSig) { lastCamSig = camSig; if (options) renderJobForm(); }
}
let lastCamSig = null;

// The phone's status (it is one of the cameras): temperature first, coloured when hot.
function phoneText(p, short) {
  if (!p) return null;
  const t = p.thermal || {};
  const parts = short ? [] : [`app ${p.version || "?"}`];
  if (t.battery_c !== undefined) parts.push(`${fmt(t.battery_c)} C`);
  if (t.status) parts.push(`thermal ${t.status}`);
  if (!short) {
    if (t.headroom !== undefined && t.headroom !== null) parts.push(`headroom ${fmt(t.headroom, 2)}`);
    if (t.level_pct !== undefined && t.level_pct !== null) parts.push(`battery ${t.level_pct} %`);
    if (t.current_ma !== undefined && t.current_ma !== null && t.voltage_mv) {
      parts.push(`${(-t.current_ma * t.voltage_mv / 1e6).toFixed(2)} W from battery`);
    }
    if (t.charging) parts.push("plugged in");
    if (p.camera_fps) parts.push(`camera ${fmt(p.camera_fps)} fps`);
  }
  const hot = ["severe", "critical", "emergency", "shutdown"].includes(t.status);
  return { text: parts.join(",  "), cls: hot ? "bad" : t.status === "moderate" || t.status === "light" ? "warn" : "" };
}

let camTableSig = null;
function renderCameras(s) {
  const n = s.sources.length;
  $("cam-summary").textContent = n ? `${n} camera${n > 1 ? "s" : ""} open` : "no camera open";
  const ph = phoneText(s.phone, false);
  const sig = JSON.stringify([s.sources.map((x) => [x.key, x.label, x.calib, x.error, Math.round(x.fps)]), ph]);
  if (sig === camTableSig) return;
  camTableSig = sig;
  $("cam-none").hidden = n > 0;
  $("cam-table").querySelector("tbody").replaceChildren(...s.sources.map((src) => {
    const close = el("button", { class: "row-x", title: "close " + src.label,
      onclick: (ev) => busy(ev.target, () => post("/api/camera/close", { key: src.key })) }, "\u2715");
    const what = [src.calib ? "calibrated" : "no calibration (preview only)", `${fmt(src.fps)} fps`];
    const detail = el("div", { class: "muted small" }, what.join(",  "));
    const rows = [el("div", { class: src.error ? "bad" : "" }, src.label), detail];
    if (src.error) rows.push(el("div", { class: "bad small" }, src.error));
    if (src.phone && ph) rows.push(el("div", { class: "small " + ph.cls }, "phone: " + ph.text));
    return el("tr", {}, el("td", {}, ...rows), el("td", { class: "x-cell" }, close));
  }));
}

// -- menus and windows ------------------------------------------------------------------------
function closeMenus(except) {
  for (const m of document.querySelectorAll(".menu.open")) if (m !== except) m.classList.remove("open");
}

function wireMenus() {
  for (const m of document.querySelectorAll(".menu")) {
    m.querySelector(".menu-btn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeMenus(m);
      m.classList.toggle("open");
      if (m.id === "menu-file") fillOpenList();
    });
    // A command closes its menu; a tick box (Layout) leaves it open.
    m.querySelector(".menu-list").addEventListener("click", (ev) => {
      if (ev.target.closest("button:not(.sub-btn)")) m.classList.remove("open");
      ev.stopPropagation();
    });
  }
  document.addEventListener("click", () => closeMenus());
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeMenus(); });
}

const WIN_KEY = "spt-windows";
function openWindow(id) {
  const win = $(id);
  if (win.open) { closeWindow(id); return; }
  win.show();  // not modal: the views and panes stay usable
  let pos = {};
  try { pos = JSON.parse(localStorage.getItem(WIN_KEY) || "{}")[id] || {}; } catch (e) { pos = {}; }
  const r = win.getBoundingClientRect();
  const x = pos.x ?? (window.innerWidth - r.width) / 2, y = pos.y ?? 70;
  placeWindow(win, x, y);
  for (const b of document.querySelectorAll(`[data-window="${id}"]`)) b.classList.add("on");
}

function placeWindow(win, x, y) {
  const r = win.getBoundingClientRect();
  win.style.left = Math.max(0, Math.min(window.innerWidth - Math.min(r.width, 120), x)) + "px";
  win.style.top = Math.max(0, Math.min(window.innerHeight - 40, y)) + "px";
}

function closeWindow(id) {
  const win = $(id);
  if (!win.open) return;
  win.close();
  for (const b of document.querySelectorAll(`[data-window="${id}"]`)) b.classList.remove("on");
}

function wireWindows() {
  for (const b of document.querySelectorAll("[data-window]")) b.addEventListener("click", () => openWindow(b.dataset.window));
  for (const win of document.querySelectorAll("dialog.win")) {
    win.querySelector(".win-x").addEventListener("click", () => closeWindow(win.id));
    win.addEventListener("cancel", (ev) => { ev.preventDefault(); closeWindow(win.id); });
    const bar = win.querySelector(".win-title");
    bar.addEventListener("pointerdown", (ev) => {
      if (ev.target.closest("button")) return;
      const r = win.getBoundingClientRect(), dx = ev.clientX - r.left, dy = ev.clientY - r.top;
      bar.setPointerCapture(ev.pointerId);
      const move = (e) => placeWindow(win, e.clientX - dx, e.clientY - dy);
      const up = () => {
        bar.removeEventListener("pointermove", move);
        let all = {};
        try { all = JSON.parse(localStorage.getItem(WIN_KEY) || "{}"); } catch (e) { all = {}; }
        const q = win.getBoundingClientRect();
        all[win.id] = { x: Math.round(q.left), y: Math.round(q.top) };
        localStorage.setItem(WIN_KEY, JSON.stringify(all));
      };
      bar.addEventListener("pointermove", move);
      bar.addEventListener("pointerup", up, { once: true });
    });
    // A window clicked comes to the front.
    win.addEventListener("pointerdown", () => {
      for (const w of document.querySelectorAll("dialog.win")) w.style.zIndex = w === win ? 41 : 40;
    });
  }
}

// -- Undo / Redo: the open project's edits (points, frame, reference pieces) ------------------
function renderUndo(p) {
  for (const [id, what, key] of [["undo-btn", "Undo", "undo"], ["redo-btn", "Redo", "redo"]]) {
    const b = $(id);
    const label = p && p[key];
    b.disabled = !label;
    b.title = label ? `${what}: ${label} (Ctrl+${key === "undo" ? "Z" : "Y"})` : `nothing to ${key}`;
  }
  renderHistory(p);
}

// History: the undo tree, fetched while its window is open and the edits change.
let historySig = null;
function renderHistory(p) {
  if (!$("history-win").open) { historySig = null; return; }
  const sig = JSON.stringify(p ? [p.name, p.history_sig] : null);
  if (sig === historySig) return;
  historySig = sig;
  if (!p) { $("history-tree").replaceChildren(el("div", { class: "muted" }, "No project open.")); return; }
  post("/api/project/history", {}).then(drawHistory).catch(() => {});
}
function drawHistory(t) {
  const byId = new Map(t.nodes.map((n) => [n.id, n]));
  const kids = new Map();
  for (const n of t.nodes) if (n.parent !== null) { if (!kids.has(n.parent)) kids.set(n.parent, []); kids.get(n.parent).push(n); }
  const past = new Set();
  for (let k = t.at; k !== null && k !== undefined; k = byId.has(k) ? byId.get(k).parent : null) past.add(k);
  const rows = [];
  // The newest child goes on at the same depth; older ones are branches, indented.
  const walk = (n, depth, branch) => {
    const cls = "h-node" + (n.id === t.at ? " at" : past.has(n.id) ? "" : " other");
    const row = el("div", { class: cls, title: n.id === t.at ? "the project is here" : "click to go to this edit" },
      el("span", { class: "h-mark" }, n.id === t.at ? "●" : branch ? "↳" : "○"),
      el("span", { class: "h-time" }, n.time), " ", n.label);
    row.style.paddingLeft = `${6 + depth * 16}px`;  // (the page's CSP refuses style attributes)
    if (n.id !== t.at) {
      row.addEventListener("click", () => post("/api/project/history", { to: n.id }).then(drawHistory).catch(() => {}));
    }
    rows.push(row);
    const ch = (kids.get(n.id) || []).sort((a, b) => a.id - b.id);
    for (const c of ch.slice(0, -1)) walk(c, depth + 1, true);
    if (ch.length) walk(ch[ch.length - 1], depth, false);
  };
  const root = t.nodes.find((n) => n.parent === null);
  if (root) walk(root, 0, false);
  $("history-tree").replaceChildren(...rows);
  const here = $("history-tree").querySelector(".h-node.at");
  if (here) here.scrollIntoView({ block: "nearest" });
}

function undoRedo(which) {
  if (!state || !state.project || !state.project[which]) return;
  post(`/api/project/${which}`).catch(() => {});
}

function wireUndo() {
  $("undo-btn").onclick = () => undoRedo("undo");
  $("redo-btn").onclick = () => undoRedo("redo");
  document.addEventListener("keydown", (ev) => {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey) return;
    const t = ev.target;
    if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return; // the field's own undo
    const k = ev.key.toLowerCase();
    if (k === "z" && !ev.shiftKey) { ev.preventDefault(); undoRedo("undo"); }
    else if (k === "y" || (k === "z" && ev.shiftKey)) { ev.preventDefault(); undoRedo("redo"); }
  });
}

// -- File menu ----------------------------------------------------------------------------
function fillOpenList() {
  const list = $("file-open-list");
  const current = state && state.project ? state.project.name : null;
  const names = (options && options.projects) || [];
  list.replaceChildren(...(names.length ? names.map((n) => el("button", { role: "menuitem", class: n === current ? "current" : "",
    onclick: () => { closeMenus(); post("/api/project/open", { name: n }).catch(() => {}); } }, n))
    : [el("button", { disabled: true }, "(no projects yet)")]));
  $("file-close").disabled = !current;
  $("file-export").disabled = !current;
  $("file-import").disabled = !current;
}

function wireFile() {
  $("file-new").onclick = () => {
    const name = prompt("New project name:");
    if (name) post("/api/project/new", { name }).then(() => { projectSig = null; return loadOptions(); }).catch(() => {});
  };
  $("file-close").onclick = () => post("/api/project/close").catch(() => {});
  $("file-import").onclick = () => $("project-file").click();
  $("project-file").onchange = async (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (file) await post("/api/project/import", { csv: await file.text() }).catch(() => {});
  };
  $("file-export").onclick = () => post("/api/project/export").then((r) => log("exported " + r.path)).catch(() => {});
}

// -- Layout: which panes show (kept in the browser) -------------------------------------------
const PANES_KEY = "spt-panes";
const PANES = { settings: "job-pane", project: "project-pane", console: "log" };
function panesShown() {
  let v = {};
  try { v = JSON.parse(localStorage.getItem(PANES_KEY) || "{}"); } catch (e) { v = {}; }
  return Object.fromEntries(Object.keys(PANES).map((k) => [k, v[k] !== false]));
}

function showPane(name, on) {
  const shown = panesShown();
  if (on !== undefined) { shown[name] = on; localStorage.setItem(PANES_KEY, JSON.stringify(shown)); }
  for (const [k, id] of Object.entries(PANES)) {
    $(id).classList.toggle("pane-off", !shown[k]);
    for (const bar of document.querySelectorAll(`.splitter[data-pane="${k}"]`)) bar.classList.toggle("pane-off", !shown[k]);
    const box = document.querySelector(`#menu-layout input[data-pane="${k}"]`);
    if (box) box.checked = shown[k];
  }
  fitViews();
}

function wireLayout() {
  for (const box of document.querySelectorAll("#menu-layout input[data-pane]")) {
    box.addEventListener("change", () => showPane(box.dataset.pane, box.checked));
  }
  $("layout-reset").onclick = () => {
    localStorage.removeItem(PANES_KEY);
    localStorage.removeItem(LAYOUT_KEY);
    localStorage.removeItem(WIN_KEY);
    for (const id of Object.values(PANES)) $(id).style.width = $(id).style.height = "";
    showPane();
  };
  showPane();
}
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
  $("hide-btn").onclick = (ev) => busy(ev.target, () => post("/api/screen/hide"));  // all of them
  for (const id of ["pitch", "diag", "ppi"]) $(id).addEventListener("input", () => sizeFrom(id));
  $("start-btn").onclick = (ev) => busy(ev.target, () => post("/api/job/start", { name: chosenJob, options: jobOptions() }));
  $("save-btn").onclick = (ev) => busy(ev.target, async () => { await post("/api/job/stop", { save: true }); await loadOptions(); });
  $("stop-btn").onclick = (ev) => busy(ev.target, () => post("/api/job/stop", { save: false }));
  $("quit-btn").onclick = () => {
    if (confirm("Quit SPT? Cameras and the board screen close.")) post("/api/shutdown").catch(() => {});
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
  renderJobForm();
  // Board screen: monitor, layout and pitch last shown.
  const sc = settings.screen;
  if (sc && options.monitors.some((m) => m.index === sc.monitor)) {
    $("monitor").value = sc.monitor;
    $("layout").value = sc.layout;
    $("pitch").value = sc.pitch_mm;
    sizeFrom("pitch");
  }
}

function cameraName(spec) {
  if (spec.calib) return spec.calib.split(/[\\/]/).pop().replace(".calib.json", "");
  return spec.camera;
}

function renderReopen(sources) {
  const btn = $("reopen-btn");
  const cams = (settings && settings.cameras) || [];
  btn.disabled = sources.length > 0 || cams.length === 0;
  btn.textContent = cams.length ? "Reopen " + cams.map(cameraName).join(" + ") : "Reopen cameras";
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
const PANE_LIMITS = { "job-pane": [180, 0.4], "project-pane": [240, 0.6], log: [30, 0.6] };

function paneEl(name) {
  return name === "log" ? $("log") : $(name);
}

function applyLayout() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}"); } catch (e) { saved = {}; }
  for (const [name, px] of Object.entries(saved)) {
    const pane = paneEl(name);
    if (!pane || typeof px !== "number") continue;
    if (!PANE_LIMITS[name]) continue;
    if (name === "log") pane.style.height = px + "px";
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
      const room = vertical ? window.innerHeight : window.innerWidth;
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

// -- points on the camera views: click to pick, right-click for a menu ------------------------
// The project point drawn under the mouse on a camera view, if any.
function pointAt(key, img, ev) {
  const src = state && state.sources.find((x) => x.key === key);
  const d = src && src.drawn;
  if (!d || !d.points.length) return null;
  const r = img.getBoundingClientRect();
  const s = Math.min(r.width / d.w, r.height / d.h);  // object-fit: contain
  let x = (ev.clientX - r.left - (r.width - d.w * s) / 2) / s;
  const y = (ev.clientY - r.top - (r.height - d.h * s) / 2) / s;
  if (img.classList.contains("mirrored")) x = d.w - x;
  const slack = 6 / s;  // a few screen pixels around a small ball
  let best = null, bestScore = Infinity;
  for (const [name, px, py, rad] of d.points) {
    const score = Math.hypot(x - px, y - py) / (rad + slack);
    if (score <= 1 && score <= bestScore) { best = name; bestScore = score; }  // (later = nearer the camera)
  }
  return best;
}

// A point clicked (its row, or the point on a view): plain click makes it the current
// point (yellow on the views, its row lit) and clears the selection; Ctrl+click adds it to
// the selection or takes it out; Shift+click selects the rows from the last one clicked.
let anchor = null;
function clickPoint(name, ev, scroll) {
  const names = ((state && state.project && state.project.points) || []).map((x) => x.name);
  if (ev.ctrlKey || ev.metaKey) {
    if (selected.has(name)) selected.delete(name); else selected.add(name);
    anchor = name;
  } else if (ev.shiftKey && anchor && names.includes(anchor)) {
    const [i, j] = [names.indexOf(anchor), names.indexOf(name)].sort((x, y) => x - y);
    for (const n of names.slice(i, j + 1)) selected.add(n);
  } else {  // a plain click: this point alone, selected and current
    selected.clear();
    selected.add(name);
    anchor = name;
    post("/api/project/select", { name }).catch(() => {});
  }
  if (scroll) {
    const pt = ((state && state.project && state.project.points) || []).find((x) => x.name === name);
    if (pt && pt.group && isFolded("points", pt.group)) setFolded("points", pt.group, false);
  }
  selectionChanged();
  if (scroll) {
    const row = document.querySelector(`#points tr[data-name="${CSS.escape(name)}"]`);
    if (row) row.scrollIntoView({ block: "nearest" });
  }
}

// A plain click away from the points (a view, the panes, not a control): nothing selected,
// no current point. Returns whether anything was selected.
function clearSelection() {
  const cur = state && state.project && state.project.current;
  if (!selected.size && !cur) return false;
  selected.clear();
  anchor = null;
  if (cur) post("/api/project/select", { name: null }).catch(() => {});
  selectionChanged();
  return true;
}

function wireClickAway() {
  document.addEventListener("click", (ev) => {
    if (ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button !== 0) return;
    const t = ev.target;
    if (!(t instanceof Element) || renaming) return;
    // Controls, rows, menus and windows keep it; the views decide for themselves.
    if (t.closest("button, input, select, textarea, a, label, summary, tr, .ctx-menu, dialog, .menubar, .view, #move-panel")) return;
    if (!t.closest("#views, #project-pane, #job-pane, footer, main")) return;
    clearSelection();
  });
}

let sentSelection = "";
function selectionChanged() {
  tableSig = null;
  if (state) renderProject(state.project);
  const sig = JSON.stringify([...selected].sort());
  if (sig !== sentSelection) {
    sentSelection = sig;
    post("/api/project/selection", { names: [...selected] }).catch(() => {});
  }
}

function closePointMenu() { $("pt-menu").hidden = true; }

// A group's row in the point list, in the points' columns: its tick box (all its points),
// eye (all its points), name (fold arrow; double-click renames), the centre of its points,
// their average confidence. Click selects its points (Ctrl: adds them); drag it to move the
// whole group; drop points on it to add them.
function groupRow(name, points) {
  const members = points.filter((x) => x.group === name).map((x) => x.name);
  const all = members.length > 0 && members.every((n) => selected.has(n));
  const some = members.some((n) => selected.has(n));
  const info = ((state && state.project && state.project.groups) || {})[name] || {};
  const nameEl = el("span", { class: "g-name", title: "double-click to rename the group" }, name);
  nameEl.addEventListener("dblclick", (ev) => {
    ev.stopPropagation();
    startEdit(nameEl, name, (v) => post("/api/project/rename_group", { group: name, new: v }));
  });
  const box = el("input", { type: "checkbox", "aria-label": "select the points of " + name });
  box.checked = all;
  box.indeterminate = some && !all;
  box.addEventListener("click", (ev) => ev.stopPropagation());
  box.addEventListener("change", () => {
    for (const n of members) if (box.checked) selected.add(n); else selected.delete(n);
    anchor = members[0] || null;
    selectionChanged();
  });
  const eye = el("button", { class: "eye-btn bare" });
  setEye(eye, !info.hidden, `${name}'s points`);
  eye.addEventListener("click", (ev) => {
    ev.stopPropagation();
    post("/api/project/visible", { names: members, visible: !!info.hidden }).catch(() => {});
  });
  let lineText = "";
  if (info.line) {
    lineText = info.length_mm !== null ? ` · ${info.line} line ${info.length_mm.toFixed(1)} mm` : ` · ${info.line} line: needs 2 placed points`;
    if (info.missing && info.missing.length) lineText += ` (leaves out ${info.missing.join(", ")}: not captured)`;
  }
  const xyz = info.xyz || [null, null, null];
  const where = `the centre of its ${info.placed || 0} point${info.placed === 1 ? "" : "s"} with a place`;
  const c = info.confidence;
  const tr = el("tr", { class: "group" + (all ? " sel" : "") + (info.line ? " line" : ""), draggable: "true",
    title: "click to select this group's points; drag it to move the group in the list; drop points on it to add them" },
    el("td", { class: "sel-cell" }, box), el("td", { class: "eye-cell" }, eye),
    el("td", { class: "name-cell g-cell" }, foldArrow("points", name), nameEl,
      el("span", { class: "g-count" }, `${members.length} point${members.length === 1 ? "" : "s"}${lineText}`)),
    ...xyz.map((v) => el("td", { class: "coord", title: where }, v === null ? "" : v.toFixed(1))),
    el("td", { class: "conf " + (c ? "lvl-" + c.level : ""), title: c ? c.detail : "" },
      c ? el("span", { class: "dot" }) : "", c ? " " + c.text : ""),
    el("td", { class: "x-cell" }));
  tr.addEventListener("click", (ev) => {
    if (!(ev.ctrlKey || ev.metaKey)) selected.clear();
    for (const n of members) if (all && (ev.ctrlKey || ev.metaKey)) selected.delete(n); else selected.add(n);
    anchor = members[0] || null;
    selectionChanged();
  });
  wireDrag(tr, { group: name });
  wireDrop(tr, { group: name });
  return tr;
}

// Under an open group's row: what it is (a plain group or a line), move, ungroup.
function groupActsRow(name) {
  const info = ((state && state.project && state.project.groups) || {})[name] || {};
  const kind = el("select", { class: "g-kind", "aria-label": `what ${name} is`,
    title: "a plain group, or a line joining its points in the list's order: straight (direct) or a smooth spline" },
    el("option", { value: "" }, "group"), el("option", { value: "direct" }, "line: direct"),
    el("option", { value: "spline" }, "line: spline"));
  kind.value = info.line || "";
  kind.addEventListener("change", () => post("/api/project/line", { group: name, line: kind.value || null }).catch(() => {}));
  const move = el("button", { class: "small", title: `move or turn ${name}'s points as one piece` }, "move");
  move.addEventListener("click", () => openMove({ of: name }));
  const ungroup = el("button", { class: "small", title: "take the points out of this group (they stay where they are)" },
    "ungroup");
  ungroup.addEventListener("click", () => post("/api/project/group", { of: name, group: "" }).catch(() => {}));
  const tr = el("tr", { class: "group-acts" }, el("td", { colspan: "8" }, el("span", { class: "g-acts" }, kind, move, ungroup)));
  wireDrop(tr, { group: name });
  return tr;
}

// Groups folded shut (the arrow on a group's row), kept in the browser per project.
const FOLD_KEY = "spt-folded";
function folded() {
  try { return new Set(JSON.parse(localStorage.getItem(FOLD_KEY) || "[]")); } catch (e) { return new Set(); }
}
function foldKey(kind, name) { return `${(state && state.project && state.project.name) || ""}|${kind}|${name}`; }
function isFolded(kind, name) { return folded().has(foldKey(kind, name)); }
function setFolded(kind, name, shut) {
  const f = folded();
  if (shut) f.add(foldKey(kind, name)); else f.delete(foldKey(kind, name));
  localStorage.setItem(FOLD_KEY, JSON.stringify([...f]));
  tableSig = null;
  piecesSig = null;
  if (state) renderProject(state.project);
}
function foldArrow(kind, name) {
  const shut = isFolded(kind, name);
  const b = el("button", { class: "fold bare", "aria-expanded": String(!shut),
    title: shut ? "show the group's items" : "hide the group's items" }, shut ? "▸" : "▾");
  b.addEventListener("click", (ev) => { ev.stopPropagation(); setFolded(kind, name, !shut); });
  return b;
}

let moveTarget = null; // { of: group } or { selected: true }
function moveTitle() {
  if (!moveTarget) return "";
  if (moveTarget.of) return `Move group ${moveTarget.of}`;
  return `Move the selected points (${selected.size})`;
}
function openMove(target) {
  moveTarget = target;
  $("move-what").textContent = moveTitle();
  $("move-panel").hidden = false;
  fillPlaces();
}

// From / to: a point of the project, or a location typed in.
function fillPlaces() {
  const pts = ((state && state.project && state.project.points) || []).filter((x) => x.xyz);
  for (const id of ["mv-from", "mv-to"]) {
    const sel = $(id), keep = sel.value;
    sel.replaceChildren(el("option", { value: "" }, "a location (x, y, z)"),
      ...pts.map((x) => el("option", { value: x.name }, `point ${x.name}`)));
    if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
    $(id + "-xyz").hidden = !!sel.value;
  }
}
function placeOf(id) {
  if ($(id).value) return { point: $(id).value };
  return { xyz: [...$(id + "-xyz").querySelectorAll("input")].map((i) => Number(i.value || 0)) };
}
function moveBody() {
  return moveTarget.of ? { of: moveTarget.of } : { names: [...selected] };
}
function grabState(on) {
  $("mv-grab").disabled = on;
  $("mv-drop").disabled = $("mv-cancel").disabled = !on;
}
function closeMove() {
  if (!$("mv-cancel").disabled) post("/api/project/grab", { op: "cancel" }).catch(() => {});
  grabState(false);
  moveTarget = null;
  $("move-panel").hidden = true;
}

// Reordering the list by dragging: point rows (the selection, when the row is in it), or a
// group's row (the whole group). Dropped on a point row: before / after it (upper / lower
// half), in its group (out of theirs if it is in none); on a group's row: points join that
// group (at its end), a group goes before / after it; on the end row: last, in no group.
let drag = null; // { names: [...] } or { group }
function clearDropMarks() {
  for (const x of document.querySelectorAll("#points .drop-before, #points .drop-after, #points .drop-into"))
    x.classList.remove("drop-before", "drop-after", "drop-into");
}
function endDrag() {
  drag = null;
  clearDropMarks();
  $("points").classList.remove("dragging");
  for (const x of document.querySelectorAll("#points tr.dragged")) x.classList.remove("dragged");
  tableSig = null;
  if (state) renderProject(state.project);
}
function wireDrag(tr, what) {
  tr.addEventListener("dragstart", (ev) => {
    if (renaming) { ev.preventDefault(); return; }
    drag = what.group ? { group: what.group }
      : { names: selected.has(what.name) && selected.size > 1 ? selectedInOrder() : [what.name] };
    ev.dataTransfer.effectAllowed = "move";
    ev.dataTransfer.setData("text/plain", drag.group || drag.names.join(", "));
    $("points").classList.add("dragging");
    const names = drag.names || [];
    for (const row of document.querySelectorAll("#points tr[data-name]"))
      if (names.includes(row.dataset.name)) row.classList.add("dragged");
    if (drag.group) tr.classList.add("dragged");
  });
  tr.addEventListener("dragend", endDrag);
}
function wireDrop(tr, at) { // at: { name } a point row, { group } a group's rows, { end: true }
  const lower = (ev) => { const r = tr.getBoundingClientRect(); return ev.clientY > r.top + r.height / 2; };
  tr.addEventListener("dragover", (ev) => {
    if (!drag) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = "move";
    clearDropMarks();
    if (at.group && drag.names) tr.classList.add("drop-into");
    else if (at.end) tr.classList.add("drop-into");
    else tr.classList.add(lower(ev) ? "drop-after" : "drop-before");
  });
  tr.addEventListener("dragleave", () => tr.classList.remove("drop-before", "drop-after", "drop-into"));
  tr.addEventListener("drop", (ev) => {
    if (!drag) return;
    ev.preventDefault();
    const d = drag, after = lower(ev);
    endDrag();
    let body;
    if (d.names) {
      if (at.name) body = { names: d.names, to: at.name, after };
      else if (at.group) body = { names: d.names, group: at.group };
      else body = { names: d.names, group: "" };
    } else {
      if (at.name) body = { of: d.group, to: at.name, after };
      else if (at.group) body = { of: d.group, to_group: at.group, after };
      else body = { of: d.group };
    }
    post("/api/project/order", body).catch(() => {});
  });
}
function nudgeSelected(step) {  // a group with all its points selected moves as one row
  const pts = (state && state.project && state.project.points) || [];
  const groups = groupNames().filter((g) => pts.filter((x) => x.group === g).every((x) => selected.has(x.name)));
  const names = pts.filter((x) => selected.has(x.name) && !groups.includes(x.group)).map((x) => x.name);
  if (!names.length && !groups.length) return Promise.resolve();
  return post("/api/project/order", { names, groups, step }).catch(() => {});
}
function addToGroup(names, group) {
  if (!names.length || !group) return Promise.resolve();
  return post("/api/project/group", { names, group })
    .then(() => log(`added ${names.join(", ")} to ${group}`)).catch(() => {});
}
function groupNames() {
  return [...new Set(((state && state.project && state.project.points) || []).map((x) => x.group).filter(Boolean))];
}

function groupSelected() {
  const names = [...selected];
  if (!names.length) return Promise.resolve();
  return post("/api/project/group", { names })
    .then((r) => log(`grouped ${names.length} point${names.length === 1 ? "" : "s"} as ${r.group} (double-click its name to rename it)`))
    .catch(() => {});
}
// Derived points from the selected points (in the list's order): tool -> [menu label, points needed].
const DERIVE = { midpoint: ["Midpoint", 2], circle: ["Circle centre", 3], sphere: ["Sphere centre", 4],
  "circle axis": ["Circle axis", 3], axis: ["Axis through", 2], plane: ["Plane", 3],
  intersection: ["Intersection (2 lines)", 4], projection: ["Projection onto the plane", 2] };
// Why the tool can't run on the selection ("" when it can).
function deriveBlock(kind, names) {
  const need = (DERIVE[kind] || ["", 2])[1];
  const pts = ((state && state.project && state.project.points) || []).filter((x) => names.includes(x.name));
  if (kind === "intersection") return names.length === 4 ? "" : "select 4 points: the first two in the list are one line, the last two the other";
  if (kind === "projection") {
    const planes = pts.filter((x) => x.derived && x.derived.kind === "plane").length;
    return planes === 1 && names.length >= 2 ? "" : "select one plane point and the points to put on it";
  }
  return names.length >= need ? "" : `select ${need} points or more`;
}
function deriveSelected(kind) {
  const names = selectedInOrder();
  const keep = $("derive-keep").checked;
  return post("/api/project/derive", { kind, names, keep })
    .then((r) => { selected.clear(); selectionChanged(); return r; }).catch(() => {});
}
function selectedInOrder() {
  return ((state && state.project && state.project.points) || []).map((x) => x.name).filter((n) => selected.has(n));
}

function deleteSelected() {
  const names = [...selected];
  if (!names.length) return Promise.resolve();
  return post("/api/project/remove", { names }).then(() => { selected.clear(); selectionChanged(); }).catch(() => {});
}

function wireMove() {
  $("move-close").addEventListener("click", closeMove);
  $("mv-apply").addEventListener("click", (ev) => {
    if (!moveTarget) return;
    const num = (id) => Number($(id).value || 0);
    const body = { offset: [num("mv-x"), num("mv-y"), num("mv-z")], axis: $("mv-axis").value, degrees: num("mv-deg") };
    if (moveTarget.of) body.of = moveTarget.of; else body.names = [...selected];
    if (body.offset.some((v) => !Number.isFinite(v)) || !Number.isFinite(body.degrees)) { log("error: type numbers for the move"); return; }
    busy(ev.target, async () => {
      const r = await post("/api/project/move", body);
      log(`moved ${r.moved.length} point${r.moved.length === 1 ? "" : "s"}: ${r.moved.slice(0, 6).join(", ")}${r.moved.length > 6 ? ", ..." : ""}`);
    });
  });
  for (const r of document.querySelectorAll('input[name="mv-mode"]')) {
    r.addEventListener("change", () => {
      for (const sec of document.querySelectorAll("#move-panel .mv-sec")) sec.hidden = sec.dataset.mode !== r.value;
    });
  }
  for (const id of ["mv-from", "mv-to"]) $(id).addEventListener("change", () => { $(id + "-xyz").hidden = !!$(id).value; });
  const moved = (r) => log(`moved ${r.moved.length} point${r.moved.length === 1 ? "" : "s"}: `
    + `${r.moved.slice(0, 6).join(", ")}${r.moved.length > 6 ? ", ..." : ""}`);
  $("mv-fromto").addEventListener("click", (ev) => {
    if (!moveTarget) return;
    busy(ev.target, async () => moved(await post("/api/project/move", { ...moveBody(), from: placeOf("mv-from"), to: placeOf("mv-to") })));
  });
  $("mv-grab").addEventListener("click", () => {
    if (!moveTarget) return;
    post("/api/project/grab", { op: "start", ...moveBody(), rotate: $("mv-w-turn").checked, translate: $("mv-w-move").checked })
      .then(() => grabState(true)).catch(() => {});
  });
  $("mv-drop").addEventListener("click", () => {
    post("/api/project/grab", { op: "drop" }).then(() => grabState(false)).catch(() => {});  // not seen: still grabbed
  });
  $("mv-cancel").addEventListener("click", () => {
    post("/api/project/grab", { op: "cancel" }).catch(() => {}).finally(() => grabState(false));
  });
  $("point-group").onclick = (ev) => busy(ev.target, groupSelected);
  $("derive-btn").onclick = (ev) => busy(ev.target, () => deriveSelected($("derive-kind").value));
  const touch = (op, extra) => post("/api/project/touch", { op, ...(extra || {}) }).catch(() => {});
  $("derive-touch").onclick = () => touch("start", { kind: $("derive-kind").value });
  $("touch-make").onclick = () => touch("make");
  $("touch-undo").onclick = () => touch("undo");
  $("touch-cancel").onclick = () => touch("cancel");
  $("derive-kind").onchange = $("derive-keep").onchange = () => { tableSig = null; if (state) renderProject(state.project); };
  $("point-move").onclick = () => openMove({ selected: true });
  $("point-up").onclick = () => nudgeSelected(-1);
  $("point-down").onclick = () => nudgeSelected(1);
  $("point-addto").onchange = () => {
    const g = $("point-addto").value;
    $("point-addto").value = "";
    addToGroup(selectedInOrder(), g);
  };
  document.addEventListener("keydown", (ev) => {  // Alt+Up / Alt+Down: the selected points up / down
    if (!ev.altKey || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") || !selected.size) return;
    if (ev.target instanceof Element && ev.target.closest("input, select, textarea")) return;
    ev.preventDefault();
    nudgeSelected(ev.key === "ArrowUp" ? -1 : 1);
  });
}

function showPointMenu(name, x, y) {
  const pt = state && state.project && state.project.points.find((p) => p.name === name);
  if (!pt) return;
  const menu = $("pt-menu");
  const xyz = pt.xyz || pt.waiting_xyz;
  const c = pt.confidence;
  const coords = xyz ? xyz.map((v) => v.toFixed(1)).join(",  ") + " mm" + (pt.xyz ? "" : " (camera, waiting)") : "not captured";
  const hide = el("button", { onclick: () => { closePointMenu(); post("/api/project/visible", { name, visible: false }).catch(() => {}); } },
    "Hide");
  const del = el("button", { class: "danger", onclick: () => { closePointMenu(); post("/api/project/remove", { name }).catch(() => {}); } },
    "Delete");
  menu.replaceChildren(
    el("div", { class: "pm-name" }, name),
    el("div", { class: "pm-line", title: "x, y, z in the project's frame" }, coords),
    el("div", { class: "pm-line " + (c ? "lvl-" + c.level : ""), title: c ? c.detail : "" },
      c ? el("span", { class: "dot" }) : "", c ? ` ${c.text}` + (c.detail ? `  (${c.detail})` : "") : "no confidence yet"),
    el("hr"), hide, del);
  if (pt.derived && pt.derived.kind === "plane") planeBoxItems(menu, pt);
  const these = selected.size > 1 && selected.has(name) ? selectedInOrder() : [name];
  const into = groupNames().filter((g) => these.some((n) => (state.project.points.find((x) => x.name === n) || {}).group !== g));
  if (into.length || pt.group) {
    menu.append(el("hr"), el("div", { class: "pm-count" }, these.length > 1 ? `add the ${these.length} selected to` : "add to"),
      ...into.map((g) => el("button", { onclick: () => { closePointMenu(); addToGroup(these, g); } }, g)));
    if (these.some((n) => (state.project.points.find((x) => x.name === n) || {}).group)) {
      menu.append(el("button", { onclick: () => { closePointMenu(); post("/api/project/group", { names: these, group: "" }).catch(() => {}); } },
        "out of its group"));
    }
  }
  if (selected.size > 1 && selected.has(name)) {
    const n = selected.size;
    const act = (text, fn, cls) => el("button", { class: cls || "", onclick: () => { closePointMenu(); fn(); } }, text);
    menu.append(el("hr"), el("div", { class: "pm-count" }, `${n} selected`),
      act("Group selected", groupSelected), act("Move selected…", () => openMove({ selected: true })),
      ...Object.entries(DERIVE).map(([k, [label]]) => {
        const why = deriveBlock(k, selectedInOrder());
        const b = act(`${label}${k === "projection" ? "" : " of these"}`, () => deriveSelected(k));
        b.disabled = !!why;
        if (why) b.title = why;
        return b;
      }),
      act(`Delete selected (${n})`, deleteSelected, "danger"));
  }
  menu.hidden = false;
  const w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = Math.min(x, window.innerWidth - w - 4) + "px";
  menu.style.top = Math.min(y, window.innerHeight - h - 4) + "px";
}

// A flat plane's bounding box: the projections onto it are held inside it.
function planeBoxItems(menu, pt) {
  const box = (names) => { closePointMenu(); post("/api/project/plane_box", { name: pt.name, names }).catch(() => {}); };
  const sel = selectedInOrder().filter((n) => n !== pt.name);
  const own = el("button", { title: "the smallest rectangle on the plane around the points it was fitted to",
    onclick: () => box(pt.derived.from) }, "Box: its own points");
  const chosen = el("button", { title: "the smallest rectangle on the plane around the selected points (3 or more)",
    onclick: () => box(sel) }, `Box: the ${sel.length} selected`);
  if (sel.length < 3) { chosen.disabled = true; chosen.title = "select 3 or more points (not the plane)"; }
  menu.append(el("hr"), el("div", { class: "pm-count" }, pt.derived.bounds
    ? `box from ${pt.derived.bounds.slice(0, 4).join(", ")}${pt.derived.bounds.length > 4 ? ", ..." : ""}` : "no box: the plane goes on forever"),
    own, chosen);
  if (pt.derived.bounds) menu.append(el("button", { onclick: () => box([]) }, "Remove the box"));
}

function wirePointMenu() {
  document.addEventListener("click", (ev) => { if (!ev.target.closest("#pt-menu")) closePointMenu(); });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closePointMenu(); });
  window.addEventListener("blur", closePointMenu);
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
  $("project-none").hidden = !!p;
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
  const before = selected.size;
  for (const n of [...selected]) if (!have.has(n)) selected.delete(n);
  if (selected.size !== before) setTimeout(selectionChanged, 0);
  $("sel-all").checked = selected.size > 0 && selected.size === have.size;
  $("point-delete").disabled = selected.size === 0;
  $("point-delete").textContent = selected.size ? `Delete selected (${selected.size})` : "Delete selected";
  $("point-group").disabled = $("point-move").disabled = selected.size === 0;
  $("point-up").disabled = $("point-down").disabled = selected.size === 0;
  const gnames = groupNames();
  const addto = $("point-addto");
  if (addto.dataset.sig !== gnames.join("|")) {
    addto.dataset.sig = gnames.join("|");
    addto.replaceChildren(el("option", { value: "" }, gnames.length ? "Add to group…" : "Add to group (none yet)"),
      ...gnames.map((g) => el("option", { value: g }, g)));
  }
  addto.disabled = selected.size === 0 || !gnames.length;
  // The tool fed by touches (Digitize): only its point is kept.
  const t = p.touch, kindNow = $("derive-kind").value;
  $("derive-touch").disabled = !p.capturing || !!t || kindNow === "projection";
  $("derive-touch").title = !p.capturing ? "start Digitize, then touch the spots with the wand"
    : kindNow === "projection" ? "a projection needs a plane point: select it with the points and Derive"
      : `touch the spots for a ${kindNow} with the wand; only the ${kindNow} point is kept`;
  $("touch-panel").hidden = !t;
  if (t) {
    $("touch-text").textContent = `Touching for a ${t.kind}: ${t.text}. Touch each spot (Add point, or hold still with auto-capture).`;
    $("touch-make").disabled = !t.ready;
    $("touch-undo").disabled = !t.names.length;
  }
  const why = deriveBlock($("derive-kind").value, selectedInOrder());
  $("derive-btn").disabled = !!why;
  $("derive-btn").title = why || ($("derive-keep").checked ? "new points that follow the selected ones"
    : "new points where the selected ones say; the selected ones leave the list");
  if (moveTarget && moveTarget.of && !p.points.some((x) => x.group === moveTarget.of)) closeMove();
  else if (moveTarget && !moveTarget.of) $("move-what").textContent = moveTitle();
  renderPieces(p.reference);
  const tsig = JSON.stringify([p.points, p.groups, p.current, allOn, [...selected], [...folded()]]);
  if (tsig === tableSig || drag) return;  // not rebuilt under a drag
  tableSig = tsig;
  const body = $("points").querySelector("tbody");
  const rows = [];
  let group = "";
  for (const pt of p.points) {
    let after = false;  // the first point in no group after a group: a line between them
    if ((pt.group || "") !== group) {
      after = !!group && !pt.group;
      group = pt.group || "";
      if (group) {
        rows.push(groupRow(group, p.points));
        if (!isFolded("points", group)) rows.push(groupActsRow(group));
      }
    }
    if (group && isFolded("points", group)) continue;
    const waiting = !pt.xyz && pt.waiting_xyz;
    const xyz = pt.xyz || pt.waiting_xyz || [null, null, null];
    const nameCell = el("td", { class: "name-cell" + (pt.derived ? " derived" : ""),
      title: pt.derived ? `${pt.derived.kind} of ${pt.derived.from.join(", ")} (double-click to rename)` : "double-click to rename" },
      pt.name);
    nameCell.addEventListener("dblclick", (ev) => {
      ev.stopPropagation();
      startEdit(nameCell, pt.name, (v) => post("/api/project/rename", { name: pt.name, new: v }));
    });
    const line = pt.group && (p.groups || {})[pt.group];
    if (line && line.line === "spline") {  // the point's tangent size in the spline
      const size = line.tangents[pt.name] ?? 1;
      const tan = el("input", { type: "number", class: "tan", min: "0", max: "5", step: "0.1", value: String(size),
        "aria-label": `tangent size at ${pt.name}`,
        title: "tangent size here: 1 the usual curve, 0 a sharp corner, more is rounder and fuller (0 to 5)" });
      for (const t of ["click", "mousedown", "dblclick"]) tan.addEventListener(t, (ev) => ev.stopPropagation());
      tan.addEventListener("change", () => {
        post("/api/project/tangent", { group: pt.group, name: pt.name, size: Number(tan.value) }).catch(() => { tan.value = String(size); });
      });
      nameCell.append(tan);
      nameCell.classList.add("has-tan");
    }
    const coordCells = xyz.map((v, i) => {
      const td = el("td", { class: "coord" + (waiting ? " waiting" : ""),
        title: waiting ? "camera coordinates: waiting for the board (join it in Digitize)"
          : pt.derived ? "derived: it follows its points" : "double-click to type a value" },
        v === null ? "" : v.toFixed(1));
      if (!waiting && !pt.derived) {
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
      anchor = pt.name;
      selectionChanged();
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
    const tr = el("tr", { "data-name": pt.name, draggable: "true", class: (pt.name === p.current ? "current " : "") + (pt.captures ? "done" : "")
                          + (pt.hidden || !allOn ? " hidden-pt" : "") + (selected.has(pt.name) ? " sel" : "")
                          + (pt.group ? " in-group" : "") + (after ? " after-group" : "") },
      el("td", { class: "sel-cell" }, box), el("td", { class: "eye-cell" }, eye), nameCell, ...coordCells, confCell,
      el("td", { class: "x-cell" }, del));
    tr.addEventListener("click", (ev) => clickPoint(pt.name, ev, false));
    tr.addEventListener("contextmenu", (ev) => { ev.preventDefault(); showPointMenu(pt.name, ev.clientX, ev.clientY); });
    wireDrag(tr, { name: pt.name });
    wireDrop(tr, { name: pt.name });
    rows.push(tr);
  }
  const end = el("tr", { class: "drop-end" }, el("td", { colspan: "8" }, "drop here: the end of the list, in no group"));
  wireDrop(end, { end: true });
  rows.push(end);
  body.replaceChildren(...rows);
}

// The project's reference pieces (its map): what is in use, so a piece isn't placed twice.
let piecesSig = null;
const pieceSel = new Set(); // markers ticked, to group
function renderPieces(r) {
  const sig = JSON.stringify([r, [...pieceSel], [...folded()]]);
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
  // Laid out like the point list: a row per piece (centre x, y, z mm in the origin's frame),
  // a group of markers as a heading with its markers under it, then the removed and the seen.
  const C = 7;
  const nameCell = (x) => el("td", { class: "name-cell", title: x.size }, x.name, el("span", { class: "size" }, x.size));
  const mm = (xyz) => (xyz || [null, null, null]).map((v) =>
    el("td", { class: "coord", title: "centre, mm, in the origin's frame" }, v === null || v === undefined ? "" : v.toFixed(1)));
  const heading = (text, cls) => el("tr", { class: "group " + (cls || "") }, el("td", { colspan: String(C) }, text));
  const button = (text, title, url, body, cls) => {
    const b = el("button", { class: cls || "small", title }, text);
    b.addEventListener("click", (ev) => { ev.stopPropagation(); post(url, body).catch(() => {}); });
    return b;
  };
  const originBtn = (x) => x.origin ? el("span", { class: "tag", title: "the origin: points are measured in its frame" }, "origin")
    : (x.kind === "board" || x.kind === "group")
    ? button("make origin", `measure from ${x.name}: its frame becomes the points' frame (the points move with it, ` +
      "staying where they are); the current origin becomes an ordinary piece", "/api/project/piece_origin", { key: x.key })
    : "";
  const removeBtn = (x, what) => x.origin ? ""
    : button("✕", what || `remove ${x.name} from the reference`, "/api/project/piece_remove", { key: x.key }, "row-x");
  const rows = [];
  const inUseList = pieces.filter((x) => !x.removed);
  let lastLoose = true;
  for (const x of inUseList) {
    if (x.members) {
      lastLoose = false;
      rows.push(el("tr", { class: "group" + (x.origin ? " origin" : "") },
        el("td", { colspan: String(C) },
          foldArrow("pieces", x.key), el("span", { class: "g-name" }, x.name), el("span", { class: "g-count" }, x.size),
          el("span", { class: "g-acts" }, originBtn(x),
            button("ungroup", "back to single markers, where the group puts them", "/api/project/piece_ungroup", { key: x.key }),
            removeBtn(x, `remove the whole group ${x.name} from the reference`)))));
      for (const mb of isFolded("pieces", x.key) ? [] : x.members) {
        rows.push(el("tr", { class: "in-group" + (mb.out ? " removed" : ""),
          title: mb.out ? `${mb.name} is out of the group (listed under removed)` : "" },
          el("td", { class: "sel-cell" }), el("td", { class: "name-cell" }, mb.name),
          ...mm(mb.xyz), el("td", {}),
          el("td", { class: "x-cell" }, mb.out ? "" : button("✕", `take ${mb.name} out of the group`,
            "/api/project/piece_remove", { key: mb.key }, "row-x"))));
      }
      continue;
    }
    if (!lastLoose) rows.push(heading("not in a group", "loose"));
    lastLoose = true;
    let pick = "";
    if (groupable.has(x.key)) {
      pick = el("input", { type: "checkbox", "aria-label": "select " + x.name + " to group" });
      pick.checked = pieceSel.has(x.key);
      pick.addEventListener("change", () => {
        if (pick.checked) pieceSel.add(x.key); else pieceSel.delete(x.key);
        renderPieces(r);
      });
    }
    rows.push(el("tr", { class: (x.origin ? "origin" : "") + (pieceSel.has(x.key) ? " sel" : "") },
      el("td", { class: "sel-cell" }, pick), nameCell(x), ...mm(x.xyz), el("td", { class: "acts" }, originBtn(x)),
      el("td", { class: "x-cell" }, removeBtn(x))));
  }
  const removed = pieces.filter((x) => x.removed);
  if (removed.length) {
    rows.push(heading("removed: ignored while they stay here; place one somewhere else to use it there, or add it back",
      "loose"));
  }
  for (const x of removed) {
    rows.push(el("tr", { class: "removed" }, el("td", { class: "sel-cell" }),
      nameCell(x), ...mm(x.xyz), el("td", { class: "acts", colspan: "2" },
        button("add back", `put ${x.name} back where it was measured`, "/api/project/piece_restore", { key: x.key }))));
  }
  const seen = (r && r.seen) || [];
  if (seen.length) rows.push(heading("seen, not joined yet: keep it in view with the reference, the camera still", "loose seen"));
  for (const s of seen) {
    rows.push(el("tr", { class: "seen" }, el("td", { class: "sel-cell" }), el("td", { class: "name-cell" }, s),
      el("td", { colspan: String(C - 2) })));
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
    busy(ev.target, deleteSelected);
  };
  $("sel-all").addEventListener("change", (ev) => {
    const pts = (state && state.project && state.project.points) || [];
    selected.clear();
    if (ev.target.checked) for (const x of pts) selected.add(x.name);
    selectionChanged();
  });
}

window.addEventListener("DOMContentLoaded", async () => {
  wireSplitters();
  wireMenus();
  wireWindows();
  wireFile();
  wireUndo();
  wirePointMenu();
  wireMove();
  wireSets();
  wireClickAway();
  wireBoards();
  wireLayout();
  wireProject();
  wire();
  await loadOptions();
  await loadSettings();
  applySettings();
  connect();
});
