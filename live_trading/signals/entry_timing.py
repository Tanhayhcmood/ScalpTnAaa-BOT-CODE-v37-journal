"""Entry-timing filter: block entries that chase an already-extended move.

Pure function. It reads the closed candles of the signal timeframe and the
trade direction, and answers one question: is this a sensible moment to enter,
or has the move already run too far (late / exhausted / spiking)?

Hard blocks (any one blocks the entry), all measured in signal-timeframe ATR so
they scale with volatility instead of using fixed dollar constants:

    extension   close is too far from EMA20 in the trade direction
    impulse     close is too far from the recent swing low/high (BUY/SELL)
    run         too many consecutive closed candles already in the direction
    spike       the signal candle itself is abnormally large (news-like spike)
    rsi         RSI is at an extreme in the trade direction

It also reports whether the entry looks like a *good* timing (a pullback
back toward EMA20 that resumes in the trade direction), for logging only.

The default thresholds are engineering judgement, NOT fitted on historical
data. Run in "shadow" first if you want to see what it would block.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

from live_trading.signals.gold_engine import calc_atr, calc_ema, calc_rsi

MIN_CANDLES = 60


@dataclass
class EntryTiming:
    passed: bool
    good_timing: bool = False
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)


def evaluate_entry_timing(
    candles: Sequence[Any],
    direction: str,
    *,
    max_extension_atr: float = 2.5,
    max_impulse_atr: float = 4.0,
    max_run: int = 6,
    spike_atr: float = 2.5,
    rsi_extreme: float = 78.0,
    impulse_lookback: int = 12,
    atr_period: int = 14,
) -> EntryTiming:
    side = str(direction or "").upper()
    if side not in {"BUY", "SELL"}:
        return EntryTiming(True, reasons=["not a directional entry"])
    if candles is None or len(candles) < MIN_CANDLES:
        # Not enough data to judge: do not invent a block.
        return EntryTiming(True, reasons=["insufficient candles for timing check"])

    candles = list(candles)
    atr = calc_atr(candles, atr_period)
    if not atr or atr <= 0:
        return EntryTiming(True, reasons=["ATR unavailable for timing check"])

    buy = side == "BUY"
    sign = 1.0 if buy else -1.0
    closes = [float(c.close) for c in candles]
    last = candles[-1]
    close = closes[-1]
    ema20 = calc_ema(closes, 20)
    ema50 = calc_ema(closes, 50)
    rsi = calc_rsi(closes, 14)

    extension = sign * (close - ema20) / atr
    extension50 = sign * (close - ema50) / atr
    window = candles[-impulse_lookback:]
    if buy:
        impulse = (close - min(float(c.low) for c in window)) / atr
    else:
        impulse = (max(float(c.high) for c in window) - close) / atr

    run = 0
    for c in reversed(candles):
        if sign * (float(c.close) - float(c.open)) > 0:
            run += 1
        else:
            break

    rng = (float(last.high) - float(last.low)) / atr
    body = abs(float(last.close) - float(last.open)) / atr

    metrics = {
        "atr": round(atr, 4),
        "ext_ema20_atr": round(extension, 2),
        "ext_ema50_atr": round(extension50, 2),
        "impulse_atr": round(impulse, 2),
        "run": float(run),
        "last_range_atr": round(rng, 2),
        "rsi": float(rsi),
    }

    reasons: List[str] = []
    if extension > max_extension_atr:
        reasons.append(
            f"extended {extension:.2f} ATR from EMA20 (max {max_extension_atr:.2f})"
        )
    if impulse > max_impulse_atr:
        reasons.append(
            f"impulse already {impulse:.2f} ATR from swing (max {max_impulse_atr:.2f})"
        )
    if run >= max_run:
        reasons.append(f"{run} consecutive {side} candles (max {max_run - 1})")
    if rng > spike_atr or body > spike_atr * 0.8:
        reasons.append(
            f"signal candle spike range={rng:.2f} ATR body={body:.2f} ATR "
            f"(max range {spike_atr:.2f})"
        )
    if (buy and rsi >= rsi_extreme) or (not buy and rsi <= 100.0 - rsi_extreme):
        reasons.append(f"RSI {rsi:.1f} at extreme for {side}")

    # Good timing: price recently pulled back near EMA20 and the signal candle
    # closes in the trade direction (a resumption, not a chase).
    recent = candles[-6:-1]
    pulled_back = any(
        sign * (float(c.close) - ema20) / atr < 0.35 for c in recent
    )
    resumes = sign * (float(last.close) - float(last.open)) > 0
    good = (not reasons) and pulled_back and resumes and 0.0 <= extension <= 1.0

    return EntryTiming(not reasons, good_timing=good, reasons=reasons, metrics=metrics)
