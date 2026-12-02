"""Sequence diagrams of scenarios (scenario/diagram.py) and the ``scenario diagram`` CLI."""

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sme_ocpp_sim.__main__ import scenario_main
from sme_ocpp_sim.scenario import cert, diagram
from sme_ocpp_sim.scenario.model import load_file, load_text

CERT = Path(__file__).resolve().parent.parent / "scenarios" / "cert"
ALL_FILES = sorted((CERT / "1.6").glob("*.yaml")) + sorted((CERT / "2.0.1").glob("*.yaml"))

MULTI = """
format: ocppsim-scenario/1
name: two-stations
params: {a: CP1}
tracks:
- name: first
  charger: ${a}
  steps:
  - {do: plug}
  - {do: swipe, id_tag: TAG1, after: 5s}
  - expect: {frame: {dir: tx, action: StartTransaction}, then: {payload: {idTagInfo.status: Accepted}}}
- name: second
  charger: CP2
  repeat: 2
  steps:
  - {do: send, action: Heartbeat}
  - {expect_not: {dir: tx, action: StatusNotification}, within: 5s}
"""


def _kinds(m):
    return [(i["kind"], i["from"], i["to"]) for i in m["items"]]


def test_model_boot_case_16():
    m = diagram.to_model(load_file(CERT / "1.6" / "TC_001_CSMS.yaml"))
    assert [p["id"] for p in m["participants"]] == ["csms", "station:CP1"]
    st = "station:CP1"
    assert _kinds(m)[:5] == [("check", st, st), ("note", st, "csms"), ("link", st, "csms"),
                             ("call", st, "csms"), ("reply", "csms", st)]
    boot = m["items"][3]
    assert boot["label"] == "BootNotification" and boot["step_id"] == "4" and boot["within"] == "30s"
    assert m["items"][4]["label"] == "answer {status: Accepted}"


def test_model_await_csms_case():
    m = diagram.to_model(load_file(CERT / "2.0.1" / "TC_A_09_CSMS.yaml"))
    assert m["participants"][0] == {"id": "operator", "label": "Operator", "kind": "operator"}
    i = next(i for i, x in enumerate(m["items"]) if x["kind"] == "trigger")  # after set_connection / online
    trig, call, answer = m["items"][i:i + 3]
    assert trig["kind"] == "trigger" and (trig["from"], trig["to"]) == ("operator", "csms")
    assert trig["label"].startswith("trigger: From the CSMS: send SetVariables to CP1")
    assert call["kind"] == "call" and call["to"] == "station:CP1"
    assert call["label"] == "SetVariables {name: BasicAuthPassword}"
    # the next step checks the station's answer, so no implicit "answer (not checked)" is drawn
    assert answer["kind"] == "reply" and answer["step_id"] == str(int(call["step_id"]) + 1)
    assert "attributeStatus: Accepted" in answer["label"]
    # the local set_connection step before it is a note on the station, secrets masked
    note = next(x for x in m["items"] if x["kind"] == "note" and x["label"].startswith("connection: "))
    assert note["from"] == note["to"] == "station:CP1"
    assert "security_profile = " in note["label"] and "password = ***" in note["label"]


def test_model_multi_track():
    m = diagram.to_model(load_text(MULTI))
    assert [p["id"] for p in m["participants"]] == ["csms", "station:CP1", "station:CP2", "ev"]
    # both tracks inside one par frame, the repeat track's steps inside a loop frame
    assert m["items"][0]["kind"] == "frame" and m["items"][0]["frame"] == "par"
    assert m["items"][-1]["kind"] == "frame_end"
    parts = [i for i in m["items"] if i["kind"] == "frame_part"]
    assert [p["track"] for p in parts] == ["first", "second"]
    assert {i["track"] for i in m["items"]} == {"", "first", "second"}
    kinds = [(i["kind"], i.get("frame")) for i in m["items"] if i["track"] == "second"]
    assert kinds == [("frame_part", None), ("frame", "loop"), ("call", None), ("reply", None),
                     ("negative", None), ("frame_end", None)]
    loop = next(i for i in m["items"] if i.get("frame") == "loop")
    assert loop["label"] == "repeat ×2 (round 1..2)"
    assert any(i["kind"] == "wait" and i["label"] == "after 5s" for i in m["items"])
    assert any(i["kind"] == "physical" and i["label"] == "present TAG1" for i in m["items"])


