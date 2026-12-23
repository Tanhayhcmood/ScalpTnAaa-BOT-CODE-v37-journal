#!/usr/bin/env python3
"""Compare OB Precision Scalper with the current production M30 signals on real XAUUSD data.

  python tools/backtest_ob_precision.py XAUUSD_M1.csv --report report.txt

Input: M1 (preferred) or M5 bid candles. MT5 "Export bars" format, or
time,open,high,low,close[,spread]. Spread column is in points.

Fill model: entry at the next base bar's open; BUY pays the ask; SELL exits pay the ask;
slippage on entry, stops and timed exits; commission per lot; if stop and target are both
inside one bar the stop is taken first. Results are in R (multiples of initial risk).
"""
from __future__ import annotations

import argparse
import csv
import itertools
import sys
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_trading.signals.ob_precision import Bar, ObConfig, replay          # noqa: E402
from live_trading.signals.m30_burst import evaluate_m30_burst, wilder_atr   # noqa: E402
from live_trading.signals.smc_order_block import evaluate_smc_ob            # noqa: E402


@dataclass(frozen=True)
class Costs:
    spread: float = 0.30        # USD/oz, used when the file has no spread column
    point: float = 0.01
    commission: float = 7.0     # USD per 1.0 lot (100 oz) round trip
    slippage: float = 0.05      # USD/oz per market/stop fill
    max_spread: float = 0.50    # MAX_SPREAD_PRICE gate


@dataclass(frozen=True)
class Order:
    time: int                   # signal bar close
    side: int                   # +1 / -1
    atr: float
    spread_frac: float          # max spread as a fraction of ATR
    stop: float | None = None
    target: float | None = None
    stop_dist: float | None = None
    rr: float | None = None


@dataclass(frozen=True)
class Trade:
    entry_time: int
    exit_time: int
    side: int
    r: float
    reason: str


