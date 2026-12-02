"""Make the README / documentation screenshots (dev only).

Starts the dev CSMS peers ``tests/peers/ocpp16_peer.py`` and ``tests/peers/ocpp201_peer.py`` in-process
(MobilityHouse ``ocpp``, a dev dependency), runs the simulator with the mixed 1.6 / 2.0.1 / 2.1 site
``scripts/screenshots.yaml`` in a temporary directory on a free port of 127.0.0.1, starts a transaction on every
charger, sends a TxDefaultProfile to the 2.0.1 station CP-0001 and sets an external (EMS) limit on it (the 2.1
stations CP-0009 / CP-0010 are on the site's own Mini CSMS, whose plan makes CP-0009's EV discharge with a V2X
TxProfile), pays one charging session on CP-0010 by card (card payment, settled with the Mini CSMS's totalCost) and
sends a VAT number, and captures the web UI with Playwright in English, Japanese and Chinese (light) plus a dark
overview: overview, live GIF, smart charging, frames, variables, settings, EVSE cards (charger.png), add charger,
the OCPP 2.1 AC station (v2x.png) and DC station with an evses tree and its payment UI (evses-dc.png), the
impairments dialog, the scenario and traffic panels, and (last) the expanded event log with the undo bar after a
delete (web-ui-basics.png). PNGs wider than 1280 px are scaled down. A second
simulator runs ``configs/mini-csms-demo.yaml`` (two chargers on the built-in Mini CSMS, its port moved to a free
one, heartbeat interval 15 s, chargers authorizing at the CSMS) for the Mini CSMS panel and, against that Mini CSMS, for the pre-check page
(``cert/1.6`` TC_001 / TC_003 / TC_012 in auto mode, then TC_003 in step mode and one step's details).
Output: ``docs/assets/screenshots/{en,ja,zh}/``. Takes about 10 minutes.

    .venv\\Scripts\\python scripts\\screenshots.py                    # everything
    .venv\\Scripts\\python scripts\\screenshots.py --only precheck    # one group: site, basics, mini, precheck

Needs the dev dependencies (Playwright, Pillow, ``ocpp``) and ``python -m playwright install chromium`` once.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

import yaml  # noqa: E402
from ocpp.v201 import call as call201  # noqa: E402

from tests.peers.ocpp16_peer import CsmsPeer  # noqa: E402
from tests.peers import ocpp201_peer  # noqa: E402
from tests.peers.ocpp201_peer import CsmsPeer201  # noqa: E402

OUT = ROOT / "docs" / "assets" / "screenshots"
CONFIG = ROOT / "scripts" / "screenshots.yaml"
MINI_CONFIG = ROOT / "configs" / "mini-csms-demo.yaml"
MINI_URL = "ws://127.0.0.1:9000/ocpp"  # the Mini CSMS URL of MINI_CONFIG, moved to a free port
MINI_FOCUS = "DEMO-201"            # the Mini CSMS station selected in mini-csms.png
MINI_WARMUP_S = 35                 # past the plan's SetChargingProfile 30 s after boot
MINI_VIEWPORT = {"width": 1440, "height": 1600}  # tall enough for the whole panel without its inner scroll
MINI_ACTION, MINI_PAYLOAD = "TriggerMessage", '{"requestedMessage": "StatusNotification", "evse": {"id": 1, "connectorId": 1}}'
ADD_TEMPLATE, ADD_COUNT, ADD_ID = "jp-ac-6kw-dual", 10, "CP-0101"  # the Add charger dialog in add-charger.png
LANGS = ("en", "ja", "zh")
STORAGE = "sme-ocpp-sim"           # data-storage prefix of the shell script tag (index.html)
VIEWPORT = {"width": 1440, "height": 1000}
WIDE = {"width": 1600, "height": 1100}  # Japanese wide image (plan §9)
CARDS_VIEWPORT = {"width": 1440, "height": 1400}  # charger.png / v2x.png / evses-dc.png: the whole detail pane
CHARGER_VIEWPORT = {"width": 1440, "height": 2000}  # charger.png with the Behaviors box open: clear of the footer
FOCUS = "CP-0001"                  # the OCPP 2.0.1 station with the Smart Charging profile
CARDS = "CP-0002"                  # the OCPP 2.0.1 station with an evses tree shown in charger.png
V21 = "CP-0009"                    # the OCPP 2.1 AC station shown in v2x.png
DC = "CP-0010"                     # the OCPP 2.1 DC station (evses tree, CCS2 + CHAdeMO) shown in evses-dc.png
MINI21 = (V21, DC)                 # the stations on the site's own Mini CSMS
PAY_EVSE, PAY_CHARGE_S = 2, 8      # card payment of DC (evses-dc.png): its EVSE, charging time before the stop
VAT_NUMBER = "DE123456789"         # VatNumberValidation of DC (evses-dc.png)
BASICS_DELETE = "CP-0008"          # the 1.6 charger deleted (and restored) for web-ui-basics.png
MAX_WIDTH = 1280                   # PNGs wider than this are scaled down (documentation images)
EXTERNAL_LIMIT_W = 5000            # external (EMS) limit of the whole FOCUS station
WARMUP_S = 15                      # let power ramp and frames accumulate before the first page
HISTORY_S = 25                     # time on the page before capturing, so the charts have a history
GIF_FRAMES, GIF_STEP_S, GIF_COLOURS = 12, 0.6, 128
# Pre-check page (precheck-*.png): the OCPP 1.6 cert suite against the Mini CSMS of the second simulator.
PC_SUITE, PC_CP = "cert/1.6", "DEMO-16"   # the suite default tag TAG1 is accepted by the Mini CSMS
PC_CASES = ["TC_001_CSMS", "TC_003_CSMS", "TC_012_CSMS"]  # cold boot, charging session, remote stop (operator)
PC_STEP_CASE, PC_STEP_NEXT = "TC_003_CSMS", 4  # step mode: Next step presses before the capture
PC_DETAIL_STEP = 3                             # the step row opened in precheck-step-detail.png (1-based)
PC_VIEWPORT = {"width": 1280, "height": 900}
# Edits of the Mini CSMS demo for the pre-check: TC_001_CSMS waits for a Heartbeat, TC_003_CSMS for an Authorize.
MINI_EDITS = (("interval: 300", "interval: 15"), ("auth_mode: accept_all", "auth_mode: csms_only"))

# Relative TxDefaultProfile with a step every PERIOD_S seconds of wall time. Charging schedules run on the wall
# clock (time_scale only speeds up the power model), so short periods keep several steps inside the chart window
# (which starts small because the page only plots what it has seen). The periods cover the whole script run.
PERIOD_S, PERIOD_LIMITS = 30, (6000, 3500, 5000, 2500, 4500)
# OCPP 2.0.1 field names in snake_case (the ``ocpp`` library camel-cases the payload).
PROFILE = {
    "id": 101,
    "stack_level": 0,
    "charging_profile_purpose": "TxDefaultProfile",
    "charging_profile_kind": "Relative",
    "charging_schedule": [{
        "id": 1,
        "charging_rate_unit": "W",
        "charging_schedule_period": [{"start_period": i * PERIOD_S, "limit": PERIOD_LIMITS[i % len(PERIOD_LIMITS)]}
                                     for i in range(20)],
    }],
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(base: str, method: str, path: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


async def wait_http(base: str, proc: subprocess.Popen, timeout: float = 30) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"simulator exited with {proc.returncode}")
        try:
            await asyncio.to_thread(http, base, "GET", "/api/version")
            return
        except OSError:
            await asyncio.sleep(0.3)
    raise TimeoutError("simulator did not start")


def charger_ids() -> dict:
    """Charger id -> OCPP version of the demo site."""
    site = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    default = site["csms_defaults"]["ocpp_version"]
    return {c["id"]: c.get("ocpp_version", default) for c in site["chargers"]}


async def page_for(browser, lang: str, theme: str, viewport: dict, base: str):
    ctx = await browser.new_context(viewport=viewport, device_scale_factor=1, locale=lang)
    await ctx.add_init_script(
        f"try {{ localStorage.setItem('{STORAGE}.lang', '{lang}');"
        f" localStorage.setItem('{STORAGE}.theme', '{theme}'); }} catch (e) {{}}")
    page = await ctx.new_page()
    await page.goto(base + "/")
    await page.wait_for_function("document.querySelectorAll('#chargerRows tr').length >= 8")
    await page.evaluate(f"openChargerDialog({FOCUS!r})")
    await page.fill("#extLimit", str(EXTERNAL_LIMIT_W))  # the value the script set through the HTTP API
    await page.wait_for_timeout(HISTORY_S * 1000)  # the charts plot what the page has seen
    return ctx, page


# Element captures run with the page in document flow: the tool layout (100vh body, footer at the bottom of the
# viewport) would otherwise put the footer over any element that reaches below the viewport.
FLOW_CSS = ("body.sh-tool { height: auto !important; overflow: visible !important; }"
            " body.sh-tool > .sh-body { overflow: visible !important; } .sh-footer { display: none !important; }")


async def flow_layout(page, on: bool) -> None:
    if on:
        await page.add_style_tag(content=FLOW_CSS)
        await page.evaluate("document.head.lastElementChild.id = 'shotFlow'")
    else:
        await page.evaluate("document.getElementById('shotFlow')?.remove()")
    await page.wait_for_timeout(200)


async def inner_rect(page, selector: str) -> dict:
    """The element's box rounded inwards to whole pixels, so no sliver of the page behind it is captured."""
    return await page.evaluate("""(sel) => {
      const r = document.querySelector(sel).getBoundingClientRect();
      const x = Math.ceil(r.left), y = Math.ceil(r.top);
      return { x, y, width: Math.floor(r.right) - x, height: Math.floor(r.bottom) - y };
    }""", selector)


