"""Run-time references of a scenario (v0.4): ``${saved.NAME}`` and ``${now}`` / ``${now+30s}`` / ``${now-5m}``.

Unlike ``${param}`` (replaced when the scenario is loaded), these are replaced when the step runs:

- ``${saved.NAME}`` is the value an earlier step of the same track captured with ``save: {NAME: path}`` from the
  frame it matched (``payload.<path>`` = the matched frame, ``reply.<path>`` = the answer ``then:`` matched). A
  string that is exactly one reference keeps the saved value's type (number, object, ...); inside a longer
  string it is inserted as text.
- ``${now}`` is the station's wire clock (the clock its own timestamps use, after a CSMS set it) as ISO-8601 UTC
  ``YYYY-MM-DDTHH:MM:SSZ``; ``${now+30s}`` / ``${now-1h30m}`` add or subtract a duration.

They are replaced in the payload of ``do: send`` and in the payload matchers of ``expect`` / ``expect_not`` /
``await_csms`` (evaluated once, when the step starts). In a matcher a value stays data: inside ``re:`` it is
escaped (matched literally), and a whole-string reference standing for a matcher must be a scalar or a list.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, Mapping

REF = re.compile(r"\$\{(?:saved\.(\w+)|now(?:([+-])((?:\d+(?:\.\d+)?(?:ms|s|m|h|d))+))?)\}")
_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d)")
_UNIT_S = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
#: ``save:`` path prefixes: the matched frame, the answer matched by ``then:``.
SAVE_SOURCES = ("payload", "reply")


class RefError(ValueError):
    """A reference that cannot be replaced (a name no earlier step saved)."""


def iso_utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _offset(sign: str, text: str) -> timedelta:
    s = sum(float(n) * _UNIT_S[u] for n, u in _PART.findall(text))
    return timedelta(seconds=-s if sign == "-" else s)


def saved_names(obj: Any) -> Iterator[str]:
    """Every ``NAME`` of a ``${saved.NAME}`` in ``obj`` (strings, keys and values of mappings / lists)."""
    if isinstance(obj, str):
        for m in REF.finditer(obj):
            if m.group(1):
                yield m.group(1)
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            yield from saved_names(k)
            yield from saved_names(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from saved_names(v)


def has_refs(obj: Any) -> bool:
    if isinstance(obj, str):
        return REF.search(obj) is not None
    if isinstance(obj, Mapping):
        return any(has_refs(k) or has_refs(v) for k, v in obj.items())
    if isinstance(obj, list):
        return any(has_refs(v) for v in obj)
    return False


def resolve(obj: Any, saved: Mapping[str, Any], now: Callable[[], datetime]) -> Any:
    """``obj`` with every run-time reference replaced (a new object; ``obj`` is not changed)."""
    if isinstance(obj, str):
        def value(m: re.Match) -> Any:
            if m.group(1):
                if m.group(1) not in saved:
                    raise RefError(f"${{saved.{m.group(1)}}}: no earlier step saved it (saved: {sorted(saved)})")
                return saved[m.group(1)]
            t = now()
            return iso_utc(t + _offset(m.group(2), m.group(3)) if m.group(2) else t)
        whole = REF.fullmatch(obj)
        if whole:
            return value(whole)
        return REF.sub(lambda m: str(value(m)), obj)
    if isinstance(obj, Mapping):
        return {resolve(k, saved, now): resolve(v, saved, now) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve(v, saved, now) for v in obj]
    return obj


def resolve_matchers(checks: Mapping[str, Any], saved: Mapping[str, Any], now: Callable[[], datetime]) -> Any:
    """Payload matchers (``{path: matcher}``) with their references replaced as data, never as matcher syntax: a
    reference inside ``re:`` is inserted ``re.escape``-d (it matches its value literally), and a whole-string
    reference in the place of a matcher must give a scalar or a list (a saved object would be read as operators)."""
    def text(s: Any) -> Any:  # a re: pattern: every reference is literal text
        if not isinstance(s, str):
            return resolve(s, saved, now)
        return REF.sub(lambda m: re.escape(str(resolve(m.group(0), saved, now))), s)

    out: Dict[str, Any] = {}
    for path, m in checks.items():
        path = resolve(path, saved, now)
        if isinstance(m, Mapping):
            out[path] = {op: text(v) if op == "re" else resolve(v, saved, now) for op, v in m.items()}
            continue
        v = resolve(m, saved, now)
        if isinstance(m, str) and isinstance(v, Mapping):
            raise RefError(f"{path}: {m} is an object; a matcher reference must be a scalar or a list "
                           f"(save the field to compare instead)")
        out[path] = v
    return out


def capture(spec: Mapping[str, str], payload: Any, reply: Any, get_path: Callable[[Any, str], Any],
            is_missing: Callable[[Any], bool]) -> Dict[str, Any]:
    """The values ``save:`` names (``{NAME: "payload.a.b" | "reply.a.b"}``) from the matched frame / answer."""
    out: Dict[str, Any] = {}
    for name, path in spec.items():
        src, _, rest = path.partition(".")
        v = get_path(payload if src == "payload" else reply, rest)
        if is_missing(v):
            raise RefError(f"save {name}: {path} is not in the matched {'frame' if src == 'payload' else 'answer'}")
        out[name] = v
    return out
