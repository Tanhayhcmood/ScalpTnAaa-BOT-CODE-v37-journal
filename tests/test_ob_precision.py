"""Correctness tests (synthetic candles). They say nothing about profitability."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from live_trading.signals.ob_precision import Bar, ObConfig, replay, evaluate_ob_precision
from backtest_ob_precision import Costs, Order, resample, simulate

LOOSE = ObConfig(min_rr=1.0, displacement_atr=0.5, max_stop_atr=8.0, max_chase_atr=6.0)


def walk(n=12000, seed=7):
    rnd, price, out = random.Random(seed), 2000.0, []
    drift = 0.0
    for i in range(n):
        if i % 1500 == 0:
            drift = rnd.choice((-0.12, 0.12))
        o = price
        c = o + drift + rnd.gauss(0, 1.0)
        out.append(Bar(1_700_000_100 // 300 * 300 + i * 300, o, max(o, c) + abs(rnd.gauss(0, .5)),
                       min(o, c) - abs(rnd.gauss(0, .5)), c))
        price = c
    return out


def frames(m5):
    return m5, resample(m5, 900), resample(m5, 3600)


def test_produces_both_sides_with_sane_levels():
    sigs = replay(*frames(walk()), LOOSE)
    assert {s.direction for s in sigs} == {"BUY", "SELL"}
    for s in sigs:
        d = 1 if s.direction == "BUY" else -1
        assert d * (s.entry_ref - s.stop) > 0 and d * (s.target - s.entry_ref) > 0
        assert d * (s.stop - (s.zone_lo if d == 1 else s.zone_hi)) < 0     # beyond the block


def test_no_lookahead_future_bars_never_change_past_signals():
    m5 = walk()
    full = replay(*frames(m5), LOOSE)
    for cut in (4000, 7001, 9502):
        # HTF input deliberately contains FUTURE bars: the engine must ignore them
        got = replay(m5[:cut], resample(m5, 900), resample(m5, 3600), LOOSE)
        assert got == [s for s in full if s.index < cut]
        assert replay(*frames(m5[:cut]), LOOSE) == got


def test_one_signal_per_order_block_and_candle():
    for mode in ("mss", "retest"):
        sigs = replay(*frames(walk()), ObConfig(**{**LOOSE.__dict__, "entry_mode": mode}))
        keys = [(s.direction, s.zone_time) for s in sigs]
        assert len(keys) == len(set(keys))
        assert len({s.index for s in sigs}) == len(sigs)


def test_live_window_matches_full_history():
    m5 = walk()
    m15, h1 = resample(m5, 900), resample(m5, 3600)
    full = [s for s in replay(m5, m15, h1, LOOSE) if s.index >= 8000]
    assert full
    for s in full:
        now = s.time
        win = m5[s.index + 1 - 2000:s.index + 1]
        live = evaluate_ob_precision(
            win, [b for b in m15 if b.t + 900 <= now][-800:], [b for b in h1 if b.t + 3600 <= now][-500:], LOOSE)
        assert live and (live.direction, live.time, live.zone_time) == (s.direction, s.time, s.zone_time)
        assert abs(live.stop - s.stop) < 0.01 and abs(live.target - s.target) < 0.01


def _bars(rows):
    return [Bar(1_700_000_100 // 300 * 300 + i * 300, *r) for i, r in enumerate(rows)]


def test_costs_and_stop_first():
    costs = Costs(spread=0.3, slippage=0.0, commission=0.0)
    bars = _bars([(100, 100, 100, 100), (100, 110, 90, 100)])
    for side in (1, -1):
        order = Order(bars[1].t, side, atr=10, spread_frac=0.15, stop_dist=2.0, rr=2.0)
        (t,) = simulate(bars, [0.3, 0.3], [order], costs)
        assert t.reason == "stop" and abs(t.r + 1.0) < 1e-9
    costs = Costs(spread=0.3, slippage=0.0, commission=7.0)
    bars = _bars([(100, 100, 100, 100), (100, 101, 99.5, 101), (101, 106, 101, 105)])
    order = Order(bars[1].t, 1, atr=10, spread_frac=0.15, stop_dist=2.0, rr=2.0)
    (t,) = simulate(bars, [0.3] * 3, [order], costs)
    assert abs(t.r - (4.0 - 0.07) / 2.0) < 1e-9
    (p,) = simulate(bars, [0.3] * 3, [order], costs, "partial_be")
    assert abs(p.r - (0.5 * 2.0 + 0.5 * 4.0 - 0.07) / 2.0) < 1e-9


def test_shadow_logs_only_and_skips_startup_bar():
    import asyncio
    from live_trading.signals import ob_precision_shadow as mod
    from live_trading.signals.gold_engine import OHLCV

    calls, state = [], {"bar": 1}

    async def fetch(symbol, tf, count):
        calls.append(tf)
        return [OHLCV(state["bar"], 1, 1, 1, 1, 0)]

    async def run():
        shadow = mod.ObPrecisionShadow("XAUUSD", fetch, interval=0)
        for bar in (1, 1, 2):
            state["bar"] = bar
            shadow.tick()
            await shadow._task

    asyncio.run(run())
    assert calls.count("H1") == 2          # once per new M5 bar, not per tick