# Expand the JSON of a short frame (StatusNotification, else Heartbeat, else the newest) and scroll it to the top.
OPEN_FRAME_JS = """() => {
  document.getElementById('fFollow').checked = false;
  const rows = [...document.querySelectorAll('#frameRows tr:not(.xrow)')];
  const pick = (a) => rows.filter((tr) => tr.cells[5] && tr.cells[5].textContent === a).pop();
  const tr = pick('StatusNotification') || pick('Heartbeat') || rows[rows.length - 1];
  tr.click();
  const wrap = document.getElementById('frameWrap');
  wrap.scrollTop = tr.offsetTop - wrap.querySelector('thead').offsetHeight;
}"""

# Crop the variables table (a 360 px scroll box) at the last row boundary that fits.
CROP_VARS_JS = """() => {
  const wrap = document.querySelector('.tablewrap.vars');
  wrap.scrollTop = 0;
  const limit = parseFloat(getComputedStyle(wrap).maxHeight);
  let h = wrap.querySelector('thead').offsetHeight;
  for (const tr of wrap.querySelectorAll('tbody tr')) {
    if (tr.offsetTop + tr.offsetHeight > limit) break;
    h = tr.offsetTop + tr.offsetHeight;
  }
  wrap.style.maxHeight = h + 'px';
}"""

