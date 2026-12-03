"""Sequence diagrams of scenarios (``sme-ocpp-sim scenario diagram``).

A parsed :class:`~.model.Scenario` becomes a neutral model (:func:`to_model`): the participants (Operator, CSMS,
one Station lane per charger, EV / user for physical actions) and an ordered list of items, each an arrow or a
note of one step. :func:`to_mermaid` writes it as a Mermaid ``sequenceDiagram``; :func:`to_svg` renders it as a
static SVG (no JavaScript) and :func:`suite_html` puts a whole pre-certification suite on one self-contained page.

Everything drawn comes from the scenario YAML (step kinds, actions, the payload fields the steps check) and the
cert index (case ids, OCPPSim's own titles, statuses); no specification text is added.

The scenario's ``clock`` (start time, time scale) and ``until`` head the diagram as a band. Parallel tracks (more
than one track, or a ``for_each`` track) are drawn inside one ``par`` frame, one part per track split by a dashed
line; a ``repeat`` track's steps are drawn inside a ``loop`` frame that says how many rounds run. Per step, ``save``
captures, ``from`` (where a frame search starts), the ``send`` answer ``timeout`` and ``on_fail: continue`` are
noted. Where no later step checks the answer to a CALL, a dashed "answer (not checked)" is drawn.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .model import Scenario, ScenarioError, Step, _subst, load_file, load_text

#: At most this many payload fields per label.
MAX_FIELDS = 3
_VALUE_CHARS = 28

OPERATOR, CSMS, EV = "operator", "csms", "ev"


# ------------------------------------------------------------------ model

def _dur(sec: Optional[float]) -> Optional[str]:
    if sec is None:
        return None
    if sec < 1:
        return f"{round(sec * 1000)}ms"
    s = int(round(sec))
    out = ""
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            out += f"{s // n}{unit}"
            s %= n
    if s or not out:
        out += f"{s}s"
    return out


def _short(v: Any) -> str:
    if isinstance(v, dict):  # a matcher such as {gte: 1} / {exists: true}
        text = " ".join(f"{k} {_short(x)}" for k, x in v.items())
    elif isinstance(v, (list, tuple)):
        text = "[" + ", ".join(_short(x) for x in v) + "]"
    elif isinstance(v, bool):
        text = "true" if v else "false"
    else:
        text = str(v)
    return text if len(text) <= _VALUE_CHARS else text[:_VALUE_CHARS - 1] + "…"


def _field(path: str) -> str:
    """``setVariableData.0.variable.name`` -> ``name`` (the last named segment)."""
    parts = [p for p in str(path).split(".") if p and not p.isdigit()]
    return parts[-1] if parts else str(path)


def _fields(payload: Optional[Dict[str, Any]]) -> str:
    if not payload:
        return ""
    items = list(payload.items())
    text = ", ".join(f"{_field(k)}: {_short(v)}" for k, v in items[:MAX_FIELDS])
    if len(items) > MAX_FIELDS:
        text += ", …"
    return "{" + text + "}"


def _label(head: str, payload: Optional[Dict[str, Any]] = None) -> str:
    f = _fields(payload)
    return f"{head} {f}" if f else head


def _charger_label(sc: Scenario, ti: int) -> str:
    tr = sc.tracks[ti]
    if tr.for_each is not None:
        ch = tr.for_each.chargers
        return "each charger" if ch == "*" else "each of " + ", ".join(ch)
    # The loaded tracks hold the charger with the parse-time placeholders put in (model.load_data); the raw text
    # with the scenario's params replaced is the real id (``${cp}`` -> CP1), as model.expand does it.
    raw = sc._raw_tracks[ti].get("charger") if sc._raw_tracks else tr.charger
    try:
        return str(_subst(raw, dict(sc.params), f"tracks.{ti}.charger"))
    except ScenarioError:
        return str(raw)


class _Builder:
    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    def add(self, step_id: str, kind: str, frm: str, to: str, label: str, *, track: str,
            note: Optional[str] = None, within: Optional[str] = None, frame: Optional[str] = None) -> None:
        self.items.append({"step_id": step_id, "kind": kind, "from": frm, "to": to, "label": label,
                           "note": note, "within": within, "track": track})
        if frame is not None:
            self.items[-1]["frame"] = frame   # "par" / "loop": which frame a "frame" item opens


def _scenario_head(sc: Scenario) -> str:
    """The scenario-wide timing drawn as a band above the steps: ``clock`` (start, time scale) and ``until``."""
    bits = []
    if sc.clock.start_at is not None:
        bits.append(f"sim clock starts {sc.clock.start_at.isoformat()}")
    if sc.clock.time_scale is not None:
        bits.append(f"time scale ×{sc.clock.time_scale:g}")
    if sc.until is not None:
        bits.append(f"until {sc.until}")
    return " · ".join(bits)


def _step_notes(st: Step) -> List[str]:
    """The per-step settings noted next to the step's first item."""
    out = []
    if st.from_ is not None:
        out.append(f"from {st.from_.replace('_', ' ')}")
    if st.save:
        out.append("save " + ", ".join(f"{k} = {v}" for k, v in st.save.items()))
    if st.do == "send" and st.timeout is not None:
        out.append("answer timeout")
    if st.on_fail == "continue":
        out.append("on fail: continue")
    return out


