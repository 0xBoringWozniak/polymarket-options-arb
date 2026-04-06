# Dashboard Metrics

This file documents the metrics shown in the dashboard as they are computed in the current code.

## Conventions

| Item | Definition |
| --- | --- |
| Price / probability | `$ per $1 payout` |
| UI cents rendering | `cents = value * 100` |
| Time to expiry | `T = max(days, 1) / 365` |
| Risk-free rate | `r = config.RISK_FREE_RATE` |
| Size ladder | `config.NOTIONAL_SIZES = [1_000, 10_000, 20_000]` |
| Action threshold | `config.MIN_EDGE_CENTS` |

## Data Sources

| Source | What it supplies |
| --- | --- |
| Deribit `public/get_index_price` | Spot |
| Deribit option chain / summaries / ticker | `mark_iv`, `bid_iv`, `ask_iv`, ATM IV, smile, IV spread |
| Polymarket CLOB | Live order book |
| Gamma | `bestBid`, `bestAsk`, `outcomePrices[0]` fallback |

## Top Bar

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `ETH Spot`, `BTC Spot` | `spot(asset) = Deribit index price` | USD |
| `ETH ATM IV`, `BTC ATM IV` | `atm_iv(asset, 30)` | Fraction shown as `%`; uses nearest matched Deribit expiry to `30` days, not interpolated constant-maturity 30D |
| `ETH Skew`, `BTC Skew` | `skew_rr = round(smile.rho * 0.8, 2)` in live mode | Heuristic skew proxy, not true RR25 |
| `Signals` | `len(_sort_signals(_apply_filter(signals, filter_mode), sort_mode))` | Count of visible rows after filter/sort |

## Market Inputs

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `days_to_exp` | `max(event_date - today_utc, 0)` | Calendar days to Polymarket event date |
| `Expiry` | `event_date.strftime("%b %-d")` | Example: `Apr 6` |
| `matched_deribit_tag` | nearest discovered Deribit expiry to `days_to_exp` | Used for live smile / ATM IV / IV spread lookup; logged, not shown in main table |

## Polymarket Price Metrics

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `poly_bid` | Prefer CLOB `best_bid`; fallback `bestBid or outcome_mid or bestAsk` | `$ per $1 payout` |
| `poly_ask` | Prefer CLOB `best_ask`; fallback `bestAsk or outcome_mid or bestBid` | `$ per $1 payout` |
| `poly_mid` | `(poly_bid + poly_ask) / 2` | Stored as `round(book.mid, 4)` |

## Fair Value Metrics

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `fair_flat` for `above` | `digital_call(S, K, T, r, atm_iv)` | Binary price with ATM IV only |
| `fair_flat` for `below` | `digital_put(S, K, T, r, atm_iv)` | Binary price with ATM IV only |
| `fair_flat` for `bracket` | `digital_call(S, K_lo, T, r, atm_iv) - digital_call(S, K_hi, T, r, atm_iv)` | Binary bracket price with ATM IV only |
| `fair_skew` for `above` | `smile.digital_call_price(S, K, r)` | Smile-adjusted fair |
| `fair_skew` for `below` | `smile.digital_put_price(S, K, r)` | Smile-adjusted fair |
| `fair_skew` for `bracket` | `smile.bracket_price(S, K_lo, K_hi, r)` | Smile-adjusted fair |
| `Skew adj.` | `(fair_skew - fair_flat) * 100` | Shown in cents in selected-contract panel |
| `sigma_k` | `smile.iv_strike(S, strike, r) * 100` | In `%`; for brackets the strike is `(K_lo + K_hi) / 2` |

## Order Book Execution

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `eff_n` for `BUY` | VWAP over asks up to size `n` | `$ per $1 payout` |
| `eff_n` for `SELL` | VWAP over bids up to size `n` | `$ per $1 payout` |
| Fill sufficiency | if filled `< 99.9%` of target notional, return `None` | Used for `1k`, `10k`, `20k` |

## Hedge Cost

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `Hedge cost` / `deribit_cost` | digital replicated with call spread around each strike | `cents per $1 digital notional` |
| Single digital approximation | `single_digital_cost = ((sp_lo / 2) * v_lo + (sp_hi / 2) * v_hi) * 100 / eps` | `sp` = IV spread, `v` = vanilla vega |
| `above` / `below` hedge | one digital | One call spread |
| `bracket` hedge | `single_digital_cost(K_lo) + single_digital_cost(K_hi)` | Two call spreads |
| `eps` for bracket | `min(config_eps, max((K_hi - K_lo) / 4, 10))` | Prevents blow-up on narrow brackets |
| `eps` otherwise | `config.CALL_SPREAD_EPS[asset]` | BTC and ETH use different defaults |
| IV spread source | `deribit.iv_spread_at(asset, days, strike)` | Falls back to default spread when live spread unavailable |
| Final clamp | `clip(cost, 0.001, 20.0)` | Then rounded to 3 decimals |

