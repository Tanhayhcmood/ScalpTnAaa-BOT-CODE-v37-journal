"""Signal-quality gate: session window + Price Action confluence (+ optional ADX band).

STATUS: DID NOT REPLICATE. Tested out-of-sample on 2024 and 2025 XAUUSD M5 data the
04-12 UTC window gave PF 0.82 / 0.95 and PA confluence PF 0.85 / 0.92 (the 2026 sample
that suggested them was one bearish market). Default is "off"; do not enforce.


Derived from a 9-month XAUUSD M5 backtest (Mar-Nov 2026). The filter pair
chosen on the train half (Mar-Jul) was: London/early-US window 04:00-12:00 UTC
AND PA confluence (>=3 simultaneous PA triggers OR pa_score >= 0.3). On the
untouched test half (Aug-Nov) it was positive but NOT statistically
significant (n=34). Treat as a hypothesis; run in shadow first.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List


@dataclass
class GateResult:
    passed: bool
    reasons: List[str] = field(default_factory=list)
    n_triggers: int = 0


def count_pa_triggers(pa: Any, direction: str) -> int:
    """Number of simultaneous Price Action triggers in the trade direction."""
    buy = str(direction).upper() == "BUY"
    flags = (
        ("bullish_engulf", "bearish_engulf"),
        ("bullish_pin_bar", "bearish_pin_bar"),
        ("strong_bullish", "strong_bearish"),
        ("valid_bull_breakout", "valid_bear_breakout"),
        ("bullish_inside_breakout", "bearish_inside_breakout"),
        ("bullish_pullback", "bearish_pullback"),
    )
    return sum(1 for b, s in flags if bool(getattr(pa, b if buy else s, False)))


def evaluate_signal_quality(
    *,
    hour_utc: int,
    adx: float,
    pa_score: float,
    n_triggers: int,
    hour_start: int = 4,
    hour_end: int = 12,
    min_triggers: int = 3,
    min_pa_score: float = 0.3,
    adx_min: float = 0.0,
    adx_max: float = 100.0,
) -> GateResult:
    reasons: List[str] = []
    if not (hour_start <= hour_utc < hour_end):
        reasons.append(f"hour {hour_utc:02d} UTC outside {hour_start:02d}-{hour_end:02d}")
    if not (n_triggers >= min_triggers or pa_score >= min_pa_score):
        reasons.append(
            f"weak PA confluence: {n_triggers} triggers (<{min_triggers}) "
            f"and pa_score {pa_score:.2f} (<{min_pa_score:.2f})"
        )
    if not (adx_min <= adx < adx_max):
        reasons.append(f"ADX {adx:.1f} outside {adx_min:.0f}-{adx_max:.0f}")
    return GateResult(not reasons, reasons, n_triggers)
