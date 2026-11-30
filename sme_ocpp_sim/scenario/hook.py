"""Operator hook (config ``operator_hook:``, CLI ``--operator-exec`` / ``--operator-url``): when an ``await_csms``
step starts, the runner hands an event JSON object to a command the user configured (``exec``: argv list, the JSON on
stdin, the working directory unchanged) and / or POSTs it to a URL (``url``, ``application/json``), so a script can
make the CSMS under test send the awaited command.

The hook runs beside the wait (the step's window starts when the step starts, not when the hook returns). A hook
that exits != 0, times out, cannot start or answers with an HTTP error is noted in the step's message and logged; it
never fails the step by itself. A hook may answer (stdout / response body) with ``{"skip": "reason"}``: the action
cannot be triggered automatically, the step ends at once as ``no_operator`` with that reason.

A suite run (CLI ``scenario run --suite`` and the web pre-check) also sends a ``before_case`` event before each case
(``suite``, ``case``, ``cp``, ``ocpp_version``, ``params``), e.g. to reset the CSMS state between cases
(:func:`.cert.before_case`). It is awaited before the case starts (given up on an abort); its reply is ignored, a
``{"skip": ...}`` included: only an ``await_csms`` step can be skipped.

Nothing the CSMS sent is put into the argv: the command is exactly the configured one, the event goes to stdin.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("sme_ocpp_sim.scenario")

#: Bytes of a hook's stdout / response body read at most (the reply is a small JSON object).
MAX_REPLY = 64 * 1024


@dataclass
class HookResult:
    notes: List[str] = field(default_factory=list)   # problems of the calls (``exec: exit 1: ...``)
    skip: Optional[str] = None                        # the reason of a ``{"skip": ...}`` reply


def split_command(text: str) -> List[str]:
    """``--operator-exec "CMD ARGS"`` as an argv list (shell-like quoting; ``ValueError`` on an unbalanced quote).
    On Windows backslashes stay and an argument may be wrapped in quotes as a whole, but a quote inside an argument
    is not supported (use the config's ``exec`` argv list then)."""
    if os.name != "nt":
        return shlex.split(text)
    out = []
    for tok in shlex.split(text, posix=False):
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
            tok = tok[1:-1]
        out.append(tok)
    return out


def _skip_of(text: str) -> Optional[str]:
    text = text.strip()
    if not text.startswith("{"):
        return None
    try:
        reply = json.loads(text)
    except ValueError:
        return None
    reason = reply.get("skip") if isinstance(reply, dict) else None
    if reason is None or reason is False:
        return None
    return str(reason) if str(reason).strip() else "skipped by the operator hook"


def _tail(b: bytes, n: int = 200) -> str:
    s = b.decode("utf-8", "replace").strip()
    return s if len(s) <= n else "..." + s[-(n - 3):]


async def _exec(argv: List[str], body: bytes, timeout: float) -> Tuple[Optional[str], str]:
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        return f"exec: cannot start {argv[0]!r}: {e}", ""
    try:
        out, err = await asyncio.wait_for(proc.communicate(body), timeout)
    except asyncio.TimeoutError:
        await _reap(proc)
        return f"exec: timed out after {timeout:g} s", ""
    except asyncio.CancelledError:
        await _reap(proc)
        raise
    text = out[:MAX_REPLY].decode("utf-8", "replace")
    if proc.returncode != 0:
        return f"exec: exit {proc.returncode}" + (f": {_tail(err)}" if err.strip() else ""), text
    return None, text


async def _reap(proc) -> None:
    """Kill ``proc`` (if it still runs) and wait for it, also while being cancelled, so no process is left behind."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(asyncio.shield(proc.wait()), 5)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        pass


def _in_daemon(fn, *args) -> "asyncio.Future":
    """Run blocking ``fn`` in a daemon thread: unlike ``asyncio.to_thread`` a hanging call never holds up the event
    loop's shutdown (``asyncio.run`` waits for its default executor); a cancelled caller just stops waiting."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    def done(result, exc) -> None:
        if not fut.done():
            fut.set_exception(exc) if exc is not None else fut.set_result(result)

    def run() -> None:
        try:
            result, exc = fn(*args), None
        except BaseException as e:  # noqa: BLE001 - handed to the caller
            result, exc = None, e
        try:
            loop.call_soon_threadsafe(done, result, exc)
        except RuntimeError:   # the loop is gone: nobody waits any more
            pass

    threading.Thread(target=run, name="operator-hook-url", daemon=True).start()
    return fut


def _post_sync(url: str, body: bytes, timeout: float) -> Tuple[Optional[str], str]:
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "sme-ocpp-sim"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310 - a URL the user configured
            return None, r.read(MAX_REPLY).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return f"url: HTTP {e.code}", ""
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f"url: {getattr(e, 'reason', e)}", ""


async def call(hook: Any, event: Dict[str, Any]) -> HookResult:
    """Run the configured forms of ``hook`` (an :class:`..config.OperatorHookConfig`) with ``event``."""
    body = json.dumps(event, ensure_ascii=False, default=str).encode("utf-8")
    jobs = []
    if hook.exec:
        jobs.append(_exec(list(hook.exec), body, hook.timeout_s))
    if hook.url:
        jobs.append(_in_daemon(_post_sync, hook.url, body, hook.timeout_s))
    res = HookResult()
    for note, text in await asyncio.gather(*jobs):
        if note is not None:
            res.notes.append(note)
        reason = _skip_of(text)
        if reason is not None and res.skip is None:
            res.skip = reason
    return res
