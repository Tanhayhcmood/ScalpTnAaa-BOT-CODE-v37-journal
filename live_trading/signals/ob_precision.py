"""OB Precision Scalper: H1 bias -> M15 order block -> M5 sweep + MSS/CHoCH.

Pure and causal. A higher-timeframe bar is used only once it has CLOSED at or before
the close of the M5 bar being processed, and a swing pivot is used only after ``wing``
later bars have closed. The backtester and the live shadow share this one code path.

Candle ``time`` is the bar OPEN time (as returned by mt5/connector.fetch_candles).
Mirrored rules apply to SELL; prices are multiplied by the direction (+1/-1).
"""
from __future__ import annotations

import json
import logging
import os
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List, Mapping, NamedTuple, Optional, Sequence

M5, M15, H1 = 300, 900, 3600


class Bar(NamedTuple):
    t: int      # open time, epoch seconds
    o: float
    h: float
    l: float
    c: float


def _epoch(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def to_bars(candles: Sequence[Any]) -> List[Bar]:
    out = []
    for c in candles:
        if isinstance(c, Bar):
            out.append(c)
            continue
        get = c.__getitem__ if isinstance(c, Mapping) else (lambda k, c=c: getattr(c, k))
        out.append(Bar(_epoch(get("time")), *(float(get(k)) for k in ("open", "high", "low", "close"))))
    return out


@dataclass(frozen=True)
class ObConfig:
    pivot_wing: int = 1
    atr_period: int = 14
    displacement_atr: float = 0.5    # M15 impulse body needed to qualify an OB
    zone_max_age: int = 96           # M15 bars
    liquidity_max_age: int = 384     # M15 bars
    visit_bars: int = 72             # M5 bars after first touch to get sweep + MSS
    mss_bars: int = 36               # M5 bars after the sweep to get the MSS
    retest_bars: int = 12            # entry_mode="retest" only
    entry_mode: str = "mss"          # "mss" (close of MSS bar) | "retest" (return to OB after MSS)
    require_fvg: bool = False
    max_chase_atr: float = 4.0       # "mss" entry: max distance from the zone, M5 ATR
    stop_buffer_atr: float = 0.5     # beyond OB / sweep extreme, M5 ATR
    min_stop_atr: float = 1.0
    max_stop_atr: float = 4.0        # wider structure is skipped, never clipped
    min_rr: float = 1.3
    max_rr: float = 4.0
    h1_filter: bool = True           # False also allows entries against (or without) the H1 bias


@dataclass(frozen=True)
class ObSignal:
    direction: str          # BUY | SELL
    time: int               # close time of the confirming M5 bar
    index: int              # index of that bar in the M5 input
    entry_ref: float        # its close (the real fill comes after)
    stop: float
    target: float           # opposing M15 liquidity (capped at max_rr)
    atr: float              # M5 ATR
    zone_lo: float
    zone_hi: float
    zone_time: int
    sweep_level: float
    mss_level: float
    fvg: bool


class _Series:
    """Incremental bars + Wilder ATR + confirmed fractal pivots."""

    def __init__(self, wing: int, period: int):
        self.w, self.p = wing, period
        self.bars: List[Bar] = []
        self.atr: List[float] = []
        self.sh: Optional[tuple] = None   # (price, index) latest confirmed swing high
        self.sl: Optional[tuple] = None

    def add(self, b: Bar):
        """Append a closed bar; return (new_high_pivot, new_low_pivot)."""
        prev = self.bars[-1] if self.bars else None
        tr = b.h - b.l if prev is None else max(b.h - b.l, abs(b.h - prev.c), abs(b.l - prev.c))
        self.atr.append(tr if prev is None else self.atr[-1] + (tr - self.atr[-1]) / self.p)
        self.bars.append(b)
        i, w, new_h, new_l = len(self.bars) - 1 - self.w, self.w, None, None
        if i >= w:
            m, side = self.bars[i], self.bars[i - w:i] + self.bars[i + 1:]
            if all(m.h > x.h for x in side):
                new_h = self.sh = (m.h, i)
            if all(m.l < x.l for x in side):
                new_l = self.sl = (m.l, i)
        return new_h, new_l


class _Structure(_Series):
    """Adds break-of-structure detection (each pivot can be broken once)."""

    def __init__(self, wing: int, period: int):
        super().__init__(wing, period)
        self.used = {1: -1, -1: -1}

    def add_and_break(self, b: Bar):
        level = {1: self.sh, -1: self.sl}       # pivots known BEFORE this bar
        new = self.add(b)
        broke = 0
        for d in (1, -1):
            p = level[d]
            if p and p[1] != self.used[d] and d * (b.c - p[0]) > 0:
                self.used[d], broke = p[1], d
        return broke, new


def replay(m5: Sequence[Any], m15: Sequence[Any], h1: Sequence[Any],
           cfg: ObConfig = ObConfig(),
           stats: Optional[dict] = None) -> List[ObSignal]:
    """All signals over the supplied history, oldest first. One signal max per order block."""
    m5, m15, h1 = to_bars(m5), to_bars(m15), to_bars(h1)
    s5 = _Series(cfg.pivot_wing, cfg.atr_period)
    s15 = _Structure(cfg.pivot_wing, cfg.atr_period)
    s60 = _Structure(cfg.pivot_wing, cfg.atr_period)
    bias, i15, i60 = 0, 0, 0
    zones: List[dict] = []
    liquidity: List[tuple] = []   # (direction_it_targets, price, m15_close_time)
    out: List[ObSignal] = []
    n: Counter = Counter()        # diagnostics only, never changes a decision

    for k, bar in enumerate(m5):
        now = bar.t + M5
        while i60 < len(h1) and h1[i60].t + H1 <= now:
            broke, _ = s60.add_and_break(h1[i60])
            bias = broke or bias
            i60 += 1
        while i15 < len(m15) and m15[i15].t + M15 <= now:
            b15 = m15[i15]
            i15 += 1
            swing = {1: s15.sl, -1: s15.sh}      # origin of the leg, known before this bar
            broke, (new_h, new_l) = s15.add_and_break(b15)
            liquidity = [x for x in liquidity
                         if (b15.h < x[1] if x[0] == 1 else b15.l > x[1])
                         and b15.t + M15 - x[2] <= cfg.liquidity_max_age * M15]
            if new_h:
                liquidity.append((1, new_h[0], b15.t + M15))
            if new_l:
                liquidity.append((-1, new_l[0], b15.t + M15))
            if broke:
                z = _order_block(s15, broke, swing[broke], cfg)
                if z:
                    zones.append(z)
                    n["order_blocks"] += 1
                else:
                    n["break_without_order_block"] += 1

        s5_high, s5_low = s5.sh, s5.sl           # M5 pivots known before this bar
        s5.add(bar)
        atr5 = s5.atr[-1]
        liquidity = [x for x in liquidity if (bar.h < x[1] if x[0] == 1 else bar.l > x[1])]

        keep: List[dict] = []
        for z in zones:
            d = z["d"]
            lo, close = d * (bar.l if d == 1 else bar.h), d * bar.c
            near, far = z["near"], z["far"]      # direction-normalised: near > far
            if now - z["born"] > cfg.zone_max_age * M15:
                n["zone_expired"] += 1
                continue
            if close < far:
                n["zone_broken"] += 1
                continue
            if bar.t < z["born"]:
                keep.append(z)
                continue
            if z["state"] == "waiting":
                if lo > near:
                    keep.append(z)
                    continue
                z.update(state="touched", touch=k, extreme=lo)
                n["touched"] += 1
            z["extreme"] = min(z["extreme"], lo)

            if z["state"] in ("touched", "swept"):
                if k - z["touch"] > cfg.visit_bars:
                    n["no_sweep_mss_in_time"] += 1
                    continue                     # first retest failed: block is spent
                pl, ph = (s5_low, s5_high) if d == 1 else (s5_high, s5_low)
                level = d * pl[0] if pl else None
                if level is not None and ph and lo < level < close:
                    if not z.get("counted_sweep"):
                        z["counted_sweep"] = True
                        n["swept"] += 1
                    z.update(state="swept", sweep=k, sweep_level=level, mss=d * ph[0])
                elif z["state"] == "swept":
                    if k - z["sweep"] > cfg.mss_bars:
                        z["state"] = "touched"
                    elif close > z["mss"] and d * (bar.c - bar.o) > 0:
                        z["fvg"] = any(
                            (m5[j].l > m5[j - 2].h) if d == 1 else (m5[j].h < m5[j - 2].l)
                            for j in range(max(2, z["sweep"] + 1), k + 1))
                        if cfg.require_fvg and not z["fvg"]:
                            continue
                        z.update(state="confirmed", confirmed=k)
                        n["mss_confirmed"] += 1
                        if cfg.entry_mode == "mss":
                            if close - near <= cfg.max_chase_atr * atr5:
                                sig = _signal(z, bar, k, atr5, bias, liquidity, cfg, n)
                                if sig:
                                    out.append(sig)
                            else:
                                n["rejected_too_far_from_zone"] += 1
                            continue
                keep.append(z)
                continue

            # entry_mode == "retest": first return to the block after confirmation
            if k - z["confirmed"] > cfg.retest_bars:
                continue
            if lo <= near:
                if close > (near + far) / 2 and d * (bar.c - bar.o) > 0:
                    sig = _signal(z, bar, k, atr5, bias, liquidity, cfg, n)
                    if sig:
                        out.append(sig)
                continue                         # only the first retest counts
            keep.append(z)
        zones = keep

    unique: dict = {}
    for s in out:
        unique.setdefault(s.index, s)            # one entry per candle
    if stats is not None:
        stats.update(n)
        stats["signals"] = len(unique)
        stats["h1_bias"] = {1: "BUY", -1: "SELL"}.get(bias, "NONE")
        stats["open_zones"] = dict(Counter(
            ("BUY_" if z["d"] == 1 else "SELL_") + z["state"] for z in zones))
    return list(unique.values())


def _order_block(s15: _Structure, d: int, origin: Optional[tuple], cfg: ObConfig) -> Optional[dict]:
    """Last opposite candle before the displacement candle of the leg that broke structure."""
    if not origin:
        return None
    end = len(s15.bars) - 1
    leg = range(origin[1], end + 1)
    body = lambda j: d * (s15.bars[j].c - s15.bars[j].o)
    impulse = max(leg, key=body)
    if body(impulse) < cfg.displacement_atr * s15.atr[impulse]:
        return None
    for j in range(impulse - 1, origin[1] - 1, -1):
        if body(j) < 0:
            b = s15.bars[j]
            lo, hi = b.l, b.h
            return {"d": d, "near": hi if d == 1 else -lo, "far": lo if d == 1 else -hi,
                    "lo": lo, "hi": hi, "ob_time": b.t, "born": s15.bars[end].t + M15,
                    "state": "waiting", "fvg": False}
    return None


def _signal(z, bar, k, atr5, bias, liquidity, cfg, n) -> Optional[ObSignal]:
    d = z["d"]
    if (cfg.h1_filter and bias != d) or not atr5 > 0:
        n["rejected_h1_bias"] += 1
        return None
    entry = d * bar.c
    stop = min(z["far"], z["extreme"]) - cfg.stop_buffer_atr * atr5
    risk = max(entry - stop, cfg.min_stop_atr * atr5)
    if risk > cfg.max_stop_atr * atr5:
        n["rejected_stop_too_wide"] += 1
        return None
    levels = sorted(d * price for side, price, _ in liquidity if side == d)
    target = next((x for x in levels if x - entry >= cfg.min_rr * risk), None)
    if target is None:
        n["rejected_no_target"] += 1
        return None
    target = min(target, entry + cfg.max_rr * risk)
    return ObSignal(
        "BUY" if d == 1 else "SELL", bar.t + M5, k, bar.c, d * (entry - risk), d * target, atr5,
        z["lo"], z["hi"], z["ob_time"], d * z["sweep_level"], d * z["mss"], z["fvg"])


def evaluate_pa_scalp(m5) -> Optional[ObSignal]:
    """M5 price-action scalp on the LAST closed bar (NOT VALIDATED on price history).

    Trend: EMA20 above EMA50 and EMA50 rising. Pullback: one of the last 4 bars reached
    EMA20. Trigger: bullish engulfing, pin bar, or close above a bearish bar's high.
    Stop beyond the pullback low, target 1.6R. SELL is the mirror.
    """
    bars = to_bars(m5)
    if len(bars) < 120:
        return None
    series = _Series(2, 14)
    ema20: List[float] = []
    ema50: List[float] = []
    for b in bars:
        series.add(b)
        ema20.append(b.c if not ema20 else ema20[-1] + (b.c - ema20[-1]) * 2 / 21)
        ema50.append(b.c if not ema50 else ema50[-1] + (b.c - ema50[-1]) * 2 / 51)
    atr = series.atr[-1]
    last = len(bars) - 1
    if not atr > 0:
        return None
    for d in (1, -1):
        def norm(b):        # (open, high, low, close) with SELL mirrored into a BUY
            return (d * b.o, d * b.h, d * b.l, d * b.c) if d == 1 else (-b.o, -b.l, -b.h, -b.c)
        o, h, low, c = norm(bars[last])
        po, ph, _, pc = norm(bars[last - 1])
        fast, slow = d * ema20[last], d * ema50[last]
        if not (fast > slow and slow > d * ema50[last - 5] and c > fast and c > o):
            continue
        if c - fast > 1.2 * atr:            # already ran away: do not chase
            continue
        pullback = min(range(last - 3, last + 1), key=lambda j: norm(bars[j])[2])
        extreme = norm(bars[pullback])[2]
        if extreme > d * ema20[pullback] + 0.25 * atr:
            continue
        body, wick = c - o, min(o, c) - low
        engulfing = pc < po and c >= po and o <= pc
        pin = wick >= 2 * body and wick >= 0.5 * (h - low) and c >= h - (h - low) / 3
        reclaim = pc < po and c > ph
        if not (engulfing or pin or reclaim):
            continue
        risk = max(c - (extreme - 0.3 * atr), atr, 3.0)   # 3.0: keep spread small vs. the stop
        if risk > max(2.5 * atr, 3.0):
            continue
        return ObSignal(
            "BUY" if d == 1 else "SELL", bars[last].t + M5, last, bars[last].c,
            d * (c - risk), d * (c + 1.6 * risk), atr,
            min(d * extreme, d * fast), max(d * extreme, d * fast), bars[pullback].t,
            d * extreme, d * ph, False)
    return None


def evaluate_ob_precision(m5, m15, h1, cfg: Optional[ObConfig] = None) -> Optional[ObSignal]:
    """Signal confirmed by the LAST closed M5 bar, else None (stateless, restart-safe)."""
    if cfg is None:     # live default; OB_MAX_CHASE_ATR (env) overrides it
        cfg = ObConfig(max_chase_atr=float(os.getenv("OB_MAX_CHASE_ATR") or ObConfig.max_chase_atr),
                       h1_filter=os.getenv("OB_H1_BIAS", "on").strip().lower() != "off")
    stats: dict = {}
    signals = replay(m5, m15, h1, cfg, stats)
    stats["m5_bars"] = len(m5)
    stats["max_chase_atr"] = cfg.max_chase_atr
    stats["h1_filter"] = cfg.h1_filter
    logging.getLogger("GSPv4").info("OB_DIAG %s", json.dumps(stats, sort_keys=True))
    if signals and signals[-1].index == len(m5) - 1:
        return signals[-1]
    if os.getenv("PA_SCALP", "off").strip().lower() == "on":
        scalp = evaluate_pa_scalp(m5)
        if scalp is not None:
            logging.getLogger("GSPv4").info(
                "PA_SCALP %s entry=%.2f stop=%.2f target=%.2f",
                scalp.direction, scalp.entry_ref, scalp.stop, scalp.target)
        return scalp
    return None
