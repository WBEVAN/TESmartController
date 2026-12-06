"""Process uptime and start time that survive wall-clock steps.

Boards without a battery-backed real-time clock (Luckfox) boot with a stale
wall clock, and NTP steps it forward only after services have started. A start
time read once from ``time.time()`` stays wrong for the life of the process,
which inflates uptime by years and lets a just-rebooted node outrank long-lived
peers in mesh elections. Uptime is therefore measured on the monotonic clock,
and the wall-clock start is re-derived from it on every read.

See ``Docs/mesh.md`` (Clock skew and boards without an RTC).
"""

from __future__ import annotations

import time
from typing import Callable


class ProcessClock:
    """Uptime since a starting point, measured on the monotonic clock.

    ``already_up_sec`` anchors the clock to a peer's reported uptime, so a
    value received once (for example in ``/mesh/join``) keeps ageing locally
    instead of freezing at the moment it arrived.
    """

    def __init__(
        self,
        *,
        already_up_sec: float = 0.0,
        monotonic: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._monotonic = monotonic
        self._wall = wall
        self._start = monotonic() - max(0.0, float(already_up_sec))

    def elapsed(self) -> float:
        return max(0.0, self._monotonic() - self._start)

    def uptime_sec(self) -> int:
        return int(self.elapsed())

    def started_at_ms(self) -> int:
        """Start time on the current wall clock (corrects itself after NTP steps it)."""
        return int((self._wall() - self.elapsed()) * 1000)
