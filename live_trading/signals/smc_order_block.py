"""M30 Smart-Money "Order Block retest with the trend" entry signal.

Pure, stateless and strictly causal. The definitions are IDENTICAL to the backtest that selected
this entry (scripts/rs_smc_pa.py, XAUUSD M1 data 2023-2025, ECN costs):

  swing structure  pivot high/low with half-width NP=3 (a pivot at bar i is known only from bar i+3)
  bullish BOS      the last CLOSED bar closes above the last confirmed swing high (not already
                   broken), previous close at/below it, bar range >= 0.8 ATR and a bullish candle
  order block      the BEARISH candle with the lowest low between the last swing low and the BOS bar
                   (zone = that candle's high-low); mirrored for bearish BOS (bullish candle, highest high)
  retest signal    within 48 bars after the BOS, a later bar that dips into the zone and closes
                   back above the zone mid on a bullish candle (bearish: mirrored). One signal per zone.
                   A close beyond the far edge of the zone invalidates it.
  trend filter     D1 and H4 must agree with the direction (same as m30_burst)
  stop             structural: |close - far edge of zone| + 0.25 ATR, clamped to [1.25, 2.0] ATR
  target           SCALP_TP2_RR x risk (production: 2R)

The history is replayed over the supplied window and only a signal on the LAST candle is returned,
so the result does not depend on any stored state (restart-safe).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Sequence

from live_trading.signals.m30_burst import _f, d1_trend, h4_trend, wilder_atr

NP = 3
ZONE_MAX_AGE = 48
BOS_MIN_RANGE_ATR = 0.8
STOP_BUFFER_ATR = 0.25
STOP_MIN_ATR = 1.25
STOP_MAX_ATR = 2.0
WARMUP = 60
MIN_CANDLES = 120


@dataclass
class SmcObSignal:
    direction: str = "NEUTRAL"
    atr: float = 0.0
    stop_distance: float = 0.0
    stop_atr: float = 0.0
    zone_lo: float = 0.0
    zone_hi: float = 0.0
    reasons: List[str] = field(default_factory=list)
    h4: Optional[int] = None
    d1: Optional[int] = None

    @property
    def active(self) -> bool:
        return self.direction in {"BUY", "SELL"}


def _raw_ob_signal(m30: Sequence[Any]):
    """Replay the structure over ``m30``; return (direction, zone_lo, zone_hi, far_edge) for the last bar or None."""
    n = len(m30)
    O = [_f(c, "open") for c in m30]
    H = [_f(c, "high") for c in m30]
    L = [_f(c, "low") for c in m30]
    C = [_f(c, "close") for c in m30]
    A = wilder_atr(m30)
    rng = [H[i] - L[i] for i in range(n)]
    nan = float("nan")
    cur_sh = cur_sl = nan
    cur_shi = cur_sli = -1
    sh_val = [nan] * n
    sl_val = [nan] * n
    sh_idx = [-1] * n
    sl_idx = [-1] * n
    for t in range(n):
        i = t - NP
        if i >= NP:
            if H[i] > max(H[i - NP:i]) and H[i] > max(H[i + 1:t + 1]):
                cur_sh, cur_shi = H[i], i
            if L[i] < min(L[i - NP:i]) and L[i] < min(L[i + 1:t + 1]):
                cur_sl, cur_sli = L[i], i
        sh_val[t], sh_idx[t], sl_val[t], sl_idx[t] = cur_sh, cur_shi, cur_sl, cur_sli
    zones: list = []
    broken_sh = broken_sl = -1
    result = None
    start = min(WARMUP, n - 1)
    for t in range(start, n):
        a = A[t]
        if not (a == a and a > 0):
            continue
        psh, psl, pshi, psli = sh_val[t - 1], sl_val[t - 1], sh_idx[t - 1], sl_idx[t - 1]
        if psh == psh and C[t] > psh and C[t - 1] <= psh and pshi != broken_sh \
                and rng[t] >= BOS_MIN_RANGE_ATR * a and C[t] > O[t]:
            broken_sh = pshi
            if psl == psl and 0 <= psli < t:
                seg = [k for k in range(psli, t) if C[k] < O[k]]
                if seg:
                    k = min(seg, key=lambda q: L[q])
                    zones.append(dict(d="BUY", lo=L[k], hi=H[k], born=t, used=False))
        if psl == psl and C[t] < psl and C[t - 1] >= psl and psli != broken_sl \
                and rng[t] >= BOS_MIN_RANGE_ATR * a and C[t] < O[t]:
            broken_sl = psli
            if psh == psh and 0 <= pshi < t:
                seg = [k for k in range(pshi, t) if C[k] > O[k]]
                if seg:
                    k = max(seg, key=lambda q: H[q])
                    zones.append(dict(d="SELL", lo=L[k], hi=H[k], born=t, used=False))
        for z in zones:
            if z["used"] or t <= z["born"] or t - z["born"] > ZONE_MAX_AGE:
                continue
            mid = (z["lo"] + z["hi"]) / 2.0
            if z["d"] == "BUY":
                if C[t] < z["lo"]:
                    z["used"] = True
                    continue
                if L[t] <= z["hi"] and C[t] > mid and C[t] > O[t]:
                    z["used"] = True
                    if t == n - 1:
                        result = ("BUY", z["lo"], z["hi"], z["lo"])
            else:
                if C[t] > z["hi"]:
                    z["used"] = True
                    continue
                if H[t] >= z["lo"] and C[t] < mid and C[t] < O[t]:
                    z["used"] = True
                    if t == n - 1:
                        result = ("SELL", z["lo"], z["hi"], z["hi"])
        zones = [z for z in zones if not z["used"] and t - z["born"] <= ZONE_MAX_AGE]
    return result, A[-1], C[-1]


def evaluate_smc_ob(
    m30: Sequence[Any],
    h4: Optional[Sequence[Any]],
    d1: Optional[Sequence[Any]],
    *,
    window: int = 300,
) -> SmcObSignal:
    """Evaluate the LAST candle of ``m30`` (must be a closed bar)."""
    sig = SmcObSignal()
    if m30 is None or len(m30) < MIN_CANDLES:
        sig.reasons.append("not enough M30 candles for SMC structure")
        return sig
    win = list(m30)[-window:]
    raw, atr_now, close = _raw_ob_signal(win)
    sig.atr = atr_now
    if raw is None:
        sig.reasons.append("no order-block retest on the last bar")
        return sig
    direction, lo, hi, far = raw
    sig.h4, sig.d1 = h4_trend(h4), d1_trend(d1)
    want = 1 if direction == "BUY" else -1
    if sig.h4 is None or sig.d1 is None:
        sig.reasons.append("H4/D1 trend unavailable")
        return sig
    if sig.h4 != want or sig.d1 != want:
        sig.reasons.append(f"order-block {direction} against H4/D1 trend")
        return sig
    if not atr_now > 0:
        sig.reasons.append("ATR unavailable")
        return sig
    dist = abs(close - far) + STOP_BUFFER_ATR * atr_now
    dist = min(max(dist, STOP_MIN_ATR * atr_now), STOP_MAX_ATR * atr_now)
    sig.direction = direction
    sig.zone_lo, sig.zone_hi = lo, hi
    sig.stop_distance = dist
    sig.stop_atr = dist / atr_now
    sig.reasons.append(
        f"SMC order-block {direction} retest: zone {lo:.2f}-{hi:.2f}, stop {sig.stop_atr:.2f} ATR, H4/D1 aligned"
    )
    return sig
