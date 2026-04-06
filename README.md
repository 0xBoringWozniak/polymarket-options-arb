# Polymarket Arb Scanner

Live dashboard for ETH/BTC binary contract arbitrage vs Deribit options.

## Quick start

```bash
pip install -r requirements.txt
cd polyarb

# Sim mode (no API keys needed)
python app.py

# Live mode (real Deribit WS + Polymarket CLOB)
python app.py --live
```

Open **http://localhost:8050**

## Docker

Run the service in live mode:

```bash
docker compose up --build
```

Open **http://localhost:8050**

Notes:
- the default container command is `python app.py --live`
- audit CSVs are persisted to local `./polyarb/audit_logs`
- if you want sim mode instead:

```bash
docker compose run --rm --service-ports arb-scanner python app.py
```

---

## API keys

Edit `.env`:

```
# Deribit — public market data needs NO key.
# Only fill in if you want to see your positions/PnL later:
DERIBIT_CLIENT_ID=your_id
DERIBIT_CLIENT_SECRET=your_secret

# Polymarket — reading order books needs NO key.
# L2 key only needed for placing orders (not used here).
```

---

## What it shows

| Column | Source | How computed |
|--------|--------|--------------|
| Poly bid/ask | Polymarket CLOB API `/book` | Best bid + ask from order book |
| Fair flat | Deribit index + ATM IV | `e^(-rT)·N(d2)` with σ = ATM IV |
| Fair +skew | Deribit option chain | `e^(-rT)·N(d2)` with σ = SVI smile at K |
| Edge $1k | Poly book VWAP | `fair_skew − vwap_fill($1k) − hedge_cost` |
| Edge $10k | Poly book VWAP | Same, fills deeper into book |
| Edge $20k | Poly book VWAP | Same; None if book too thin |
| σ_K | SVI calibration | `√(w(ln K/F) / T)` |

---

In live mode the app now auto-discovers current Deribit option expiries.
`config.DERIBIT_EXPIRIES` is kept only as a fallback if Deribit expiry discovery fails.

---

## Architecture

```
feeds.py        ← DeribitFeed (WebSocket), PolymarketFeed (REST), SimFeed
engine.py       ← BS, SVI, OrderBook, Signal, edge math
scanner.py      ← Scanner (background thread), builds Signal list
app.py          ← Dash UI, polls MarketSnapshot every REFRESH_MS
config.py / .env← all tunable params
```

---

## Switching to live data

The code is already written for real APIs.
`python app.py --live` will:
1. Query Deribit public market data and auto-discover current option expiries
2. Load spot, smile and IV spread data for those live expiries
3. Poll `https://gamma-api.polymarket.com/markets` every 60s for active ETH/BTC markets
4. Fetch order books from `https://clob.polymarket.com/book?token_id=...` per signal

No auth required for any of this — Deribit public WS and Polymarket public CLOB both work without keys.

## CSV audit logs

When `CSV_AUDIT_ENABLED=1` (default), live mode keeps a compact set of CSV files under
`polyarb/audit_logs/`.

Files:
- `requests.csv` appends all Deribit and Polymarket HTTP requests
- `deribit_snapshot.csv` is replaced on each Deribit poll
- `polymarket_snapshot.csv` is replaced on each Polymarket market refresh
- `scanner_signals.csv` is replaced on each scan cycle

Use `CSV_AUDIT_DIR` to change the output directory or `CSV_AUDIT_ENABLED=0` to disable it.
