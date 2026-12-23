"""Proves that only OB Precision can open a position. Uses the robot env from render.yaml;
the broker is faked, so this is NOT a substitute for verification on a demo account."""
import ast, asyncio, os, re, sys, tempfile, types
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
block = (ROOT / "render.yaml").read_text().split("name: goldscalper-v4-robot-sg")[1].split("Telegram control panel")[0]
os.environ.update(dict(re.findall(r'- key: (\w+)\n\s+value: "([^"]*)"', block)))
tmp = tempfile.mkdtemp()
for k in ("STATE_FILE", "MT5_SNAPSHOT", "COMMANDS_FILE", "GUARDIAN_STATE_FILE", "LOG_FILE"):
    os.environ[k] = f"{tmp}/{k}"
os.environ.update(MT5_USER="1", MT5_PASSWORD="x", NEWS_FILTER_MODE="off", ENTRY_GATES_MODE="off",
                  BLOCKED_UTC_HOURS="")
try:
    import aiohttp  # noqa: F401
except ImportError:  # offline sandbox: the broker is faked anyway
    sys.modules["aiohttp"] = types.SimpleNamespace(
        ClientSession=object, ClientTimeout=lambda **k: None, ClientError=Exception,
        TCPConnector=object, web=None)

from live_trading import config
from live_trading.mt5.connector import OHLCV
from live_trading.mt5.executor import TradeResult
from live_trading.signals import ob_precision_entry as entry
from live_trading.signals.ob_precision import ObSignal
from live_trading.trading import live_loop as ll


def candles(n=1500, minutes=5):
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0, tzinfo=None) - timedelta(minutes=10)
    return [OHLCV(time=end - timedelta(minutes=minutes * (n - 1 - i)), open=2000.0,
                  high=2001.0, low=1999.0, close=2000.0 + (i % 3) * 0.1, volume=100.0) for i in range(n)]


def signal(direction):
    d = 1 if direction == "BUY" else -1
    return ObSignal(direction, 0, 0, 2000.0, 2000.0 - d * 3, 2000.0 + d * 9, 2.0,
                    1997, 1999, 0, 1998, 2001, False)


def run_bar(ob, **cfg):
    """One real _on_new_bar pass. ob: ObSignal | None | Exception. Returns (orders, stage)."""
    orders = []
    bars = candles()

    async def fetch(symbol, tf, count=300): return bars[-count:]
    async def account(): return {"balance": 10000.0, "equity": 10000.0, "currency": "USD"}
    async def positions(*a, **k): return ([], []) if k.get("return_diagnostics") else []
    async def quote(symbol): return {"bid": 1999.95, "ask": 2000.05}
    async def params(symbol):
        return {"symbol": "XAUUSD", "_mtapi_volume_units": "lots", "_mtapi_volume_scale": 1.0, "digits": 2, "point": 0.01, "stopsLevel": 10, "freezeLevel": 0, "volumeMin": 0.01,
                "volumeStep": 0.01, "volumeMax": 10, "tickSize": 0.01, "tickValue": 1.0,
                "contractSize": 100, "profitCurrency": "USD", "currency": "USD"}
    async def order(**kw):
        orders.append(kw)
        return TradeResult(True, "101", "OK", "101")
    async def post_fill(*a, **k): return None

    def evaluate(*a, **k):
        if isinstance(ob, Exception):
            raise ob
        return ob

    saved = {n: getattr(ll, n) for n in ("fetch_candles", "get_account_info", "get_open_positions",
             "get_current_quote", "get_symbol_params", "place_market_order", "_post_fill_risk_guard")}
    for n, f in zip(saved, (fetch, account, positions, quote, params, order, post_fill)):
        setattr(ll, n, f)
    old_eval, entry.evaluate_ob_precision = entry.evaluate_ob_precision, evaluate
    old_cfg = {k: getattr(config, k) for k in cfg}
    for k, v in cfg.items():
        setattr(config, k, v)
    try:
        engine = ll.GoldScalperLive()
        asyncio.run(engine._on_new_bar(bars[-1].time, "M5"))
        return orders, engine._last_trade_permission
    finally:
        entry.evaluate_ob_precision = old_eval
        for n, f in saved.items():
            setattr(ll, n, f)
        for k, v in old_cfg.items():
            setattr(config, k, v)


def test_ob_signal_opens_with_structural_levels():
    for d, sl, tp in (("BUY", 1997.0, 2009.0), ("SELL", 2003.0, 1991.0)):
        orders, perm = run_bar(signal(d))
        assert len(orders) == 1, perm
        o = orders[0]
        assert (o["direction"], o["sl"], o["tp"], o["lot_size"]) == (d, sl, tp, 0.01)
        assert o["comment"].startswith("OBP|")


def test_no_signal_or_error_means_no_order():
    for ob in (None, RuntimeError("boom")):
        orders, perm = run_bar(ob)
        assert orders == [], perm


def test_live_server_and_other_modes_are_blocked():
    assert run_bar(signal("BUY"), MT5_HOST="AMarkets-Real")[0] == []
    assert run_bar(signal("BUY"), STRATEGY_MODE="m30_burst")[0] == []


def test_single_order_call_site_and_no_burst_in_live_code():
    calls = []
    for f in (ROOT / "live_trading").rglob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "place_market_order":
                calls.append(f.name)
            if isinstance(node, ast.ImportFrom) and node.module and node.module.endswith("m30_burst"):
                assert f.name == "smc_order_block.py", f  # indicator helpers; itself not imported live
            if isinstance(node, ast.ImportFrom) and node.module and node.module.endswith("smc_order_block"):
                raise AssertionError(f"{f} imports an M30 entry module")
    assert calls == ["live_loop.py"], calls


def test_open_m30_position_is_not_closed_or_modified():
    touched = []
    bars = candles()
    pos = {"ticket": 7, "symbol": "XAUUSD", "type": "Buy", "lots": 0.01, "openPrice": 1998.0,
           "stopLoss": 1990.0, "takeProfit": 2040.0, "comment": "GSPv4|S=XVTB|B=old",
           "openTime": datetime.now(timezone.utc).isoformat()}

    async def positions(*a, **k): return ([pos], []) if k.get("return_diagnostics") else [pos]
    async def quote(symbol): return {"bid": 2020.0, "ask": 2020.1}
    async def fetch(symbol, tf, count=300): return bars[-count:]
    async def change(*a, **k):
        touched.append(a)
        return TradeResult(True, "7", "OK")

    names = ("get_open_positions", "get_current_quote", "fetch_candles", "close_position",
             "modify_position", "friday_flatten_due", "daily_flatten_due")
    saved = {n: getattr(ll, n) for n in names}
    for n, f in zip(names, (positions, quote, fetch, change, change,
                            lambda *a: False, lambda *a: False)):
        setattr(ll, n, f)
    try:
        asyncio.run(ll.GoldScalperLive()._manage_trailing_stop())
    finally:
        for n, f in saved.items():
            setattr(ll, n, f)
    assert touched == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
