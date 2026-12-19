"""Confluence score (0-100) for a candidate entry.

Pure function: it reads the already-computed DecisionResult plus the H1 bias,
the UTC hour and the current spread. It never fetches data and never changes
the decision; the live loop decides what to do with the result.

Components (maximum points):
    trend      30  Trend engine agrees with the direction (strength-weighted)
    action     25  Price Action trigger quality and score
    location   15  Entry is on the right side of nearby support/resistance
    h1         15  Higher-timeframe (H1) bias agrees
    regime     10  Market regime suits the direction
    session     5  Liquid session hours
    spread     -5  Penalty when spread eats a noticeable part of ATR

The weights and the default threshold are engineering judgement, not fitted
values. Validate them on out-of-sample data before trusting them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

_BAD_REGIMES = {"HIGH_VOLATILITY", "DISTRIBUTION", "ACCUMULATION"}


@dataclass
class SetupScore:
    total: float
    passed: bool
    components: Dict[str, float] = field(default_factory=dict)
    reasons: List[str] = field(default_factory=list)


def _g(obj: Any, name: str, default: Any = None) -> Any:
    return getattr(obj, name, default) if obj is not None else default


def _trend_points(trend: Any, direction: str) -> float:
    state = str(_g(trend, "trend", "NEUTRAL")).upper()
    strength = str(_g(trend, "strength", "WEAK")).upper()
    wanted = "BULLISH" if direction == "BUY" else "BEARISH"
    if state == wanted:
        base = {"STRONG": 30.0, "MODERATE": 22.0}.get(strength, 14.0)
        if bool(_g(trend, "pullback", False)):
            base = min(30.0, base + 2.0)  # buying/selling a dip with the trend
        return base
    if state == "NEUTRAL":
        return 8.0
    return 0.0  # counter-trend


def _action_points(pa: Any, direction: str) -> float:
    buy = direction == "BUY"
    sig = str(_g(pa, "pa_signal", "NEUTRAL")).upper()
    if sig != direction:
        return 0.0
    if bool(_g(pa, "fake_bull_breakout" if buy else "fake_bear_breakout", False)):
        return 0.0
    points = 10.0 + 10.0 * float(_g(pa, "pa_score", 0.0) or 0.0)
    clear = (
        _g(pa, "bullish_engulf" if buy else "bearish_engulf", False)
        or _g(pa, "valid_bull_breakout" if buy else "valid_bear_breakout", False)
        or _g(pa, "bullish_inside_breakout" if buy else "bearish_inside_breakout", False)
        or _g(pa, "bullish_pullback" if buy else "bearish_pullback", False)
    )
    if clear:
        points += 5.0
    if _g(pa, "breakout_overextended", False):
        points -= 8.0
    return max(0.0, min(25.0, points))


def _location_points(pa: Any, direction: str) -> float:
    buy = direction == "BUY"
    with_level = _g(pa, "near_support" if buy else "near_resistance", False) or _g(
        pa, "near_demand_zone" if buy else "near_supply_zone", False
    )
    against = _g(pa, "near_resistance" if buy else "near_support", False) or _g(
        pa, "near_supply_zone" if buy else "near_demand_zone", False
    )
    retest = _g(pa, "bullish_pullback" if buy else "bearish_pullback", False)
    breakout = _g(pa, "valid_bull_breakout" if buy else "valid_bear_breakout", False)
    if against and not (retest or breakout):
        return 0.0
    if with_level or retest:
        return 15.0
    return 8.0


def _h1_points(h1_bias: Optional[str], direction: str) -> float:
    bias = str(h1_bias or "UNAVAILABLE").upper()
    if bias == "NEUTRAL":
        return 7.0
    if bias == "BULL":
        return 15.0 if direction == "BUY" else 0.0
    if bias == "BEAR":
        return 15.0 if direction == "SELL" else 0.0
    return 5.0  # unavailable


def _regime_points(regime: str, direction: str) -> float:
    r = str(regime or "").upper()
    if r in _BAD_REGIMES:
        return 2.0
    if r == "RANGE":
        return 6.0
    if "BULL" in r:
        return 10.0 if direction == "BUY" else 2.0
    if "BEAR" in r:
        return 10.0 if direction == "SELL" else 2.0
    return 6.0


def _session_points(utc_hour: Optional[int]) -> float:
    if utc_hour is None:
        return 3.0
    if 12 <= utc_hour < 16:   # London/New York overlap
        return 5.0
    if 7 <= utc_hour < 20:    # London or New York
        return 3.0
    return 0.0


def _spread_penalty(spread_price: Optional[float], m5_atr: Optional[float]) -> float:
    try:
        ratio = float(spread_price) / float(m5_atr)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0
    if ratio > 0.12:
        return -5.0
    if ratio > 0.08:
        return -2.0
    return 0.0


def score_setup(
    decision: Any,
    *,
    h1_bias: Optional[str],
    utc_hour: Optional[int],
    spread_price: Optional[float],
    m5_atr: Optional[float],
    min_score: float = 55.0,
) -> SetupScore:
    direction = str(_g(decision, "direction", "NEUTRAL")).upper()
    if direction not in {"BUY", "SELL"}:
        return SetupScore(0.0, False, {}, ["no directional candidate"])

    parts = {
        "trend": _trend_points(_g(decision, "trend"), direction),
        "action": _action_points(_g(decision, "pa"), direction),
        "location": _location_points(_g(decision, "pa"), direction),
        "h1": _h1_points(h1_bias, direction),
        "regime": _regime_points(_g(decision, "regime", ""), direction),
        "session": _session_points(utc_hour),
        "spread": _spread_penalty(spread_price, m5_atr),
    }
    total = round(max(0.0, min(100.0, sum(parts.values()))), 1)
    passed = total >= float(min_score)
    reasons: List[str] = []
    if not passed:
        weakest = sorted(
            (k for k in parts if k != "spread"), key=lambda k: parts[k]
        )[:2]
        reasons.append(
            f"setup score {total:.1f} below minimum {float(min_score):.1f} "
            f"(weakest: {', '.join(f'{k}={parts[k]:.0f}' for k in weakest)})"
        )
    return SetupScore(total, passed, parts, reasons)
