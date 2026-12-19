"""
GoldScalperPro v4 – Configuration

All settings are read from environment variables so they can be changed
on Render without touching code.

Required:
    MTAPI_URL          – MTAPI REST base URL
    MT5_HOST           – broker server name accepted by MTAPI
    MT5_USER           – MT5 account login number
    MT5_PASSWORD       – MT5 account password
"""
import os
import sys
import math

# ── Bounded env-var helpers ───────────────────────────────────────────────────

def _int(name: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    raw = os.getenv(name, str(default))
    try:
        val = int(raw)
    except ValueError:
        print(
            f"ERROR: {name}={raw!r} is not a valid integer. "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    if lo is not None and val < lo:
        print(
            f"ERROR: {name}={val} is below the minimum allowed value ({lo}). "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    if hi is not None and val > hi:
        print(
            f"ERROR: {name}={val} is above the maximum allowed value ({hi}). "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def _float(name: str, default: float, lo: float | None = None, hi: float | None = None) -> float:
    raw = os.getenv(name, str(default))
    try:
        val = float(raw)
    except ValueError:
        print(
            f"ERROR: {name}={raw!r} is not a valid number. "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    if lo is not None and val < lo:
        print(
            f"ERROR: {name}={val} is below the minimum allowed value ({lo}). "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    if hi is not None and val > hi:
        print(
            f"ERROR: {name}={val} is above the maximum allowed value ({hi}). "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def _broker_utc_offset_hours() -> str | float:
    raw = os.getenv("BROKER_UTC_OFFSET_HOURS", "auto").strip()
    if raw.lower() == "auto":
        return "auto"
    try:
        value = float(raw)
    except ValueError:
        print(
            f"ERROR: BROKER_UTC_OFFSET_HOURS={raw!r} must be 'auto' or a number. "
            "Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not math.isfinite(value):
        print(
            "ERROR: BROKER_UTC_OFFSET_HOURS must be 'auto' or a finite number. "
            "Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    return value


def _locked_float(
    name: str,
    expected: float,
    lo: float | None = None,
    hi: float | None = None,
) -> float:
    """Keep a safety-critical threshold authoritative over stale ENV values."""
    value = _float(name, expected, lo=lo, hi=hi)
    if value != expected:
        print(
            f"WARNING: {name}={value} is legacy; using locked value {expected}.",
            file=sys.stderr,
        )
    return expected


def _locked_bool(name: str, expected: bool) -> bool:
    """Keep a runtime feature flag authoritative over stale ENV values."""
    raw = os.getenv(name)
    if raw is not None:
        requested = raw.strip().lower() in {"1", "true", "yes", "on"}
        if requested != expected:
            print(
                f"WARNING: {name}={requested} is legacy; using locked value "
                f"{expected}.",
                file=sys.stderr,
            )
    return expected


def _strategy_list(name: str, default: str) -> tuple[str, ...]:
    """Parse the signal engines that are allowed to authorize live entries."""
    valid = ("smc", "trend", "price_action", "wyckoff")
    raw = os.getenv(name, default)
    strategies = tuple(dict.fromkeys(
        item.strip().lower() for item in raw.split(",") if item.strip()
    ))
    invalid = tuple(item for item in strategies if item not in valid)
    if invalid or not strategies:
        print(
            f"ERROR: {name} contains invalid or empty strategy names: "
            f"{', '.join(invalid or ('<empty>',))}. "
            f"Valid values: {', '.join(valid)}. "
            "Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    return strategies


# Live entries use Trend and Price Action. SMC and Wyckoff continue to run for
# diagnostics and telemetry, but their signals never authorize or veto entries.
LIVE_ENTRY_STRATEGIES = ("trend", "price_action")


def _entry_confirmation_floor(
    name: str,
    default: int = 1,
    *,
    locked_to: int | None = None,
) -> int:
    """Read a confirmation setting without allowing diagnostic-engine votes.

    Render may retain an older environment value after a deployment. Capping
    here keeps the Trend/Price Action policy authoritative even when that happens.
    """
    value = _int(name, default, lo=1, hi=4)
    if locked_to is not None:
        if value != locked_to:
            print(
                f"WARNING: {name}={value} is legacy; using locked value "
                f"{locked_to}.",
                file=sys.stderr,
            )
        return locked_to
    if value > len(LIVE_ENTRY_STRATEGIES):
        print(
            f"WARNING: {name}={value} exceeds the Trend/Price Action live-entry "
            f"policy; using {len(LIVE_ENTRY_STRATEGIES)} instead.",
            file=sys.stderr,
        )
    return min(value, len(LIVE_ENTRY_STRATEGIES))


# ── Valid timeframe labels ────────────────────────────────────────────────────
_VALID_TIMEFRAMES = {
    "1m", "5m", "10m", "15m", "20m", "30m", "1h", "4h", "1d",
    "M1", "M5", "M10", "M15", "M20", "M30", "H1", "H4", "D1",
}

# Minute-equivalent of every supported timeframe — used to sort TRADE_TIMEFRAMES
# highest-first so that longer TF signals always get evaluated before shorter ones.
_TF_MINUTES: dict[str, int] = {
    "1m": 1,   "M1":  1,
    "5m": 5,   "M5":  5,
    "10m": 10, "M10": 10,
    "15m": 15, "M15": 15,
    "20m": 20, "M20": 20,
    "30m": 30, "M30": 30,
    "1h":  60, "H1":  60,
    "4h":  240,"H4":  240,
    "1d":  1440,"D1": 1440,
}


def _trade_timeframes(name: str, default: str) -> list[str]:
    """Parse a comma-separated list of timeframe labels, validate each entry
    against _VALID_TIMEFRAMES, and return them sorted highest-first.

    Example:  TRADE_TIMEFRAMES=M20,M15,M10,5m  →  ["M20","M15","M10","5m"]
    """
    raw = os.getenv(name, default)
    tfs = [tf.strip() for tf in raw.split(",") if tf.strip()]
    if not tfs:
        print(
            f"ERROR: {name} is empty. Provide a comma-separated list "
            f"of timeframes, e.g. M20,M15,M10,5m",
            file=sys.stderr,
        )
        sys.exit(1)
    for tf in tfs:
        if tf not in _VALID_TIMEFRAMES:
            print(
                f"ERROR: {name} contains invalid timeframe {tf!r}. "
                f"Valid values: {', '.join(sorted(_VALID_TIMEFRAMES))}. "
                f"Fix it in the Render dashboard and redeploy.",
                file=sys.stderr,
            )
            sys.exit(1)
    # Sort highest-first so the loop processes longer-TF signals first.
    return sorted(tfs, key=lambda t: _TF_MINUTES.get(t, 0), reverse=True)


def _timeframe(name: str, default: str) -> str:
    val = os.getenv(name, default)
    if val not in _VALID_TIMEFRAMES:
        print(
            f"ERROR: {name}={val!r} is not a recognised timeframe. "
            f"Valid values: {', '.join(sorted(_VALID_TIMEFRAMES))}. "
            f"Fix it in the Render dashboard and redeploy.",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


# ── MTAPI REST connection ─────────────────────────────────────────────────────
# /ConnectEx returns an in-memory session token using the broker server name.
# No MetaAPI account or self-hosted MT5 terminal is required by the robot.
MTAPI_URL      = os.getenv("MTAPI_URL", "https://mt5.mtapi.io").rstrip("/")
MT5_HOST       = os.getenv("MT5_HOST", "AMarkets-Demo").strip()
MT5_PORT      = _int("MT5_PORT", 443, lo=1, hi=65535)
MT5_USER      = os.getenv("MT5_USER", "").strip()
MT5_PASSWORD  = os.getenv("MT5_PASSWORD", "").strip()
BROKER_UTC_OFFSET_HOURS = _broker_utc_offset_hours()
# Deprecated compatibility aliases. They stay empty and are not used by the
# direct MTAPI connector.
METAAPI_TOKEN      = ""
METAAPI_ACCOUNT_ID = ""

# ── Symbol & Timeframe ───────────────────────────────────────────────────────
SYMBOL        = os.getenv("SYMBOL", "XAUUSD")
SCALP_PROFILE = os.getenv("SCALP_PROFILE", "off").strip().lower()
if SCALP_PROFILE not in {"off", "on"}:
    print(
        "ERROR: SCALP_PROFILE must be off or on. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
# Entry strategy. "legacy" = the original multi-engine M5 decision pipeline.
# "m30_burst" = M30 momentum burst traded only in the D1+H4 trend direction
# (signals/m30_burst.py). In this mode the protective ATR is the M30 ATR and the
# scalp exit profile (fixed SL/TP, no software management) is reused.
STRATEGY_MODE = os.getenv("STRATEGY_MODE", "legacy").strip().lower()
if STRATEGY_MODE not in {"legacy", "m30_burst"}:
    print(
        "ERROR: STRATEGY_MODE must be legacy or m30_burst. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
M30_BURST_K = _float("M30_BURST_K", 1.5, lo=0.5, hi=5.0)
M30_BURST_CLOSE_POS = _float("M30_BURST_CLOSE_POS", 0.8, lo=0.5, hi=0.99)
M30_BURST_STOP_ATR = _float("M30_BURST_STOP_ATR", 1.5, lo=0.5, hi=3.5)
# Second M30 entry (m30_burst mode only): SMC order-block retest with the D1/H4 trend.
# Burst has priority when both fire on the same bar. on | off
SMC_OB_ENABLED = os.getenv("SMC_OB_ENABLED", "off").strip().lower()
if SMC_OB_ENABLED not in {"on", "off"}:
    print("ERROR: SMC_OB_ENABLED must be on or off.", file=sys.stderr)
    sys.exit(1)
# Explicit final fallback for XAUUSD when MTAPI omits the broker tick size.
# Keep this visible/configurable rather than silently assuming a price step.
XAUUSD_TICK_SIZE = _float("XAUUSD_TICK_SIZE", 0.01, lo=0.00000001, hi=10.0)
if not (0 < XAUUSD_TICK_SIZE <= 10.0):
    print(
        "ERROR: XAUUSD_TICK_SIZE must be finite and between 0 and 10. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
TIMEFRAME     = _timeframe("TIMEFRAME", "5m")
CANDLE_WINDOW = _int("CANDLE_WINDOW", 300, lo=50, hi=5000)
# Stop-loss volatility is intentionally independent from the signal timeframe.
# The scalp profile always measures protective stops and time limits from M5.
SL_ATR_TIMEFRAME = (
    "M30"
    if STRATEGY_MODE == "m30_burst"
    else "M5"
    if SCALP_PROFILE == "on"
    else _timeframe("SL_ATR_TIMEFRAME", "M5")
)
SL_ATR_PERIOD = _int("SL_ATR_PERIOD", 14, lo=2, hi=100)
# A signal is only actionable while the executable broker price remains close
# to the price that produced it. This is deliberately based on the signal
# timeframe ATR, not the wider protective-stop ATR.
ENTRY_SIGNAL_ATR_PERIOD = _int("ENTRY_SIGNAL_ATR_PERIOD", 14, lo=2, hi=100)
STALENESS_LIMIT_STRONG_TREND = _float(
    "STALENESS_LIMIT_STRONG_TREND", 1.30, lo=0.10, hi=3.0
)
STALENESS_LIMIT_WEAK_TREND = _float(
    "STALENESS_LIMIT_WEAK_TREND", 1.00, lo=0.10, hi=3.0
)
STALENESS_LIMIT_RANGE = _float(
    "STALENESS_LIMIT_RANGE", 0.75, lo=0.10, hi=3.0
)

# ── Risk & Trade Rules ───────────────────────────────────────────────────────
# Production defaults — override via Render env vars if needed.
ENTRY_GATES_MODE = os.getenv("ENTRY_GATES_MODE", "enforce").strip().lower()
DECISION_FUNNEL_ENABLED = os.getenv(
    "DECISION_FUNNEL_ENABLED", "true"
).strip().lower() == "true"
if ENTRY_GATES_MODE not in {"off", "shadow", "enforce"}:
    print(
        "ERROR: ENTRY_GATES_MODE must be off, shadow, or enforce. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
NEWS_FILTER_MODE = os.getenv("NEWS_FILTER_MODE", "enforce").strip().lower()
if NEWS_FILTER_MODE not in {"off", "shadow", "enforce"}:
    print(
        "ERROR: NEWS_FILTER_MODE must be off, shadow, or enforce. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)

# ── Upgrade: independent loss-streak pause and setup-quality score ───────────
# The loss-streak pause used to run only inside ENTRY_GATES_MODE (and did
# nothing in shadow mode). It now has its own switch.
LOSS_STREAK_MODE = os.getenv("LOSS_STREAK_MODE", "enforce").strip().lower()
# Confluence score (0-100) computed from trend, price action, location, H1
# bias, regime, session and spread. Entries below SETUP_MIN_SCORE are blocked.
# NOTE: the default threshold is a conservative starting point and has NOT
# been fitted or validated on historical data. Run it in "shadow" first if
# you want to see how many trades it would remove.
SETUP_SCORE_MODE = os.getenv("SETUP_SCORE_MODE", "enforce").strip().lower()
SETUP_MIN_SCORE = _float("SETUP_MIN_SCORE", 55.0, lo=0.0, hi=100.0)
# Entry-timing filter: blocks entries that chase an already-extended move
# (far from EMA20, exhausted impulse, long same-direction run, spike candle,
# RSI extreme). All distances are in signal-timeframe ATR. Thresholds are
# engineering judgement and have NOT been fitted on historical data; use
# "shadow" first to see what it would block.
ENTRY_TIMING_MODE = os.getenv("ENTRY_TIMING_MODE", "shadow").strip().lower()
ENTRY_TIMING_MAX_EXTENSION_ATR = _float("ENTRY_TIMING_MAX_EXTENSION_ATR", 2.5, lo=0.2, hi=10.0)
ENTRY_TIMING_MAX_IMPULSE_ATR = _float("ENTRY_TIMING_MAX_IMPULSE_ATR", 4.0, lo=0.5, hi=20.0)
ENTRY_TIMING_MAX_RUN = _int("ENTRY_TIMING_MAX_RUN", 6, lo=2, hi=30)
ENTRY_TIMING_SPIKE_ATR = _float("ENTRY_TIMING_SPIKE_ATR", 2.5, lo=0.5, hi=20.0)
ENTRY_TIMING_RSI_EXTREME = _float("ENTRY_TIMING_RSI_EXTREME", 78.0, lo=60.0, hi=99.0)
# Signal-quality gate (session window + PA confluence + optional ADX band).
# Hypothesis from a 9-month backtest, not statistically confirmed: run "shadow".
SIGNAL_GATE_MODE = os.getenv("SIGNAL_GATE_MODE", "off").strip().lower()
SIGNAL_GATE_HOUR_START = _int("SIGNAL_GATE_HOUR_START", 4, lo=0, hi=23)
SIGNAL_GATE_HOUR_END = _int("SIGNAL_GATE_HOUR_END", 12, lo=1, hi=24)
SIGNAL_GATE_MIN_TRIGGERS = _int("SIGNAL_GATE_MIN_TRIGGERS", 3, lo=1, hi=6)
SIGNAL_GATE_MIN_PA_SCORE = _float("SIGNAL_GATE_MIN_PA_SCORE", 0.3, lo=0.0, hi=1.0)
SIGNAL_GATE_ADX_MIN = _float("SIGNAL_GATE_ADX_MIN", 0.0, lo=0.0, hi=100.0)
SIGNAL_GATE_ADX_MAX = _float("SIGNAL_GATE_ADX_MAX", 100.0, lo=1.0, hi=100.0)
# Higher-timeframe context (H4 + Daily trend must match the trade direction).
# Research on 9 months of XAUUSD (one bearish market) was promising but not
# statistically established: keep "shadow" until live data confirms.
HTF_CONTEXT_MODE = os.getenv("HTF_CONTEXT_MODE", "shadow").strip().lower()
HTF_CONTEXT_REQUIRE = os.getenv("HTF_CONTEXT_REQUIRE", "H4+D1").strip().upper()
HTF_CONTEXT_REFRESH_S = _int("HTF_CONTEXT_REFRESH_S", 900, lo=60, hi=86400)
HTF_H4_CANDLE_WINDOW = _int("HTF_H4_CANDLE_WINDOW", 150, lo=70, hi=500)
HTF_D1_CANDLE_WINDOW = _int("HTF_D1_CANDLE_WINDOW", 80, lo=30, hi=500)
for _name, _value in (
    ("LOSS_STREAK_MODE", LOSS_STREAK_MODE),
    ("SIGNAL_GATE_MODE", SIGNAL_GATE_MODE),
    ("HTF_CONTEXT_MODE", HTF_CONTEXT_MODE),
    ("SETUP_SCORE_MODE", SETUP_SCORE_MODE),
    ("ENTRY_TIMING_MODE", ENTRY_TIMING_MODE),
):
    if _value not in {"off", "shadow", "enforce"}:
        print(f"ERROR: {_name} must be off, shadow, or enforce.", file=sys.stderr)
        sys.exit(1)
# Trade history persistence retains the latest 50 records.
LOSS_STREAK_PAUSE_COUNT = _int("LOSS_STREAK_PAUSE_COUNT", 3, lo=1, hi=50)
LOSS_STREAK_PAUSE_MINUTES = _int("LOSS_STREAK_PAUSE_MINUTES", 60, lo=1)
MAX_SPREAD_PRICE = _float("MAX_SPREAD_PRICE", 0.50, lo=0.0)
if not math.isfinite(MAX_SPREAD_PRICE):
    print(
        "ERROR: MAX_SPREAD_PRICE must be a finite number. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
MAX_SPREAD_ATR_FRACTION = _float("MAX_SPREAD_ATR_FRACTION", 0.15, lo=0.0)
# m30_burst mode: the spread gate compares the spread with the M30 ATR (the strategy's own
# volatility scale) instead of M5 ATR. 0.08 x M30 ATR ~= $0.30-0.45 on gold.
MAX_SPREAD_ATR_FRACTION_M30 = _float("MAX_SPREAD_ATR_FRACTION_M30", 0.08, lo=0.0)
if not math.isfinite(MAX_SPREAD_ATR_FRACTION):
    print(
        "ERROR: MAX_SPREAD_ATR_FRACTION must be a finite number. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
TRADE_WINDOW_UTC_START = _int("TRADE_WINDOW_UTC_START", 7, lo=0, hi=23)
TRADE_WINDOW_UTC_END = _int("TRADE_WINDOW_UTC_END", 20, lo=1, hi=24)
if TRADE_WINDOW_UTC_START >= TRADE_WINDOW_UTC_END:
    print(
        "ERROR: TRADE_WINDOW_UTC_START must be earlier than "
        "TRADE_WINDOW_UTC_END.",
        file=sys.stderr,
    )
    sys.exit(1)
FRIDAY_LAST_ENTRY_UTC_HOUR = _int(
    "FRIDAY_LAST_ENTRY_UTC_HOUR", 19, lo=0, hi=23
)
# Backtest-derived entry filters (2023-2025 XAUUSD M1): shorts lost in both the
# 2023-24 and 2025 samples; UTC hours 9, 10, 12 and 18 lost in both as well.
# ALLOWED_DIRECTIONS: comma list of BUY / SELL. BLOCKED_UTC_HOURS: comma list 0-23.
ALLOWED_DIRECTIONS = frozenset(
    x.strip().upper() for x in os.getenv("ALLOWED_DIRECTIONS", "BUY,SELL").split(",") if x.strip()
)
if not ALLOWED_DIRECTIONS or not ALLOWED_DIRECTIONS <= {"BUY", "SELL"}:
    print("ERROR: ALLOWED_DIRECTIONS must be BUY, SELL or BUY,SELL.", file=sys.stderr)
    sys.exit(1)
try:
    BLOCKED_UTC_HOURS = frozenset(
        int(x) for x in os.getenv("BLOCKED_UTC_HOURS", "").split(",") if x.strip()
    )
except ValueError:
    print("ERROR: BLOCKED_UTC_HOURS must be comma-separated integers 0-23.", file=sys.stderr)
    sys.exit(1)
if any(h < 0 or h > 23 for h in BLOCKED_UTC_HOURS):
    print("ERROR: BLOCKED_UTC_HOURS values must be 0-23.", file=sys.stderr)
    sys.exit(1)
H1_GATE_MODE = os.getenv("H1_GATE_MODE", "enforce").strip().lower()
if H1_GATE_MODE not in {"off", "shadow", "enforce"}:
    print(
        "ERROR: H1_GATE_MODE must be off, shadow, or enforce. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
H1_GATE_STRICTNESS = os.getenv("H1_GATE_STRICTNESS", "counter").strip().lower()
if H1_GATE_STRICTNESS not in {"counter", "aligned"}:
    print(
        "ERROR: H1_GATE_STRICTNESS must be counter or aligned. "
        "Fix it in the Render dashboard and redeploy.",
        file=sys.stderr,
    )
    sys.exit(1)
# ENABLED_STRATEGIES remains as a compatibility name for callers and old
# Render variables. Its value is deliberately fixed so an old environment
# setting cannot re-enable SMC or Wyckoff for live entries.
ENABLED_STRATEGIES = LIVE_ENTRY_STRATEGIES
# MIN_CONFIRMATIONS: minimum enabled engines that must agree for ordinary
# entries.
# CONF_HARD_MIN: trades below this confidence % are always rejected.
# The scalp profile uses a bounded structural stop and a paired two-target
# exit. It is opt-in; the existing profile retains its original validation.
SCALP_SL_MIN_ATR = _float("SCALP_SL_MIN_ATR", 1.0, lo=0.1, hi=3.5)
SCALP_SL_MAX_ATR = _float(
    "SCALP_SL_MAX_ATR", 1.8, lo=SCALP_SL_MIN_ATR, hi=3.5
)
SCALP_TIME_STOP_BARS = _int("SCALP_TIME_STOP_BARS", 6, lo=0, hi=100)  # 0 = disabled
# Normal-trade time exits use completed M5 bars and the original stop risk.
TIME_STOP_BARS = _int("TIME_STOP_BARS", 12, lo=1, hi=100)
TIME_STOP_MIN_R = _float("TIME_STOP_MIN_R", 0.5, lo=0.0, hi=10.0)
MAX_TRADE_MINUTES = _int("MAX_TRADE_MINUTES", 240, lo=1)
# NOTE: MAX_TRADE_MINUTES / TIME_STOP_* only apply to NON-scalp positions. In scalp
# mode the only time exits are SCALP_TIME_STOP_BARS and the two switches below.
# Close every position on Friday at/after this UTC hour (and over the weekend).
# 24 = disabled (default, no behaviour change). Gold gaps at the weekly close.
FRIDAY_FLATTEN_UTC_HOUR = _int("FRIDAY_FLATTEN_UTC_HOUR", 24, lo=0, hi=24)
# DAILY_FLATTEN_UTC="HH:MM": close open positions every weekday from this UTC time, ahead of the
# broker rollover when spreads spike. Empty = disabled (legacy behaviour).
_dfl = os.getenv("DAILY_FLATTEN_UTC", "").strip()
try:
    if _dfl:
        _hh, _mm = _dfl.split(":")
        DAILY_FLATTEN_UTC_MINUTE = int(_hh) * 60 + int(_mm)
        if not (0 <= int(_hh) <= 23 and 0 <= int(_mm) <= 59):
            raise ValueError
    else:
        DAILY_FLATTEN_UTC_MINUTE = 1440
except ValueError:
    print("ERROR: DAILY_FLATTEN_UTC must look like 20:55 (UTC) or be empty.", file=sys.stderr)
    sys.exit(1)
# Loss post-mortem: when a trade closes with a net loss, record the probable cause
# (path statistics + entry context) in the trade history and push it to the
# Telegram panel. Never affects trading.
LOSS_ANALYSIS_ENABLED = os.getenv("LOSS_ANALYSIS_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
# Scalp exit management. "partial_be" = close half at TP1 (1R) then move the stop to
# breakeven, remainder to TP2 (1.5R). "fixed" = no software management: the broker holds
# the original stop and TP2. Use "fixed" when the volume cannot be split (0.01 lot): the
# partial path would then close the WHOLE position at 1R, the worst variant in testing
# (PF 1.04 vs 1.16 for fixed). Forced exits (Friday flatten, age cap) still apply.
SCALP_EXIT_MODE = os.getenv("SCALP_EXIT_MODE", "partial_be").strip().lower()
if SCALP_EXIT_MODE not in {"partial_be", "fixed"}:
    raise ValueError(f"SCALP_EXIT_MODE must be 'partial_be' or 'fixed', got {SCALP_EXIT_MODE!r}")
# Optional age cap for scalp positions in minutes. 0 = disabled.
SCALP_MAX_AGE_MINUTES = _int("SCALP_MAX_AGE_MINUTES", 0, lo=0)
SCALP_TP1_RR = 1.0
SCALP_TP2_RR = _float("SCALP_TP2_RR", 1.5, lo=1.0, hi=6.0)
SCALP_MIN_NET_RR = 1.2

# Base protective stop distance in protective-timeframe ATR units.
if SCALP_PROFILE == "on":
    SL_ATR_BASE_MULTIPLIER = _float(
        "SL_ATR_BASE_MULTIPLIER",
        SCALP_SL_MAX_ATR,
        lo=SCALP_SL_MIN_ATR,
        hi=3.5,
    )
else:
    SL_ATR_BASE_MULTIPLIER = _float(
        "SL_ATR_BASE_MULTIPLIER", 2.0, lo=1.5, hi=3.5
    )
# LOW_VOLATILITY often precedes expansion, so widen the protective stop while
# retaining the global 3.5x cap in the capital manager.
LOW_VOLATILITY_SL_ATR_ADD = _float(
    "LOW_VOLATILITY_SL_ATR_ADD", 0.5, lo=0.0, hi=1.0
)

# Smart structural-stop controls. These tune the distance around a valid
# invalidation level without changing the protective ATR timeframe.
# Structural stop: place the stop beyond the latest confirmed M5 swing pivot
# (plus the ATR buffer) instead of a pure ATR multiple. Off by default; the
# decision engine treats SMC structure as telemetry only, so this is the
# only structure-based stop path. Not validated live.
STRUCTURAL_SL_ENABLED = os.getenv("STRUCTURAL_SL_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
SL_MIN_ATR_MULTIPLIER = _float(
    "SL_MIN_ATR_MULTIPLIER", 1.5, lo=0.75, hi=3.0
)
SL_STRUCTURE_BUFFER_ATR = _float(
    "SL_STRUCTURE_BUFFER_ATR", 0.20, lo=0.05, hi=1.0
)
# Swing + spread stop (risk/swing_stop.py): stop beyond the latest meaningful
# confirmed M5 swing, plus live spread and an ATR buffer, bounded in ATR units
# (scalp: SCALP_SL_MIN_ATR..SCALP_SL_MAX_ATR). off | shadow (log only, ATR stop
# still trades) | enforce. Takes precedence over the legacy STRUCTURAL_SL_ENABLED.
SWING_SL_MODE = os.getenv("SWING_SL_MODE", "enforce").strip().lower()
if SWING_SL_MODE not in {"off", "shadow", "enforce"}:
    raise ValueError(f"SWING_SL_MODE must be off, shadow or enforce, got {SWING_SL_MODE!r}")
SWING_SL_LOOKBACK = _int("SWING_SL_LOOKBACK", 48, lo=10, hi=500)
SWING_SL_WING = _int("SWING_SL_WING", 2, lo=1, hi=5)
SWING_SL_BUFFER_ATR = _float("SWING_SL_BUFFER_ATR", 0.15, lo=0.0, hi=1.0)
SWING_SL_SPREAD_MULT = _float("SWING_SL_SPREAD_MULT", 1.0, lo=0.0, hi=3.0)
# cap = keep the trade with the stop capped at the max ATR distance;
# reject = block the trade when the swing is farther than the max distance.
SWING_SL_FAR_POLICY = os.getenv("SWING_SL_FAR_POLICY", "cap").strip().lower()
if SWING_SL_FAR_POLICY not in {"cap", "reject"}:
    raise ValueError(f"SWING_SL_FAR_POLICY must be cap or reject, got {SWING_SL_FAR_POLICY!r}")
# Decision-time spread estimate (USD) when no live quote is available; the
# order is always re-anchored with the live spread before it is sent.
SWING_SL_FALLBACK_SPREAD = _float("SWING_SL_FALLBACK_SPREAD", 0.30, lo=0.0, hi=5.0)
# Minimum room beyond the next equal high/low before a target can be trusted.
# This is deliberately small; the dominant requirement remains the regime R:R.
TARGET_ROOM_BUFFER_ATR = _float(
    "TARGET_ROOM_BUFFER_ATR", 0.15, lo=0.0, hi=1.0
)
RISK_PERCENT      = _float("RISK_PERCENT",      1.0,  lo=0.01, hi=10.0)
# Fixed lot size per trade (0 = off, use percentage-risk sizing). When set, every
# order uses exactly this lot; FIXED_LOT_MAX_RISK_PCT is a safety cap on the loss-to-stop
# of that lot as a percent of equity (the order is skipped when the stop is too wide).
FIXED_LOT         = _float("FIXED_LOT",         0.0,  lo=0.0,  hi=1.0)
FIXED_LOT_MAX_RISK_PCT = _float("FIXED_LOT_MAX_RISK_PCT", 8.0, lo=0.1, hi=100.0)
# Hard ceiling for the combined loss-to-stop risk of all open positions on the
# configured symbol, including a proposed new order. This is separate from
# RISK_PERCENT, which remains the per-trade sizing target.
MAX_TOTAL_RISK_PERCENT = _float(
    "MAX_TOTAL_RISK_PERCENT", 2.0, lo=0.01, hi=100.0
)
#
# Confidence policy:
# - NORMAL_MIN_CONFIDENCE applies to every non-RANGE market regime.
# - RANGE_MIN_CONFIDENCE applies to the dedicated RANGE playbook.
# - CONF_HARD_MIN is the global confidence floor.
# - MTF_OPPOSITION_THRESHOLD is the independent HTF opposition gate.
# Keep these aligned when the operator wants one confidence threshold across
# both live entry modes.
NORMAL_MIN_CONFIDENCE = _float("NORMAL_MIN_CONFIDENCE", 40.0, lo=0.0, hi=100.0)
RANGE_MIN_CONFIDENCE  = _float("RANGE_MIN_CONFIDENCE",  40.0, lo=0.0, hi=100.0)
# Ordinary entries use Trend and Price Action. A single-engine entry must
# separately pass its enabled standalone policy and score threshold.
# RANGE has its own confirmation floor below, independent of
# TREND_MIN_CONFIRMATIONS and the ordinary entry policy.
ENTRY_CONFIRMATION_FLOOR = 1
MIN_CONFIRMATIONS = _entry_confirmation_floor(
    "MIN_CONFIRMATIONS",
    default=ENTRY_CONFIRMATION_FLOOR,
    locked_to=ENTRY_CONFIRMATION_FLOOR,
)
# A Trend-aligned ordinary entry has its own compatibility setting.
TREND_MIN_CONFIRMATIONS = _entry_confirmation_floor(
    "TREND_MIN_CONFIRMATIONS",
    default=ENTRY_CONFIRMATION_FLOOR,
    locked_to=ENTRY_CONFIRMATION_FLOOR,
)
# Dedicated RANGE playbook. Its confirmation floor is intentionally separate
# from both MIN_CONFIRMATIONS and TREND_MIN_CONFIRMATIONS so RANGE can use a
# lighter vote requirement without changing ordinary or TREND entries.
RANGE_TRADING_ENABLED = os.getenv("RANGE_TRADING_ENABLED", "true").strip().lower() in {
    "1", "true", "yes", "on",
}
RANGE_MIN_CONFIRMATIONS = _entry_confirmation_floor(
    "RANGE_MIN_CONFIRMATIONS",
    default=ENTRY_CONFIRMATION_FLOOR,
    locked_to=ENTRY_CONFIRMATION_FLOOR,
)
# Weak RANGE conditions are noisier, so the entry policy can require a
# stronger consensus without changing the normal RANGE floor.
RANGE_WEAK_MIN_CONFIRMATIONS = _entry_confirmation_floor(
    "RANGE_WEAK_MIN_CONFIRMATIONS"
)
RANGE_MIN_RR = _float("RANGE_MIN_RR", 1.5, lo=1.0, hi=10.0)
RANGE_EDGE_ATR_DISTANCE = _float("RANGE_EDGE_ATR_DISTANCE", 0.25, lo=0.05, hi=2.0)
RANGE_RISK_PERCENT = _float("RANGE_RISK_PERCENT", 0.5, lo=0.01, hi=10.0)
# RANGE edge proximity is an optional structural safeguard. It is disabled by
# default so valid directional RANGE signals are not blocked in the channel
# middle; sweep/reversal checks remain governed by RANGE_ENTRY_FILTERS_ENABLED.
RANGE_REQUIRE_EDGE_POSITION = os.getenv(
    "RANGE_REQUIRE_EDGE_POSITION", "false"
).strip().lower() in {"1", "true", "yes", "on"}
# When false, the optional structural RANGE checks are relaxed. The
# confirmation floor remains controlled independently by RANGE_MIN_CONFIRMATIONS.
RANGE_ENTRY_FILTERS_ENABLED = os.getenv(
    "RANGE_ENTRY_FILTERS_ENABLED", "true"
).strip().lower() in {"1", "true", "yes", "on"}
MAX_RANGE_TRADES_PER_SESSION = _int("MAX_RANGE_TRADES_PER_SESSION", 2, lo=1, hi=20)
# When enabled, a clear Price Action signal may authorize a standalone entry.
PRICE_ACTION_STANDALONE = os.getenv(
    "PRICE_ACTION_STANDALONE", "true"
).strip().lower() in {"1", "true", "yes", "on"}
# Standalone PA entries still require a directional signal and this minimum
# score; clear engulfing, breakout, and inside-bar triggers remain directional
# below it.
PA_STANDALONE_MIN_SCORE = _locked_float(
    "PA_STANDALONE_MIN_SCORE", 0.16, lo=0.15, hi=1.0
)
# A Trend-only entry is available only when the signed Trend score is strong
# and aligned with its direction.
TREND_STANDALONE = os.getenv(
    "TREND_STANDALONE", "true"
).strip().lower() in {"1", "true", "yes", "on"}
TREND_STANDALONE_MIN_SCORE = _float(
    "TREND_STANDALONE_MIN_SCORE", 55.0, lo=0.0, hi=100.0
)
# A closed-candle breakout that has already travelled this far beyond its
# trigger level is not chased at market. The strategy waits for a retest on a
# later bar instead of paying the worst part of the impulse.
PA_MAX_BREAKOUT_EXTENSION_ATR = _float(
    "PA_MAX_BREAKOUT_EXTENSION_ATR", 0.75, lo=0.25, hi=1.5
)
# When enabled, every new trade must also have a same-direction Price Action signal.
# Default false preserves existing behavior until explicitly enabled on Render.
REQUIRE_PRICE_ACTION = os.getenv("REQUIRE_PRICE_ACTION", "false").strip().lower() in {
    "1", "true", "yes", "on",
}
# Exact option 1 gate: SMC, Price Action, and Wyckoff must all agree with the
# candidate direction. EMA remains informational/confirmatory and is not
# required for entry.
REQUIRE_SMC_PRICE_ACTION_WYCKOFF = os.getenv(
    "REQUIRE_SMC_PRICE_ACTION_WYCKOFF", "false"
).strip().lower() in {"1", "true", "yes", "on"}
# CONF_HARD_MIN is the absolute confidence floor shared by normal and RANGE
# entries. The floor is 30%; independent quality and risk gates remain active.
# MTF, R:R, quality, broker, and risk gates remain active.
CONF_HARD_MIN = _locked_float("CONF_HARD_MIN", 30.0, lo=0.0, hi=100.0)
# QUALITY_ADX_MIN: minimum ADX value required to confirm usable momentum.
# 12 blocks very weak/choppy entries without requiring a fully developed trend.
QUALITY_ADX_MIN   = _float("QUALITY_ADX_MIN",    12.0, lo=5.0,  hi=40.0)
# Maximum age of the structure event that can authorize a new entry.
# 300 bars on M5 is roughly 25 hours and is too permissive for scalping;
# the default 24 closed bars keeps BOS/CHoCH actionable for about two hours.
STRUCTURE_MAX_AGE_BARS = _int("STRUCTURE_MAX_AGE_BARS", 24, lo=3, hi=100)
# Allow bounded scale-in for the active strategy while keeping the aggregate
# position cap explicit. Legacy SMC/Wyckoff slots still fail closed during
# transition, and the live loop retains its one-way and within-tick guards.
MAX_OPEN_TRADES   = _int("MAX_OPEN_TRADES", 2, lo=1, hi=10)
# The account is directional by default. Strategy slots may still be used for
# scale-in decisions, but an opposite-side position is never opened while a
# position on this symbol is live unless the operator explicitly opts into
# hedging on Render.
ALLOW_HEDGED_POSITIONS = os.getenv(
    "ALLOW_HEDGED_POSITIONS", "false"
).strip().lower() in {"1", "true", "yes", "on"}

USE_ATR_HIGH_VOL_FILTER = os.getenv("USE_ATR_HIGH_VOL_FILTER", "false").lower() == "true"
# ── Multi-Timeframe (HTF) negative filter ────────────────────────────────────
# MTF_ENABLED       : retained for compatibility, but locked off so HTF data
#                     cannot block live entries.
# MTF_TIMEFRAME     : the Higher TimeFrame to use for bias detection.
#                     "H1" is the recommended default for M5 scalping of gold.
# MTF_CANDLE_WINDOW : number of HTF bars to fetch (needs ≥ 210 for EMA-200).
MTF_ENABLED       = _locked_bool("MTF_ENABLED", False)
MTF_TIMEFRAME     = _timeframe("MTF_TIMEFRAME", "H1")
MTF_CANDLE_WINDOW = _int("MTF_CANDLE_WINDOW", 300, lo=50, hi=1000)
# Only strong opposition at or above this Trend Engine score can be rejected.
# This is intentionally separate from all confidence/confirmation settings so
# operators can tune the HTF safety threshold without changing the code.
MTF_OPPOSITION_THRESHOLD = _float(
    "MTF_OPPOSITION_THRESHOLD", 55.0, lo=0.0, hi=100.0
)
# Require the executable timeframe to agree with a confirmed HTF bias.  This
# is stricter than the legacy opposition-only filter and prevents a lower-TF
# bullish candle from buying directly into a bearish H1 structure.
MTF_REQUIRE_ALIGNMENT = _locked_bool("MTF_REQUIRE_ALIGNMENT", False)
# Retained for telemetry/config compatibility; MTF itself is locked off.
MTF_DRY_RUN = _locked_bool("MTF_DRY_RUN", True)
# Deprecated compatibility settings retained for panel/config consumers. They
# no longer act as MTF approval gates.
OPTION_TWO_MIN_CONFIDENCE = _float("OPTION_TWO_MIN_CONFIDENCE", 40.0, lo=0.0, hi=100.0)
OPTION_TWO_MIN_TIMEFRAMES = _int("OPTION_TWO_MIN_TIMEFRAMES", 2, lo=2, hi=10)

# ── Trade Timeframes (Multi-Timeframe entry) ─────────────────────────────────
# Comma-separated list of timeframes the robot will watch for new bars and
# generate independent trade signals on.  Sorted automatically highest-first
# so M20 and M15 signals take priority over M10 and M5 when bars close
# simultaneously (e.g. at minute :20 all four TFs close at once).
#
# The H1 HTF bias filter (MTF_TIMEFRAME above) is separate — it is always
# computed on H1 regardless of which trade TFs are active, because H1
# represents the directional context for the whole session.
#
# The live entry service currently watches only the 5m bar stream.
TRADE_TIMEFRAMES  = _trade_timeframes("TRADE_TIMEFRAMES", "5m")



# ── Order Settings ───────────────────────────────────────────────────────────
COMMENT = "GSPv4"

# ── Loop Timing ──────────────────────────────────────────────────────────────
# Poll frequently enough to notice a newly closed 5m candle promptly.  This
# only checks bar timestamps; signal evaluation still uses closed candles.
BAR_CHECK_INTERVAL = _int("BAR_CHECK_INTERVAL", 5, lo=1, hi=60)
RECONNECT_DELAY    = 30       # seconds before reconnect attempt
SYNC_TIMEOUT       = 120      # seconds to wait for initial connect
# MTAPI connection retry policy. The cap prevents an invalid environment value
# from producing an unbounded wait; authentication/trial failures use a separate
# long interval because rapid retries cannot resolve them.
MT5_CONNECT_RETRY_BASE_S = _int(
    "MT5_CONNECT_RETRY_BASE_S", 5, lo=1, hi=120
)
MT5_CONNECT_RETRY_MAX_S = _int(
    "MT5_CONNECT_RETRY_MAX_S", 120, lo=1, hi=3600
)
MT5_CONNECT_AUTH_RETRY_S = _int(
    "MT5_CONNECT_AUTH_RETRY_S", 900, lo=60, hi=86400
)
MT5_CONNECT_RETRY_JITTER = _float(
    "MT5_CONNECT_RETRY_JITTER", 0.2, lo=0.0, hi=0.5
)
# Bound individual broker HTTP calls so one stalled request cannot freeze the
# trading loop and its heartbeat indefinitely.
RPC_CALL_TIMEOUT   = _int("RPC_CALL_TIMEOUT", 30, lo=5, hi=120)
# Historical candle requests are the noisiest MetaAPI RPC in this service:
# several timeframes can request data around the same bar close. Keep their
# concurrency bounded and retry a transient data-plane timeout without tearing
# down an otherwise healthy broker session.
HISTORICAL_RPC_CONCURRENCY = _int(
    "HISTORICAL_RPC_CONCURRENCY", 2, lo=1, hi=4
)
HISTORICAL_RETRY_ATTEMPTS = _int(
    "HISTORICAL_RETRY_ATTEMPTS", 2, lo=1, hi=3
)
HISTORICAL_RETRY_BACKOFF = _float(
    "HISTORICAL_RETRY_BACKOFF", 1.0, lo=0.1, hi=10.0
)

# ── File Paths (for Telegram panel) ─────────────────────────────────────────
STATE_FILE          = os.getenv("STATE_FILE",           "robot_state.json")
MT5_SNAPSHOT        = os.getenv("MT5_SNAPSHOT",         "robot_mt5_snapshot.json")
COMMANDS_FILE       = os.getenv("COMMANDS_FILE",        "robot_commands.json")
GUARDIAN_STATE_FILE = os.getenv("GUARDIAN_STATE_FILE",  "guardian_state.json")
LOG_FILE            = os.getenv("LOG_FILE",             "live_trading/robot.log")
# Broker history is the source of truth after a Render restart.  Keep the
# window bounded so a large account history cannot delay the first scan.
HISTORY_LOOKBACK_DAYS = _int("HISTORY_LOOKBACK_DAYS", 90, lo=1, hi=3650)
HISTORY_SYNC_INTERVAL  = _int("HISTORY_SYNC_INTERVAL", 300, lo=30, hi=86400)

# ── Risk Guardian – Circuit Breakers ─────────────────────────────────────────
# lo=0.1 prevents accidentally disabling protection with 0 or negative values.
# The daily loss circuit breaker may be raised temporarily for controlled
# paper/live testing, but remains bounded at 100% to reject invalid values.
DAILY_LOSS_LIMIT_PCT = _float("DAILY_LOSS_LIMIT_PCT", 3.0,  lo=0.1, hi=100.0)
MAX_DRAWDOWN_PCT     = _float("MAX_DRAWDOWN_PCT",      8.0,  lo=0.1, hi=50.0)
SLIPPAGE_POINTS      = _int("SLIPPAGE_POINTS",         30,   lo=1,   hi=500)

# ── Adaptive ATR Trailing Stop ─────────────────────────────────────────────────
# The staged stop moves to buffered breakeven at 1R, locks 0.5R at 1.5R,
# then uses a protective-timeframe Chandelier from 2R onward.
# Retained only for compatibility; trailing behavior no longer branches on V1/V2.
ADAPTIVE_TRAIL_V2 = False
TRAIL_ENABLED        = os.getenv("TRAIL_ENABLED", "true").lower() == "true"
TRAIL_ATR_PERIOD = _int("TRAIL_ATR_PERIOD", 14, lo=1, hi=100)
TRAIL_CHANDELIER_ATR_MULTIPLIER = _float(
    "TRAIL_CHANDELIER_ATR_MULTIPLIER",
    1.5,
    lo=0.8,
    hi=3.0,
)
TRAIL_BE_ARM_R = _float("TRAIL_BE_ARM_R", 1.0, lo=0.1, hi=20.0)
TRAIL_LOCK_ARM_R = _float("TRAIL_LOCK_ARM_R", 1.5, lo=0.1, hi=20.0)
TRAIL_LOCK_PROFIT_R = _float("TRAIL_LOCK_PROFIT_R", 0.5, lo=0.0, hi=10.0)
TRAIL_BE_BUFFER_PRICE = _float("TRAIL_BE_BUFFER_PRICE", 0.2, lo=0.0, hi=100.0)
TRAIL_CHANDELIER_ARM_R = _float(
    "TRAIL_CHANDELIER_ARM_R", 2.0, lo=0.1, hi=20.0
)
TRAIL_MIN_DISTANCE_R = _float("TRAIL_MIN_DISTANCE_R", 0.75, lo=0.1, hi=10.0)
TRAIL_MODIFY_COOLDOWN_S = _float(
    "TRAIL_MODIFY_COOLDOWN_S", 15.0, lo=0.0, hi=3600.0
)
TRAIL_NORMAL_MULTIPLIER = _float("TRAIL_NORMAL_MULTIPLIER", 2.0, lo=0.1, hi=5.0)
TRAIL_TIGHT_MULTIPLIER = _float("TRAIL_TIGHT_MULTIPLIER", 0.9, lo=0.1, hi=3.0)
TRAIL_EXHAUSTION_CONFIRM_COUNT = _int(
    "TRAIL_EXHAUSTION_CONFIRM_COUNT", 2, lo=2, hi=3
)
TRAIL_MOMENTUM_LOOKBACK = _int("TRAIL_MOMENTUM_LOOKBACK", 3, lo=2, hi=20)
TRAIL_BODY_SHRINK_RATIO = _float("TRAIL_BODY_SHRINK_RATIO", 0.8, lo=0.1, hi=1.0)
TRAIL_VOLUME_SHRINK_RATIO = _float("TRAIL_VOLUME_SHRINK_RATIO", 0.8, lo=0.1, hi=1.0)
TRAIL_MIN_PROFIT_ATR = _float("TRAIL_MIN_PROFIT_ATR", 1.5, lo=0.0, hi=20.0)
TRAIL_MIN_DISTANCE_ATR = _float("TRAIL_MIN_DISTANCE_ATR", 1.0, lo=0.1, hi=10.0)
if TRAIL_TIGHT_MULTIPLIER >= TRAIL_NORMAL_MULTIPLIER:
    print(
        "ERROR: TRAIL_TIGHT_MULTIPLIER must be smaller than "
        "TRAIL_NORMAL_MULTIPLIER.",
        file=sys.stderr,
    )
    sys.exit(1)
TRAIL_MIN_STEP_PRICE = _float("TRAIL_MIN_STEP_PRICE", 0.05, lo=0.01, hi=100.0)

# ── Wyckoff Calibration ──────────────────────────────────────────────────────
WYCKOFF_MAX_RANGE_PCT = 0.01163
WYCKOFF_SPRING_MARGIN = 2.06

# ── Redis IPC ────────────────────────────────────────────────────────────────
REDIS_URL = os.getenv("REDIS_URL", "")



# ── Startup coherence check: SL distance vs TP cap ───────────────────────────
def _warn_sl_tp_coherence() -> None:
    try:
        from live_trading.risk.capital_manager import FIXED_TP_RR, TP_MAX_ATR
    except Exception:  # pragma: no cover - never block startup on a warning
        return
    max_rr = TP_MAX_ATR / max(SL_ATR_BASE_MULTIPLIER, 1e-9)
    if max_rr + 1e-9 < FIXED_TP_RR:
        print(
            f"WARNING: SL_ATR_BASE_MULTIPLIER={SL_ATR_BASE_MULTIPLIER} with "
            f"TP_MAX_ATR={TP_MAX_ATR} caps the achievable R:R at {max_rr:.2f}, "
            f"below TP_RR={FIXED_TP_RR}. Raise TP_MAX_ATR or lower the SL "
            "multiplier.",
            file=sys.stderr,
        )


_warn_sl_tp_coherence()
