"""M30 "momentum burst with the trend" entry signal.

Pure functions, no I/O. The definitions are IDENTICAL to the backtest that selected this
entry (XAUUSD M1 data 2023-2025, ECN costs; see UPGRADE_NOTES.md):

  trend (D1 and H4 must both agree with the trade direction)
      H4 up   : EMA20 > EMA50  and  close > EMA20      (down: mirrored)
      D1 up   : close > EMA20                            (down: close < EMA20)
  burst bar (the last CLOSED M30 candle)
      range = high - low  >  K * ATR14(previous bar)
      BUY : close in the top    (1 - CLOSE_POS) of the range  -> (close-low)/range  >= CLOSE_POS
      SELL: close in the bottom (1 - CLOSE_POS) of the range  -> (close-low)/range  <= 1 - CLOSE_POS

Stop = STOP_ATR * ATR14 of the signal bar, target = TP_RR * risk (set by the caller/config).
Backtest result for K=1.5, CLOSE_POS=0.8, STOP_ATR=1.5, TP_RR=3: 451 trades / 3 years,
PF 1.44 at 3R; production runs 2R (PF ~1.31), +0.21R per trade, positive in each of 2023, 2024 and 2025.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Mapping, Optional, Sequence

H4_FAST, H4_SLOW, H4_MIN_BARS = 20, 50, 60
D1_EMA, D1_MIN_BARS = 20, 25
ATR_PERIOD = 14


def _f(candle: Any, key: str) -> float:
    if isinstance(candle, Mapping):
        return float(candle[key])
    return float(getattr(candle, key))


def ema_last(values: Sequence[float], period: int) -> float:
    """Recursive EMA seeded with the first value (identical to pandas ewm(adjust=False))."""
    k = 2.0 / (period + 1.0)
    e = values[0]
    for v in values[1:]:
        e += k * (v - e)
    return e


def wilder_atr(candles: Sequence[Any], period: int = ATR_PERIOD, upto: Optional[int] = None) -> List[float]:
    """Wilder ATR for every bar (alpha = 1/period, seeded with the first true range).

    Same recursion as the research code (pandas ewm(alpha=1/n, adjust=False)). The result has
    one value per candle; element 0 uses high-low only.
    """
    n = len(candles) if upto is None else upto
    out: List[float] = []
    prev_close: Optional[float] = None
    atr_v: Optional[float] = None
    alpha = 1.0 / period
    for i in range(n):
        h, l, c = _f(candles[i], "high"), _f(candles[i], "low"), _f(candles[i], "close")
        tr = h - l if prev_close is None else max(h - l, abs(h - prev_close), abs(l - prev_close))
        atr_v = tr if atr_v is None else atr_v + alpha * (tr - atr_v)
        out.append(atr_v)
        prev_close = c
    return out


def h4_trend(candles: Optional[Sequence[Any]]) -> Optional[int]:
    """+1 up, -1 down, 0 mixed, None unavailable (closed H4 candles, oldest first)."""
    if not candles or len(candles) < max(H4_MIN_BARS, H4_SLOW + 1):
        return None
    closes = [_f(c, "close") for c in candles]
    if any(v != v or v <= 0 for v in closes):
        return None
    e20, e50, last = ema_last(closes, H4_FAST), ema_last(closes, H4_SLOW), closes[-1]
    if e20 > e50 and last > e20:
        return 1
    if e20 < e50 and last < e20:
        return -1
    return 0


def d1_trend(candles: Optional[Sequence[Any]]) -> Optional[int]:
    if not candles or len(candles) < max(D1_MIN_BARS, D1_EMA + 1):
        return None
    closes = [_f(c, "close") for c in candles]
    if any(v != v or v <= 0 for v in closes):
        return None
    e20, last = ema_last(closes, D1_EMA), closes[-1]
    return 1 if last > e20 else -1 if last < e20 else 0


@dataclass
class M30BurstSignal:
    direction: str = "NEUTRAL"           # BUY | SELL | NEUTRAL
    atr: float = 0.0                     # ATR14 of the signal bar (price units)
    stop_distance: float = 0.0           # STOP_ATR * atr
    reasons: List[str] = field(default_factory=list)   # why NEUTRAL, or why accepted
    h4: Optional[int] = None
    d1: Optional[int] = None
    range_atr: float = 0.0               # bar range / previous ATR
    close_pos: float = 0.0

    @property
    def active(self) -> bool:
        return self.direction in {"BUY", "SELL"}


def evaluate_m30_burst(
    m30: Sequence[Any],
    h4: Optional[Sequence[Any]],
    d1: Optional[Sequence[Any]],
    *,
    k: float = 1.5,
    close_pos: float = 0.8,
    stop_atr: float = 1.5,
) -> M30BurstSignal:
    """Evaluate the LAST candle of ``m30`` (must be a closed bar)."""
    sig = M30BurstSignal()
    if m30 is None or len(m30) < ATR_PERIOD + 2:
        sig.reasons.append("not enough M30 candles")
        return sig
    atrs = wilder_atr(m30)
    atr_now, atr_prev = atrs[-1], atrs[-2]
    bar = m30[-1]
    hi, lo, cl = _f(bar, "high"), _f(bar, "low"), _f(bar, "close")
    rng = hi - lo
    sig.atr = atr_now
    if not (atr_prev > 0 and rng > 0):
        sig.reasons.append("ATR or range unavailable")
        return sig
    sig.range_atr = rng / atr_prev
    sig.close_pos = (cl - lo) / rng
    if rng <= k * atr_prev:
        sig.reasons.append(f"no burst: range {sig.range_atr:.2f} ATR <= {k:.2f}")
        return sig
    if sig.close_pos >= close_pos:
        candidate = "BUY"
    elif sig.close_pos <= 1.0 - close_pos:
        candidate = "SELL"
    else:
        sig.reasons.append(f"burst bar closed mid-range (pos {sig.close_pos:.2f})")
        return sig
    sig.h4, sig.d1 = h4_trend(h4), d1_trend(d1)
    want = 1 if candidate == "BUY" else -1
    if sig.h4 is None or sig.d1 is None:
        sig.reasons.append("H4/D1 trend unavailable")
        return sig
    if sig.h4 != want or sig.d1 != want:
        names = {1: "UP", -1: "DOWN", 0: "MIXED"}
        sig.reasons.append(
            f"{candidate} against trend (H4 {names[sig.h4]}, D1 {names[sig.d1]})"
        )
        return sig
    sig.direction = candidate
    sig.stop_distance = stop_atr * atr_now
    sig.reasons.append(
        f"M30 burst {candidate}: range {sig.range_atr:.2f} ATR, close pos {sig.close_pos:.2f}, H4/D1 aligned"
    )
    return sig
