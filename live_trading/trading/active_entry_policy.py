"""
Authoritative live-entry policy: OB Precision is the ONLY strategy that may open a trade.
Everything else (trend, price action, M30 burst, SMC, Wyckoff) is rejected here.
"""

from dataclasses import dataclass

from live_trading import config
from live_trading.signals.ob_precision import ObSignal
from live_trading.signals.market_regime import (
    STRONG_ADX_TREND_THRESHOLD,
)
from live_trading.utils import canonical_symbol


ACTIVE_ENTRY_STRATEGY = "OB_PRECISION_SCALPER"
ACTIVE_ENTRY_GRADE = "OB_PRECISION"
ACTIVE_ENTRY_SYMBOL = "XAUUSD"
ACTIVE_ENTRY_TIMEFRAME = "5m"


@dataclass(frozen=True)
class ActiveEntryPolicyResult:
    allowed: bool
    strategy: str
    reason: str = ""


def _trend_direction(trend) -> str:
    value = str(getattr(trend, "trend", "")).upper().strip()
    if value == "BULLISH":
        return "BUY"
    if value == "BEARISH":
        return "SELL"
    return "NEUTRAL"


def _pa_has_structural_confirmation(pa, direction: str) -> bool:
    if pa is None:
        return False
    if str(getattr(pa, "pa_signal", "")).upper().strip() != direction:
        return False

    flags = (
        ("valid_bull_breakout", "bullish_inside_breakout", "bullish_pullback")
        if direction == "BUY"
        else ("valid_bear_breakout", "bearish_inside_breakout", "bearish_pullback")
    )
    return any(bool(getattr(pa, flag, False)) for flag in flags)


def _decision_adx(decision) -> float | None:
    quality = getattr(decision, "quality_filter", None)
    raw_adx = getattr(quality, "adx", None)
    try:
        adx = float(raw_adx)
    except (TypeError, ValueError):
        return None
    if adx < 0:
        return None
    return adx


def strong_trend_validation_reason(decision) -> str | None:
    """Fail closed for an unconfirmed ADX-driven strong trend."""
    regime = str(getattr(decision, "regime", "")).upper().strip()
    expected_direction = (
        "BUY" if regime == "STRONG_TREND_BULL"
        else "SELL" if regime == "STRONG_TREND_BEAR"
        else "NEUTRAL"
    )
    if expected_direction == "NEUTRAL":
        return None

    adx = _decision_adx(decision)
    if adx is None:
        return (
            "Strong Trend final validation blocked: ADX is missing or invalid "
            f"for {regime}"
        )
    if adx < STRONG_ADX_TREND_THRESHOLD:
        return None

    direction = str(getattr(decision, "direction", "")).upper().strip()
    if direction != expected_direction:
        return (
            "Strong Trend final validation blocked: decision direction "
            f"{direction or 'UNKNOWN'} does not match regime direction "
            f"{expected_direction}"
        )

    trend_direction = _trend_direction(getattr(decision, "trend", None))
    if trend_direction == expected_direction:
        return None

    if _pa_has_structural_confirmation(
        getattr(decision, "pa", None), expected_direction
    ):
        return None

    return (
        "Strong Trend final validation blocked: ADX "
        f"{adx:.1f} >= {STRONG_ADX_TREND_THRESHOLD:.0f} for {regime}, "
        f"but Trend Engine is {trend_direction} and no structural Price "
        f"Action confirmation exists for {expected_direction}"
    )


def evaluate_active_entry(
    decision,
    *,
    symbol: str,
    timeframe: str,
) -> ActiveEntryPolicyResult:
    """Fail closed unless ``decision`` carries a matching OB Precision signal."""

    def blocked(why: str) -> ActiveEntryPolicyResult:
        return ActiveEntryPolicyResult(
            False, ACTIVE_ENTRY_STRATEGY, f"{ACTIVE_ENTRY_STRATEGY} blocked: {why}"
        )

    if config.STRATEGY_MODE != "ob_precision":
        return blocked(f"STRATEGY_MODE={config.STRATEGY_MODE!r}, must be 'ob_precision'")
    if (config.OB_PRECISION_ALLOW_LIVE != "on"
            and "demo" not in str(config.MT5_HOST).lower()):
        return blocked(f"MT5_HOST={config.MT5_HOST!r} is not a demo server")
    if canonical_symbol(symbol) != ACTIVE_ENTRY_SYMBOL:
        return blocked(f"symbol {symbol!r} is not {ACTIVE_ENTRY_SYMBOL}")
    if str(timeframe or "").strip().lower() not in {"5m", "m5"}:
        return blocked(f"timeframe must be M5 (got {timeframe!r})")
    signal = getattr(decision, "ob_signal", None)
    if not isinstance(signal, ObSignal):
        return blocked(getattr(decision, "ob_reason", "") or "no OB Precision signal")
    if str(getattr(decision, "grade", "")) != ACTIVE_ENTRY_GRADE:
        return blocked("decision was not produced by OB Precision")
    if not getattr(decision, "allowed", False):
        return blocked("decision not approved")
    if getattr(decision, "direction", None) != signal.direction:
        return blocked("direction differs from the OB signal")
    params = getattr(decision, "trade_params", None)
    if params is None or not getattr(params, "absolute_levels", False):
        return blocked("OB stop/target are missing")
    return ActiveEntryPolicyResult(True, ACTIVE_ENTRY_STRATEGY)
