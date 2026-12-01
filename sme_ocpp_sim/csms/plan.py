"""Mini CSMS plan: scheduled CALLs per connection (``mini_csms.plan``).

Each connection gets its own :class:`PlanRunner` with the items that match the station (``charger`` pattern,
``ocpp_version``). An item fires ``at_s`` seconds after its trigger: ``connect`` (the WebSocket connection) or
``boot`` (the first BootNotification of the connection that was answered Accepted). A reconnecting station runs
the plan again. Every item is sent once per connection; its state (``waiting`` -> ``sent`` -> ``ok`` / ``error``,
``cancelled`` when the connection ends first) is visible in the session detail. The plan of a connection is
fixed when it connects: a changed ``mini_csms.plan`` applies to the next connection.

A third trigger, ``transaction``, is the first transaction the station starts on the connection (1.6
StartTransaction, 2.0.1 / 2.1 TransactionEvent of a new transaction), fired once the answer went out. In the
payload of such an item a string value that is exactly a placeholder of :data:`PLACEHOLDERS` is replaced by that
transaction's value (e.g. a 2.1 TxProfile with ``"transactionId": "${transactionId}"``, V2X setpoints).
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

log = logging.getLogger(__name__)

Send = Callable[[str, dict], Awaitable[Dict[str, Any]]]

#: ``transaction`` trigger placeholders -> the value's name: the transaction id (1.6 integer, 2.0.1 / 2.1 string)
#: and the EVSE id (1.6: the connectorId) of the transaction.
PLACEHOLDERS = {"${transactionId}": "transactionId", "${evseId}": "evseId"}
#: Stand-in values for the config check of a payload with placeholders (per version: the type each field has).
SAMPLE_VALUES = {"1.6": {"transactionId": 1, "evseId": 1}, "2.0.1": {"transactionId": "1", "evseId": 1},
                 "2.1": {"transactionId": "1", "evseId": 1}}


class MissingPlaceholder(ValueError):
    """A placeholder of the payload has no value (e.g. ``${evseId}`` of a TransactionEvent without ``evse``)."""


def placeholders_in(payload: Any) -> List[str]:
    """The :data:`PLACEHOLDERS` keys used as string values anywhere in ``payload`` (sorted, no duplicates)."""
    found: set = set()

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str) and v in PLACEHOLDERS:
            found.add(v)

    walk(payload)
    return sorted(found)


def substitute(payload: Any, values: Dict[str, Any]) -> Any:
    """``payload`` with every string that is exactly a :data:`PLACEHOLDERS` key replaced by its value.

    Raises :class:`MissingPlaceholder` when a used placeholder has no value (absent or ``None``): the item cannot be
    sent then, rather than going out with ``null`` or the literal placeholder."""
    if isinstance(payload, dict):
        return {k: substitute(v, values) for k, v in payload.items()}
    if isinstance(payload, list):
        return [substitute(v, values) for v in payload]
    if isinstance(payload, str) and payload in PLACEHOLDERS:
        value = values.get(PLACEHOLDERS[payload])
        if value is None:
            raise MissingPlaceholder(f"{payload} is not available for this transaction")
        return value
    return payload


def matching_items(items: List[Any], cp_id: str, version: str) -> List[Any]:
    return [i for i in items
            if (i.charger is None or fnmatch.fnmatchcase(cp_id, i.charger))
            and (i.ocpp_version is None or i.ocpp_version == version)]


class PlanRunner:
    def __init__(self, items: List[Any], send: Send, states: List[dict],
                 clock: Callable[[], float] = time.time) -> None:
        """``items`` are ``MiniCsmsPlanItem``-like (at_s, after, action, payload); ``states`` is the list the
        session shows (filled here, one dict per item)."""
        self._items = list(items)
        self._send = send
        self._clock = clock
        self._tasks: set = set()
        self._fired: set = set()
        self.states = states
        states.clear()
        for n, i in enumerate(items):
            states.append({"index": n, "action": i.action, "after": i.after, "at_s": i.at_s,
                           "status": "waiting", "due_at": None, "sent_at": None, "result": None, "error": None})

    def trigger(self, event: str, values: Optional[Dict[str, Any]] = None) -> None:
        """Start the items waiting for ``event`` (``connect`` / ``boot`` / ``transaction``, the latter with the
        placeholder ``values``); a repeated event does nothing."""
        if event in self._fired:
            return
        self._fired.add(event)
        for n, item in enumerate(self._items):
            if item.after == event:
                try:
                    payload = substitute(item.payload, values or {}) if event == "transaction" else item.payload
                except MissingPlaceholder as e:  # e.g. ${evseId} of a TransactionEvent without evse: not sent
                    self.states[n].update(status="error", error=f"not sent: {e}")
                    continue
                self.states[n]["due_at"] = self._clock() + item.at_s
                t = asyncio.create_task(self._run(n, item, payload), name=f"csms-plan:{n}")
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)

    async def _run(self, n: int, item: Any, payload: dict) -> None:
        st = self.states[n]
        try:
            if item.at_s > 0:
                await asyncio.sleep(item.at_s)
            st.update(status="sent", sent_at=self._clock())
            res = await self._send(item.action, payload)
        except asyncio.CancelledError:
            if st["status"] in ("waiting", "sent"):
                st["status"] = "cancelled"
            raise
        except Exception as e:  # noqa: BLE001 - shown in the plan state
            st.update(status="error", error=f"{type(e).__name__}: {e}")
            return
        if res.get("ok"):
            st.update(status="ok", result=res.get("result"))
        else:
            st.update(status="error", error=res.get("error"))

    def cancel(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        for st in self.states:
            if st["status"] in ("waiting", "sent"):
                st["status"] = "cancelled"
