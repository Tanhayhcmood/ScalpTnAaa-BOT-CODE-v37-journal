"""Loss post-mortem: explain WHY a closed trade lost, with the numbers as evidence.

Pure functions (no I/O, no live-loop imports) so every rule is unit-tested.

The analysis is rule based and deterministic. It reports a *probable* primary
cause plus context factors; one loss never proves a cause (a 1R loss is normal
in 50-70% of trades), so every message says so. The primary cause comes from
what the price did after entry (path statistics from M5 candles) and how the
trade was closed; the context factors come from the snapshot taken at entry.

Cause codes (primary, first match wins):
    FORCED_EXIT          closed by a rule (Friday flatten, age cap, time stop...) or manually
    EXECUTION_SLIPPAGE   stop filled materially beyond the planned stop
    GAVE_BACK_PROFIT     trade was clearly in profit (>= 1R or TP1 taken) and still lost
    COST_DRIVEN          near-breakeven result turned into a loss by spread/commission/swap
    IMMEDIATE_ADVERSE    price went against the trade within the first 2 bars, no follow-through
    NO_FOLLOW_THROUGH    trade never moved in favour (<0.3R) and bled to the stop
    PARTIAL_REVERSAL     modest gain (0.3R-1R) then reversal to the stop
    STOP_HIT             stop hit; path data unavailable or nothing unusual
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

REPORT_VERSION = 1

_FORCED_REASONS = {
    "FRIDAY_FLATTEN": ("بسته‌شدن اجباری پایان هفته", "Friday flatten"),
    "SCALP_MAX_AGE": ("سقف سن معامله‌ی اسکلپ", "Scalp max-age cap"),
    "MAX_AGE": ("سقف زمانی نگهداری معامله", "Max trade age"),
    "TIME_STOP": ("توقف زمانی", "Time stop"),
    "SCALP_TIME_STOP": ("توقف زمانی اسکلپ", "Scalp time stop"),
    "TRAIL_STOP_CROSSED_CLOSED": ("شکست سطح بریک‌ایون/قفل سود", "Trail level crossed"),
}

TITLES = {
    "FORCED_EXIT": ("بسته‌شدن توسط قاعده/دستی", "Closed by a rule / manually"),
    "EXECUTION_SLIPPAGE": ("لغزش اجرای حد ضرر", "Stop execution slippage"),
    "GAVE_BACK_PROFIT": ("پس‌دادن سود", "Gave back profit"),
    "COST_DRIVEN": ("ضرر ناشی از هزینه", "Cost-driven loss"),
    "IMMEDIATE_ADVERSE": ("حرکت فوری خلاف جهت", "Immediate adverse move"),
    "NO_FOLLOW_THROUGH": ("نبود ادامه‌ی حرکت", "No follow-through"),
    "PARTIAL_REVERSAL": ("برگشت پس از سود کم", "Reversal after a small gain"),
    "STOP_HIT": ("برخورد به حد ضرر", "Stop hit"),
}

_FACTOR_TITLES = {
    "COUNTER_H1": "خلاف روند H1",
    "EXTENDED_ENTRY": "ورود کشیده/دیرهنگام",
    "WIDE_SPREAD": "اسپرد بزرگ نسبت به حد ضرر",
    "AGAINST_HTF": "خلاف روند H4/روزانه",
}


# --------------------------------------------------------------------------- helpers
def _f(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        out = float(value)
        return out if out == out else None  # drop NaN
    except (TypeError, ValueError):
        return None


def _parse_time(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, datetime):
            t = value
        elif isinstance(value, (int, float)):
            t = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _candle(c: Any, name: str) -> Optional[float]:
    return _f(c.get(name) if isinstance(c, Mapping) else getattr(c, name, None))


def path_stats(
    candles: Optional[Sequence[Any]],
    direction: str,
    entry: float,
    risk: float,
    opened_at: Optional[datetime],
    closed_at: Optional[datetime],
    close_price: Optional[float] = None,
) -> Optional[Dict[str, float]]:
    """Max favourable / adverse excursion in R from candles between entry and exit.

    Three rules keep the numbers honest (found by checking against M1 ground truth):
      * the ENTRY candle is included when the fill happened within 120 s of its open
        (the bot enters seconds after a bar closes; dropping that candle hid the
        whole first bar, e.g. a +0.3R early gain was reported as 0.0R);
      * a candle that ended before entry is ignored;
      * the candle CONTAINING the exit is never used for its high/low (it also holds
        price action after the exit, which overstated both the best and worst
        excursion); its single known point, the exit price, is used instead.
    Returns None when there is no usable data.
    """
    if risk <= 0 or opened_at is None or entry is None:
        return None
    buy = direction == "BUY"
    rows = []
    for c in candles or []:
        t = _parse_time(c.get("time") if isinstance(c, Mapping) else getattr(c, "time", None))
        hi, lo = _candle(c, "high"), _candle(c, "low")
        if t is not None and hi is not None and lo is not None:
            rows.append((t, hi, lo))
    rows.sort(key=lambda x: x[0])
    step = 300.0
    if len(rows) >= 2:
        diffs = sorted((b[0] - a[0]).total_seconds() for a, b in zip(rows, rows[1:]))
        step = min(3600.0, max(60.0, diffs[len(diffs) // 2]))
    sel = []
    for t, hi, lo in rows:
        end = (t - opened_at).total_seconds() + step          # seconds from entry to candle end
        if end <= 0:
            continue                                           # candle finished before entry
        if closed_at is not None and t > closed_at:
            continue                                           # starts after the exit
        if t <= opened_at and (opened_at - t).total_seconds() > 120:
            continue                                           # entry candle with a long pre-entry part
        contains_exit = closed_at is not None and t <= closed_at < t + timedelta(seconds=step)
        if contains_exit:
            if close_price is None:
                continue
            hi = lo = float(close_price)                       # only the exit price is trustworthy
        sel.append((t, hi, lo))
    if not sel and close_price is not None:
        sel = [(opened_at, float(close_price), float(close_price))]
    if not sel:
        return None

    def fav(hi: float, lo: float) -> float:
        return (hi - entry) if buy else (entry - lo)

    def adv(hi: float, lo: float) -> float:
        return (entry - lo) if buy else (hi - entry)

    first2 = sel[:2]
    return {
        "mfe_r": round(max(0.0, max(fav(h, l) for _, h, l in sel)) / risk, 3),
        "mae_r": round(max(0.0, max(adv(h, l) for _, h, l in sel)) / risk, 3),
        "early_mae_r": round(max(0.0, max(adv(h, l) for _, h, l in first2)) / risk, 3),
        "early_mfe_r": round(max(0.0, max(fav(h, l) for _, h, l in first2)) / risk, 3),
        "bars": float(len(sel)),
    }


# --------------------------------------------------------------------------- analysis
def _context_factors(
    direction: str, ctx: Mapping[str, Any], risk: Optional[float]
) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    h1 = str(ctx.get("h1_bias") or "").upper()
    if (direction == "BUY" and h1 == "BEAR") or (direction == "SELL" and h1 == "BULL"):
        out.append({"code": "COUNTER_H1", "detail_fa": f"سمت معامله خلاف روند ساعتی بود (H1={h1})"})
    audit = ctx.get("filter_audit") or {}
    timing = audit.get("entry_timing") or {}
    if timing and timing.get("passed") is False:
        why = "؛ ".join(str(x) for x in (timing.get("reasons") or [])[:2])
        out.append({"code": "EXTENDED_ENTRY", "detail_fa": f"فیلتر زمان‌بندی ورود اعلام کرد حرکت کشیده بود ({why})"})
    htf = audit.get("htf_context") or {}
    if htf and htf.get("passed") is False and not htf.get("unavailable"):
        why = "؛ ".join(str(x) for x in (htf.get("reasons") or [])[:2])
        out.append({"code": "AGAINST_HTF", "detail_fa": f"خلاف روند تایم‌فریم بالاتر بود ({why})"})
    spread = _f(ctx.get("spread_at_entry"))
    if spread is not None and risk and risk > 0 and spread >= 0.25 * risk:
        out.append({"code": "WIDE_SPREAD", "detail_fa": f"اسپرد ورود {spread:.2f} نسبت به حد ضرر {risk:.2f} بزرگ بود"})
    return out


def analyze_trade_loss(
    trade: Mapping[str, Any],
    candles: Optional[Sequence[Any]] = None,
    *,
    now: Optional[datetime] = None,
    path_override: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    """Build the post-mortem report for ONE closed trade (any profit sign)."""
    direction = str(trade.get("direction") or trade.get("type") or "").upper()
    entry = _f(trade.get("entry") if trade.get("entry") is not None else trade.get("open_price"))
    sl, close_price = _f(trade.get("sl")), _f(trade.get("close_price"))
    net = _f(trade.get("profit")) or 0.0
    ctx = dict(trade.get("entry_context") or {})
    risk = abs(entry - sl) if entry is not None and sl is not None else None
    opened_at = _parse_time(trade.get("opened_at") or trade.get("open_time") or trade.get("bar_time"))
    closed_at = _parse_time(trade.get("close_time"))
    minutes = (
        round((closed_at - opened_at).total_seconds() / 60.0, 1)
        if opened_at and closed_at and closed_at >= opened_at else None
    )
    sign = 1.0 if direction == "BUY" else -1.0
    r_price = (
        round(sign * (close_price - entry) / risk, 3)
        if entry is not None and close_price is not None and risk else None
    )
    reason_raw = str(trade.get("pending_exit_reason") or trade.get("close_reason") or "")
    reason = reason_raw.upper()
    costs = -sum(v for v in (_f(trade.get("commission")), _f(trade.get("swap")), _f(trade.get("fee"))) if v is not None and v < 0)
    cost_share = (costs / abs(net)) if net and costs else 0.0
    tp1_done = bool(trade.get("tp1_done"))

    path = (
        dict(path_override) if path_override is not None
        else path_stats(candles, direction, entry, risk, opened_at, closed_at, close_price)
        if entry is not None and risk else None
    )
    # A single point (the exit price alone, e.g. a trade that ended inside its entry
    # candle) cannot support path-based causes; claiming "immediate adverse move" from
    # one point would be invented evidence.
    if path is not None and path["bars"] < 2:
        path = None
    slip_r = None
    if reason == "SL" and sl is not None and close_price is not None and risk:
        slip_r = round(max(0.0, sign * (sl - close_price)) / risk, 3)

    code, detail = "STOP_HIT", "حد ضرر فعال شد."
    mfe = path["mfe_r"] if path else None
    mae = path["mae_r"] if path else None
    held = f"{minutes:g} دقیقه" if minutes is not None else "نامشخص"

    if reason in _FORCED_REASONS or reason == "MANUAL":
        title = _FORCED_REASONS.get(reason, ("بسته‌شدن دستی/توسط قاعده", ""))[0]
        code = "FORCED_EXIT"
        detail = (f"معامله با «{title}» و نه با حد ضرر/هدف بسته شد؛ نتیجه‌ی لحظه‌ی بسته‌شدن "
                  f"{r_price if r_price is not None else '?'}R بود (مدت {held}).")
    elif slip_r is not None and slip_r >= 0.2:
        code = "EXECUTION_SLIPPAGE"
        detail = f"حد ضرر {slip_r:.2f}R بدتر از قیمت برنامه‌ریزی‌شده پر شد (لغزش/شکاف قیمت)."
    elif tp1_done or (mfe is not None and mfe >= 1.0):
        code = "GAVE_BACK_PROFIT"
        peak = f"{mfe:.2f}R" if mfe is not None else "TP1"
        detail = (f"معامله تا {peak} سودده بود و باز هم با ضرر بسته شد؛ "
                  "حفاظت (بریک‌ایون/برداشت سود) دیر یا اصلاً فعال نشد.")
    elif r_price is not None and abs(r_price) < 0.25 and cost_share >= 0.5:
        code = "COST_DRIVEN"
        detail = f"قیمت تقریباً سر‌به‌سر بسته شد ({r_price}R) و هزینه‌ها (اسپرد/کمیسیون/سواپ) آن را ضرر کرد."
    elif path and path["early_mae_r"] >= 0.7 and path["early_mfe_r"] < 0.3 and (mfe or 0) < 0.3:
        code = "IMMEDIATE_ADVERSE"
        detail = (f"در ۲ کندل اول قیمت {path['early_mae_r']:.2f}R خلاف جهت رفت و بیشینه‌ی سود "
                  f"فقط {mfe:.2f}R بود؛ نشانه‌ی ورود دیرهنگام/شکست کاذب.")
    elif path and (mfe or 0) < 0.3 and path["bars"] >= 6:
        code = "NO_FOLLOW_THROUGH"
        detail = (f"در {int(path['bars'])} کندل بیشینه‌ی سود فقط {mfe:.2f}R بود و قیمت آرام‌آرام تا حد ضرر "
                  "برگشت؛ نشانه‌ی نبود مومنتوم/بازار رنج.")
    elif path and 0.3 <= (mfe or 0) < 1.0:
        code = "PARTIAL_REVERSAL"
        detail = f"معامله تا {mfe:.2f}R موافق رفت (کمتر از آستانه‌ی ۱R) و سپس تا حد ضرر برگشت."
    elif path is None:
        detail = "حد ضرر فعال شد؛ داده‌ی مسیر قیمت برای تحلیل دقیق‌تر در دسترس نبود."

    all_factors = _context_factors(direction, ctx, risk)
    factors = all_factors[:4]
    metrics = {
        "direction": direction, "entry": entry, "sl": sl, "close_price": close_price,
        "risk_distance": round(risk, 4) if risk else None, "r_price": r_price,
        "mfe_r": mfe, "mae_r": mae, "bars": int(path["bars"]) if path else None,
        "minutes_held": minutes, "exit_slippage_r": slip_r, "costs": round(costs, 2),
        "regime": ctx.get("regime") or trade.get("regime"), "adx": _f(ctx.get("adx")),
        "h1_bias": ctx.get("h1_bias"), "hour_utc": ctx.get("hour_utc"),
        "spread_at_entry": _f(ctx.get("spread_at_entry")),
    }
    # Confidence is never "high": a rule-based post-mortem cannot prove causation.
    short = minutes is not None and minutes < 5
    confidence = "low" if (path is None or path["bars"] < 2 or short) else "medium"
    report: Dict[str, Any] = {
        "version": REPORT_VERSION,
        "confidence": confidence,
        "ticket": str(trade.get("ticket") or trade.get("position_id") or ""),
        "direction": direction, "net_profit": round(net, 2), "r_price": r_price,
        "close_reason": reason_raw or None,
        "primary": {"code": code, "title_fa": TITLES[code][0], "title_en": TITLES[code][1], "detail_fa": detail},
        "factors": [{**f, "title_fa": _FACTOR_TITLES[f["code"]]} for f in factors],
        "extra_factors": max(0, len(all_factors) - len(factors)),
        "symbol": str(trade.get("symbol") or "XAUUSD"),
        "metrics": metrics,
        "created_at": (now or datetime.now(timezone.utc)).isoformat(),
    }
    report["message_fa"] = format_report_fa(report)
    return report


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def format_report_fa(report: Mapping[str, Any]) -> str:
    """Telegram HTML message (<= ~1200 chars)."""
    m, p = report["metrics"], report["primary"]
    side = "خرید" if report["direction"] == "BUY" else "فروش" if report["direction"] == "SELL" else "؟"
    r = report.get("r_price")
    head = (f"📉 <b>تحلیل ضرر — #{_esc(report['ticket'])}</b>\n"
            f"{_esc(report.get('symbol') or 'XAUUSD')} {side} | نتیجه: <b>{report['net_profit']:+.2f}$</b>"
            + (f" ({r:+.2f}R)" if r is not None else "")
            + (f" | مدت: {m['minutes_held']:g} دقیقه" if m.get("minutes_held") is not None else ""))
    conf_fa = "کم (مسیر قیمت ناقص یا معامله خیلی کوتاه)" if report.get("confidence") == "low" else "متوسط"
    lines = [head, "", f"🔎 <b>علت اصلی (محتمل):</b> {_esc(p['title_fa'])}", _esc(p["detail_fa"]),
             f"اطمینان تحلیل: {conf_fa}"]
    if report["factors"]:
        lines += ["", "🧩 <b>عوامل زمینه‌ای:</b>"] + [f"• {_esc(f['detail_fa'])}" for f in report["factors"]]
        if report.get("extra_factors"):
            lines.append(f"• (+{int(report['extra_factors'])} عامل دیگر در گزارش کامل)")
    nums = []
    if m.get("mfe_r") is not None:
        nums.append(f"بیشینه سود {m['mfe_r']:.2f}R")
    if m.get("mae_r") is not None:
        nums.append(f"بیشینه ضرر {m['mae_r']:.2f}R")
    if m.get("regime"):
        nums.append(f"رژیم {_esc(m['regime'])}")
    if m.get("adx") is not None:
        nums.append(f"ADX {m['adx']:.0f}")
    if m.get("spread_at_entry") is not None:
        nums.append(f"اسپرد {m['spread_at_entry']:.2f}")
    if nums:
        lines += ["", "📊 " + " | ".join(nums)]
    lines += ["", "ℹ️ <i>یک ضرر به‌تنهایی علت را اثبات نمی‌کند؛ این تحلیل بر اساس قواعد ثابت و ارقام ثبت‌شده است.</i>"]
    return "\n".join(lines)[:3500]
