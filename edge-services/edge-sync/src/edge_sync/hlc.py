"""Hybrid Logical Clock: total order across nodes with unsynchronised wall clocks (edge devices drift)."""
from __future__ import annotations

import time
from typing import Callable, Tuple

HLC = Tuple[int, int, str]       # (physical_ms, counter, node_id) - tuples compare lexicographically


class HybridLogicalClock:
    def __init__(self, node_id: str, clock: Callable[[], float] = time.time):
        self.node_id, self._clock = node_id, clock
        self._ms, self._ctr = 0, 0

    def now(self) -> HLC:
        pt = int(self._clock() * 1000)
        if pt > self._ms:
            self._ms, self._ctr = pt, 0
        else:
            self._ctr += 1
        return (self._ms, self._ctr, self.node_id)

    def update(self, remote: HLC) -> HLC:
        pt = int(self._clock() * 1000)
        rms, rctr = remote[0], remote[1]
        new_ms = max(self._ms, rms, pt)
        if new_ms == self._ms == rms:
            self._ctr = max(self._ctr, rctr) + 1
        elif new_ms == self._ms:
            self._ctr += 1
        elif new_ms == rms:
            self._ctr = rctr + 1
        else:
            self._ctr = 0
        self._ms = new_ms
        return (self._ms, self._ctr, self.node_id)
