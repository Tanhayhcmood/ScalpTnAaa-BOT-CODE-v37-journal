"""Swing + spread protective stop for XAUUSD.

The stop is placed just beyond the most recent *meaningful* confirmed swing
(fractal pivot) and always includes the broker spread plus a small ATR
buffer, so that wicks and spread widening do not take the trade out
before the structure is really invalidated.  The resulting distance is
bounded in ATR units so the stop is neither noise-tight nor unreasonably
wide.

Geometry (candles are bid prices; BUY exits on Bid, SELL exits on Ask)::

    BUY  stop = swing_low  - buffer - spread_margin     (reference = Bid)
    SELL stop = swing_high + buffer + spread_margin     (reference = Ask)

``distance`` is always measured from the *stop reference* (Bid for BUY, Ask
for SELL).  This is the same quantity the live loop's scalp gate
(``SCALP_SL_MIN_ATR`` .. ``SCALP_SL_MAX_ATR``) measures after the order
prices are re-anchored, so the two can never disagree.

Selection (newest swing first):

1. A swing whose stop distance lies inside ``[min_atr, max_atr]`` wins.
   If a more recent swing was too tight, an older, more significant swing
   that fits the band is used (``SWING_OLDER``).
2. If swings exist but all that fit are too tight, the stop is floored at
   ``min_atr`` (still beyond that swing: ``SWING_MIN_FLOOR``).
3. If the structure is too far away the policy decides:
   ``cap``    -> stop at ``max_atr`` (``SWING_MAX_CAP``; trade is kept),
   ``reject`` -> invalid (the trade is blocked, ``SWING_TOO_FAR``).
4. With no swing at all the plain ATR stop is used (``ATR_FALLBACK``).

No look-ahead: a pivot needs ``wing`` bars on each side, so the newest
``wing`` candles are never pivots.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence

MODE_SWING = "SWING"
MODE_SWING_OLDER = "SWING_OLDER"
MODE_MIN_FLOOR = "SWING_MIN_FLOOR"
MODE_MAX_CAP = "SWING_MAX_CAP"
MODE_TOO_FAR = "SWING_TOO_FAR"
MODE_ATR_FALLBACK = "ATR_FALLBACK"

SWING_MODES = frozenset({MODE_SWING, MODE_SWING_OLDER, MODE_MIN_FLOOR, MODE_MAX_CAP})
FAR_POLICIES = frozenset({"cap", "reject"})

_EPS = 1e-9
MAX_SL_ATR_MULT = 3.5
MIN_SL_ATR_FLOOR = 0.75


@dataclass(frozen=True)
class SwingStopPlan:
    stop_loss: float                 # absolute order price for the SL
    valid: bool
    mode: str
    reason: str
    swing_level: Optional[float]     # the swing price the stop is built on
    direction: str
    buffer: float                    # ATR buffer in price units
    spread: float                    # spread used for the plan (price units)
    spread_mult: float
    stop_reference: float            # Bid (BUY) / Ask (SELL) used for the plan
    distance: float                  # |stop_reference - stop_loss|
    distance_atr: float
    min_distance: float
    max_distance: float
    far_policy: str
    pivots_considered: int

    @property
    def active(self) -> bool:
        """True when the stop is anchored to a swing (not the ATR fallback)."""
        return self.valid and self.mode in SWING_MODES

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "valid": self.valid,
            "stop_loss": self.stop_loss,
            "swing_level": self.swing_level,
            "spread": round(self.spread, 5),
            "buffer": round(self.buffer, 5),
            "distance": round(self.distance, 5),
            "distance_atr": round(self.distance_atr, 4),
            "min_distance": round(self.min_distance, 5),
            "max_distance": round(self.max_distance, 5),
            "pivots_considered": self.pivots_considered,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ReanchoredStop:
    stop_loss: float
    distance: float
    mode: str
    reason: str


def _finite_positive(value: object) -> Optional[float]:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _decimals(tick: float) -> int:
    if tick <= 0 or not math.isfinite(tick):
        return 2
    return max(0, min(8, int(round(-math.log10(tick)))))


def _round_away(price: float, tick: float, direction: str) -> float:
    """Round the stop *away* from the market so rounding never cuts inside it."""
    if tick <= 0 or not math.isfinite(tick):
        return round(price, 2)
    steps = price / tick
    if direction == "BUY":
        rounded = math.floor(steps + _EPS) * tick  # lower = farther
    else:
        rounded = math.ceil(steps - _EPS) * tick   # higher = farther
    return round(rounded, _decimals(tick))


def find_swing_pivots(
    candles: Sequence,
    direction: str,
    entry: float,
    lookback: int = 48,
    wing: int = 2,
) -> List[float]:
    """Confirmed fractal pivots that can invalidate the trade, newest first.

    BUY  -> swing lows strictly below ``entry``.
    SELL -> swing highs strictly above ``entry``.
    Consecutive identical levels (equal highs/lows) are returned once.
    """
    n = len(candles)
    wing = max(1, int(wing))
    if n < 2 * wing + 1:
        return []
    start = max(wing, n - max(int(lookback), 2 * wing + 1))
    side = str(direction).upper().strip()
    pivots: List[float] = []
    for idx in range(n - wing - 1, start - 1, -1):
        window = candles[idx - wing: idx + wing + 1]
        if side == "BUY":
            low = float(candles[idx].low)
            if math.isfinite(low) and low < entry and all(low <= float(c.low) for c in window):
                if not pivots or abs(pivots[-1] - low) > _EPS:
                    pivots.append(low)
        else:
            high = float(candles[idx].high)
            if math.isfinite(high) and high > entry and all(high >= float(c.high) for c in window):
                if not pivots or abs(pivots[-1] - high) > _EPS:
                    pivots.append(high)
    return pivots


def _stop_price(side: str, level: float, buffer: float, spread_margin: float) -> float:
    return level - buffer - spread_margin if side == "BUY" else level + buffer + spread_margin


def _bounds(atr: float, min_mult: float, max_mult: float) -> tuple[float, float]:
    low_mult = max(MIN_SL_ATR_FLOOR, min(float(min_mult), MAX_SL_ATR_MULT))
    high_mult = max(low_mult, min(float(max_mult), MAX_SL_ATR_MULT))
    return atr * low_mult, atr * high_mult


def plan_swing_stop(
    direction: str,
    candles: Sequence,
    entry: float,
    atr: float,
    spread: Optional[float],
    *,
    min_atr_mult: float,
    max_atr_mult: float,
    buffer_atr: float = 0.15,
    spread_mult: float = 1.0,
    lookback: int = 48,
    wing: int = 2,
    far_policy: str = "cap",
    tick_size: float = 0.01,
) -> SwingStopPlan:
    """Build the swing + spread stop for a signal priced at ``entry`` (Bid)."""
    side = str(direction).upper().strip()
    if side not in {"BUY", "SELL"}:
        raise ValueError(f"direction must be BUY or SELL, got {direction!r}")
    policy = str(far_policy).lower().strip()
    if policy not in FAR_POLICIES:
        raise ValueError(f"far_policy must be one of {sorted(FAR_POLICIES)}, got {far_policy!r}")

    safe_entry = float(entry)
    safe_atr = max(float(atr), 1e-9)
    safe_spread = 0.0
    if spread is not None:
        try:
            safe_spread = max(0.0, float(spread))
        except (TypeError, ValueError):
            safe_spread = 0.0
        if not math.isfinite(safe_spread):
            safe_spread = 0.0
    spread_margin = safe_spread * max(0.0, float(spread_mult))
    buffer = safe_atr * max(0.0, float(buffer_atr))
    min_d, max_d = _bounds(safe_atr, min_atr_mult, max_atr_mult)
    # BUY exits on Bid (== signal close); SELL exits on Ask (== close + spread).
    reference = safe_entry if side == "BUY" else safe_entry + safe_spread

    def distance_for(stop: float) -> float:
        return reference - stop if side == "BUY" else stop - reference

    def build(stop: float, mode: str, reason: str, level: Optional[float],
              valid: bool, considered: int) -> SwingStopPlan:
        stop = _round_away(stop, tick_size, side)
        dist = distance_for(stop)
        return SwingStopPlan(
            stop_loss=stop, valid=valid, mode=mode, reason=reason,
            swing_level=(round(level, _decimals(tick_size)) if level is not None else None),
            direction=side, buffer=buffer, spread=safe_spread,
            spread_mult=float(spread_mult), stop_reference=reference,
            distance=dist, distance_atr=dist / safe_atr,
            min_distance=min_d, max_distance=max_d,
            far_policy=policy, pivots_considered=considered,
        )

    def at_distance(dist: float) -> float:
        return reference - dist if side == "BUY" else reference + dist

    pivots = find_swing_pivots(candles, side, safe_entry, lookback, wing)
    if not pivots:
        return build(at_distance(max_d), MODE_ATR_FALLBACK,
                     "no confirmed swing in the lookback window; bounded ATR stop",
                     None, True, 0)

    tight_level: Optional[float] = None
    far_level: Optional[float] = None
    for rank, level in enumerate(pivots):
        stop = _stop_price(side, level, buffer, spread_margin)
        dist = distance_for(stop)
        if dist < min_d - _EPS:
            if tight_level is None:
                tight_level = level
            continue
        if dist > max_d + _EPS:
            if far_level is None:
                far_level = level
            continue
        mode = MODE_SWING if rank == 0 else MODE_SWING_OLDER
        why = (
            "newest swing + spread + ATR buffer"
            if rank == 0 else
            f"swing #{rank + 1} back (newer swings were outside the "
            f"{min_d / safe_atr:.2f}-{max_d / safe_atr:.2f} ATR band)"
        )
        return build(stop, mode, why, level, True, len(pivots))

    if tight_level is not None:
        return build(
            at_distance(min_d), MODE_MIN_FLOOR,
            f"swing is closer than {min_d / safe_atr:.2f} ATR; floored beyond it "
            "to avoid a noise-tight stop",
            tight_level, True, len(pivots),
        )

    # Only too-far structure remains.
    assert far_level is not None
    far_stop = _stop_price(side, far_level, buffer, spread_margin)
    far_atr = distance_for(far_stop) / safe_atr
    if policy == "reject":
        return build(
            at_distance(max_d), MODE_TOO_FAR,
            f"nearest valid swing needs a {far_atr:.2f} ATR stop, beyond the "
            f"{max_d / safe_atr:.2f} ATR limit",
            far_level, False, len(pivots),
        )
    return build(
        at_distance(max_d), MODE_MAX_CAP,
        f"swing needs {far_atr:.2f} ATR; stop capped at {max_d / safe_atr:.2f} ATR "
        "(inside the swing, risk kept bounded)",
        far_level, True, len(pivots),
    )


def reanchor_swing_stop(
    plan: SwingStopPlan,
    bid: float,
    ask: float,
    *,
    broker_min_distance: float = 0.0,
    tick_size: float = 0.01,
) -> Optional[ReanchoredStop]:
    """Recompute the SL on the live quote just before the order is sent.

    The swing *level* is kept (not the old distance), the spread is the live
    spread, and the result is re-bounded to the plan's ATR band.  Returns
    ``None`` when the far policy is ``reject`` and the live quote pushed the
    stop beyond the band, or when the quote is unusable.
    """
    bid_f = _finite_positive(bid)
    ask_f = _finite_positive(ask)
    if bid_f is None or ask_f is None or not plan.active or ask_f < bid_f:
        return None
    side = plan.direction
    live_spread = ask_f - bid_f
    reference = bid_f if side == "BUY" else ask_f
    min_d, max_d = plan.min_distance, plan.max_distance

    if plan.mode == MODE_MIN_FLOOR:
        dist, mode, why = min_d, plan.mode, "floored at the minimum ATR distance"
    elif plan.mode == MODE_MAX_CAP:
        dist, mode, why = max_d, plan.mode, "capped at the maximum ATR distance"
    else:
        level = plan.swing_level
        if level is None:
            return None
        stop0 = _stop_price(side, level, plan.buffer, live_spread * plan.spread_mult)
        dist = reference - stop0 if side == "BUY" else stop0 - reference
        mode, why = plan.mode, "swing level kept, live spread applied"
        if dist < min_d - _EPS:
            dist, mode, why = min_d, MODE_MIN_FLOOR, "price drift made the swing too tight; floored"
        elif dist > max_d + _EPS:
            if plan.far_policy == "reject":
                return None
            dist, mode, why = max_d, MODE_MAX_CAP, "price drift/spread pushed the swing too far; capped"

    if broker_min_distance > dist:
        dist, why = broker_min_distance, why + "; widened to broker minimum stop distance"

    stop = reference - dist if side == "BUY" else reference + dist
    stop = _round_away(stop, tick_size, side)
    final_dist = reference - stop if side == "BUY" else stop - reference
    if final_dist <= 0:
        return None
    return ReanchoredStop(stop_loss=stop, distance=final_dist, mode=mode, reason=why)