def _answered(rest: List[Step], action: Optional[str], sender_is_station: bool) -> bool:
    """Whether a later step of the track checks the answer to the CALL just drawn (then no implicit answer is
    drawn): one naming ``action``, or the very next step when it names no action."""
    answer_dir = "rx" if sender_is_station else "tx"
    for i, s in enumerate(rest):
        f = s.expect.frame if s.expect is not None else None
        if f is None or f.message_type not in ("CALLRESULT", "CALLERROR") or f.dir not in (None, answer_dir):
            continue
        if f.action == action or (f.action is None and i == 0):
            return True
    return False


def _implicit_answer(b: "_Builder", sid: str, rest: List[Step], action: Optional[str], station: str,
                     sender_is_station: bool, track: str) -> None:
    if action and not _answered(rest, action, sender_is_station):
        frm, to = (CSMS, station) if sender_is_station else (station, CSMS)
        b.add(sid, "reply", frm, to, f"{action} answer", track=track, note="not checked")


def _do(b: _Builder, sid: str, st: Step, rest: List[Step], station: str, track: str, within: Optional[str]):
    d = st.do
    conn = f" (connector {st.connector})" if st.connector not in (1, None) else ""
    add = b.add
    if d == "plug":
        add(sid, "physical", EV, station, f"plug in{conn}", track=track)
    elif d == "unplug":
        add(sid, "physical", EV, station, f"unplug{conn}", track=track)
    elif d == "swipe":
        add(sid, "physical", EV, station, f"present {st.id_tag or 'token'}{conn}", track=track)
    elif d == "master_pass":
        add(sid, "physical", EV, station, f"master pass {st.id_tag or 'token'}, stop{conn}", track=track)
    elif d == "start":
        add(sid, "physical", EV, station, f"local start{' ' + st.id_tag if st.id_tag else ''}{conn}", track=track)
    elif d == "stop":
        add(sid, "physical", EV, station, f"local stop{conn}", track=track)
    elif d == "set_ev":
        bits = [x for x in (st.ev_model, st.initial_soc is not None and f"SoC {st.initial_soc:g}%",
                            st.target_soc is not None and f"target {st.target_soc:g}%") if x]
        add(sid, "physical", EV, station, "EV: " + ", ".join(bits) if bits else "set EV", track=track)
    elif d == "connect":
        prof = f" (security profile {st.security_profile})" if st.security_profile is not None else ""
        add(sid, "link", station, CSMS, f"WebSocket connect{prof}", track=track)
    elif d == "disconnect":
        add(sid, "note", station, CSMS, "disconnect", track=track)
    elif d == "drop":
        bits = [st.mode or "abort"] + ([f"reconnect after {_dur(st.reconnect_after_s)}"]
                                        if st.reconnect_after_s is not None else [])
        add(sid, "note", station, CSMS, f"connection drop ({', '.join(bits)})", track=track)
    elif d == "power_loss":
        back = f", back after {_dur(st.reconnect_after_s)}" if st.reconnect_after_s is not None else ""
        add(sid, "note", station, station, f"power loss{back}", track=track)
    elif d == "send":
        head = st.action or "raw frame"
        add(sid, "call", station, CSMS, _label(head, st.payload if isinstance(st.payload, dict) else None),
            track=track, within=within)
        _implicit_answer(b, sid, rest, st.action, station, True, track)
    elif d == "set_variable":
        comp = f"{st.component}." if st.component else ""
        add(sid, "note", station, station, f"set {comp}{st.variable} = {_short(st.value)}", track=track)
    elif d == "set_monitor":
        add(sid, "note", station, station, f"monitor {st.component}.{st.variable} {st.type} {_short(st.value)}",
            track=track)
    elif d == "set_maintenance":
        bits = ", ".join(f"{k} = {_short(v)}" for k, v in (st.maintenance or {}).items())
        add(sid, "note", station, station, f"maintenance: {bits}", track=track)
    elif d == "set_connection":
        # secrets (password / key material) are never drawn
        bits = ", ".join(f"{k} = ***" if re.search(r"password|key|secret", k) else f"{k} = {_short(v)}"
                         for k, v in (st.connection or {}).items())
        add(sid, "note", station, station, f"connection: {bits}", track=track)
    elif d == "cache_token":
        add(sid, "note", station, station, f"cache {st.id_tag} ({st.status or 'Accepted'})", track=track)
    elif d == "external_limit":
        lim = "released" if st.limit_w is None else f"{st.limit_w:g} W"
        add(sid, "note", station, station, f"external limit {lim}{conn}", track=track)
    elif d == "set_frequency":
        hz = "default" if st.hz is None else f"{st.hz:g} Hz"
        add(sid, "note", station, station, f"grid frequency {hz}{'' if st.charger else ' (all)'}",
            track=track)
    elif d == "set_voltage":
        v = "default" if st.v is None else f"{st.v:g} V"
        add(sid, "note", station, station, f"grid voltage {v}{'' if st.charger else ' (all)'}", track=track)
    elif d == "impair":
        keys = ", ".join(f"{k} {', '.join(v)}" if k == "answer" and isinstance(v, dict) else k
                         for k, v in (st.impairments or {}).items())
        add(sid, "note", station, station, f"impair: {keys or 'clear'}", track=track)
    elif d == "fault":
        add(sid, "note", station, station, f"fault {st.error_code or ''}{conn}".strip(), track=track)
    elif d == "clear_fault":
        add(sid, "note", station, station, f"clear fault{conn}", track=track)
    elif d == "wait":
        add(sid, "wait", station, station, f"wait {_dur(st.duration)}", track=track)
    elif d == "log":
        add(sid, "note", station, station, f"log: {_short(st.message)}", track=track)
    else:  # pragma: no cover - every action of model.ACTIONS is handled above
        add(sid, "note", station, station, str(d), track=track)


