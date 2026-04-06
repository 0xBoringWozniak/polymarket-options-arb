import os
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── Deribit public REST ───────────────────────────────────────
# No auth needed for market data (spots, IVs, option chains)
DERIBIT_BASE_URL   = "https://www.deribit.com/api/v2"

# ── Polymarket public CLOB + Gamma ───────────────────────────
# No key needed for reading order books
POLY_CLOB_URL      = os.getenv("POLY_CLOB_URL",  "https://clob.polymarket.com")
POLY_GAMMA_URL     = os.getenv("POLY_GAMMA_URL", "https://gamma-api.polymarket.com")

# ── Assets & expiries ─────────────────────────────────────────
ASSETS             = ["ETH", "BTC"]
# Fallback Deribit expiry tags used only if live expiry discovery fails
DERIBIT_EXPIRIES   = ["25APR25", "27JUN25", "26SEP25", "26DEC25"]

# ── Strategy params ───────────────────────────────────────────
NOTIONAL_SIZES     = [1_000, 10_000, 20_000]   # USD
MIN_EDGE_CENTS     = float(os.getenv("MIN_EDGE_CENTS", "1.5"))
RISK_FREE_RATE     = 0.05
CALL_SPREAD_EPS    = {"ETH": 50.0, "BTC": 500.0}   # ε in USD; ~0.7% of BTC spot

# ── Dashboard ─────────────────────────────────────────────────
REFRESH_MS         = int(os.getenv("REFRESH_INTERVAL_MS", "180000"))
PORT               = int(os.getenv("PORT", "8050"))

# ── CSV audit logs ────────────────────────────────────────────
CSV_AUDIT_ENABLED  = os.getenv("CSV_AUDIT_ENABLED", "1").lower() not in {
    "0", "false", "no", "off"
}
CSV_AUDIT_DIR      = os.getenv(
    "CSV_AUDIT_DIR",
    os.path.join(os.path.dirname(__file__), "audit_logs"),
)
