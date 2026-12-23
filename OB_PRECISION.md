# OB Precision Scalper: status NOT VALIDATED

No price history was available when this was built, so there are **no performance results**.
OB Precision is now wired as the only entry strategy (`STRATEGY_MODE=ob_precision`, M5).
Orders are sent only if `MT5_HOST` contains "demo", unless `OB_PRECISION_ALLOW_LIVE=on`.
The audit below describes the engine before this change.

## Audit of the existing engine
- Production (`render.yaml`) runs `STRATEGY_MODE=m30_burst` on M30 with a D1+H4 trend filter.
  `SMC_OB_ENABLED=off`.
- `legacy` mode authorises entries from Trend + Price Action. SMC/OB output is diagnostic only.
- `signals/smc_order_block.py` is an M30 order-block retest without liquidity sweep, MSS or FVG.
- The backtest figures quoted in the code cite `UPGRADE_NOTES.md` and `scripts/rs_smc_pa.py`.
  Neither is in the archive, so those figures could not be reproduced.
- Existing duplicate protection (startup bar baseline, per-bar signal id, position checks) is untouched.
- The legacy indicator engines were not audited line by line for look-ahead.

## Rules implemented (`live_trading/signals/ob_precision.py`; SELL is the mirror)
1. H1 bias: direction of the last close beyond a confirmed swing point.
2. M15 order block: last opposite candle before a displacement (body >= 1 ATR) that breaks structure.
3. First visit to the block only. Within 2 hours M5 must sweep a swing low, then close above the
   prior swing high (MSS) within 1 hour of the sweep.
4. Entry `mss` (the MSS close) or `retest` (first return to the block afterwards). FVG is optional.
5. Stop: beyond block/sweep extreme + 0.5 M5 ATR; 1 to 4 ATR, wider setups are skipped.
6. Target: nearest unswept M15 swing high giving at least `min_rr`, capped at 4R.

These numbers are starting assumptions, not optimised values.

## Run the comparison
    python tools/backtest_ob_precision.py XAUUSD_M1.csv --utc-offset 3 --report report.txt
Set `--utc-offset` to your broker's offset and `--commission/--spread/--slippage` to your account.
Use 3+ years of M1. It tests 24 variants against production, BUY and SELL separately, with a 70/30
out-of-sample split, rolling 12/3-month walk-forward and a PASS/FAIL list.

Limits: news, session, loss-streak, guardian, lot-size cap and broker stop-distance rules are not
modelled for either side. Without a spread column the spread is constant. Results are in R.
If you tune the rules after seeing the out-of-sample table, it is no longer out-of-sample.

## Forward test
`OB_PRECISION_SHADOW=on` logs `OB_PRECISION_SHADOW {...}` lines (default rules) on each new M5 bar.
It adds candle requests to the bridge. Test on demo first.

## Order path
`_on_new_bar` -> `ob_signal_for_bar` -> `apply_ob_authority` -> `evaluate_active_entry`
-> `_safe_entry_order` (risk gates, sizing) -> `place_market_order`.
Stop and target are the OB structural levels. Exits: broker-held (`SCALP_EXIT_MODE=fixed`).

## Tests
    python -m pytest tests