def _assert(b: _Builder, sid: str, st: Step, rest: List[Step], station: str, track: str,
            within: Optional[str]) -> None:
    if st.await_csms is not None:
        a = st.await_csms
        b.add(sid, "trigger", OPERATOR, CSMS, f"trigger: {a.prompt or a.action}", track=track)
        b.items[-1]["short"] = f"Operator: {a.action}"   # the SVG label; the full prompt is its tooltip
        b.add(sid, "call", CSMS, station, _label(a.action, a.payload), track=track, within=within)
        _implicit_answer(b, sid, rest, a.action, station, False, track)
        return
    if st.expect_not is not None:
        f = st.expect_not
        arrow = {"tx": "station → CSMS", "rx": "CSMS → station"}.get(f.dir or "", "any direction")
        what = _label(" ".join(x for x in (f.action, f.message_type) if x) or "frame", f.payload)
        b.add(sid, "negative", station, CSMS, f"none: {what} ({arrow})", track=track, within=within)
        return
    e = st.expect
    if e.state is not None:
        checks = ", ".join(f"{k}={_short(v)}" for k, v in e.state.checks().items())
        conn = f" connector {e.state.connector}" if e.state.connector != 1 else ""
        b.add(sid, "check", station, station, f"check{conn}: {checks}", track=track, within=within)
        return
    f = e.frame
    if f.dir is None:
        b.add(sid, "check", station, CSMS, _label(f"frame {f.action or ''} {f.message_type or ''}".strip(),
                                                  f.payload), track=track, within=within)
        return
    frm, to = (station, CSMS) if f.dir == "tx" else (CSMS, station)
    is_answer = f.message_type in ("CALLRESULT", "CALLERROR")
    head = f.action or "frame"
    if is_answer:
        head = f"{head} {f.message_type}"
    b.add(sid, "reply" if is_answer else "call", frm, to, _label(head, f.payload), track=track, within=within)
    if e.then is not None:
        t = e.then
        b.add(sid, "reply", to, frm, _label(t.message_type or "answer", t.payload), track=track)
    elif not is_answer:
        _implicit_answer(b, sid, rest, f.action, station, f.dir == "tx", track)