def load_csv(path: str, costs: Costs):
    """Return (bars, spreads)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        head = fh.readline()
        fh.seek(0)
        rows = csv.reader(fh, delimiter="\t" if "\t" in head else ";" if ";" in head else ",")
        names = [n.strip().strip("<>").lower() for n in next(rows)]
        col = {n: i for i, n in enumerate(names)}
        data = {}
        for row in rows:
            if not row:
                continue
            raw = f"{row[col['date']]} {row[col['time']]}" if "date" in col else row[col["time"]]
            raw = raw.strip().replace(".", "-", 2).replace("Z", "+00:00")
            if raw.isdigit():
                t = int(raw)
            else:
                dt = datetime.fromisoformat(raw)
                t = int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())
            sp = float(row[col["spread"]]) * costs.point if "spread" in col and row[col["spread"]] else 0.0
            bar = Bar(t, *(float(row[col[k]]) for k in ("open", "high", "low", "close")))
            data[t] = (bar, sp if sp > 0 else costs.spread)
    ordered = [data[t] for t in sorted(data)]
    return [x[0] for x in ordered], [x[1] for x in ordered]


def resample(bars, seconds):
    out = []
    for b in bars:
        t = b.t - b.t % seconds
        if out and out[-1].t == t:
            p = out[-1]
            out[-1] = Bar(t, p.o, max(p.h, b.h), min(p.l, b.l), b.c)
        else:
            out.append(Bar(t, b.o, b.h, b.l, b.c))
    return out


def baseline_orders(bars, *, stop_atr, rr, with_ob, window=300):
    """Production entry functions, called exactly as the decision engine calls them."""
    m30, h4, d1 = (resample(bars, s) for s in (1800, 14400, 86400))
    h4_end, d1_end = [b.t + 14400 for b in h4], [b.t + 86400 for b in d1]
    as_dict = lambda b: {"open": b.o, "high": b.h, "low": b.l, "close": b.c}
    m30d, h4d, d1d = ([as_dict(b) for b in s] for s in (m30, h4, d1))
    orders = []
    for i in range(window, len(m30)):
        now = m30[i].t + 1800
        if now > bars[-1].t:
            break
        win = m30d[i + 1 - window:i + 1]
        a, b = bisect_right(h4_end, now), bisect_right(d1_end, now)
        sig = evaluate_m30_burst(win, h4d[max(0, a - 300):a], d1d[max(0, b - 100):b], stop_atr=stop_atr)
        mult = stop_atr
        if not sig.active and with_ob:
            sig = evaluate_smc_ob(win, h4d[max(0, a - 300):a], d1d[max(0, b - 100):b])
            mult = sig.stop_atr
        if sig.active:
            orders.append(Order(now, 1 if sig.direction == "BUY" else -1, sig.atr, 0.08,
                                stop_dist=mult * sig.atr, rr=rr))
    return orders


def ob_orders(bars, cfg):
    m5, m15, h1 = (resample(bars, s) for s in (300, 900, 3600))
    return [Order(s.time, 1 if s.direction == "BUY" else -1, s.atr, 0.15, stop=s.stop, target=s.target)
            for s in replay(m5, m15, h1, cfg)]


def simulate(bars, spreads, orders, costs: Costs, exit_mode="fixed", max_age_min=360,
             friday_hour=20, utc_offset=0):
    """One position at a time. exit_mode: fixed | be (stop to entry at 1R) | partial_be."""
    times = [b.t for b in bars]
    trades, free_at = [], 0
    fee = costs.commission / 100.0

    def friday_flat(t):
        dt = datetime.fromtimestamp(t, timezone.utc) - timedelta(hours=utc_offset)
        return dt.weekday() == 4 and dt.hour >= friday_hour

    for o in orders:
        i = bisect_right(times, o.time - 1)
        if i >= len(bars) or times[i] < free_at or times[i] - o.time > 900 or friday_flat(times[i]):
            continue
        d, sp = o.side, spreads[i]
        if sp > costs.max_spread or sp > o.spread_frac * o.atr:
            continue
        entry = bars[i].o + (sp if d == 1 else 0.0) + d * costs.slippage
        if o.stop is None:
            stop, target = entry - d * o.stop_dist, entry + d * o.rr * o.stop_dist
        else:
            stop, target = o.stop, o.target
        risk = d * (entry - stop)
        if risk <= 0 or d * (target - entry) < risk:       # gapped past the level or under 1R
            continue
        one_r, open_frac, pnl, armed, reason = entry + d * risk, 1.0, 0.0, False, "end_of_data"
        exit_price, j = None, i
        for j in range(i, len(bars)):
            b, s = bars[j], spreads[j]
            add = 0.0 if d == 1 else s                     # shorts close on the ask
            o_, hi, lo = b.o + add, b.h + add, b.l + add
            adverse, favour = (lo, hi) if d == 1 else (hi, lo)
            if j > i and (times[j] - times[i] >= max_age_min * 60 or friday_flat(times[j])):
                exit_price, reason = o_ - d * costs.slippage, "time"
                break
            if d * (adverse - stop) <= 0:
                gapped = o_ if d * (o_ - stop) < 0 else stop
                exit_price, reason = gapped - d * costs.slippage, "breakeven" if armed else "stop"
                break
            if exit_mode != "fixed" and not armed and d * (favour - one_r) >= 0:
                if exit_mode == "partial_be":
                    pnl += 0.5 * d * (one_r - entry)
                    open_frac = 0.5
                armed = True
                stop = entry + d * fee                     # takes effect from the next bar
            if d * (favour - target) >= 0:
                exit_price, reason = target, "target"
                break
        if exit_price is None:
            continue                                       # never count unfinished trades
        pnl += open_frac * d * (exit_price - entry) - fee
        trades.append(Trade(times[i], times[j], d, pnl / risk, reason))
        free_at = times[j] + 1
    return trades


def stats(trades):
    if not trades:
        return dict(n=0, win=0.0, exp=0.0, pf=0.0, total=0.0, dd=0.0)
    rs = [t.r for t in trades]
    gain, loss = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return dict(n=len(rs), win=100 * sum(r > 0 for r in rs) / len(rs), exp=sum(rs) / len(rs),
                pf=gain / loss if loss else float("inf"), total=sum(rs), dd=dd)


def table(title, rows):
    lines = [f"\n{title}", f"{'run':<34}{'side':<6}{'n':>6}{'win%':>7}{'expR':>8}{'PF':>7}{'totR':>8}{'maxDD':>7}"]
    for name, trades in rows:
        for side, label in ((0, "ALL"), (1, "BUY"), (-1, "SELL")):
            s = stats([t for t in trades if side in (0, t.side)])
            lines.append(f"{name if not side else '':<34}{label:<6}{s['n']:>6}{s['win']:>7.1f}"
                         f"{s['exp']:>8.3f}{s['pf']:>7.2f}{s['total']:>8.1f}{s['dd']:>7.1f}")
    return "\n".join(lines)


def score(trades, min_trades):
    """Return / drawdown, only for positive-expectancy runs with enough trades."""
    s = stats(trades)
    if s["n"] < min_trades or s["exp"] <= 0:
        return None
    return s["total"] / max(s["dd"], 1.0)


def pick(runs, start, end, min_trades):
    best = None
    for name, trades in runs.items():
        sc = score([t for t in trades if start <= t.entry_time and t.exit_time < end], min_trades)
        if sc is not None and (best is None or sc > best[0]):
            best = (sc, name)
    return best[1] if best else None


def between(trades, start, end):
    return [t for t in trades if start <= t.entry_time < end]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("--spread", type=float, default=0.30)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--slippage", type=float, default=0.05)
    ap.add_argument("--utc-offset", type=int, default=0, help="broker time minus UTC, hours")
    ap.add_argument("--train-months", type=int, default=12)
    ap.add_argument("--test-months", type=int, default=3)
    ap.add_argument("--min-trades", type=int, default=60)
    ap.add_argument("--report")
    a = ap.parse_args(argv)
    costs = Costs(spread=a.spread, commission=a.commission, slippage=a.slippage)
    bars, spreads = load_csv(a.csv, costs)
    if len(bars) < 10000:
        sys.exit("Not enough data: supply at least several months of M1/M5 candles.")
    step = min(y.t - x.t for x, y in zip(bars[:1000], bars[1:1001]))
    if step > 300:
        sys.exit("Base candles must be M5 or finer.")
    first, last = bars[0].t, bars[-1].t + 1
    run = lambda orders, mode: simulate(bars, spreads, orders, costs, mode, utc_offset=a.utc_offset)

    base = {
        "PROD m30_burst 0.7ATR/5R": run(baseline_orders(bars, stop_atr=0.7, rr=5.0, with_ob=False), "fixed"),
        "ALT  m30_burst+OB 1.5ATR/3R": run(baseline_orders(bars, stop_atr=1.5, rr=3.0, with_ob=True), "fixed"),
    }
    variants = {}
    for entry, min_rr, fvg in itertools.product(("mss", "retest"), (1.5, 2.0), (False, True)):
        orders = ob_orders(bars, replace(ObConfig(), entry_mode=entry, min_rr=min_rr, require_fvg=fvg))
        for mode in ("fixed", "be", "partial_be"):
            variants[f"OB {entry} rr{min_rr} fvg={int(fvg)} {mode}"] = run(orders, mode)

    day = lambda t: datetime.fromtimestamp(t, timezone.utc).date()
    out = [f"Data: {a.csv}  {day(first)} -> {day(last - 1)}  base={step // 60}m  bars={len(bars)}",
           f"Costs: spread file/default ${costs.spread}, commission ${costs.commission}/lot, slippage ${costs.slippage}",
           f"{len(variants)} OB variants tested; in-sample figures are selection-biased."]
    out.append(table("FULL PERIOD", [*base.items(), *variants.items()]))

    split = first + int((last - first) * 0.70)
    chosen = pick(variants, first, split, a.min_trades)
    if not chosen:
        out.append("\nNo OB variant had positive expectancy with enough trades in-sample. DO NOT DEPLOY.")
    else:
        rows = [*base.items(), (chosen, variants[chosen])]
        out.append(table(f"IN-SAMPLE first 70% (selected: {chosen})", [(n, between(t, first, split)) for n, t in rows]))
        out.append(table("OUT-OF-SAMPLE last 30% (not used for selection)", [(n, between(t, split, last)) for n, t in rows]))

    month = int(30.44 * 86400)
    start, wf, folds = first, [], []
    while start + a.train_months * month + a.test_months * month <= last:
        t0 = start + a.train_months * month
        t1 = t0 + a.test_months * month
        name = pick(variants, start, t0, max(20, a.min_trades // 2))
        got = between(variants[name], t0, t1) if name else []
        wf += got
        s = stats(got)
        folds.append(f"  {day(t0)}..{day(t1)}  {name or 'stand aside':<34} n={s['n']:<4} totR={s['total']:.1f}")
        start += a.test_months * month
    if folds:
        oos_start = first + a.train_months * month
        oos_end = oos_start + len(folds) * a.test_months * month
        out.append("\nWALK-FORWARD folds\n" + "\n".join(folds))
        out.append(table("WALK-FORWARD stitched test windows",
                         [("OB walk-forward", wf), *((n, between(t, oos_start, oos_end)) for n, t in base.items())]))
    else:
        out.append("\nWALK-FORWARD skipped: history shorter than train + test months.")

    if chosen:
        o = between(variants[chosen], split, last)
        s, b = stats(o), stats(between(base["PROD m30_burst 0.7ATR/5R"], split, last))
        checks = {
            "OOS trades >= 100": s["n"] >= 100,
            "OOS expectancy > 0 and > baseline": s["exp"] > max(0.0, b["exp"]),
            "OOS PF >= 1.2": s["pf"] >= 1.2,
            "OOS max drawdown <= baseline": s["dd"] <= b["dd"],
            "OOS BUY and SELL both >= 0": all(stats([t for t in o if t.side == d])["total"] >= 0 for d in (1, -1)),
            "walk-forward expectancy > 0": stats(wf)["exp"] > 0,
        }
        out.append("\nACCEPTANCE\n" + "\n".join(f"  {'PASS' if v else 'FAIL'}  {k}" for k, v in checks.items()))
    text = "\n".join(out)
    print(text)
    if a.report:
        Path(a.report).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
