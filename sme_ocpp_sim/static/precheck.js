"use strict";
// SME OCPPSim - Pre-check page (cert suites in the running app). Loaded after app.js and uses its helpers (api, fail,
// h, t, $, enc, pretty, S). Polls only while the dialog is open.
//
// GET /api/precheck/suites, /cases?suite=, /diagram?suite=&case= (server-rendered SVG, step groups with data-step /
// data-track, plus the planned steps), /current?case= (run state, banner items "next", step records of a case),
// /step?case=&track=&step=, /result?format=json|junit; POST /run {suite, cases, params, mode}, /next, /mode {mode},
// /operator {action}, /abort.
//
// Global entry point: openPrecheckPanel().

(() => {
  const POLL_MS = 1000;
  const NOTICE_MS = 6000;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const MAIN_PARAMS = ["cp", "tag", "reply_within", "operator_within"];
  const RESULT_CLASS = { pass: "b-ok", fail: "b-bad", error: "b-bad", aborted: "b-bad", incomplete: "b-warn",
    running: "b-run", skipped: "b-muted", not_run: "b-muted" };
  const STEP_CLASS = { pass: "b-ok", running: "b-run", no_operator: "b-warn", fail: "b-bad", error: "b-bad",
    aborted: "b-bad", skipped: "b-muted", pending: "b-muted", planned: "b-muted" };
  const PC = { suites: [], suite: null, info: null, checked: new Set(), view: null, follow: true, st: null,
    diagramKey: null, planned: [], fetched: 0, timer: null, tick: null, busy: false, again: false,
    casesSig: null, scrolledTo: null, rowShown: null, noticeTimer: null };

  const versionOf = (suite) => String(suite || "").replace(/^cert\//, "");
  const mmss = (s) => {
    const v = Math.max(0, Math.round(s));
    return `${Math.floor(v / 60)}:${String(v % 60).padStart(2, "0")}`;
  };
  const resultBadge = (r, why) => h("span", { class: `badge ${RESULT_CLASS[r] || ""}`, title: why || null },
    t(`pc.result.${r || "not_run"}`));
  // The run state only counts for the suite on screen (another suite's run is not shown as this one's).
  const runOf = () => (PC.st && PC.st.state !== "idle" && PC.st.suite === PC.suite ? PC.st : null);
  const running = () => !!PC.st && (PC.st.state === "running" || PC.st.state === "aborting");
  // A step's diagram track / step id: a run's records carry them as dtrack / sid (beside the runner's track / id),
  // the planned steps of /diagram only as track / id.
  const dtrackOf = (s) => s.dtrack ?? s.track;
  const sidOf = (s) => s.sid ?? s.id;
  const PAD_PX = 10;   // the diagram box's top / bottom padding (style.css .pc-diagram)
  const svgScale = (svg) => (svg ? svg.getBoundingClientRect().width / svg.viewBox.baseVal.width || 1 : 1);
  const stepName = (s) => (s.label && s.label.kind ? `${t(`pc.kind.${s.label.kind}`)}: ${s.label.subject}`
    : (s.label && s.label.subject) || s.kind);

  // Messages inside the dialog (a page toast would sit under the modal).
  function notice(text, kind) {
    const el = $("pcNotice");
    el.textContent = text;
    el.className = `pc-notice ${kind || ""}`;
    el.hidden = !text;
    clearTimeout(PC.noticeTimer);
    if (text && kind !== "warn") PC.noticeTimer = setTimeout(() => { el.hidden = true; }, NOTICE_MS);
  }

  // ------------------------------------------------------------------ suites, params, cases

  async function loadSuites() {
    if (PC.suites.length) return;
    try { PC.suites = (await api("GET", "/api/precheck/suites")).suites || []; } catch (e) { fail(e); return; }
    $("pcSuite").replaceChildren(...PC.suites.map((s) => h("option", { value: s.name, title: s.title }, s.name)));
    await selectSuite(PC.suites[0] && PC.suites[0].name);
  }

  async function selectSuite(name) {
    if (!name) return;
    PC.suite = name;
    $("pcSuite").value = name;
    PC.checked.clear();
    try { PC.info = await api("GET", `/api/precheck/cases?suite=${enc(name)}`); } catch (e) { fail(e); return; }
    $("pcProfile").replaceChildren(h("option", { value: "" }, t("pc.filter.all_profiles")),
      ...PC.info.profiles.map((p) => h("option", { value: p }, p)));
    $("pcCov").value = "";
    $("pcSearch").value = "";
    renderParams();
    PC.casesSig = null;
    await filterChanged();
    renderControls();
    renderBanner();
  }

  // A suite or filter change: when the case on screen is no longer listed, show the first listed one.
  async function filterChanged() {
    const rows = shownCases();
    renderCases(true);
    if (!rows.some((c) => c.id === PC.view)) {
      const first = rows.find((c) => c.status === "covered") || rows[0];
      if (first) await showCase(first.id, false);
      else clearCase();
    }
  }

  // The charger the cases run on: keep the suite default when it is configured, else the first charger of the
  // suite's OCPP version.
  function defaultCp() {
    const ids = [...S.chargers.keys()];
    const def = PC.info.params.cp;
    if (ids.includes(def)) return def;
    const v = versionOf(PC.suite);
    const same = [...S.chargers.values()].find((c) => c.ocpp_version === v);
    return same ? same.id : def;
  }

  function paramInput(name, value) {
    const attrs = { id: `pcP_${name}`, "data-param": name, "data-default": String(value), value: String(value) };
    if (name === "cp") attrs.list = "pcChargers";
    return h("label", { class: "pc-param" }, h("span", null, name), h("input", attrs));
  }

  function renderParams() {
    const params = PC.info.params || {};
    const main = MAIN_PARAMS.filter((k) => k in params);
    const rest = Object.keys(params).filter((k) => !main.includes(k));
    $("pcParamMain").replaceChildren(...main.map((k) => paramInput(k, params[k])));
    $("pcParamMore").replaceChildren(...rest.map((k) => paramInput(k, params[k])));
    $("pcChargers").replaceChildren(...[...S.chargers.keys()].map((id) => h("option", { value: id })));
    const cp = $("pcP_cp");
    if (cp) cp.value = defaultCp();
  }

  // Only the parameters changed from the suite default go to the server (a case keeps its own defaults).
  function paramValues() {
    const out = {};
    for (const el of document.querySelectorAll("#dlgPrecheck [data-param]")) {
      if (el.value !== el.dataset.default) out[el.dataset.param] = el.value;
    }
    return out;
  }

  function caseResult(id) {
    const run = runOf();
    return (run && (run.cases || []).find((x) => x.id === id)) || null;
  }

  function shownCases() {
    if (!PC.info) return [];
    const prof = $("pcProfile").value, cov = $("pcCov").value, q = $("pcSearch").value.trim().toLowerCase();
    return PC.info.cases.filter((c) => (!prof || c.profile === prof) && (!cov || c.status === cov)
      && (!q || c.id.toLowerCase().includes(q) || c.title.toLowerCase().includes(q)));
  }

  // Re-rendered only when something it shows changed (keeps the list's scroll and focus between polls).
  function renderCases(force) {
    const rows = shownCases();
    const run = runOf();
    const sig = JSON.stringify([PC.suite, rows.map((c) => c.id), [...PC.checked], PC.view, running(),
      run && run.current, run && run.cases]);
    if (!force && sig === PC.casesSig) return;
    PC.casesSig = sig;
    const covered = rows.filter((c) => c.status === "covered");
    $("pcAll").checked = covered.length > 0 && covered.every((c) => PC.checked.has(c.id));
    $("pcCount").textContent = t("pc.count", { shown: rows.length, checked: PC.checked.size });
    $("pcCases").replaceChildren(...rows.map((c) => {
      const res = caseResult(c.id);
      const chk = h("input", { type: "checkbox", disabled: c.status !== "covered" || running(),
        checked: PC.checked.has(c.id), "aria-label": c.id,
        onchange: (e) => { if (e.target.checked) PC.checked.add(c.id); else PC.checked.delete(c.id); renderCases(); },
        onclick: (e) => e.stopPropagation() });
      const cls = ["pc-case", c.id === PC.view ? "sel" : "", run && c.id === run.current ? "cur" : "",
        c.status !== "covered" ? "nc" : ""].filter(Boolean).join(" ");
      return h("div", { class: cls, "data-case": c.id, title: c.reason || c.title, onclick: () => showCase(c.id, true) },
        chk,
        h("div", { class: "pc-case-t" }, h("b", null, c.id), h("span", null, c.title)),
        res ? resultBadge(res.result, res.message)
          : h("span", { class: `badge b-muted pc-cov-${c.status}` }, t(`pc.cov.${c.status}`)));
    }));
    // keep the case on screen (the running one while following) visible, with a margin
    const row = $("pcCases").querySelector(".pc-case.sel");
    if (row && PC.rowShown !== PC.view) row.scrollIntoView({ block: "nearest" });
    PC.rowShown = PC.view;
  }

  // ------------------------------------------------------------------ diagram and steps

  function clearCase() {
    PC.view = null;
    PC.diagramKey = null;
    PC.planned = [];
    $("pcCaseTitle").textContent = "";
    $("pcCaseReason").textContent = "";
    $("pcDiagram").replaceChildren();
    renderSteps([]);
  }

  // Lane headers stay at the top while the diagram scrolls: they move into one group drawn last, shifted by the
  // scroll offset (see the scroll listener below).
  function stickyHeads(svg) {
    const heads = [...svg.querySelectorAll(".sq-head, .sq-head-t")];
    if (!heads.length) return;
    const r = svg.querySelector("rect.sq-head");
    const g = document.createElementNS(SVG_NS, "g");
    g.setAttribute("class", "sq-heads");
    const bg = document.createElementNS(SVG_NS, "rect");
    bg.setAttribute("class", "sq-heads-bg");
    bg.setAttribute("x", "0");
    bg.setAttribute("y", "0");
    bg.setAttribute("width", String(svg.viewBox.baseVal.width));
    bg.setAttribute("height", String(Number(r.getAttribute("y")) + Number(r.getAttribute("height")) + 6));
    g.append(bg, ...heads);
    svg.append(g);
  }

  async function showCase(id, byUser) {
    if (!id) return;
    const changed = PC.view !== id;
    PC.view = id;
    if (byUser) {
      const run = runOf();
      PC.follow = !!run && run.state === "running" && id === run.current;
    }
    $("pcFollow").checked = PC.follow;
    const c = PC.info && PC.info.cases.find((x) => x.id === id);
    $("pcCaseTitle").textContent = c ? `${c.id} - ${c.title}` : id;
    $("pcCaseReason").textContent = c && c.reason ? c.reason : "";
    const key = `${PC.suite}/${id}`;
    if (PC.diagramKey !== key) {
      PC.diagramKey = key;
      PC.planned = [];
      PC.scrolledTo = null;
      const box = $("pcDiagram");
      if (changed) { box.scrollTop = 0; box.scrollLeft = 0; }
      if (!c || !c.file) {
        box.replaceChildren(h("p", { class: "empty" }, t("pc.no_diagram")));
      } else {
        try {
          const d = await api("GET", `/api/precheck/diagram?suite=${enc(PC.suite)}&case=${enc(id)}`);
          if (PC.diagramKey !== key) return;
          box.innerHTML = d.svg;   // server-rendered from the scenario YAML, values escaped by diagram.py
          box.scrollTop = 0;
          const svg = box.querySelector("svg");
          if (svg) {
            svg.removeAttribute("width");    // fit the box width; the viewBox keeps the proportions
            svg.removeAttribute("height");
            stickyHeads(svg);
          }
          for (const g of box.querySelectorAll(".sq-step")) {
            g.addEventListener("click", () => openStep(id, g.dataset.track, g.dataset.step));
          }
          PC.planned = d.steps || [];
          if (d.description) $("pcCaseReason").textContent = [c.reason, d.description].filter(Boolean).join(" · ");
        } catch (e) { box.replaceChildren(h("p", { class: "err" }, e.message)); }
      }
    }
    renderCases();
    if (byUser) await refresh();
    else renderViewSteps();
  }

  // The steps of the case on screen: its records in the run on screen, else the planned steps.
  function viewSteps() {
    const run = runOf();
    const recs = run && run.case === PC.view ? (run.steps || []) : [];
    return recs.length ? recs : PC.planned;
  }

  function renderViewSteps() {
    const run = runOf();
    const steps = viewSteps();
    // a running pre-check that does not include the case on screen: its planned steps, with a note
    renderSteps(steps, running() && !!run && !!PC.view && !caseResult(PC.view));
    markDiagram(steps, run && run.case === PC.view ? run.next : []);
  }

  // The records of a diagram step: same diagram track, the step id without a repeat round (#n); the last wins.
  function markDiagram(steps, next) {
    const box = $("pcDiagram");
    const by = new Map();
    for (const s of steps) by.set(`${dtrackOf(s)}\u0000${sidOf(s)}`, s);
    const nextKeys = new Set((next || []).map((n) => `${n.dtrack}\u0000${n.sid}`));
    for (const old of box.querySelectorAll(".sq-hl")) old.remove();
    for (const g of box.querySelectorAll(".sq-step")) {
      const k = `${g.dataset.track}\u0000${g.dataset.step}`;
      const s = by.get(k);
      g.setAttribute("class", ["sq-step", s && s.status !== "planned" ? `st-${s.status}` : "",
        nextKeys.has(k) ? "st-next" : ""].filter(Boolean).join(" "));
    }
    // The step that runs / waits now: a filled background, centred in view once when it changes.
    const live = box.querySelector(".sq-step.st-next, .sq-step.st-running");
    if (!live) { PC.scrolledTo = null; return; }
    // the box covers every element of the step (its labels included), measured after the bold style applied
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const el of live.querySelectorAll("text, line, rect")) {
      const e = el.getBBox();
      x0 = Math.min(x0, e.x); y0 = Math.min(y0, e.y); x1 = Math.max(x1, e.x + e.width); y1 = Math.max(y1, e.y + e.height);
    }
    const b = { x: x0, y: y0, width: x1 - x0, height: y1 - y0 };
    const hl = document.createElementNS(SVG_NS, "rect");
    hl.setAttribute("class", "sq-hl");
    for (const [a, v] of [["x", b.x - 10], ["y", b.y - 6], ["width", b.width + 20], ["height", b.height + 12],
      ["rx", 4]]) hl.setAttribute(a, String(v));
    live.insertBefore(hl, live.firstChild);
    const key = `${PC.diagramKey}/${live.dataset.track}/${live.dataset.step}`;
    const k = svgScale(live.ownerSVGElement);
    if (key !== PC.scrolledTo) box.scrollTop = Math.max(0, PAD_PX + (b.y + b.height / 2) * k - box.clientHeight / 2);
    PC.scrolledTo = key;
  }

  function renderSteps(steps, notInRun) {
    const box = $("pcSteps");
    const note = notInRun ? h("p", { class: "muted" }, t("pc.steps.not_in_run")) : null;
    if (!steps.length) {
      box.replaceChildren(...[note, h("p", { class: "empty" }, t("pc.steps.none"))].filter(Boolean));
      return;
    }
    const multi = new Set(steps.map((s) => s.track)).size > 1;
    box.replaceChildren(...[note].filter(Boolean), h("table", { class: "tbl pc-steptbl" },
      h("thead", null, h("tr", null, ...["pc.col.step", "pc.col.kind", "pc.col.status", "pc.col.message"]
        .map((k) => h("th", null, t(k))))),
      h("tbody", null, ...steps.map((s) => h("tr", { onclick: () => openStep(PC.view, dtrackOf(s), sidOf(s), s) },
        h("td", null, multi ? `${s.track} ${s.id}` : s.id),
        h("td", null, stepName(s)),
        h("td", null, h("span", { class: `badge ${STEP_CLASS[s.status] || ""}` }, t(`pc.step.${s.status}`)),
          s.acked ? h("span", { class: "muted" }, ` ${t("pc.acked_short")}`) : null),
        h("td", { class: "wrap" }, s.message || h("span", { class: "muted" }, s.desc || "")))))));
  }

  // ------------------------------------------------------------------ banner

  function renderBanner() {
    const st = runOf();
    const box = $("pcBanner");
    if (!st) {
      box.className = "pc-banner idle";
      box.replaceChildren(h("span", { class: "muted" }, t("pc.banner.idle")));
      return;
    }
    if (st.state === "done") {
      box.className = `pc-banner done r-${st.result || "error"}`;
      const c = st.counts || {};
      box.replaceChildren(h("b", null, t("pc.banner.done")), " ", resultBadge(st.result || "error", st.error), " ",
        h("span", null, t("pc.banner.counts", { pass: c.pass || 0, fail: c.fail || 0, incomplete: c.incomplete || 0,
          error: (c.error || 0) + (c.aborted || 0), skipped: c.skipped || 0 })),
        h("span", { class: "muted" }, ` ${t("pc.banner.note")}`));
      return;
    }
    const items = st.next || [];
    box.className = "pc-banner live";
    if (!items.length) {
      box.replaceChildren(h("b", null, t("pc.banner.next")), " ",
        h("span", { class: "muted" }, t(st.state === "aborting" ? "pc.banner.aborting" : "pc.banner.between")));
      return;
    }
    box.replaceChildren(...items.map((n) => {
      const text = n.prompt || n.what;
      const kids = [h("b", { class: "pc-next-l" }, t("pc.banner.next")),
        h("span", { class: `pc-actor a-${n.actor}` }, t(`pc.actor.${n.actor}`)),
        h("span", { class: "pc-what", title: text }, text),
        h("span", { class: "muted" }, `${st.current} · ${t("pc.step_n", { n: n.index, m: n.total })}`)];
      if (n.window_s != null) {
        kids.push(h("span", { class: "pc-chip", "data-remaining": n.remaining_s == null ? "" : n.remaining_s,
          "data-kind": n.window_kind || "wall", "data-window": n.window_s },
        countdownText(n.remaining_s, n.window_s, n.window_kind)));
      }
      if (n.phase === "paused") {
        kids.push(h("button", { class: "btn small primary", type: "button", onclick: nextStep }, t("pc.next_step")));
      }
      if (n.operator) {
        kids.push(h("button", { class: "btn small", type: "button", disabled: n.acked, onclick: () => operator("done") },
          t("pc.op.done")));
        kids.push(h("button", { class: "btn small danger", type: "button", onclick: () => operator("skip") },
          t("pc.op.skip")));
        if (n.acked) kids.push(h("span", { class: "muted" }, t("pc.op.acked")));
      }
      return h("div", { class: `pc-next ph-${n.phase}` }, ...kids);
    }));
  }

  function countdownText(remaining, windowS, kind) {
    const sim = kind === "sim" ? ` ${t("pc.sim")}` : "";
    if (remaining == null || remaining === "") return t("pc.window", { w: mmss(windowS) }) + sim;
    return t("pc.left", { left: mmss(remaining), w: mmss(windowS) }) + sim;
  }

  // Wall windows count down locally between polls.
  function tickCountdown() {
    const dt = (Date.now() - PC.fetched) / 1000;
    for (const el of document.querySelectorAll("#pcBanner .pc-chip")) {
      if (el.dataset.remaining === "" || el.dataset.kind !== "wall") continue;
      el.textContent = countdownText(Number(el.dataset.remaining) - dt, Number(el.dataset.window), "wall");
    }
  }

  // ------------------------------------------------------------------ state

  function renderControls() {
    const live = running();
    $("pcRunSel").disabled = live;
    $("pcRunAll").disabled = live;
    $("pcAbort").disabled = !live;
    $("pcSuite").disabled = live;
    const run = runOf();
    const done = !!run && run.state === "done" && !run.error;
    for (const id of ["pcJson", "pcJunit"]) {
      const a = $(id);
      a.classList.toggle("disabled", !done);
      if (done) { a.removeAttribute("aria-disabled"); a.removeAttribute("tabindex"); }
      else { a.setAttribute("aria-disabled", "true"); a.setAttribute("tabindex", "-1"); }
    }
    $("pcStatus").textContent = !run ? "" : t("pc.status", { suite: run.suite, state: t(`pc.state.${run.state}`),
      mode: t(`pc.mode.${run.mode}`), current: run.current || run.case || "-" });
    $("pcError").textContent = (run && run.error) || "";
    $("pcHint").hidden = $("pcMode").value !== "step";
  }

  // One request at a time; a refresh asked for meanwhile runs once right after.
  async function refresh() {
    if (PC.busy) { PC.again = true; return; }
    PC.busy = true;
    try {
      do {
        PC.again = false;
        const q = PC.view && !PC.follow ? `?case=${enc(PC.view)}` : "";
        const st = await api("GET", `/api/precheck/current${q}`);
        PC.fetched = Date.now();
        PC.st = st;
        // while a run is active the page shows its suite
        if (running() && st.suite !== PC.suite) await selectSuite(st.suite);
        // not while the user's own mode change is on its way (the answer would flip the select back)
        if (st.state === "running" && !PC.modePosting && $("pcMode").value !== st.mode) $("pcMode").value = st.mode;
        const run = runOf();
        if (PC.follow && run && run.current && run.current !== PC.view) await showCase(run.current, false);
        renderControls();
        renderBanner();
        renderCases();
        renderViewSteps();
      } while (PC.again);
    } catch (e) { $("pcError").textContent = e.message; }
    finally { PC.busy = false; }
  }

  // ------------------------------------------------------------------ actions

  async function run(all) {
    const body = { suite: PC.suite, params: paramValues(), mode: $("pcMode").value };
    if (!all) {
      const ids = PC.info.cases.filter((c) => PC.checked.has(c.id) && c.status === "covered").map((c) => c.id);
      if (!ids.length) { notice(t("pc.none_selected"), "err"); return; }
      body.cases = ids;
    }
    try {
      const r = await api("POST", "/api/precheck/run", body);
      PC.follow = true;
      PC.casesSig = null;
      if (r.ignored_params && r.ignored_params.length) {
        notice(t("pc.ignored", { names: r.ignored_params.join(", ") }), "warn");
      } else notice(t("pc.started", { suite: PC.suite }), "ok");
    } catch (e) { notice(String(e.message || e), "err"); }
    await refresh();
  }

  async function post(url, body) {
    try { await api("POST", url, body); } catch (e) { notice(String(e.message || e), "err"); }
    await refresh();
  }
  const nextStep = () => post("/api/precheck/next");
  const operator = (action) => post("/api/precheck/operator", { action });

  async function changeMode() {
    renderControls();
    if (!running()) return;
    PC.modePosting = true;
    try { await api("POST", "/api/precheck/mode", { mode: $("pcMode").value }); }
    catch (e) { notice(String(e.message || e), "err"); }
    finally { PC.modePosting = false; }
    await refresh();
  }

  // ------------------------------------------------------------------ step details

  async function openStep(caseId, dtrack, sid, rec) {
    const steps = PC.st && PC.st.case === caseId ? PC.st.steps || [] : [];
    const s = rec && rec.status !== "planned" ? rec
      : [...steps].reverse().find((x) => dtrackOf(x) === dtrack && sidOf(x) === sid);
    if (!s) { notice(t("pc.step.not_run"), "err"); return; }
    let d;
    try {
      d = await api("GET", `/api/precheck/step?case=${enc(caseId)}&track=${enc(s.track)}&step=${enc(s.id)}`);
    } catch (e) { notice(String(e.message || e), "err"); return; }
    $("pcStepTitle").textContent = `${caseId} · ${s.track} · ${t("pc.col.step")} ${s.id} · ${stepName(s)}`;
    const r = d.record || {};
    const frames = d.frames || [];
    $("pcStepBody").replaceChildren(
      h("div", { class: "pc-stepgrid" },
        h("div", null, h("h4", null, t("pc.detail.expected")),
          h("pre", { class: "json" }, JSON.stringify(d.expected || {}, null, 2))),
        h("div", null, h("h4", null, t("pc.detail.actual")),
          h("p", null, h("span", { class: `badge ${STEP_CLASS[r.status] || ""}` }, t(`pc.step.${r.status || "pending"}`)),
            " ", r.message || ""),
          frames.length ? frames.map((f) => h("div", { class: "pc-frame" },
            h("div", { class: "muted" }, f.missing ? t("pc.detail.frame_gone", { seq: f.seq })
              : `#${f.seq} ${f.direction === "tx" ? "CP → CSMS" : "CSMS → CP"} ${f.message_type || ""} ${f.action || ""}`),
            f.missing ? null : h("pre", { class: "json" }, pretty(f.raw))))
            : h("p", { class: "muted" }, t("pc.detail.no_frames")))));
    $("dlgPcStep").showModal();
  }

  // ------------------------------------------------------------------ open / wiring

  function stopTimers() {
    if (PC.timer) clearInterval(PC.timer);
    if (PC.tick) clearInterval(PC.tick);
    PC.timer = PC.tick = null;
  }

  async function openPrecheckPanel() {
    const dlg = $("dlgPrecheck");
    if (!dlg.open) dlg.showModal();
    stopTimers();
    $("pcError").textContent = "";
    await loadSuites();
    PC.timer = setInterval(refresh, POLL_MS);
    PC.tick = setInterval(tickCountdown, 250);
    await refresh();
  }

  $("dlgPrecheck").addEventListener("close", stopTimers);
  // the step details close on Esc (native), the Close button and a click on the backdrop
  $("dlgPcStep").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });
  $("pcDiagram").addEventListener("scroll", (e) => {
    const g = e.currentTarget.querySelector(".sq-heads");
    if (!g) return;
    const shift = Math.max(0, e.currentTarget.scrollTop - PAD_PX) / svgScale(g.ownerSVGElement);
    g.setAttribute("transform", `translate(0 ${shift})`);
  });
  $("pcSuite").addEventListener("change", (e) => selectSuite(e.target.value));
  $("pcMode").addEventListener("change", changeMode);
  for (const id of ["pcProfile", "pcCov"]) $(id).addEventListener("change", filterChanged);
  $("pcSearch").addEventListener("input", filterChanged);
  $("pcAll").addEventListener("change", (e) => {
    for (const c of shownCases()) {
      if (c.status !== "covered") continue;
      if (e.target.checked) PC.checked.add(c.id); else PC.checked.delete(c.id);
    }
    renderCases();
  });
  $("pcFollow").addEventListener("change", (e) => { PC.follow = e.target.checked; refresh(); });
  $("pcRunSel").addEventListener("click", () => run(false));
  $("pcRunAll").addEventListener("click", () => run(true));
  $("pcAbort").addEventListener("click", () => post("/api/precheck/abort"));
  window.openPrecheckPanel = openPrecheckPanel;
})();
