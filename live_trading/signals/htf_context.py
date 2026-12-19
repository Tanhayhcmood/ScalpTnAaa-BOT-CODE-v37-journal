"""Higher-timeframe trend context (H4 and Daily) for entry confirmation.

Pure functions, no I/O. Definitions are IDENTICAL to the research that selected this
filter (9 months of XAUUSD M5 data, Mar-Nov 2026):

    state = +1  fast EMA > slow EMA  AND  last close > slow EMA   (uptrend)
            -1  fast EMA < slow EMA  AND  last close < slow EMA   (downtrend)
             0  mixed / no clear trend
          None  not enough completed candles

    H4: EMA20 / EMA50, needs 60 closed bars     Daily: EMA10 / EMA20, needs 25 closed bars

Research result (see UPGRADE_NOTES): requiring the trade direction to match H4 and Daily
trend turned PF 0.90 into PF 1.09 on the bot's own signals and was positive in both halves
of the data under both exit models, BUT the sample is one bearish market (BUY side almost
untested) and the gain is not statistically established. Default mode is therefore
"shadow": it records the verdict and never blocks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

H4_FAST, H4_SLOW, H4_MIN_BARS = 20, 50, 60
D1_FAST, D1_SLOW, D1_MIN_BARS = 10, 20, 25

_NAMES = {1: "UP", -1: "DOWN", 0: "MIXED", None: "UNAVAILABLE"}
VALID_TIMEFRAMES = ("H4", "D1")


def _ema_last(values: Sequence[float], period: int) -> float:
    """Standard recursive EMA seeded with the first value; returns the last value."""
    k = 2.0 / (period + 1.0)
    e = values[0]
    for v in values[1:]:
        e += k * (v - e)
    return e


def htf_state(
    candles: Optional[Sequence[Any]], fast: int, slow: int, min_bars: int
) -> Optional[int]:
    """Trend state of a list of CLOSED candles (oldest first)."""
    if not candles or len(candles) < max(min_bars, slow + 1):
        return None
    try:
        closes = [float(c.close if not isinstance(c, Mapping) else c["close"]) for c in candles]
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if any(v != v or v <= 0 for v in closes):          # NaN or non-positive price
        return None
    ef, es, last = _ema_last(closes, fast), _ema_last(closes, slow), closes[-1]
    if ef > es and last > es:
        return 1
    if ef < es and last < es:
        return -1
    return 0


def h4_state(candles: Optional[Sequence[Any]]) -> Optional[int]:
    return htf_state(candles, H4_FAST, H4_SLOW, H4_MIN_BARS)


def d1_state(candles: Optional[Sequence[Any]]) -> Optional[int]:
    return htf_state(candles, D1_FAST, D1_SLOW, D1_MIN_BARS)


@dataclass
class HTFResult:
    passed: bool
    unavailable: bool = False
    reasons: List[str] = field(default_factory=list)
    states: Dict[str, str] = field(default_factory=dict)


def parse_require(require: str) -> List[str]:
    """'H4+D1' -> ['H4', 'D1'] (unknown tokens are ignored; empty -> both)."""
    tokens = [t.strip().upper() for t in str(require or "").split("+") if t.strip()]
    chosen = [t for t in VALID_TIMEFRAMES if t in tokens]
    return chosen or list(VALID_TIMEFRAMES)


def evaluate_htf_context(
    direction: str,
    states: Mapping[str, Optional[int]],
    require: str = "H4+D1",
) -> HTFResult:
    """Pass only if every required higher timeframe trends the same way as the trade."""
    side = str(direction or "").upper()
    if side not in {"BUY", "SELL"}:
        return HTFResult(True, states={k: _NAMES.get(v, "?") for k, v in states.items()})
    want = 1 if side == "BUY" else -1
    reasons: List[str] = []
    unavailable = False
    for tf in parse_require(require):
        s = states.get(tf)
        if s is None:
            unavailable = True
            reasons.append(f"{tf} trend unavailable")
        elif s != want:
            reasons.append(f"{tf} trend {_NAMES[s]} vs {side}")
    return HTFResult(
        passed=not reasons,
        unavailable=unavailable,
        reasons=reasons,
        states={k: _NAMES.get(states.get(k), "?") for k in VALID_TIMEFRAMES},
    )