def to_model(sc: Scenario) -> Dict[str, Any]:
    """The neutral diagram model of ``sc``: ``{name, description, participants, items}``."""
    b = _Builder()
    stations: List[str] = []
    head = _scenario_head(sc)
    if head:
        b.add("", "section", "", "", head, track="")
    par = len(sc.tracks) > 1 or any(t.for_each is not None for t in sc.tracks)
    if par:
        b.add("", "frame", "", "", "parallel tracks", track="", frame="par")
    for ti, tr in enumerate(sc.tracks):
        ch = _charger_label(sc, ti)
        station = f"station:{ch}"
        if station not in stations:
            stations.append(station)
        track = tr.name or f"track{ti + 1}"
        if par:
            each = " (one track per charger)" if tr.for_each is not None else ""
            b.add("", "frame_part", "", "", f"track {track} · station {ch}{each}", track=track)
        if tr.generate is not None:
            b.add("", "note", station, CSMS, "traffic generator: " + _short(sorted(tr.generate)), track=track)
            continue
        if tr.repeat > 1:
            b.add("", "frame", "", "", f"repeat ×{tr.repeat} (round 1..{tr.repeat})", track=track, frame="loop")
        for si, st in enumerate(tr.steps):
            sid = st.id or str(si + 1)
            rest = tr.steps[si + 1:]
            if st.after is not None:
                b.add(sid, "wait", station, station, f"after {_dur(st.after)}", track=track)
            elif st.at is not None:
                b.add(sid, "wait", station, station, f"at {st.at}", track=track)
            within = _dur(st.within if st.within is not None else st.within_sim)
            if st.within_sim is not None and within:
                within += " sim"
            if st.do == "send" and st.timeout is not None and within is None:
                within = _dur(st.timeout)
            first = len(b.items)
            (_do if st.do is not None else _assert)(b, sid, st, rest, station, track, within)
            if len(b.items) > first:
                it = b.items[first]
                it["note"] = "; ".join(x for x in (it["note"], *_step_notes(st)) if x) or None
        if tr.repeat > 1:
            b.add("", "frame_end", "", "", "", track=track)
    if par:
        b.add("", "frame_end", "", "", "", track="")
    used = ({i["from"] for i in b.items} | {i["to"] for i in b.items}) - {""}
    parts: List[Dict[str, str]] = []
    if OPERATOR in used:
        parts.append({"id": OPERATOR, "label": "Operator", "kind": "operator"})
    parts.append({"id": CSMS, "label": "CSMS", "kind": "csms"})
    parts += [{"id": s, "label": f"Station {s.split(':', 1)[1]}", "kind": "station"} for s in stations]
    if EV in used:
        parts.append({"id": EV, "label": "EV / user", "kind": "ev"})
    return {"name": sc.name, "description": sc.description, "participants": parts, "items": b.items}


# ------------------------------------------------------------------ mermaid

#: Characters Mermaid would read as syntax inside a message / note text, as its ``#<code>;`` entities.
_MM_ESC = str.maketrans({"#": "#35;", ";": "#59;", "%": "#37;", "<": "#60;", ">": "#62;", "\n": " ", "\r": " "})


def _mm_text(s: str) -> str:
    return _C0.sub("", str(s).translate(_MM_ESC))


def to_mermaid(sc: Scenario) -> str:
    m = to_model(sc)
    ids = {p["id"]: f"P{i}" for i, p in enumerate(m["participants"])}
    out = ["sequenceDiagram", f"    %% {_mm_text(m['name'])}"]
    for p in m["participants"]:
        kind = "actor" if p["kind"] in ("operator", "ev") else "participant"
        out.append(f"    {kind} {ids[p['id']]} as {_mm_text(p['label'])}")
    first, last = ids[m["participants"][0]["id"]], ids[m["participants"][-1]["id"]]
    arrows = {"call": "->>", "link": "->>", "physical": "->>", "reply": "-->>", "trigger": "--)"}
    pending_par = False
    for it in m["items"]:
        sid = f"[{it['step_id']}] " if it["step_id"] else ""
        tail = "".join(f" ({x})" for x in (it["within"] and f"≤{it['within']}", it["note"]) if x)
        text = _mm_text(sid + it["label"] + tail)
        if it["kind"] == "section":
            out.append(f"    Note over {first},{last}: {text}")
        elif it["kind"] == "frame":
            if it["frame"] == "loop":
                out.append(f"    loop {text}")
            else:
                pending_par = True   # Mermaid names a par block by its first part
        elif it["kind"] == "frame_part":
            out.append(f"    {'par' if pending_par else 'and'} {text}")
            pending_par = False
        elif it["kind"] == "frame_end":
            out.append("    end")
        elif it["kind"] in arrows:
            out.append(f"    {ids[it['from']]}{arrows[it['kind']]}{ids[it['to']]}: {text}")
        else:
            over = ids[it["from"]] if it["from"] == it["to"] else f"{ids[it['from']]},{ids[it['to']]}"
            out.append(f"    Note over {over}: {text}")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ svg

