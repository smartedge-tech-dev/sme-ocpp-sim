"use strict";
// SME OCPPSim - Pre-check page (cert suites in the running app). Loaded after app.js and uses its helpers (api, fail,
// h, t, $, enc, pretty, S). Polls only while the dialog is open.
//
// GET /api/precheck/suites, /cases?suite=, /diagram?suite=&case= (server-rendered SVG, step groups with data-step /
// data-track), /current?case= (run state, banner items "next", step records of a case), /step?case=&track=&step=,
// /result?format=json|junit; POST /run {suite, cases, params, mode}, /next, /mode {mode}, /operator {action},
// /abort.
//
// Global entry point: openPrecheckPanel().

(() => {
  const POLL_MS = 1000;
  const MAIN_PARAMS = ["cp", "tag", "reply_within", "operator_within"];
  const RESULT_CLASS = { pass: "b-ok", fail: "b-bad", error: "b-bad", aborted: "b-bad", incomplete: "b-warn",
    running: "b-run", skipped: "b-muted", not_run: "b-muted" };
  const STEP_CLASS = { pass: "b-ok", running: "b-run", no_operator: "b-warn", fail: "b-bad", error: "b-bad",
    aborted: "b-bad", skipped: "b-muted", pending: "b-muted" };
  const PC = { suites: [], suite: null, info: null, checked: new Set(), view: null, follow: true, st: null,
    diagram: null, diagramKey: null, fetched: 0, timer: null, tick: null, busy: false };

  const versionOf = (suite) => String(suite || "").replace(/^cert\//, "");
  const mmss = (s) => {
    const v = Math.max(0, Math.round(s));
    return `${Math.floor(v / 60)}:${String(v % 60).padStart(2, "0")}`;
  };
  const resultBadge = (r) => h("span", { class: `badge ${RESULT_CLASS[r] || ""}` }, t(`pc.result.${r || "not_run"}`));
  const running = () => !!PC.st && PC.st.state === "running";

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
    renderParams();
    renderCases();
    const first = PC.info.cases.find((c) => c.status === "covered");
    if (!PC.view || !PC.info.cases.some((c) => c.id === PC.view)) await showCase(first && first.id, false);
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
    const c = PC.st && PC.st.suite === PC.suite && (PC.st.cases || []).find((x) => x.id === id);
    return c || null;
  }

  function shownCases() {
    if (!PC.info) return [];
    const prof = $("pcProfile").value, cov = $("pcCov").value, q = $("pcSearch").value.trim().toLowerCase();
    return PC.info.cases.filter((c) => (!prof || c.profile === prof) && (!cov || c.status === cov)
      && (!q || c.id.toLowerCase().includes(q) || c.title.toLowerCase().includes(q)));
  }

  function renderCases() {
    const rows = shownCases();
    const covered = rows.filter((c) => c.status === "covered");
    $("pcAll").checked = covered.length > 0 && covered.every((c) => PC.checked.has(c.id));
    $("pcCount").textContent = t("pc.count", { shown: rows.length, checked: PC.checked.size });
    $("pcCases").replaceChildren(...rows.map((c) => {
      const res = caseResult(c.id);
      const chk = h("input", { type: "checkbox", disabled: c.status !== "covered" || running(),
        checked: PC.checked.has(c.id), "aria-label": c.id,
        onchange: (e) => { if (e.target.checked) PC.checked.add(c.id); else PC.checked.delete(c.id); renderCases(); },
        onclick: (e) => e.stopPropagation() });
      const cls = ["pc-case", c.id === PC.view ? "sel" : "", PC.st && c.id === PC.st.current ? "cur" : "",
        c.status !== "covered" ? "nc" : ""].filter(Boolean).join(" ");
      return h("div", { class: cls, title: c.reason || c.title, onclick: () => showCase(c.id, true) },
        chk,
        h("div", { class: "pc-case-t" }, h("b", null, c.id), h("span", null, c.title)),
        res ? resultBadge(res.result)
          : h("span", { class: `badge b-muted pc-cov-${c.status}` }, t(`pc.cov.${c.status}`)));
    }));
  }

  // ------------------------------------------------------------------ diagram and steps

  async function showCase(id, byUser) {
    if (!id) return;
    PC.view = id;
    if (byUser) PC.follow = PC.st ? id === PC.st.current : false;
    $("pcFollow").checked = PC.follow;
    const c = PC.info && PC.info.cases.find((x) => x.id === id);
    $("pcCaseTitle").textContent = c ? `${c.id} - ${c.title}` : id;
    $("pcCaseReason").textContent = c && c.reason ? c.reason : "";
    const key = `${PC.suite}/${id}`;
    if (PC.diagramKey !== key) {
      PC.diagramKey = key;
      if (!c || !c.file) {
        $("pcDiagram").replaceChildren(h("p", { class: "empty" }, t("pc.no_diagram")));
      } else {
        try {
          const d = await api("GET", `/api/precheck/diagram?suite=${enc(PC.suite)}&case=${enc(id)}`);
          if (PC.diagramKey !== key) return;
          const box = $("pcDiagram");
          box.innerHTML = d.svg;   // server-rendered from the scenario YAML, values escaped by diagram.py
          for (const g of box.querySelectorAll(".sq-step")) {
            g.addEventListener("click", () => openStep(id, g.dataset.track, g.dataset.step));
          }
        } catch (e) { $("pcDiagram").replaceChildren(h("p", { class: "err" }, e.message)); }
      }
    }
    renderCases();
    if (byUser) await refresh();
  }

  // The records of a diagram step: same diagram track, the step id without a repeat round (#n); the last wins.
  function markDiagram(steps, next) {
    const box = $("pcDiagram");
    const by = new Map();
    for (const s of steps) by.set(`${s.dtrack}\u0000${s.sid}`, s);
    const nextKeys = new Set((next || []).map((n) => `${n.dtrack}\u0000${n.sid}`));
    for (const g of box.querySelectorAll(".sq-step")) {
      const k = `${g.dataset.track}\u0000${g.dataset.step}`;
      const s = by.get(k);
      g.setAttribute("class", ["sq-step", s ? `st-${s.status}` : "", nextKeys.has(k) ? "st-next" : ""]
        .filter(Boolean).join(" "));
    }
    // Bring the step that runs / waits now into view once, when it changes (the user may scroll meanwhile).
    const live = box.querySelector(".sq-step.st-next, .sq-step.st-running");
    const key = live ? `${PC.diagramKey}/${live.dataset.track}/${live.dataset.step}` : null;
    if (live && key !== PC.scrolledTo) live.scrollIntoView({ block: "nearest", inline: "nearest" });
    PC.scrolledTo = key;
  }

  function renderSteps(steps) {
    const box = $("pcSteps");
    if (!steps.length) {
      box.replaceChildren(h("p", { class: "empty" }, t(PC.st && PC.st.state !== "idle" ? "pc.steps.not_in_run" : "pc.steps.none")));
      return;
    }
    box.replaceChildren(h("table", { class: "tbl pc-steptbl" },
      h("thead", null, h("tr", null, ...["pc.col.step", "pc.col.kind", "pc.col.status", "pc.col.message"]
        .map((k) => h("th", null, t(k))))),
      h("tbody", null, ...steps.map((s) => h("tr", { onclick: () => openStep(PC.view, s.dtrack, s.sid, s) },
        h("td", null, steps.some((x) => x.track !== s.track) ? `${s.track} ${s.id}` : s.id),
        h("td", null, s.kind),
        h("td", null, h("span", { class: `badge ${STEP_CLASS[s.status] || ""}` }, t(`pc.step.${s.status}`)),
          s.acked ? h("span", { class: "muted" }, ` ${t("pc.acked_short")}`) : null),
        h("td", { class: "wrap" }, s.message || ""))))));
  }

  // ------------------------------------------------------------------ banner

  function actorLabel(a) { return t(`pc.actor.${a}`); }

  function renderBanner() {
    const st = PC.st;
    const box = $("pcBanner");
    if (!st || st.state === "idle") {
      box.className = "pc-banner idle";
      box.replaceChildren(h("span", { class: "muted" }, t("pc.banner.idle")));
      return;
    }
    if (st.state === "done") {
      box.className = `pc-banner done r-${st.result || "error"}`;
      const c = st.counts || {};
      box.replaceChildren(h("b", null, t("pc.banner.done")), " ", resultBadge(st.result || "error"), " ",
        h("span", null, t("pc.banner.counts", { pass: c.pass || 0, fail: c.fail || 0, incomplete: c.incomplete || 0,
          error: (c.error || 0) + (c.aborted || 0), skipped: c.skipped || 0 })),
        h("span", { class: "muted" }, ` ${t("pc.banner.note")}`));
      return;
    }
    const items = st.next || [];
    box.className = "pc-banner live";
    if (!items.length) {
      box.replaceChildren(h("b", null, t("pc.banner.next")), " ", h("span", { class: "muted" }, t("pc.banner.between")));
      return;
    }
    box.replaceChildren(...items.map((n) => {
      const kids = [h("b", { class: "pc-next-l" }, t("pc.banner.next")),
        h("span", { class: `pc-actor a-${n.actor}` }, actorLabel(n.actor)),
        h("span", { class: "pc-what" }, n.prompt || n.what),
        h("span", { class: "muted" }, `${n.track} · ${t("pc.col.step")} ${n.step}`)];
      if (n.window_s != null) {
        kids.push(h("span", { class: "pc-count", "data-remaining": n.remaining_s == null ? "" : n.remaining_s,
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
    for (const el of document.querySelectorAll("#pcBanner .pc-count")) {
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
    const done = !!PC.st && PC.st.state === "done" && !PC.st.error;
    for (const id of ["pcJson", "pcJunit"]) {
      const a = $(id);
      a.classList.toggle("disabled", !done);
      if (done) { a.removeAttribute("aria-disabled"); a.removeAttribute("tabindex"); }
      else { a.setAttribute("aria-disabled", "true"); a.setAttribute("tabindex", "-1"); }
    }
    const st = PC.st;
    $("pcStatus").textContent = !st || st.state === "idle" ? "" : t("pc.status", { suite: st.suite,
      state: t(`pc.state.${st.state}`), mode: t(`pc.mode.${st.mode}`), current: st.current || st.case || "-" });
    $("pcError").textContent = (st && st.error) || "";
  }

  async function refresh() {
    if (PC.busy) return;
    PC.busy = true;
    try {
      const q = PC.view && !PC.follow ? `?case=${enc(PC.view)}` : "";
      const st = await api("GET", `/api/precheck/current${q}`);
      PC.fetched = Date.now();
      const prev = PC.st;
      PC.st = st;
      if (st.state !== "idle" && st.suite !== PC.suite && !prev) await selectSuite(st.suite);
      if (st.state === "running" && $("pcMode").value !== st.mode) $("pcMode").value = st.mode;
      if (PC.follow && st.current && st.current !== PC.view) await showCase(st.current, false);
      renderControls();
      renderBanner();
      renderCases();
      const steps = st.case === PC.view ? (st.steps || []) : [];
      renderSteps(steps);
      markDiagram(steps, st.case === PC.view ? st.next : []);
    } catch (e) { $("pcError").textContent = e.message; }
    finally { PC.busy = false; }
  }

  // ------------------------------------------------------------------ actions

  async function run(all) {
    const body = { suite: PC.suite, params: paramValues(), mode: $("pcMode").value };
    if (!all) {
      const ids = PC.info.cases.filter((c) => PC.checked.has(c.id) && c.status === "covered").map((c) => c.id);
      if (!ids.length) { Shell.toast(t("pc.none_selected"), "error"); return; }
      body.cases = ids;
    }
    try {
      await api("POST", "/api/precheck/run", body);
      PC.follow = true;
      Shell.toast(t("pc.started", { suite: PC.suite }), "ok");
    } catch (e) { fail(e); }
    await refresh();
  }

  async function post(url, body) {
    try { await api("POST", url, body); } catch (e) { fail(e); }
    await refresh();
  }
  const nextStep = () => post("/api/precheck/next");
  const operator = (action) => post("/api/precheck/operator", { action });

  async function changeMode() {
    if (running()) await post("/api/precheck/mode", { mode: $("pcMode").value });
  }

  // ------------------------------------------------------------------ step details

  async function openStep(caseId, dtrack, sid, rec) {
    const steps = PC.st && PC.st.case === caseId ? PC.st.steps || [] : [];
    const s = rec || [...steps].reverse().find((x) => x.dtrack === dtrack && x.sid === sid);
    if (!s) { Shell.toast(t("pc.step.not_run"), "error"); return; }
    let d;
    try {
      d = await api("GET", `/api/precheck/step?case=${enc(caseId)}&track=${enc(s.track)}&step=${enc(s.id)}`);
    } catch (e) { fail(e); return; }
    $("pcStepTitle").textContent = `${caseId} · ${s.track} · ${t("pc.col.step")} ${s.id} (${s.kind})`;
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
  $("pcSuite").addEventListener("change", (e) => selectSuite(e.target.value));
  $("pcMode").addEventListener("change", changeMode);
  for (const id of ["pcProfile", "pcCov"]) $(id).addEventListener("change", renderCases);
  $("pcSearch").addEventListener("input", renderCases);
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
