"""Trade journal: one structured record per decision / entry / exit / config snapshot.

Purpose: let an operator (or an analyst) answer "why did this trade win or lose and is the
bot behaving like the backtest?" from real data. Every record is a single JSON object:

    {"v": 1, "kind": "ENTRY|EXIT|DECISION|CONFIG", "ts": "<UTC ISO>", ...}

Sinks (all best-effort, a failure here must NEVER affect trading):
  * robot log line  "TRADE_JOURNAL {json}"   (ENTRY / EXIT / CONFIG only; survives in Render logs)
  * local file      trade_journal.jsonl      (rotated at ~5 MB; lost on a free-plan redeploy)
  * Redis list      goldscalper:journal      (newest first, capped; survives restarts)
Read it back with GET /journal (auth header X-Robot-Command-Token) or scripts/analyze_journal.py.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("goldscalper.journal")


def _ensure_stdout_handler() -> None:
    """Make TRADE_JOURNAL lines visible in the platform (Render) logs.

    The rest of the project attaches its console handler only to the "GSPv4"
    logger and never configures the root logger, so records from this module's
    own logger were silently dropped (INFO < the default WARNING last-resort
    level).  Attach a dedicated stdout handler once, with the same format as
    the main log.  File and Redis journaling are unaffected by this.
    """
    if logger.handlers:
        return
    try:
        import sys

        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(logging.INFO)
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s  %(levelname)-8s  %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        # The handler above is the single output path; do not also bubble up to
        # the root logger (avoids duplicate lines if one is ever configured).
        logger.propagate = False
    except Exception:  # pragma: no cover - logging must never break trading
        pass


_ensure_stdout_handler()

JOURNAL_VERSION = 1
JOURNAL_FILE = os.getenv("TRADE_JOURNAL_FILE", "trade_journal.jsonl")
JOURNAL_ENABLED = os.getenv("TRADE_JOURNAL", "on").strip().lower() not in ("off", "0", "false", "no")
_REDIS_KEY = "goldscalper:journal"
_REDIS_MAX = 10000
_FILE_MAX_BYTES = 5 * 1024 * 1024
CONTRACT_SIZE = float(os.getenv("JOURNAL_CONTRACT_SIZE", "100") or 100)  # XAUUSD: 100 oz per lot

_lock = threading.Lock()
_last_decision_key: Optional[tuple] = None

# Keys of a trade-history entry that are worth keeping in the EXIT record.
_ENTRY_KEYS = (
    "position_id", "direction", "entry", "open_price", "sl", "tp", "lot", "rr", "grade",
    "regime", "timeframe", "bar_time", "signal_id", "opened_at",
    "spread_at_entry", "atr", "stop_atr_mult", "balance", "equity",
)
_EXIT_KEYS = (
    "close_price", "close_time", "profit_gross", "commission", "swap", "fee", "profit",
    "close_reason", "close_comment", "pending_exit_reason", "close_source",
)


def _clean(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat() if value.tzinfo else value.isoformat()
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v) for v in value]
    if isinstance(value, (int, str, bool)) or value is None:
        return value
    return str(value)


def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def record(kind: str, payload: dict, *, to_log: bool = True) -> Optional[dict]:
    """Write one journal record; never raises."""
    if not JOURNAL_ENABLED:
        return None
    try:
        rec = {"v": JOURNAL_VERSION, "kind": kind, "ts": datetime.now(timezone.utc).isoformat()}
        rec.update(_clean(payload))
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str)
        if to_log:
            logger.info("TRADE_JOURNAL %s", line)
        _write_file(line)
        _write_redis(line)
        return rec
    except Exception as exc:  # pragma: no cover - defensive
        try:
            logger.warning("journal write failed: %s", exc)
        except Exception:
            pass
        return None


def _write_file(line: str) -> None:
    try:
        with _lock:
            try:
                if os.path.getsize(JOURNAL_FILE) > _FILE_MAX_BYTES:
                    os.replace(JOURNAL_FILE, JOURNAL_FILE + ".1")
            except OSError:
                pass
            with open(JOURNAL_FILE, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass


def _write_redis(line: str) -> None:
    try:
        from live_trading import redis_ipc

        client = redis_ipc._get_client()
        if client is None:
            return
        client.lpush(_REDIS_KEY, line)
        client.ltrim(_REDIS_KEY, 0, _REDIS_MAX - 1)
    except Exception:
        pass


def read_recent(limit: int = 500) -> list[dict]:
    """Newest-last list of journal records (Redis first, local file as fallback)."""
    limit = max(1, min(int(limit), _REDIS_MAX))
    rows: list[str] = []
    try:
        from live_trading import redis_ipc

        client = redis_ipc._get_client()
        if client is not None:
            raw = client.lrange(_REDIS_KEY, 0, limit - 1)
            rows = [r.decode() if isinstance(r, (bytes, bytearray)) else str(r) for r in raw][::-1]
    except Exception:
        rows = []
    if not rows:
        try:
            with open(JOURNAL_FILE, "r", encoding="utf-8") as fh:
                rows = fh.read().splitlines()[-limit:]
        except OSError:
            rows = []
    out = []
    for row in rows:
        try:
            out.append(json.loads(row))
        except ValueError:
            continue
    return out


# ── record builders ──────────────────────────────────────────────────────────────

def decision(allowed: bool, stage: str, reasons: list, *, bar_time: Any = None) -> None:
    """One DECISION per distinct (stage, first reason, minute): why a bar did / did not trade."""
    global _last_decision_key
    now = datetime.now(timezone.utc)
    key = (bool(allowed), str(stage), str(reasons[0])[:80] if reasons else "", now.strftime("%Y%m%d%H%M"))
    if key == _last_decision_key:
        return
    _last_decision_key = key
    record("DECISION", {
        "allowed": bool(allowed), "stage": stage,
        "reasons": [str(r)[:200] for r in (reasons or [])][:4],
        "hour_utc": now.hour, "bar_time": bar_time,
    }, to_log=False)


def _signal_text(e: dict) -> Any:
    st = e.get("strategy")
    if isinstance(st, dict):
        return (st.get("signals") or [])[:3]
    return None


def entry(entry_log: dict, **context: Any) -> None:
    payload = {k: entry_log.get(k) for k in _ENTRY_KEYS if k in entry_log}
    payload["signal_text"] = _signal_text(entry_log)
    payload.update(context)
    risk = _risk_distance(entry_log)
    if risk:
        payload["risk_distance"] = risk
        payload["risk_usd"] = round(risk * float(entry_log.get("lot") or 0.0) * CONTRACT_SIZE, 2)
    record("ENTRY", payload)


def _risk_distance(e: dict) -> Optional[float]:
    try:
        ent = float(e.get("entry") if e.get("entry") is not None else e.get("open_price"))
        sl = float(e.get("initial_sl") if e.get("initial_sl") else e.get("sl"))
        d = abs(ent - sl)
        return d if d > 0 and math.isfinite(d) else None
    except (TypeError, ValueError):
        return None


def exit(entry_log: dict) -> None:
    payload = {k: entry_log.get(k) for k in _ENTRY_KEYS + _EXIT_KEYS if k in entry_log}
    payload["signal_text"] = _signal_text(entry_log)
    risk = _risk_distance(entry_log)
    lot = float(entry_log.get("lot") or entry_log.get("volume") or 0.0)
    gross = entry_log.get("profit_gross")
    net = entry_log.get("profit")
    if risk and lot:
        risk_usd = risk * lot * CONTRACT_SIZE
        payload["risk_distance"] = round(risk, 4)
        payload["risk_usd"] = round(risk_usd, 2)
        for src, dst in ((gross, "r_gross"), (net, "r_net")):
            try:
                payload[dst] = round(float(src) / risk_usd, 3)
            except (TypeError, ValueError, ZeroDivisionError):
                pass
    t0 = _parse_dt(entry_log.get("opened_at") or entry_log.get("open_time"))
    t1 = _parse_dt(entry_log.get("close_time"))
    if t0 and t1:
        payload["hold_min"] = round((t1 - t0).total_seconds() / 60.0, 1)
    try:  # how far the actual close was from the planned stop / target, in R
        cp = float(entry_log["close_price"]); ent = float(entry_log["entry"])
        if risk:
            sign = 1.0 if str(entry_log.get("direction", "")).upper() == "BUY" else -1.0
            payload["close_r_price"] = round(sign * (cp - ent) / risk, 3)
    except (KeyError, TypeError, ValueError):
        pass
    record("EXIT", payload)


def has_exit(ticket: Any) -> bool:
    """True if an EXIT for this position was already written (survives restarts via Redis/file)."""
    if not JOURNAL_ENABLED:
        return False
    return any(
        r.get("kind") == "EXIT" and str(r.get("position_id")) == str(ticket)
        for r in read_recent(2000)
    )


def config_snapshot(settings: dict) -> None:
    record("CONFIG", settings)