_LANE = 250          # px between lifelines
_LEFT = 70           # step id margin
_HEAD_H = 34
_CHAR_W = 6.6        # average glyph width at 12px
_LINE_H = 15


def _cols(s: str) -> int:
    """Display width in average glyphs (East Asian wide / full-width characters count 2)."""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _cut(word: str, cap: int) -> Tuple[str, str]:
    n = w = 0
    while n < len(word) and w + _cols(word[n]) <= cap:
        w += _cols(word[n])
        n += 1
    n = max(n, 1)
    return word[:n], word[n:]


def _wrap(text: str, width_px: float) -> List[str]:
    cap = max(12, int(width_px / _CHAR_W))
    lines: List[str] = []
    cur = ""
    for word in str(text).split(" "):
        while _cols(word) > cap:
            if cur:
                lines.append(cur)
                cur = ""
            head, word = _cut(word, cap)
            lines.append(head)
        if not cur:
            cur = word
        elif _cols(cur) + 1 + _cols(word) <= cap:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    if cur or not lines:
        lines.append(cur)
    return lines


_C0 = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _esc(s: Any) -> str:
    return html.escape(_C0.sub("", str(s)), quote=True)


def to_svg(sc: Scenario, uid: str = "d") -> str:
    """A static SVG of ``sc``'s diagram; ``uid`` keeps marker ids unique when several SVGs share a page.
    Colours come from CSS classes (``sq-*``), so the embedding page sets the theme. The elements of each
    step are a ``<g class="sq-step" data-step="<step id>" data-track="<track>">`` (a ``wait`` before a step shares
    its id)."""
    m = to_model(sc)
    parts = m["participants"]
    x = {p["id"]: _LEFT + 90 + i * _LANE for i, p in enumerate(parts)}
    width = _LEFT + 90 + (len(parts) - 1) * _LANE + 110
    body: List[str] = []
    y = _HEAD_H + 26
    span_all = (_LEFT, width - 10)
    frames: List[Dict[str, Any]] = []   # the open par / loop frames: kind, top y, parts drawn

    def inset() -> Tuple[float, float]:
        d = len(frames) * 8
        return span_all[0] + d, span_all[1] - d

    for it in m["items"]:
        kind = it["kind"]
        sid = it["step_id"]
        tail = " ".join(t for t in (it["within"] and f"≤{it['within']}", it["note"]) if t)
        if kind == "frame":
            lo, _ = inset()
            frames.append({"kind": it["frame"], "top": y, "parts": 0})
            if it["frame"] == "loop":
                body.append(f'<text class="sq-frame-t" x="{lo + 48}" y="{y + 13}">[{_esc(it["label"])}]</text>')
            y += 24
            continue
        if kind == "frame_part":
            lo, hi = inset()
            fr = frames[-1]
            if fr["parts"]:
                body.append(f'<line class="sq-frame-sep" x1="{lo - 8}" y1="{y}" x2="{hi + 8}" y2="{y}"/>')
                body.append(f'<text class="sq-frame-t" x="{lo}" y="{y + 15}">[{_esc(it["label"])}]</text>')
                y += 24
            else:
                body.append(f'<text class="sq-frame-t" x="{lo + 40}" y="{y - 11}">[{_esc(it["label"])}]</text>')
            fr["parts"] += 1
            continue
        if kind == "frame_end":
            fr = frames.pop()
            lo, hi = inset()
            body.append(f'<rect class="sq-frame" x="{lo}" y="{fr["top"]}" width="{hi - lo}" '
                        f'height="{y - fr["top"]}" rx="2"/>'
                        f'<path class="sq-frame-tab" d="M{lo},{fr["top"]} h34 v12 l-6,6 h-28 z"/>'
                        f'<text class="sq-frame-k" x="{lo + 5}" y="{fr["top"] + 13}">{fr["kind"]}</text>')
            y += 10
            continue
        if kind == "section":
            lines = _wrap(it["label"], span_all[1] - span_all[0] - 20)
            h = 8 + len(lines) * _LINE_H
            body.append(f'<rect class="sq-sect" x="{span_all[0]}" y="{y}" width="{span_all[1] - span_all[0]}" '
                        f'height="{h}" rx="3"/>')
            body += [f'<text class="sq-sect-t" x="{span_all[0] + 10}" y="{y + 15 + i * _LINE_H}">{_esc(t)}</text>'
                     for i, t in enumerate(lines)]
            y += h + 12
            continue
        x1, x2 = x[it["from"]], x[it["to"]]
        first = len(body)
        arrow = kind in ("call", "reply", "trigger", "link", "physical")
        if arrow:
            rows = [(t, "sq-lbl") for t in _wrap(it.get("short") or it["label"], max(abs(x2 - x1) - 16, 150))]
            if tail:
                rows.append((tail, "sq-muted"))
            top = y
            line_y = top + len(rows) * _LINE_H + 4
            mid = (x1 + x2) / 2
            for i, (t, cls) in enumerate(rows):
                body.append(f'<text class="{cls}" x="{mid}" y="{top + 11 + i * _LINE_H}" '
                            f'text-anchor="middle">{_esc(t)}</text>')
            dash = ' stroke-dasharray="6 4"' if kind in ("reply", "trigger") else ""
            cls = "sq-msg sq-op" if kind == "trigger" else "sq-msg"
            end = x2 - 2 if x2 > x1 else x2 + 2
            body.append(f'<line class="{cls}" x1="{x1}" y1="{line_y}" x2="{end}" y2="{line_y}"{dash} '
                        f'marker-end="url(#{uid}-ah)"/>')
            sid_y = line_y + 4
            y = line_y + 16
        else:
            lo, hi = min(x1, x2), max(x1, x2)
            left, right = (lo - 85, hi + 85) if lo == hi else (lo - 30, hi + 30)
            text = it["label"] + (f" ({tail})" if tail else "")
            lines = _wrap(text, right - left - 14)
            h = 8 + len(lines) * _LINE_H
            cls = {"negative": "sq-note sq-neg", "wait": "sq-note sq-wait", "check": "sq-note sq-check"}.get(
                kind, "sq-note")
            body.append(f'<rect class="{cls}" x="{left}" y="{y}" width="{right - left}" height="{h}" rx="3"/>')
            body += [f'<text class="sq-lbl" x="{(left + right) / 2}" y="{y + 15 + i * _LINE_H}" '
                     f'text-anchor="middle">{_esc(t)}</text>' for i, t in enumerate(lines)]
            sid_y = y + 15
            y += h + 10
        if sid:
            # data-step / data-track: the web pre-check page marks the steps of a running case by these
            body.insert(first, f'<g class="sq-step" data-step="{_esc(sid)}" data-track="{_esc(it["track"])}">'
                               f'<title>{_esc(it["label"])}</title>')
            body.append(f'<text class="sq-sid" x="8" y="{sid_y}">{_esc(sid)}</text></g>')
    height = y + 10
    head: List[str] = []
    for p in parts:
        px = x[p["id"]]
        if p["kind"] == "operator":
            head.append(f'<rect class="sq-op-band" x="{px - _LANE / 2 + 15}" y="0" width="{_LANE - 30}" '
                        f'height="{height}"/>')
        head.append(f'<line class="sq-life" x1="{px}" y1="{_HEAD_H + 6}" x2="{px}" y2="{height - 4}"/>')
        head.append(f'<rect class="sq-head sq-head-{p["kind"]}" x="{px - 85}" y="6" width="170" height="{_HEAD_H}" '
                    f'rx="4"/><text class="sq-head-t" x="{px}" y="{6 + _HEAD_H / 2 + 4}" text-anchor="middle">'
                    f'{_esc(p["label"])}</text>')
    defs = (f'<defs><marker id="{uid}-ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" '
            f'orient="auto-start-reverse"><path class="sq-ah" d="M0,0 L10,5 L0,10 z"/></marker></defs>')
    return (f'<svg class="sq" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{_esc(m["name"])} sequence diagram">{defs}'
            + "".join(head) + "".join(body) + "</svg>")