def test_mermaid_syntax():
    for sc in (load_file(CERT / "2.0.1" / "TC_A_09_CSMS.yaml"), load_text(MULTI)):
        text = diagram.to_mermaid(sc)
        lines = text.splitlines()
        assert lines[0] == "sequenceDiagram"
        ids = set()
        for ln in lines[1:]:
            ln = ln.strip()
            if ln.startswith("%%"):
                continue
            decl = re.fullmatch(r"(participant|actor) (P\d+) as .+", ln)
            if decl:
                ids.add(decl.group(2))
                continue
            if re.fullmatch(r"(loop|par|and) .+|end", ln):
                continue
            msg = re.fullmatch(r"(P\d+)(->>|-->>|--\))(P\d+): .+", ln)
            note = re.fullmatch(r"Note over (P\d+)(?:,(P\d+))?: .+", ln)
            assert msg or note, ln
            refs = [msg.group(1), msg.group(3)] if msg else [g for g in note.groups() if g]
            assert set(refs) <= ids, ln
            assert not re.search(r"[;<>%]", re.sub(r"#\d+;", "", ln.split(": ", 1)[1]))


def test_mermaid_escapes():
    assert diagram._mm_text("a#b;c<d>%%e\r\nf") == "a#35;b#59;c#60;d#62;#37;#37;e  f"


LOOKAHEAD = """
format: ocppsim-scenario/1
name: lookahead
tracks:
- charger: CP1
  steps:
  - await_csms: {action: Reset}
  - {expect: {state: {online: true}}}
  - expect: {frame: {dir: tx, action: Reset, message_type: CALLRESULT}}
  - expect: {frame: {dir: tx, action: Heartbeat}}
    on_fail: continue
  - {do: set_ev, ev_model: X}
"""


def test_implicit_answers_look_ahead():
    m = diagram.to_model(load_text(LOOKAHEAD))
    replies = [i for i in m["items"] if i["kind"] == "reply"]
    # Reset is answered by step 3 (two steps later): no implicit answer; the Heartbeat CALL gets one
    assert [(r["step_id"], r["note"]) for r in replies] == [("3", None), ("4", "not checked")]
    hb = next(i for i in m["items"] if i["step_id"] == "4" and i["kind"] == "call")
    assert hb["note"] == "on fail: continue"
    assert next(i for i in m["items"] if i["step_id"] == "5")["label"] == "EV: X"


def test_cli_stdout_is_utf8(capfdbinary):
    assert scenario_main(["diagram", str(CERT / "1.6" / "TC_001_CSMS.yaml")]) == 0
    assert "≤".encode("utf-8") in capfdbinary.readouterr().out


