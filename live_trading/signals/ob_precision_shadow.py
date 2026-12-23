"""Forward-test logger for OB Precision Scalper. Has no access to the order path."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict

from live_trading.logger import get_logger
from live_trading.signals.ob_precision import evaluate_ob_precision

log = get_logger()


class ObPrecisionShadow:
    def __init__(self, symbol, fetch, interval: float = 30.0):
        self.symbol, self.fetch, self.interval = symbol, fetch, interval
        self._task = None
        self._next = 0.0
        self._last_bar = None

    def tick(self) -> None:
        """Cheap and non-blocking; safe to call on every main-loop pass."""
        now = time.monotonic()
        if now < self._next or (self._task and not self._task.done()):
            return
        self._next = now + self.interval
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        try:
            latest = await self.fetch(self.symbol, "M5", 3)
            if not latest or latest[-1].time == self._last_bar:
                return
            m5 = await self.fetch(self.symbol, "M5", 1500)
            m15 = await self.fetch(self.symbol, "M15", 800)
            h1 = await self.fetch(self.symbol, "H1", 500)
            if not (m5 and m15 and h1):
                return
            first_run, self._last_bar = self._last_bar is None, m5[-1].time
            signal = evaluate_ob_precision(m5, m15, h1)
            if signal and not first_run:      # never replay a signal after a restart
                log.info("OB_PRECISION_SHADOW %s", json.dumps(asdict(signal)))
        except Exception as exc:  # noqa: BLE001 - diagnostics must never affect trading
            log.warning("OB_PRECISION_SHADOW failed: %s", exc)
