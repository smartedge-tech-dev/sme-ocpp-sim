"""Per-charger OCPP 1.6 configuration key store (key -> value + attributes, GetConfiguration / ChangeConfiguration)."""

from __future__ import annotations

import logging
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..base import ConfigEntry, ConfigKeyDef, ConfigStatus, KeyType

log = logging.getLogger(__name__)

Listener = Callable[[str, str], None]

_TRUE, _FALSE = "true", "false"


def normalize(defn: ConfigKeyDef, value: str) -> Optional[str]:
    """Return the canonical string for ``value`` or ``None`` if it does not fit the key's type."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if defn.type is KeyType.BOOL:
        low = v.lower()
        return low if low in (_TRUE, _FALSE) else None
    if defn.type is KeyType.INT:
        # All 1.6 integer keys are counts / seconds / percentages. TODO(spec): verify ranges against OCPP 1.6 §9
        # Only plain ASCII digits: int() would also take "+5", "1_0" and non-ASCII digits. This also rejects
        # negative values (simulator choice, see config_keys).
        if not (v.isascii() and v.isdigit()):
            return None
        return str(int(v))
    if defn.type is KeyType.CSL:
        items = [p.strip() for p in v.split(",")] if v else []
        if any(not p for p in items):
            return None
        if defn.allowed is not None and any(p not in defn.allowed for p in items):
            return None
        return ",".join(items)
    if defn.allowed is not None and v not in defn.allowed:
        return None
    return v


class ConfigStore:
    def __init__(self, keys: Iterable[ConfigKeyDef], overrides: Optional[Mapping[str, str]] = None):
        self._defs: Dict[str, ConfigKeyDef] = {}
        self._values: Dict[str, str] = {}
        self._listeners: List[Listener] = []
        for d in keys:
            self._defs[d.name] = d
            self._values[d.name] = d.default
        for key, value in (overrides or {}).items():
            d = self._defs.get(key)
            if d is None:
                raise ValueError(f"unknown configuration key {key!r}")
            norm = normalize(d, value)
            if norm is None and d.type is KeyType.CSL and d.allowed is not None:
                # A YAML / template / Excel value may list items the simulator does not support (e.g. a measurand
                # the meter does not report): drop them instead of refusing the whole configuration.
                # ChangeConfiguration still Rejects them (set()).
                items = [p.strip() for p in str(value).split(",") if p.strip()]
                dropped = [p for p in items if p not in d.allowed]
                if dropped:
                    log.warning("configuration key %s: unsupported item(s) %s dropped", key, ", ".join(dropped))
                norm = normalize(d, ",".join(p for p in items if p in d.allowed))
            if norm is None:
                raise ValueError(f"configuration key {key!r}: {value!r} is not a valid {d.type.value}")
            self._values[key] = norm  # overrides may set readonly keys

    # ------------------------------------------------------------------ queries

    def __contains__(self, key: object) -> bool:
        return key in self._defs

    def definition(self, key: str) -> ConfigKeyDef:
        return self._defs[key]

    def value(self, key: str) -> str:
        return self._values[key]

    def get(self, keys: Sequence[str] = ()) -> Tuple[List[ConfigEntry], List[str]]:
        """``(known, unknown)``; empty ``keys`` = every key."""
        if not keys:
            return [self._entry(k, d) for k, d in self._defs.items()], []
        known, unknown = [], []
        for k in keys:
            d = self._defs.get(k)
            if d is None:
                unknown.append(k)
            else:
                known.append(self._entry(k, d))
        return known, unknown

    def _entry(self, key: str, d: ConfigKeyDef) -> ConfigEntry:
        return ConfigEntry(key, d.readonly, None if d.write_only else self._values[key])

    def get_int(self, key: str) -> int:
        self._expect(key, KeyType.INT)
        return int(self._values[key])

    def get_bool(self, key: str) -> bool:
        self._expect(key, KeyType.BOOL)
        return self._values[key] == _TRUE

    def get_csl(self, key: str) -> List[str]:
        self._expect(key, KeyType.CSL)
        v = self._values[key]
        return v.split(",") if v else []

    def _expect(self, key: str, t: KeyType) -> None:
        if self._defs[key].type is not t:
            raise TypeError(f"configuration key {key!r} is {self._defs[key].type.value}, not {t.value}")

    # ------------------------------------------------------------------ changes

    def set(self, key: str, value: str) -> ConfigStatus:
        """ChangeConfiguration semantics: NotSupported / Rejected / RebootRequired / Accepted."""
        d = self._defs.get(key)
        if d is None:
            return ConfigStatus.NOT_SUPPORTED
        if d.readonly:
            return ConfigStatus.REJECTED
        norm = normalize(d, value)
        if norm is None:
            return ConfigStatus.REJECTED
        limit = self._defs.get(key + "MaxLength")  # e.g. StopTxnSampledDataMaxLength (§9.1.28)
        if d.type is KeyType.CSL and limit is not None and norm and len(norm.split(",")) > int(self._values[limit.name]):
            return ConfigStatus.REJECTED
        changed = self._values[key] != norm
        self._values[key] = norm
        if changed:
            for cb in list(self._listeners):
                try:
                    cb(key, norm)
                except Exception:  # noqa: BLE001 - the value is already stored; one listener must not undo set()
                    log.exception("configuration listener failed for %s", key)
        return ConfigStatus.REBOOT_REQUIRED if d.reboot_required else ConfigStatus.ACCEPTED

    def put(self, key: str, value: str) -> None:
        """Store a value the charger derives itself (also for a readonly key; no listener is called)."""
        d = self._defs[key]
        norm = normalize(d, value)
        if norm is None:
            raise ValueError(f"configuration key {key!r}: {value!r} is not a valid {d.type.value}")
        self._values[key] = norm

    def values(self) -> Dict[str, str]:
        """A copy of every key's current value (for :meth:`restore`)."""
        return dict(self._values)

    def restore(self, values: Mapping[str, str], keep: Iterable[str] = ()) -> None:
        """Put back the values of :meth:`values` (except the keys in ``keep``), whatever their mutability; the
        listeners of a changed key are called, as after an accepted ChangeConfiguration."""
        skip = set(keep)
        for key, value in values.items():
            if key in skip or key not in self._values or self._values[key] == value:
                continue
            self._values[key] = value
            for cb in list(self._listeners):
                try:
                    cb(key, value)
                except Exception:  # noqa: BLE001 - as in set()
                    log.exception("configuration listener failed for %s", key)

    def add_listener(self, cb: Listener) -> None:
        self._listeners.append(cb)

    def remove_listener(self, cb: Listener) -> None:
        self._listeners.remove(cb)
