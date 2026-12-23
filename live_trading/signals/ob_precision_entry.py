"""The only source of new-trade decisions: turns an OB Precision signal into a decision."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from live_trading.logger import get_logger
from live_trading.risk.capital_manager import CapitalOutput
from live_trading.signals.ob_precision import ObConfig, _epoch, evaluate_ob_precision

log = get_logger()


async def ob_signal_for_bar(fetch, symbol: str, timeframe: str, bar_time: datetime):
    """(signal, reason) for the closed M5 bar. Any problem yields (None, reason): wait."""
    if str(timeframe).strip().lower() not in {"5m", "m5"}:
        return None, f"OB Precision runs on M5 only (got {timeframe})"
    try:
        m5 = await fetch(symbol, "M5", 1500)
        m15 = await fetch(symbol, "M15", 800)
        h1 = await fetch(symbol, "H1", 500)
        if not (m5 and m15 and h1):
            return None, "OB Precision candle data unavailable"
        if _epoch(m5[-1].time) != _epoch(bar_time):
            return None, "OB Precision candle data does not end at the bar being processed"
        signal = evaluate_ob_precision(m5, m15, h1)
    except Exception as exc:  # noqa: BLE001 - no fallback strategy, just wait
        log.warning("OB Precision evaluation failed: %s", exc)
        return None, f"OB Precision error: {exc}"
    return signal, "" if signal else "No OB Precision signal on this bar"


def apply_ob_authority(context, signal, reason, balance: float, risk_percent: float):
    """Discard the context engine's verdict; approve only what ``signal`` says."""
    decision = replace(
        context, allowed=False, direction="NEUTRAL", trade_params=None,
        grade="OB_PRECISION", confidence=0.0, entry_filter=None, ob_signal=None,
        blocked_reasons=[reason], reasoning=[reason],
    )
    if signal is None:
        return decision
    entry, stop, target = signal.entry_ref, signal.stop, signal.target
    risk = abs(entry - stop)
    budget = balance * risk_percent / 100.0
    decision.trade_params = CapitalOutput(
        entry_price=entry, stop_loss=stop, take_profit=target,
        risk_reward_ratio=round(abs(target - entry) / risk, 2),
        trailing_stop_distance=round(risk * 0.5, 2),
        trailing_activation_at=entry, break_even_at=entry, break_even_sl=entry,
        lot_size=0.0, risk_amount=0.0,  # sized at the order boundary
        sl_distance_usd=round(risk, 2), sl_distance_pips=0.0,
        risk_budget=round(budget, 2), risk_percent=risk_percent,
        min_lot_risk_exceeded=False, stop_loss_mode="OB_STRUCTURE",
        stop_loss_reason="Beyond order block / sweep extreme", absolute_levels=True,
    )
    note = (f"OB Precision {signal.direction}: zone {signal.zone_lo:.2f}-{signal.zone_hi:.2f}, "
            f"MSS {signal.mss_level:.2f}")
    decision.allowed, decision.direction, decision.ob_signal = True, signal.direction, signal
    decision.confidence = 100.0
    decision.minimum_rr = min(1.2, ObConfig().min_rr)  # after spread, at the live price
    decision.blocked_reasons, decision.reasoning = [], [note]
    decision.quality_filter = replace(decision.quality_filter, allowed=True, blocked_reasons=[])
    return decision