# ------------------------------------------------------------------ html

_CSS = """
:root{--bg:#fbfbfa;--fg:#1d1f23;--muted:#6b7078;--line:#c9ccd1;--card:#ffffff;--head:#eef1f5;--op:#fff3d6;
--op-line:#c98a00;--note:#f3f4f6;--check:#e8f3ec;--neg:#b42318;--wait:#eef2fb;--sect:#e6e9ef;--accent:#2f5bd3;
--ok:#1f7a3f;--part:#9a6200;--nc:#7a7f87}
@media (prefers-color-scheme:dark){:root{--bg:#16181c;--fg:#e6e7e9;--muted:#9aa0a8;--line:#3b4048;--card:#1e2126;
--head:#262a31;--op:#3a2f12;--op-line:#e0a526;--note:#262a31;--check:#1d3326;--neg:#f97066;--wait:#1f2638;
--sect:#2b3039;--accent:#7ea2ff;--ok:#5cc983;--part:#e0a526;--nc:#9aa0a8}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1200px;margin:0 auto;padding:24px 16px 64px}h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--muted);margin:0 0 20px}table{border-collapse:collapse;width:100%;margin-bottom:32px}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:600}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.st{display:inline-block;padding:0 8px;border-radius:10px;font-size:12px;border:1px solid currentColor}
.st-covered{color:var(--ok)}.st-partial{color:var(--part)}.st-not_covered{color:var(--nc)}.st-not_supported{color:var(--nc)}
section{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:16px;margin:0 0 20px}
section h2{font-size:17px;margin:0 0 4px}.reason{color:var(--muted);margin:4px 0 8px}.scroll{overflow-x:auto}
.legend{color:var(--muted);font-size:13px;margin-bottom:16px}
.sq{display:block;font:12px system-ui,-apple-system,"Segoe UI",sans-serif}
.sq-head{fill:var(--head);stroke:var(--line)}.sq-head-operator{fill:var(--op);stroke:var(--op-line)}
.sq-head-t{fill:var(--fg);font-weight:600;font-size:13px}.sq-life{stroke:var(--line);stroke-dasharray:3 4}
.sq-op-band{fill:var(--op);opacity:.35}.sq-msg{stroke:var(--fg);stroke-width:1.3}.sq-op{stroke:var(--op-line)}
.sq-ah{fill:var(--fg)}.sq-lbl{fill:var(--fg)}.sq-muted{fill:var(--muted);font-size:11px}
.sq-sid{fill:var(--muted);font-family:ui-monospace,Consolas,monospace;font-size:11px}
.sq-note{fill:var(--note);stroke:var(--line)}.sq-check{fill:var(--check)}.sq-wait{fill:var(--wait)}
.sq-neg{stroke:var(--neg);stroke-dasharray:4 3}.sq-sect{fill:var(--sect)}.sq-sect-t{fill:var(--fg);font-weight:600}
.sq-frame{fill:none;stroke:var(--muted)}.sq-frame-tab{fill:var(--sect);stroke:var(--muted)}
.sq-frame-sep{stroke:var(--muted);stroke-dasharray:6 4}.sq-frame-k{fill:var(--fg);font-weight:600;font-size:11px}
.sq-frame-t{fill:var(--muted);font-size:12px}
"""

