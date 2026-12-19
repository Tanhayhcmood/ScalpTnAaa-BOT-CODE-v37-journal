#!/usr/bin/env python3
"""Analyse the bot's trade journal: why trades won/lost and whether the bot behaves like the backtest.

Usage:
  python3 tools/analyze_journal.py trade_journal.jsonl
  python3 tools/analyze_journal.py render_logs.txt          # raw log text containing "TRADE_JOURNAL {...}"
  python3 tools/analyze_journal.py journal.json             # response of GET /journal

Prints a plain-text report. Exit code 0 always (it is a report, not a gate).
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import median

# Backtest expectations (2021-04/2026, costs included) per profile, used for the live-vs-backtest check.
EXPECT = {
    "tight": {"win": 0.28, "avgR": 0.20, "pf": 1.28, "trades_per_month": 15, "label": "M30 burst 0.7 ATR / 5R"},
    "standard": {"win": 0.44, "avgR": 0.12, "pf": 1.31, "trades_per_month": 15, "label": "M30 burst+OB 1.5 ATR / 3R"},
}


def load(path: str) -> list[dict]:
    text = open(path, encoding="utf-8", errors="replace").read()
    stripped = text.lstrip()
    if stripped.startswith("{") and '"records"' in stripped[:200]:
        return list(json.loads(text).get("records", []))
    out = []
    for line in text.splitlines():
        i = line.find("TRADE_JOURNAL ")
        chunk = line[i + len("TRADE_JOURNAL "):] if i >= 0 else line
        chunk = chunk.strip()
        if not chunk.startswith("{"):
            continue
        try:
            rec = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("kind"):
            out.append(rec)
    # de-duplicate (same record can come from log + file)
    seen, uniq = set(), []
    for r in out:
        key = (r.get("kind"), r.get("ts"), r.get("position_id"), r.get("stage"), r.get("hour_utc"), json.dumps(r.get("reasons"), sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    return uniq


def f(x, default=None):
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def dt(x):
    if not x:
        return None
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def pf(rs):
    w = sum(r for r in rs if r > 0)
    l = -sum(r for r in rs if r < 0)
    return w / l if l > 0 else float("inf") if w > 0 else 0.0


def kind_of(reason: str, e: dict) -> str:
    r = (reason or "").upper()
    if r == "TP":
        return "target"
    if r == "SL":
        return "stop"
    pend = str(e.get("pending_exit_reason") or "").upper()
    if any(k in pend or k in r for k in ("AGE", "FLATTEN", "FRIDAY", "DAILY", "TIME")):
        return "time/forced"
    if r in ("MANUAL", ""):
        return "manual/forced" if pend or r else "unknown"
    return r.lower()


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    a = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - a) / d, (c + a) / d


def main(path: str) -> None:
    recs = load(path)
    if not recs:
        print("No journal records found.")
        return
    cfgs = [r for r in recs if r["kind"] == "CONFIG"]
    entries = {str(r.get("position_id")): r for r in recs if r["kind"] == "ENTRY"}
    exits = [r for r in recs if r["kind"] == "EXIT"]
    decisions = [r for r in recs if r["kind"] == "DECISION"]
    env = (cfgs[-1].get("env") if cfgs else {}) or {}
    stop_mult = f(env.get("M30_BURST_STOP_ATR"), 1.5)
    profile = "tight" if stop_mult <= 0.9 else "standard"
    exp = EXPECT[profile]
    fixed_lot = f(env.get("FIXED_LOT"))
    tp_rr = f(env.get("SCALP_TP2_RR"))
    blocked = {int(x) for x in str(env.get("BLOCKED_UTC_HOURS", "")).split(",") if x.strip().isdigit()}
    w_start, w_end = int(f(env.get("TRADE_WINDOW_UTC_START"), 7)), int(f(env.get("TRADE_WINDOW_UTC_END"), 20))
    max_age = f(env.get("SCALP_MAX_AGE_MINUTES"), 360)
    first = min((dt(r["ts"]) for r in recs if dt(r["ts"])), default=None)
    last = max((dt(r["ts"]) for r in recs if dt(r["ts"])), default=None)

    print("=" * 70)
    print(f"TRADE JOURNAL REPORT  | records={len(recs)} entries={len(entries)} exits={len(exits)} decisions={len(decisions)}")
    print(f"period: {first:%Y-%m-%d %H:%M} .. {last:%Y-%m-%d %H:%M} UTC" if first and last else "period: n/a")
    print(f"config: profile={profile} ({exp['label']}) env={env or 'n/a'}")
    print("=" * 70)

    rs = [f(e.get("r_net")) for e in exits if f(e.get("r_net")) is not None]
    pnl = [f(e.get("profit"), 0.0) for e in exits]
    n = len(exits)
    if n:
        wins = sum(1 for e in exits if f(e.get("profit"), 0) > 0)
        lo, hi = wilson(wins, n)
        days = max(((last - first).days if first and last else 1), 1)
        print(f"\n[1] RESULT  trades={n}  win={wins / n * 100:.1f}% (95% CI {lo * 100:.0f}-{hi * 100:.0f}%)  "
              f"net=${sum(pnl):+.2f}  avgR={sum(rs) / len(rs):+.3f}  PF={pf(rs):.2f}  trades/month~{n / days * 30:.1f}" if rs else
              f"\n[1] RESULT trades={n} net=${sum(pnl):+.2f}")
        print(f"    backtest expectation: win~{exp['win'] * 100:.0f}% avgR~{exp['avgR']:+.2f} PF~{exp['pf']} trades/month~{exp['trades_per_month']}")
        if n < 30:
            print(f"    NOTE: only {n} trades - far too few to judge the edge (need >= 30, ideally 100).")
        elif not (lo <= exp['win'] <= hi):
            print(f"    WARNING: live win rate differs from the backtest beyond chance.")

    print("\n[2] EXIT TYPES")
    by = defaultdict(list)
    for e in exits:
        by[kind_of(str(e.get("close_reason")), e)].append(e)
    for k, g in sorted(by.items(), key=lambda kv: -len(kv[1])):
        rr = [f(x.get("r_net")) for x in g if f(x.get("r_net")) is not None]
        print(f"    {k:14} n={len(g):3}  avgR={(sum(rr) / len(rr)) if rr else float('nan'):+.2f}  $={sum(f(x.get('profit'), 0) for x in g):+.2f}  median hold={median([f(x.get('hold_min'), 0) for x in g]):.0f}min")

    print("\n[3] LOSS ATTRIBUTION (losing trades)")
    cause = Counter()
    losers = [e for e in exits if f(e.get("profit"), 0) < 0]
    for e in losers:
        r = f(e.get("r_net"), 0)
        k = kind_of(str(e.get("close_reason")), e)
        hold = f(e.get("hold_min"), 0)
        gross = f(e.get("profit_gross"), 0)
        if gross >= 0:
            c = "cost_only (gross>=0, commission/swap made it a loss)"
        elif k == "stop" and f(e.get("close_r_price"), -1) < -1.15:
            c = "stop_slippage (closed worse than the planned stop)"
        elif k == "stop" and hold < 30:
            c = "stop_fast (<30min: immediate reversal)"
        elif k == "stop":
            c = "stop_normal (market moved against the trade)"
        elif k == "time/forced":
            c = "time_exit_loss (no follow-through before forced exit)"
        else:
            c = f"other:{k}"
        cause[c] += 1
    for c, v in cause.most_common():
        print(f"    {v:3}  {c}")
    if losers:
        by_dir = Counter(str(e.get("direction")) for e in losers)
        by_hour = Counter(int((dt(e.get("opened_at")) or dt(e.get("ts"))).hour) for e in losers if (dt(e.get("opened_at")) or dt(e.get("ts"))))
        print(f"    losers by direction: {dict(by_dir)} | worst hours: {by_hour.most_common(3)}")

    print("\n[4] PROFIT ATTRIBUTION (winning trades)")
    winners = [e for e in exits if f(e.get("profit"), 0) > 0]
    for k, g in sorted(defaultdict(list, {kk: [x for x in vv if f(x.get('profit'), 0) > 0] for kk, vv in by.items()}).items()):
        if g:
            print(f"    {k:14} n={len(g):3}  avgR={sum(f(x.get('r_net'), 0) for x in g) / len(g):+.2f}  $={sum(f(x.get('profit'), 0) for x in g):+.2f}")
    comm = sum(f(e.get("commission"), 0) + f(e.get("swap"), 0) + f(e.get("fee"), 0) for e in exits)
    print(f"    total commission+swap+fee: ${comm:+.2f}  | gross ${sum(f(e.get('profit_gross'), 0) for e in exits):+.2f}")

    print("\n[5] INTEGRITY CHECKS (bot vs its own rules)")
    issues = []
    for pid, e in entries.items():
        ent, sl, tp, lot = f(e.get("entry")), f(e.get("sl")), f(e.get("tp")), f(e.get("lot"))
        if sl is None or sl <= 0:
            issues.append(f"ticket {pid}: NO STOP LOSS recorded")
            continue
        if tp is None or tp <= 0:
            issues.append(f"ticket {pid}: NO TAKE PROFIT recorded")
        elif ent:
            rr = abs(tp - ent) / abs(ent - sl) if abs(ent - sl) else 0
            if tp_rr and abs(rr - tp_rr) > 0.25:
                issues.append(f"ticket {pid}: R:R {rr:.2f} != configured {tp_rr}")
        if fixed_lot and lot and abs(lot - fixed_lot) > 1e-9:
            issues.append(f"ticket {pid}: lot {lot} != FIXED_LOT {fixed_lot}")
        sp = f(e.get("spread_at_entry"))
        if sp is not None and sp > 0.40:
            issues.append(f"ticket {pid}: wide spread at entry {sp:.2f}")
        atr = f(e.get("atr"))
        rd = f(e.get("risk_distance"))
        if atr and rd and profile == "tight" and not (stop_mult * 0.8 <= rd / atr <= stop_mult * 1.25):
            issues.append(f"ticket {pid}: stop = {rd / atr:.2f} ATR (expected ~{stop_mult})")
        t = dt(e.get("opened_at")) or dt(e.get("ts"))
        if t:
            if t.hour in blocked or not (w_start <= t.hour < w_end):
                issues.append(f"ticket {pid}: entered at {t:%a %H:%M} UTC (blocked/outside window)")
            if t.weekday() == 4 and t.hour >= 19:
                issues.append(f"ticket {pid}: Friday late entry {t:%H:%M}")
    for e in exits:
        pid = str(e.get("position_id"))
        if pid not in entries:
            issues.append(f"ticket {pid}: EXIT without ENTRY record (recovered/adopted position?)")
        h = f(e.get("hold_min"))
        if h is not None and max_age and h > max_age + 15:
            issues.append(f"ticket {pid}: held {h:.0f} min > max age {max_age:.0f}")
        if str(e.get("close_reason")).upper() == "TRAILING":
            issues.append(f"ticket {pid}: closed by TRAILING but trailing should be OFF")
        if f(e.get("close_r_price"), 0) < -1.5:
            issues.append(f"ticket {pid}: closed at {e['close_r_price']}R price move (stop slippage/gap)")
    open_too_long = [pid for pid, en in entries.items() if pid not in {str(x.get('position_id')) for x in exits}
                     and (dt(en.get("opened_at")) and last and (last - dt(en.get("opened_at"))).total_seconds() / 60 > (max_age or 360) + 60)]
    for pid in open_too_long:
        issues.append(f"ticket {pid}: ENTRY has no EXIT after > max age (still open or close not recorded)")
    print("    none found" if not issues else "\n".join("    - " + i for i in issues[:60]))
    if len(issues) > 60:
        print(f"    ... {len(issues) - 60} more")

    print("\n[6] WHY NO TRADE (decision funnel, last records)")
    if decisions:
        c = Counter()
        for d in decisions:
            reason = (d.get("reasons") or [""])[0]
            reason = "".join(ch if not ch.isdigit() else "#" for ch in reason)[:70]
            c[(d.get("stage"), reason)] += 1
        for (stage, reason), v in c.most_common(12):
            print(f"    {v:5}  {stage}: {reason}")
        by_h = Counter(int(d.get("hour_utc", -1)) for d in decisions if d.get("allowed"))
        print(f"    allowed decisions by hour: {dict(sorted(by_h.items()))}")
    else:
        print("    no DECISION records")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)
    main(sys.argv[1])
