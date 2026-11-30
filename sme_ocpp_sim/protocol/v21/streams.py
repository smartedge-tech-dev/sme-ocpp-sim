"""Periodic event streams of the 2.1 station (N11 - N15), without the wire I/O.

- A monitor set by SetVariableMonitoring with ``periodicEventStream`` gets a stream (N11.FR.01), at most
  MonitoringCtrlr.MaxPeriodicEventStreams; beyond it the monitor reports by NotifyEvent. The station sends
  OpenPeriodicEventStream after the answer (N11.FR.02); only an ``Accepted`` answer opens the stream, otherwise the
  monitor keeps using NotifyEvent (N11.FR.07). Hard-wired / preconfigured monitors have no stream (N11.FR.03 is a
  may).
- While a stream is open, every event of its monitor (within ActiveMonitoringLevel, MonitoringCtrlr.Enabled true)
  is buffered as ``(time, actualValue)`` instead of a NotifyEvent. The buffer is flushed by a
  NotifyPeriodicEventStream SEND when it holds ``params.values`` values (at most that many per message, N15.FR.07 /
  FR.08) or ``params.interval`` seconds after the last flush (N15.FR.06; nothing is sent for an empty buffer, the
  message needs one value). ``basetime`` = the time of the first value, ``t`` = seconds from it (N15.FR.09),
  ``pending`` = the values still buffered (N15.FR.04); at most :data:`BUFFER_MAX` values are buffered (the oldest
  are dropped). A ``cleared`` event is sent as NotifyEvent, not buffered: a stream value cannot carry ``cleared``.
- Streams live for one session (AMBIGUOUS, the spec does not say what a reconnect does to them): when the
  connection ends every stream is dropped with its buffer, without ClosePeriodicEventStream, and the monitors report
  by NotifyEvent again (queued offline as in 2.0.1). A SetVariableMonitoring with ``periodicEventStream`` opens a
  new stream.
- ClearVariableMonitoring of the monitor, a SetVariableMonitoring of it without ``periodicEventStream`` and
  SetMonitoringBase removing it close the stream: the buffer is flushed (``params.values`` values per message),
  then ClosePeriodicEventStream is sent (N13.FR.03 / FR.05 / FR.06); a stream closed while not online loses its
  buffer. A stream closed while its OpenPeriodicEventStream is unanswered is closed at the CSMS too when the answer
  is ``Accepted``. Setting the monitor again with ``periodicEventStream`` adjusts the open stream.
- GetPeriodicEventStream lists the open streams (N12.FR.01). AdjustPeriodicEventStream: ``Rejected`` for an unknown
  stream or params without a positive ``interval`` / ``values`` (N14.FR.02), else ``Accepted`` (N14.FR.03).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Deque, Dict, List, Optional, Tuple

#: Most values buffered per stream; the oldest are dropped beyond it.
BUFFER_MAX = 1000
#: MonitoringCtrlr.MaxPeriodicEventStreams default.
DEFAULT_MAX_STREAMS = 4


@dataclass
class Stream:
    id: int
    monitor_id: int
    interval: int = 0
    values: int = 0
    #: False until the CSMS accepted the OpenPeriodicEventStream.
    open: bool = False
    last_flush: Optional[datetime] = None
    buffer: Deque[Tuple[datetime, str]] = field(default_factory=lambda: deque(maxlen=BUFFER_MAX))

    def adjust(self, interval: Optional[int], values: Optional[int]) -> None:
        self.interval, self.values = max(0, interval or 0), max(0, values or 0)

    def batch(self, now: datetime, *, force: bool = False) -> Optional[List[Tuple[datetime, str]]]:
        """The values to send now (taken from the buffer), else ``None``."""
        if not self.buffer:
            return None
        full = self.values > 0 and len(self.buffer) >= self.values
        late = self.interval > 0 and (self.last_flush is None
                                      or (now - self.last_flush).total_seconds() >= self.interval)
        if not (force or full or late):
            return None
        # ``force`` only skips the due check: a message still holds at most ``values`` values (N15.FR.07 / FR.08)
        n = len(self.buffer) if self.values <= 0 else min(self.values, len(self.buffer))
        self.last_flush = now
        return [self.buffer.popleft() for _ in range(n)]


@dataclass
class StreamStore:
    streams: Dict[int, Stream] = field(default_factory=dict)  # by stream id
    _next_id: int = 1

    def by_monitor(self, monitor_id: int) -> Optional[Stream]:
        return next((s for s in self.streams.values() if s.monitor_id == monitor_id), None)

    def create(self, monitor_id: int, interval: Optional[int], values: Optional[int], now: datetime) -> Stream:
        s = Stream(self._next_id, monitor_id, last_flush=now)
        s.adjust(interval, values)
        self._next_id += 1
        self.streams[s.id] = s
        return s

    @staticmethod
    def valid(interval: Optional[int], values: Optional[int]) -> bool:
        return (interval or 0) > 0 or (values or 0) > 0