_LEGEND = ("Solid arrow: a CALL. Dashed arrow: an answer (CALLRESULT / CALLERROR) or an operator trigger "
           "(highlighted lane). Boxes: checks of the station state, waits, local actions; a red dashed box is a "
           "frame that must not appear. ≤ = the time the step waits. Step ids on the left.")


def _page(title: str, sub: str, inner: str) -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{_esc(title)}</title><style>{_CSS}</style></head><body><main>"
            f"<h1>{_esc(title)}</h1><p class=\"sub\">{_esc(sub)}</p><p class=\"legend\">{_esc(_LEGEND)}</p>"
            f"{inner}</main></body></html>\n")


def scenario_html(sc: Scenario) -> str:
    return _page(f"{sc.name} sequence", sc.description or "",
                 f"<section><div class=\"scroll\">{to_svg(sc)}</div></section>")


def _suite_cases(suite: str, root: Optional[Path] = None):
    from . import cert
    root = root or cert.folder()
    idx = cert.load_index(root)
    v = cert.suite_name(suite)
    if v not in idx.suites:
        raise ScenarioError(f"unknown suite {suite!r} (suites: {', '.join(cert.PREFIX + k for k in idx.suites)})")
    out: List[Tuple[Any, Optional[Scenario]]] = []
    for case in idx.suites[v].cases:
        out.append((case, cert.scenario_of(case, root) if case.file else None))
    return v, idx.suites[v].title, out


def suite_html(suite: str, root: Optional[Path] = None) -> str:
    """One self-contained page for suite ``cert/<version>``: the case list and every case's diagram (each case's
    section has its id as anchor, e.g. ``#TC_A_09_CSMS``). ``root``: the cert folder (default: the built-in one)."""
    v, title, cases = _suite_cases(suite, root)
    rows, secs = [], []
    for case, sc in cases:
        anchor = _esc(case.id)
        status = _esc(case.status)
        st = f'<span class="st st-{status}">{_esc(case.status.replace("_", " "))}</span>'
        rows.append(f'<tr><td><a href="#{anchor}">{anchor}</a></td><td>{_esc(case.title)}</td>'
                    f'<td>{_esc(case.profile)}</td><td>{st}</td></tr>')
        reason = f'<p class="reason">{_esc(case.reason)}</p>' if case.reason else ""
        diagram = (f'<div class="scroll">{to_svg(sc, uid=anchor)}</div>' if sc is not None
                   else '<p class="reason">No scenario.</p>')
        secs.append(f'<section id="{anchor}"><h2>{anchor} \u2014 {_esc(case.title)} {st}</h2>{reason}{diagram}'
                    f'</section>')
    table = ("<table><thead><tr><th>Case</th><th>Title</th><th>Profile</th><th>Status</th></tr></thead><tbody>"
             + "".join(rows) + "</tbody></table>")
    return _page(f"cert/{v} sequence diagrams",
                 f"{title}. OCPPSim's own scenarios drawn from their YAML; a pre-check, not a certification.",
                 table + "".join(secs))