## Action, Edge, PASS

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| Initial side | `BUY if fair_skew > poly_mid else SELL` | This side is used for execution and edge computation |
| `edge_n` for `BUY` | `(fair_skew - eff_n) * 100 - hedge_cost` | In cents |
| `edge_n` for `SELL` | `(eff_n - fair_skew) * 100 - hedge_cost` | In cents |
| `edge_n` if no fill | `None` | |
| Final `direction` | `PASS` if `edge_1k is None or edge_1k < MIN_EDGE_CENTS`, else keep initial `BUY/SELL` | Negative edge is not interpreted as "good in the opposite direction" |
| `confidence` | `0.0` if `PASS`, else `min(edge_1k / 6.0, 1.0)` | Heuristic, not calibrated probability |

## Main Table

| Column | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `Asset` | raw signal asset | `ETH` / `BTC` |
| `Strike` | parsed market strike or bracket bounds | Rendered label only |
| `Kind` | parsed market kind | `above`, `below`, `bracket` |
| `Expiry` | Polymarket event label | Example: `Apr 9` |
| `Poly bid/ask` | `poly_bid`, `poly_ask` | Rendered in cents |
| `Fair (skew)` | `fair_skew` with small trailing `fair_flat` | Both rendered in cents |
| `sigma_k` | smile IV at strike | Rendered as `%` |
| `Edge $1k / $10k / $20k` | `edge_1k`, `edge_10k`, `edge_20k` plus `eff_1k`, `eff_10k`, `eff_20k` | `n/a` if insufficient liquidity |
| `Action` | thresholded signal direction | `BUY`, `SELL`, `PASS` |

## Selected Contract Panel

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `Action` | If signal action is actionable, show it; otherwise for `PASS`, show hypothetical side `BUY if fair_skew >= poly_mid else SELL` | This can differ from table `Action` on `PASS` rows |
| `Poly mid` | `poly_mid` | Rendered in cents |
| `Fair flat` | `fair_flat` | Rendered in cents |
| `Fair+skew` | `fair_skew` | Rendered in cents |
| `sigma_k` | stored `sigma_k` | Percent |
| `Skew adj.` | `(fair_skew - fair_flat) * 100` | Cents |
| `Mid edge` for `BUY` | `(fair_skew - poly_mid) * 100` | Midpoint-based, not executable |
| `Mid edge` for `SELL` | `(poly_mid - fair_skew) * 100` | Midpoint-based, not executable |
| `Hedge cost` | `deribit_cost` | Cents |
| `Net edge ($1k)` | `edge_1k` | Executable, hedge-adjusted |
| `Days` | `int(days_to_exp)` | |

## Liquidity Depth Panel

| Metric | Formula / Logic | Units / Notes |
| --- | --- | --- |
| Shown ladder | `edge_1k`, `edge_10k`, `edge_20k` with `eff_1k`, `eff_10k`, `eff_20k` | |
| Bar width | `abs(edge_n) / max(abs(edge_1k), abs(edge_10k), abs(edge_20k))` | Normalized within selected signal |
| Missing level | `n/a` | Happens when `eff_n is None` |

## Charts

| Chart | Formula / Logic | Units / Notes |
| --- | --- | --- |
| `Vol Smile - 30D` | `smile_plot_data("ETH", 30) = smile("ETH", 30).smile_data(spot_ETH, r, n=35)` | ETH only; nearest matched expiry to `30` days |
| `Term Structure ATM IV` | `[(tag, atm_iv[tag] * 100) for discovered cached tags]` | ETH only; discrete expiry curve, not interpolated constant-maturity curve |
| Term fallback in UI | synthetic curve from current ETH ATM IV | Display-only fallback if live term data missing |

## Sorting And Filters

| Item | Formula / Logic |
| --- | --- |
| Filters | `ALL`, `ETH`, `BTC`, `Above`, `Below`, `Bracket` |
| Sort `Net $1k` | `(edge_1k is None, -edge_1k, days_to_exp, asset, contract)` |
| Sort `Expiry` | `(days_to_exp, -edge_1k, asset, contract)` |
| Status bar | `min edge {MIN_EDGE_CENTS}c · sort {sort_label} · showing {visible}/{total} · refresh {REFRESH_MS}s · {mode}` |

## Practical Notes

| Topic | What it means |
| --- | --- |
| Positive edge | Chosen side is favorable after execution and hedge cost |
| Negative edge | Chosen side is unfavorable; it does not mean the opposite side is automatically attractive |
| `30D` label | Means "nearest matched expiry around 30 days", not a true interpolated 30-day surface |
| `PASS` rows | Can still show a hypothetical `BUY` or `SELL` in the detail panel |