# The detail pane from its top edge down to the bottom of the EVSE cards (or of another element of the pane: the
# argument, its id).
CARDS_CLIP_JS = """(last) => {
  last = last || 'connectors';  // page.evaluate without an argument passes null, not undefined
  document.getElementById('detail').scrollTop = 0;  // the pane scrolls on its own: its header not cut off at the top
  const pane = document.getElementById('detail').getBoundingClientRect();
  const cards = document.getElementById(last).getBoundingClientRect();
  const x = Math.ceil(pane.left), y = Math.ceil(pane.top);
  return { x, y, width: Math.floor(pane.right) - x, height: Math.ceil(cards.bottom) + 12 - y };
}"""


async def capture_lang(browser, lang: str, base: str) -> None:
    out = OUT / lang
    out.mkdir(parents=True, exist_ok=True)
    ctx, page = await page_for(browser, lang, "light", VIEWPORT, base)
    await page.screenshot(path=out / "overview.png")

    await flow_layout(page, True)
    sc = page.locator("#scChart").locator("xpath=ancestor::*[.//h3[@data-i18n='sc.title']][1]")
    await sc.screenshot(path=out / "smart-charging.png")
    # Frame log with one frame's JSON detail expanded (the row toggle), the row scrolled to the top of the log.
    await page.evaluate(OPEN_FRAME_JS)
    await page.wait_for_timeout(300)
    await page.locator("section.pane.frames").screenshot(path=out / "frames.png")
    await page.evaluate("document.querySelector('#frameRows tr.xrow')?.previousElementSibling.click();"
                        " document.getElementById('fFollow').checked = true")
    await page.evaluate("document.getElementById('varsBox').open = true")  # the toggle loads the variables
    await page.wait_for_function("document.querySelectorAll('#varRows tr').length > 5")
    await page.evaluate(CROP_VARS_JS)
    await page.locator("#varsBox").screenshot(path=out / "variables.png")
    await page.evaluate("document.getElementById('varsBox').open = false;"
                        " document.querySelector('.tablewrap.vars').style.maxHeight = ''")
    await flow_layout(page, False)

    frames = []
    for _ in range(GIF_FRAMES):
        im = Image.open(io.BytesIO(await page.screenshot())).convert("RGB")
        im = im.resize((im.width * 2 // 3, im.height * 2 // 3), Image.LANCZOS)
        frames.append(im.quantize(colors=GIF_COLOURS, method=Image.Quantize.MEDIANCUT))
        await page.wait_for_timeout(int(GIF_STEP_S * 1000))
    frames[0].save(out / "live.gif", save_all=True, append_images=frames[1:],
                   duration=int(GIF_STEP_S * 1000), loop=0, optimize=True)

    await page.evaluate(f"openSettingsDialog({FOCUS!r})")
    await page.wait_for_timeout(800)
    await page.screenshot(path=out / "settings.png", clip=await inner_rect(page, "#dlgSettings"))
    await page.keyboard.press("Escape")

    # EVSE cards of the two-connector 2.0.1 station: the detail header and the cards only. A taller viewport for the
    # detail captures, so the detail pane (its own scroll box) shows the header and all cards without scrolling.
    await page.set_viewport_size(CARDS_VIEWPORT)
    await page.evaluate(f"openChargerDialog({CARDS!r})")
    await page.wait_for_timeout(1500)
    # charger.png only: the Behaviors box opened (the toggle loads the rows), the clip down to its bottom edge, so the
    # behavior editor shows; closed again for the other detail captures.
    await page.set_viewport_size(CHARGER_VIEWPORT)
    await page.evaluate("document.getElementById('behBox').open = true")
    await page.wait_for_function("document.querySelectorAll('#behRows tr').length > 0")
    await page.wait_for_timeout(300)
    print(lang, "charger.png Behaviors box inside the pane:",
          await page.evaluate("document.getElementById('behBox').getBoundingClientRect().bottom"
                              " <= document.getElementById('detail').getBoundingClientRect().bottom"))
    await page.screenshot(path=out / "charger.png", clip=await page.evaluate(CARDS_CLIP_JS, "behBox"))
    await page.evaluate("document.getElementById('behBox').open = false")
    await page.set_viewport_size(CARDS_VIEWPORT)

    # Add charger dialog filled in for a bulk add from a built-in template (not submitted).
    await page.evaluate("openAddChargerDialog()")
    await page.wait_for_function("document.getElementById('addTemplate').options.length > 1")
    await page.select_option("#addTemplate", ADD_TEMPLATE)
    await page.fill("#addCount", str(ADD_COUNT))
    await page.fill("#addId", ADD_ID)
    await page.wait_for_timeout(400)
    await page.screenshot(path=out / "add-charger.png", clip=await inner_rect(page, "#dlgAdd"))
    await page.keyboard.press("Escape")

    # OCPP 2.1 AC station (V2X / DER part of the detail) and the 2.1 DC station with its evses tree and payment UI
    # (Pay by card / VAT number / Settlement buttons, the settled card payment, the receipt driver text).
    for cid, name in ((V21, "v2x.png"), (DC, "evses-dc.png")):
        await page.evaluate(f"openChargerDialog({cid!r})")
        await page.wait_for_timeout(1500)
        c = http(base, "GET", f"/api/chargers/{cid}")["connectors"][0]
        print(lang, name, cid, "power", c["power_w"], "W, SoC", c.get("soc_pct"), "cards inside the pane:",
              await page.evaluate("document.getElementById('connectors').getBoundingClientRect().bottom"
                                  " <= document.getElementById('detail').getBoundingClientRect().bottom"))
        await page.screenshot(path=out / name, clip=await page.evaluate(CARDS_CLIP_JS))
    await page.set_viewport_size(VIEWPORT)

    # Network impairments dialog, scenario panel with a built-in scenario loaded, traffic panel with its plan.
    await page.evaluate("openImpairDialog()")
    await page.wait_for_timeout(800)
    await page.screenshot(path=out / "impair.png", clip=await inner_rect(page, "#dlgImpair"))
    await page.keyboard.press("Escape")
    await page.evaluate("openScenarioPanel()")
    await page.wait_for_function("document.getElementById('scnBuiltin').options.length > 1")
    await page.evaluate("""() => { const s = document.getElementById('scnBuiltin');
        s.value = s.options[1].value; s.dispatchEvent(new Event('change')); }""")
    await page.wait_for_timeout(1200)
    await page.screenshot(path=out / "scenario.png", clip=await inner_rect(page, "#dlgScenario"))
    await page.keyboard.press("Escape")
    await page.evaluate("openTrafficPanel()")
    await page.wait_for_function("document.getElementById('trfPlan').childElementCount > 0")
    await page.wait_for_timeout(800)
    await page.screenshot(path=out / "traffic.png", clip=await inner_rect(page, "#dlgTraffic"))
    await page.keyboard.press("Escape")
    await ctx.close()

    ctx, page = await page_for(browser, lang, "dark", VIEWPORT, base)
    await page.screenshot(path=out / "overview-dark.png")
    await ctx.close()

    if lang == "ja":
        ctx, page = await page_for(browser, lang, "light", WIDE, base)
        await page.screenshot(path=out / "overview-wide.png")
        await ctx.close()


async def capture_basics(browser, lang: str, base: str) -> None:
    """web-ui-basics.png: the engine event log expanded and the undo bar (with the Unsaved marker) after deleting
    BASICS_DELETE; the undo is clicked afterwards, so the site is back for the next language. Runs after all other
    site captures, which so show no Unsaved marker."""
    ctx, page = await page_for(browser, lang, "light", VIEWPORT, base)
    await page.evaluate("document.getElementById('evLog').open = true")
    page.once("dialog", lambda d: asyncio.ensure_future(d.accept()))  # the delete confirmation
    await page.evaluate(f"deleteCharger({BASICS_DELETE!r})")
    await page.wait_for_selector("#sh-undo-bar")
    await page.wait_for_timeout(1500)
    # The event log sits below the frame log in the scrolling main area; the undo bar and header stay in view.
    await page.evaluate("document.getElementById('evLog').scrollIntoView({ block: 'end' })")
    await page.wait_for_timeout(300)
    await page.screenshot(path=OUT / lang / "web-ui-basics.png")
    await page.click("#sh-undo-bar .sh-undo-btn")
    await page.wait_for_function(f"[...document.querySelectorAll('#chargerRows tr')]"
                                 f".some((tr) => tr.textContent.includes({BASICS_DELETE!r}))")
    await page.wait_for_timeout(3000)  # the restored charger reconnects
    await ctx.close()


async def capture_mini_csms(browser, lang: str, base: str) -> None:
    ctx = await browser.new_context(viewport=MINI_VIEWPORT, device_scale_factor=1, locale=lang)
    await ctx.add_init_script(
        f"try {{ localStorage.setItem('{STORAGE}.lang', '{lang}');"
        f" localStorage.setItem('{STORAGE}.theme', 'light'); }} catch (e) {{}}")
    page = await ctx.new_page()
    await page.goto(base + "/")
    await page.wait_for_function("document.querySelectorAll('#chargerRows tr').length >= 2")
    # The whole dialog down to its Close button: no dialog height limit, a shorter frame list.
    await page.add_style_tag(content="#dlgCsms { max-height: none !important; }"
                                     " #dlgCsms .csms-frames { max-height: 260px !important; }")
    await page.evaluate(f"openCsmsPanel({MINI_FOCUS!r})")
    await page.wait_for_function("document.querySelectorAll('#csmsFrames tr').length > 3")
    await page.select_option("#csmsAction", MINI_ACTION)  # a filled-in CALL in the JSON editor (not sent)
    await page.fill("#csmsPayload", MINI_PAYLOAD)
    await page.wait_for_timeout(1500)
    await page.screenshot(path=OUT / lang / "mini-csms.png", clip=await inner_rect(page, "#dlgCsms"))
    await ctx.close()


async def pc_wait(base: str, cond, what: str, timeout: float = 240):
    """Poll /api/precheck/current until ``cond(state)`` holds; returns that state."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = await asyncio.to_thread(http, base, "GET", "/api/precheck/current")
        if cond(st):
            return st
        if st.get("state") == "done" and what not in ("done", "start"):
            raise RuntimeError(f"pre-check ended while waiting for {what}: {st.get('result')}")
        await asyncio.sleep(0.5)
    raise TimeoutError(f"pre-check: no {what}")


def pc_next(st: dict, key: str):
    """The first 'next' item of the running case that is an operator step / paused (key operator / paused)."""
    return next((n for n in st.get("next") or [] if n.get(key) or n.get("phase") == key), None)


async def pc_run(page, base: str, cases: list, mode: str) -> None:
    """Choose the suite, mode, parameters and cases in the page and press Run selected, as a user would."""
    await page.select_option("#pcSuite", PC_SUITE)
    await page.select_option("#pcMode", mode)
    await page.wait_for_selector(f'#pcCases [data-case="{cases[0]}"]')
    await page.locator("#pcParamMain input").first.fill(PC_CP)
    checked = page.locator("#pcCases input[type=checkbox]:checked")
    while await checked.count():  # click, not uncheck(): the list is redrawn after every change
        await checked.first.click()
    for cid in cases:
        box = page.locator(f'#pcCases [data-case="{cid}"] input[type=checkbox]')
        if not await box.is_checked():
            await box.click()
    await page.click("#pcRunSel")
    await pc_wait(base, lambda s: s.get("state") == "running", "start")


async def pc_scroll_cases(page, first: str) -> None:
    """Scroll the case list so that case ``first`` is the top row."""
    await page.evaluate("""(id) => { const box = document.getElementById('pcCases');
        box.scrollTop = box.querySelector(`[data-case="${id}"]`).offsetTop - box.offsetTop; }""", first)
    await page.wait_for_timeout(300)


def pc_report(base: str) -> None:
    """Print each case's result (and the first failed step) of the last run."""
    for c in http(base, "GET", "/api/precheck/result?format=json")["cases"]:
        print("pre-check", c["id"], c["result"], c.get("message") or "")


async def capture_precheck(browser, lang: str, base: str) -> None:
    """precheck-run.png, precheck-step.png and precheck-step-detail.png of the Mini CSMS simulator."""
    out = OUT / lang
    ctx = await browser.new_context(viewport=PC_VIEWPORT, device_scale_factor=1, locale=lang)
    await ctx.add_init_script(
        f"try {{ localStorage.setItem('{STORAGE}.lang', '{lang}');"
        f" localStorage.setItem('{STORAGE}.theme', 'light'); }} catch (e) {{}}")
    page = await ctx.new_page()
    await page.goto(base + "/")
    await page.wait_for_function("document.querySelectorAll('#chargerRows tr').length >= 2")
    await page.evaluate("openPrecheckPanel()")
    await page.wait_for_function("document.getElementById('pcSuite').options.length > 0")

    # 1. Auto run of three cases, captured while the last one waits for the operator (RemoteStopTransaction).
    await pc_run(page, base, PC_CASES, "auto")
    await pc_wait(base, lambda s: s.get("current") == PC_CASES[-1] and pc_next(s, "operator"), "operator step")
    await pc_scroll_cases(page, PC_CASES[0])
    await page.wait_for_timeout(2500)
    await page.screenshot(path=out / "precheck-run.png", clip=await inner_rect(page, "#dlgPrecheck"))
    # The operator's part from the Mini CSMS, so the case passes and the run ends.
    tx = [x for x in http(base, "GET", f"/api/csms/chargers/{PC_CP}")["transactions"] if x.get("active")]
    if tx:
        http(base, "POST", f"/api/csms/chargers/{PC_CP}/call",
             {"action": "RemoteStopTransaction", "payload": {"transactionId": int(tx[-1]["id"])}})
    await pc_wait(base, lambda s: s.get("state") == "done", "done", timeout=120)
    pc_report(base)

    # 2. Step mode: a few steps of the charging session, paused before the next one.
    await pc_run(page, base, [PC_STEP_CASE], "step")
    for _ in range(PC_STEP_NEXT):
        await pc_wait(base, lambda s: pc_next(s, "paused"), "pause")
        await asyncio.to_thread(http, base, "POST", "/api/precheck/next")
        await asyncio.sleep(1)
    await pc_wait(base, lambda s: pc_next(s, "paused"), "pause")
    await pc_scroll_cases(page, PC_CASES[0])
    await page.wait_for_timeout(2500)
    await page.screenshot(path=out / "precheck-step.png", clip=await inner_rect(page, "#dlgPrecheck"))

    # 3. Details of a finished step: expected beside actual with its evidence frame.
    await page.locator("#pcSteps tbody tr").nth(PC_DETAIL_STEP - 1).click()
    await page.wait_for_selector("#dlgPcStep[open]")
    await page.wait_for_timeout(500)
    await page.screenshot(path=out / "precheck-step-detail.png", clip=await inner_rect(page, "#dlgPcStep"))
    await page.keyboard.press("Escape")
    await asyncio.to_thread(http, base, "POST", "/api/precheck/abort")
    await pc_wait(base, lambda s: s.get("state") != "running", "end of the run", timeout=60)
    await ctx.close()


def shrink(path: Path) -> None:
    """Scale a PNG down to MAX_WIDTH (the wide Japanese overview excepted) and re-save it optimised."""
    with Image.open(path) as im:
        im.load()  # read fully: the file is overwritten below
        out = im
        if im.width > MAX_WIDTH and path.name != "overview-wide.png":
            out = im.resize((MAX_WIDTH, im.height * MAX_WIDTH // im.width), Image.LANCZOS)
        out.save(path, optimize=True)


def launch(tmp: Path, site: str, port: int, *extra: str):
    """Write ``site`` to ``tmp`` and start the simulator on ``port``; returns (process, log file)."""
    tmp.mkdir(parents=True, exist_ok=True)
    with open(tmp / "site.yaml", "w", encoding="utf-8", newline="") as f:
        f.write(site)
    env = {**os.environ, "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
           "SME_OCPP_SIM_TEMPLATES": str(tmp / "templates")}  # built-in templates only, not the developer's own
    log = open(tmp / "sim.log", "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "sme_ocpp_sim", "-c", "site.yaml", "--host", "127.0.0.1",
                             "--http-port", str(port), "--no-browser", *extra], cwd=tmp, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    return proc, log


async def start_peer201(peer: CsmsPeer201, subprotocol: str) -> None:
    """Start a 2.0.1 dev peer that accepts ``subprotocol`` (the peer reads a module constant at start)."""
    saved = ocpp201_peer.SUBPROTOCOL
    ocpp201_peer.SUBPROTOCOL = subprotocol
    try:
        await peer.start()
    finally:
        ocpp201_peer.SUBPROTOCOL = saved


async def card_payment_demo(base: str) -> None:
    """OCPP 2.1 payment UI of DC (evses-dc.png): a card payment on EVSE PAY_EVSE charges for a while and stops, so
    NotifySettlement settles it with the Mini CSMS's totalCost (payment line, receipt driver text), and a VAT number
    is validated. EVSE PAY_EVSE is free again afterwards, so its Pay by card button is enabled."""
    conn = next(c["id"] for c in http(base, "GET", f"/api/chargers/{DC}")["connectors"] if c.get("evse_id") == PAY_EVSE)
    print("card payment", DC, http(base, "POST", f"/api/chargers/{DC}/card-payment", {"connector": conn}))
    await asyncio.to_thread(http, base, "POST", f"/api/chargers/{DC}/plug", {"connector": conn})
    await asyncio.sleep(PAY_CHARGE_S)
    await asyncio.to_thread(http, base, "POST", f"/api/chargers/{DC}/stop", {"connector": conn})
    async with asyncio.timeout(30):
        while not (s := http(base, "GET", f"/api/chargers/{DC}").get("last_settlement")):
            await asyncio.sleep(0.5)
    print("settlement", DC, s.get("status"), s.get("settlementAmount"))
    print("VAT", DC, http(base, "POST", f"/api/chargers/{DC}/vat-number-validation",
                          {"vat_number": VAT_NUMBER, "evse_id": PAY_EVSE}))


async def main(parts: set) -> None:
    run_started = time.time() - 1  # mtime granularity
    versions = charger_ids()
    ids = list(versions)
    peer = CsmsPeer(hb_interval=10, registered={c for c, v in versions.items() if v == "1.6"})
    peer201 = CsmsPeer201(hb_interval=10, registered={c for c, v in versions.items() if v == "2.0.1"})
    await peer.start()
    try:  # stop the 1.6 peer if the 2.0.1 one fails
        await start_peer201(peer201, "ocpp2.0.1")
    except BaseException:
        await peer.stop()
        raise
    peers = {"1.6": peer, "2.0.1": peer201}
    tmp = Path(tempfile.mkdtemp(prefix="sme-ocpp-sim-shots-"))
    port, mini_port, csms_port, site_csms_port = free_port(), free_port(), free_port(), free_port()
    site = CONFIG.read_text(encoding="utf-8").replace("__CSMS201_URL__", peer201.url).replace("__CSMS_URL__", peer.url)
    site = site.replace("__MINI21_URL__", f"ws://127.0.0.1:{site_csms_port}/ocpp")
    base, mini_base = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{mini_port}"
    proc, log = launch(tmp / "site", site, port, "--csms-port", str(site_csms_port))
    mini_site = MINI_CONFIG.read_text(encoding="utf-8").replace(MINI_URL, f"ws://127.0.0.1:{csms_port}/ocpp")
    for old, new in MINI_EDITS:
        mini_site = mini_site.replace(old, new)
    mini_proc, mini_log = launch(tmp / "mini", mini_site, mini_port, "--csms-port", str(csms_port))
    try:
        await wait_http(base, proc)
        await wait_http(mini_base, mini_proc)
        mini_started = time.monotonic()
        async with asyncio.timeout(30):
            for cid in ids:
                if cid in MINI21:  # on the site's own Mini CSMS
                    while not [c for c in http(base, "GET", "/api/csms")["chargers"]
                               if c["id"] == cid and c["boot_status"] == "Accepted"]:
                        await asyncio.sleep(0.2)
                    continue
                sessions = peers[versions[cid]].sessions
                while cid not in sessions:
                    await asyncio.sleep(0.2)
                await sessions[cid].booted.wait()
        res = await peer201.request(FOCUS, call201.SetChargingProfile(evse_id=1, charging_profile=PROFILE))
        print("SetChargingProfile", FOCUS, res.status)
        for cid in ids:
            await asyncio.to_thread(http, base, "POST", f"/api/chargers/{cid}/start", {"connector": 1})
        await asyncio.to_thread(http, base, "POST", f"/api/chargers/{FOCUS}/external-limit",
                                {"connector": 0, "limit_w": EXTERNAL_LIMIT_W})
        print("fault codes of", FOCUS, http(base, "GET", f"/api/chargers/{FOCUS}")["fault_codes"])
        async with asyncio.timeout(30):  # the Mini CSMS plan's V2X TxProfile: the EV discharges
            while (power := http(base, "GET", f"/api/chargers/{V21}")["connectors"][0]["power_w"]) >= 0:
                await asyncio.sleep(0.5)
        print("V2X power of", V21, power, "W")
        await card_payment_demo(base)
        for cid in ("DEMO-16", MINI_FOCUS):
            await asyncio.to_thread(http, mini_base, "POST", f"/api/chargers/{cid}/start",
                                    {"connector": 1, "id_tag": "04D3M0A1"})  # the demo chargers accept any tag
        await asyncio.sleep(WARMUP_S)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            if "site" in parts:
                for lang in LANGS:
                    await capture_lang(browser, lang, base)
            if parts & {"site", "basics"}:
                for lang in LANGS:  # last: the delete / undo marks the configuration unsaved
                    await capture_basics(browser, lang, base)
            await asyncio.sleep(max(0.0, MINI_WARMUP_S - (time.monotonic() - mini_started)))
            if "mini" in parts:
                for lang in LANGS:
                    await capture_mini_csms(browser, lang, mini_base)
            if "precheck" in parts:  # last: the pre-check ends the transactions of the Mini CSMS simulator
                for lang in LANGS:
                    await capture_precheck(browser, lang, mini_base)
            await browser.close()
    finally:
        for p, f in ((proc, log), (mini_proc, mini_log)):
            p.terminate()
            p.wait(10)
            f.close()
        await peer.stop()
        await peer201.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    for p in sorted(OUT.rglob("*.png")):
        if p.stat().st_mtime >= run_started:  # only this run's captures: the other parts' images stay untouched
            shrink(p)
    for p in sorted(OUT.rglob("*.*")):
        print(f"{p.relative_to(ROOT)}  {p.stat().st_size / 1024:.0f} KiB")


PARTS = ("site", "basics", "mini", "precheck")  # basics: web-ui-basics.png only (also part of site)

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--lang", nargs="+", choices=LANGS, default=list(LANGS), help="UI languages (default: all)")
    ap.add_argument("--only", nargs="+", choices=PARTS, default=list(PARTS),
                    help="capture only these groups (default: all)")
    args = ap.parse_args()
    LANGS = tuple(args.lang)
    asyncio.run(main(set(args.only)))