@pytest.mark.parametrize("path", ALL_FILES, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_every_cert_scenario_draws(path):
    sc = load_file(path)
    m = diagram.to_model(sc)
    assert m["items"], path
    ET.fromstring(diagram.to_svg(sc))  # well-formed XML
    assert diagram.to_mermaid(sc).startswith("sequenceDiagram\n")


@pytest.mark.parametrize("suite", ["cert/1.6", "cert/2.0.1"])
def test_suite_html(suite):
    page = diagram.suite_html(suite)
    cases = cert.cases(suite)
    assert page.startswith("<!doctype html>") and "<script" not in page and "http://" not in page.replace(
        "http://www.w3.org/2000/svg", "")
    for c in cases:
        assert f'id="{c.id}"' in page
    assert page.count("<svg ") == sum(1 for c in cases if c.file)


def test_cli(tmp_path, capsys):
    assert scenario_main(["diagram", str(CERT / "1.6" / "TC_001_CSMS.yaml")]) == 0
    assert capsys.readouterr().out.startswith("sequenceDiagram")
    out = tmp_path / "d"
    assert scenario_main(["diagram", "--suite", "cert/1.6", "--format", "json", "--out", str(out)]) == 0
    idx = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert idx["suite"] == "cert/1.6" and len(idx["cases"]) == len(cert.cases("1.6"))
    assert (out / "TC_001_CSMS.json").is_file()
    assert scenario_main(["diagram", "--suite", "cert/1.6", "--out", str(tmp_path / "m")]) == 0
    assert (tmp_path / "m" / "index.md").is_file() and (tmp_path / "m" / "TC_001_CSMS.mmd").is_file()
    assert scenario_main(["diagram", "--suite", "cert/2.0.1", "--format", "html", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "cert-2.0.1.html").is_file()
    assert scenario_main(["diagram"]) == 2


@pytest.mark.parametrize("version", ["1.6", "2.0.1"])
def test_published_suite_pages_up_to_date(version):
    """docs/assets/precheck/cert-<v>.html must match the generator; regenerate with
    ``sme-ocpp-sim scenario diagram --suite cert/<v> --format html --out docs/assets/precheck/``."""
    page = Path(__file__).resolve().parent.parent / "docs" / "assets" / "precheck" / f"cert-{version}.html"
    committed = page.read_text(encoding="utf-8").replace("\r\n", "\n")
    fresh = diagram.suite_html(f"cert/{version}", root=CERT)  # this repo's scenarios, not an installed copy
    assert committed == fresh, f"{page.name} is stale: regenerate it"


def test_svg_escapes_scenario_text():
    sc = load_text("""
format: ocppsim-scenario/1
name: x<script>alert(1)</script>
description: '<img src=x onerror=alert(1)>'
tracks:
- charger: CP1
  steps:
  - {do: send, action: DataTransfer, payload: {vendorId: "<script>alert(1)</script>", data: '" onload="x'}}
  - await_csms: {action: Reset, prompt: '<b onclick=alert(1)>now</b>'}
""")
    svg = diagram.to_svg(sc)
    assert "<script" not in svg and "<b " not in svg and "<img" not in svg
    root = ET.fromstring(svg)   # well-formed: nothing broke out of an attribute or a text node
    assert not [a for el in root.iter() for a in el.attrib if a.lower().startswith("on")]


CONTRACT = """
format: ocppsim-scenario/1
name: contract
tracks:
- name: main
  charger: CP1
  steps:
  - {do: plug}
  - {id: boot, expect: {frame: {dir: tx, action: StatusNotification}}}
- charger: CP2
  steps:
  - {do: send, action: Heartbeat}
"""


def test_svg_contract_of_the_precheck_page():
    """What the web pre-check page (precheck.js) relies on: one ``g.sq-step`` per step with ``data-step`` (the step
    id, else its 1-based position) and ``data-track`` (the track name, else ``track<n>``), and participant heads
    (``.sq-head`` / ``.sq-head-t``) that the page gathers into a sticky ``.sq-heads`` group."""
    sc = load_text(CONTRACT)
    root = ET.fromstring(diagram.to_svg(sc, uid="pc"))
    ns = "{http://www.w3.org/2000/svg}"

    def classes(el):
        return (el.get("class") or "").split()

    steps = [g for g in root.iter(f"{ns}g") if "sq-step" in classes(g)]
    assert {(g.get("data-track"), g.get("data-step")) for g in steps} == {("main", "1"), ("main", "boot"),
                                                                          ("track2", "1")}
    assert any("sq-head" in classes(el) for el in root.iter())
    assert any("sq-head-t" in classes(el) for el in root.iter())


TIMING = """
format: ocppsim-scenario/1
name: timing
clock: {start_at: '2026-01-01T08:00:00+00:00', time_scale: 60}
until: '+2h'
tracks:
- charger: CP1
  steps:
  - {do: send, action: Heartbeat, timeout: 20, on_fail: continue}
  - {expect: {frame: {dir: tx, action: StatusNotification}}, from: scenario_start,
     save: {st: payload.connectorStatus}}
"""


def test_timing_and_step_settings_are_drawn():
    m = diagram.to_model(load_text(TIMING))
    head = m["items"][0]
    assert head["kind"] == "section" and head["label"] == (
        "sim clock starts 2026-01-01T08:00:00+00:00 · time scale ×60 · until +2h")
    send = m["items"][1]
    assert send["within"] == "20s" and send["note"] == "answer timeout; on fail: continue"
    st = next(i for i in m["items"] if i["step_id"] == "2")
    assert st["note"] == "from scenario start; save st = payload.connectorStatus"
    assert not any(i["kind"].startswith("frame") for i in m["items"])   # one plain track: no frame


def test_mermaid_and_svg_frames():
    sc = load_text(MULTI)
    lines = [ln.strip() for ln in diagram.to_mermaid(sc).splitlines()]
    blocks = [ln for ln in lines if re.match(r"(par|and|loop) |end$", ln)]
    assert blocks == ["par track first · station CP1", "and track second · station CP2",
                      "loop repeat ×2 (round 1..2)", "end", "end"]
    root = ET.fromstring(diagram.to_svg(sc))
    cls = [el.get("class") for el in root.iter()]
    assert cls.count("sq-frame") == 2 and cls.count("sq-frame-sep") == 1
    kinds = [el.text for el in root.iter() if el.get("class") == "sq-frame-k"]
    assert sorted(kinds) == ["loop", "par"]
