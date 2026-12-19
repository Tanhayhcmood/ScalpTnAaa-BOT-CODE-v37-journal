"""Sanity checks for the SL / TP / trailing / time-limit combination.

Found in a 9-month M5 audit: with TP_RR=1.5 the LOCK stage (arm 1.5R) and the
CHANDELIER stage (arm 2.0R) could never be reached, because the fixed target
closes the trade first. TP_MAX_ATR also silently caps the target distance, and
the time limits can cut runners. These checks turn those silent interactions
into explicit startup warnings.
"""
from __future__ import annotations

from typing import List


def exit_config_warnings(
    *,
    tp_rr: float,
    tp_max_atr: float,
    sl_atr_multiplier: float,
    trail_enabled: bool,
    be_arm_r: float,
    lock_arm_r: float,
    chandelier_arm_r: float,
    max_trade_minutes: int,
    time_stop_bars: int,
    time_stop_min_r: float,
    scalp_profile: bool = False,
    scalp_time_stop_bars: int = 6,
    scalp_max_age_minutes: int = 0,
    friday_flatten_hour: int = 24,
) -> List[str]:
    out: List[str] = []
    if trail_enabled and not scalp_profile:   # scalp mode uses its own exit manager
        for name, arm in (
            ("BREAKEVEN", be_arm_r),
            ("LOCK", lock_arm_r),
            ("CHANDELIER", chandelier_arm_r),
        ):
            if arm >= tp_rr:
                out.append(
                    f"trail stage {name} (arm {arm:.2f}R) can never be reached: "
                    f"fixed target is {tp_rr:.2f}R and closes the trade first"
                )
    effective_rr_cap = tp_max_atr / sl_atr_multiplier if sl_atr_multiplier > 0 else tp_rr
    if effective_rr_cap < tp_rr - 1e-9:
        out.append(
            f"TP_MAX_ATR={tp_max_atr:g} caps the target at ~{effective_rr_cap:.2f}R "
            f"(SL={sl_atr_multiplier:g} ATR), below TP_RR={tp_rr:g}"
        )
    if tp_rr >= 3.0 and max_trade_minutes < 360:
        out.append(
            f"MAX_TRADE_MINUTES={max_trade_minutes} is short for TP_RR={tp_rr:g}: "
            "the 9-month backtest lost its edge when runners were force-closed at 4h"
        )
    if tp_rr >= 3.0 and time_stop_bars <= 12 and time_stop_min_r >= 0.5:
        out.append(
            f"time stop ({time_stop_bars} bars below {time_stop_min_r:g}R) will cut "
            f"runners early at TP_RR={tp_rr:g}"
        )
    if (
        scalp_profile
        and scalp_time_stop_bars <= 0
        and scalp_max_age_minutes <= 0
        and friday_flatten_hour >= 24
    ):
        out.append(
            "scalp mode has NO time-based exit and no Friday flatten: "
            "MAX_TRADE_MINUTES is ignored for scalp positions, so a trade can stay "
            "open through rollover and the weekend gap"
        )
    return out