# ------------------------------------------------------------------ cli

def _load(path: str) -> Scenario:
    from . import builtin
    if path.startswith(builtin.PREFIX):
        return load_text(builtin.text(path))
    return load_file(path)


def _render(sc: Scenario, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(to_model(sc), ensure_ascii=False, indent=2) + "\n"
    if fmt == "html":
        return scenario_html(sc)
    return to_mermaid(sc)


_EXT = {"mermaid": ".mmd", "json": ".json", "html": ".html"}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _stdout(text: str) -> None:
    """UTF-8 to stdout whatever the console code page (labels hold \u2264, \u2192 ...)."""
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:
        sys.stdout.write(text)
        return
    sys.stdout.flush()
    buf.write(text.encode("utf-8"))
    buf.flush()


def _md_cell(s: Any) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def main(argv) -> int:
    """``scenario diagram FILE|--suite S [--format mermaid|json|html] [--out DIR_or_FILE]``."""
    ap = argparse.ArgumentParser(prog="sme-ocpp-sim scenario diagram",
                                 description="Draw a scenario (or every case of a pre-certification suite) as a "
                                 "sequence diagram")
    ap.add_argument("file", nargs="?", help="scenario YAML, or builtin:<name>")
    ap.add_argument("--suite", help="instead of FILE: a pre-certification suite, e.g. cert/2.0.1")
    ap.add_argument("--format", choices=tuple(_EXT), default="mermaid")
    ap.add_argument("--out", help="output file (FILE; --suite --format html: a path ending in / or \\ or an "
                    "existing folder gets cert-<version>.html) or folder (--suite, mermaid / json: one file per case "
                    "plus an index). Default: stdout for FILE, cert-<version>.html or diagrams-<version>/ for --suite")
    args = ap.parse_args(argv)
    if (args.file is None) == (args.suite is None):
        print("scenario error: give FILE or --suite", file=sys.stderr)
        return 2
    try:
        if args.file is not None:
            text = _render(_load(args.file), args.format)
            if args.out:
                _write(Path(args.out), text)
                print(f"wrote {args.out}", file=sys.stderr)
            else:
                _stdout(text)
            return 0
        v, title, cases = _suite_cases(args.suite)
        if args.format == "html":
            out = Path(args.out or f"cert-{v}.html")
            if args.out and (args.out.endswith(("/", "\\")) or out.is_dir()):
                out = out / f"cert-{v}.html"
            _write(out, suite_html(args.suite))
            print(f"wrote {out} ({len(cases)} case(s))", file=sys.stderr)
            return 0
        folder = Path(args.out or f"diagrams-{v}")
        ext = _EXT[args.format]
        index = []
        for case, sc in cases:
            entry = {"id": case.id, "title": case.title, "profile": case.profile, "status": case.status,
                     "file": None}
            if sc is not None:
                _write(folder / f"{case.id}{ext}", _render(sc, args.format))
                entry["file"] = f"{case.id}{ext}"
            index.append(entry)
        if args.format == "json":
            body = json.dumps({"suite": f"cert/{v}", "title": title, "cases": index}, ensure_ascii=False, indent=2)
            _write(folder / "index.json", body + "\n")
        else:
            lines = [f"# cert/{v} sequence diagrams", "", "| Case | Title | Status | Diagram |", "|---|---|---|---|"]
            lines += [f"| {_md_cell(e['id'])} | {_md_cell(e['title'])} | {e['status']} | "
                      + (f"[{e['file']}]({e['file']})" if e["file"] else "-") + " |" for e in index]
            _write(folder / "index.md", "\n".join(lines) + "\n")
        print(f"wrote {folder} ({len(index)} case(s))", file=sys.stderr)
        return 0
    except (ScenarioError, OSError, UnicodeError) as e:
        print(f"scenario error: {e}", file=sys.stderr)
        return 2
