"""
scanner.py — строит список Signal из feeds, крутится в фоновом треде
"""
from __future__ import annotations
import time, logging, threading
from datetime import datetime, timezone
from typing import Optional

from audit import CsvAuditLogger
from engine import Signal, compute_edge_cents, SVISmile, digital_call, digital_put
from feeds import _d2tag
import config

log = logging.getLogger("scanner")
audit = CsvAuditLogger(config.CSV_AUDIT_DIR, config.CSV_AUDIT_ENABLED)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _book_levels(levels, limit=5):
    return [
        {"price": round(lvl.price, 6), "cum_size": round(lvl.size, 2)}
        for lvl in (levels or [])[:limit]
    ]


class Scanner:
    def __init__(self, snapshot, deribit=None, polymarket=None, sim=None):
        self.snapshot    = snapshot
        self.deribit     = deribit
        self.polymarket  = polymarket
        self.sim         = sim
        self._use_sim    = sim is not None
        self._stop       = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True,
                         name="scanner").start()
        log.info("Scanner started (sim=%s)", self._use_sim)

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                signals, meta = self.scan()
                self.snapshot.update([s.__dict__ for s in signals], meta)
            except Exception:
                log.exception("scan error")
            time.sleep(max(0, config.REFRESH_MS / 1000 - (time.time() - t0)))

    def scan(self):
        return self._scan_sim() if self._use_sim else self._scan_live()

    # ── Sim ───────────────────────────────────────────────────

    def _scan_sim(self):
        sim = self.sim
        sim.poll()
        r, signals = config.RISK_FREE_RATE, []

        for asset in config.ASSETS:
            S = sim.spot(asset)
            for (label, kind, strike_info, days, base_mid) in sim.contracts(asset):
                T     = days / 365
                smile = sim.smile(asset, days)
                book  = sim.order_book(base_mid)
                iv    = sim.atm_iv(asset)

                ff, fs, sk, K, Kl, Kh = _fair(
                    asset, kind, strike_info, S, T, r, smile, iv)

                K_centre_sim = (Kl + Kh) / 2 if kind == "bracket" else (K or S)
                hedge_c_sim  = _hedge_cost(asset, days, S, K_centre_sim, sk,
                                           K_lo=Kl, K_hi=Kh)
                signals.append(_build(
                    asset=asset, label=label, kind=kind,
                    expiry_label=label.split("·")[-1].strip(),
                    days=days, book=book,
                    fair_flat=ff, fair_skew=fs, sigma_k=sk,
                    deribit_cost=hedge_c_sim,
                    K=K, K_lo=Kl, K_hi=Kh,
                ))

        meta = {a: {"spot": sim.spot(a), "atm_iv": sim.atm_iv(a),
                    "skew_rr": sim.skew_rr(a)}
                for a in config.ASSETS}
        meta["ts"] = time.strftime("%H:%M:%S")
        meta["smile_data"] = {a: sim.smile_plot_data(a, 30) for a in config.ASSETS}
        meta["term_data"]  = {a: sim.term_structure(a)      for a in config.ASSETS}
        return _sort(signals), meta

    # ── Live ──────────────────────────────────────────────────

    def _scan_live(self):
        scan_ts = _utc_now_iso()
        # 1. Refresh Deribit spots + smiles
        try:
            self.deribit.poll()
        except Exception as e:
            log.warning("Deribit poll: %s", e)

        # 2. Fetch Polymarket bracket markets (cached 60s)
        try:
            markets = self.polymarket.fetch_markets()
        except Exception as e:
            log.warning("Polymarket fetch: %s", e)
            markets = []

        r, signals = config.RISK_FREE_RATE, []
        signal_rows = []

        for mkt in markets:
            asset = mkt.get("asset", "")
            kind  = mkt.get("kind", "")
            days  = int(mkt.get("days_to_exp", 1))
            if asset not in config.ASSETS:
                continue

            S = self.deribit.spot(asset)
            if not S:
                continue

            T     = max(days, 1) / 365
            matched_tag = (self.deribit.matched_tag(asset, days)
                           if hasattr(self.deribit, "matched_tag")
                           else _d2tag(days))
            smile = self.deribit.smile(asset, days)
            iv    = self.deribit.atm_iv(asset, days)

            strike_info = (mkt["K"] if kind != "bracket"
                           else (mkt["K_lo"], mkt["K_hi"]))

            ff, fs, sk, K, Kl, Kh = _fair(
                asset, kind, strike_info, S, T, r, smile, iv)

            # ── Order book ───────────────────────────────────
            # Prefer live CLOB book; fall back to Gamma bid/ask
            token_id = mkt.get("token_id", "")
            book     = self.polymarket.order_book(token_id)
            book_source = "clob"

            if book is None:
                # Build a synthetic 1-level book from Gamma prices
                bid = mkt.get("poly_bid") or mkt.get("outcome_mid")
                ask = mkt.get("poly_ask") or mkt.get("outcome_mid")
                if bid is None and ask is None:
                    continue
                bid = bid or ask
                ask = ask or bid
                from engine import Level, OrderBook
                book = OrderBook(
                    bids=[Level(float(bid), 5_000)],
                    asks=[Level(float(ask), 5_000)],
                )
                book_source = "gamma_fallback"

            # Central strike for hedge cost (mid of bracket, or K)
            K_centre = (Kl + Kh) / 2 if kind == "bracket" else (K or S)
            hedge_c  = _hedge_cost(asset, days, S, K_centre, sk,
                                   deribit=self.deribit,
                                   K_lo=Kl, K_hi=Kh)

            label = mkt.get("question", "")[:45]
            signal = _build(
                asset=asset, label=label, kind=kind,
                expiry_label=mkt.get("expiry_label", ""),
                days=days, book=book,
                fair_flat=ff, fair_skew=fs, sigma_k=sk,
                deribit_cost=hedge_c,
                K=K, K_lo=Kl, K_hi=Kh,
                token_id=token_id,
            )
            signals.append(signal)
            signal_rows.append({
                "scan_ts_utc": scan_ts,
                "asset": asset,
                "contract": signal.contract,
                "kind": signal.kind,
                "expiry_label": signal.expiry_label,
                "days_to_exp": signal.days_to_exp,
                "matched_deribit_tag": matched_tag,
                "spot": S,
                "book_source": book_source,
                "token_id": token_id,
                "poly_bid": signal.poly_bid,
                "poly_ask": signal.poly_ask,
                "poly_mid": signal.poly_mid,
                "book_bids_top": _book_levels(book.bids),
                "book_asks_top": _book_levels(book.asks),
                "fair_flat": signal.fair_flat,
                "fair_skew": signal.fair_skew,
                "sigma_k": signal.sigma_k,
                "hedge_cost_cents": signal.deribit_cost,
                "direction": signal.direction,
                "confidence": signal.confidence,
                "K": signal.K,
                "K_lo": signal.K_lo,
                "K_hi": signal.K_hi,
                "edge_1k": signal.edge.get(1_000),
                "edge_10k": signal.edge.get(10_000),
                "edge_20k": signal.edge.get(20_000),
                "eff_1k": signal.eff_mid.get(1_000),
                "eff_10k": signal.eff_mid.get(10_000),
                "eff_20k": signal.eff_mid.get(20_000),
            })

        meta = {}
        for asset in config.ASSETS:
            S     = self.deribit.spot(asset) or 0
            iv    = self.deribit.atm_iv(asset, 30)
            smile = self.deribit.smile(asset, 30)
            # Approximate 25-delta risk reversal from SVI rho
            # RR25 ≈ -2 * rho * b / sqrt(a) (rough but directionally correct)
            # Simpler: use smile rho directly scaled to RR units
            skew  = round(smile.rho * 0.8, 2) if hasattr(smile, "rho") else -0.33
            meta[asset] = {"spot": S, "atm_iv": iv, "skew_rr": skew}
        meta["ts"] = time.strftime("%H:%M:%S")
        meta["smile_data"] = {a: self.deribit.smile_plot_data(a, 30)
                               for a in config.ASSETS}
        meta["term_data"]  = {a: self.deribit.term_structure(a)
                               for a in config.ASSETS}
        if signal_rows:
            audit.write_rows("scanner_signals", signal_rows, mode="replace")
        return _sort(signals), meta


# ── Pure helpers ──────────────────────────────────────────────

def _fair(asset, kind, strike_info, S, T, r, smile, atm_iv):
    if kind == "above":
        K = float(strike_info)
        return (digital_call(S, K, T, r, atm_iv),
                smile.digital_call_price(S, K, r),
                smile.iv_strike(S, K, r) * 100,
                K, None, None)
    elif kind == "below":
        K = float(strike_info)
        return (digital_put(S, K, T, r, atm_iv),
                smile.digital_put_price(S, K, r),
                smile.iv_strike(S, K, r) * 100,
                K, None, None)
    else:  # bracket
        Kl, Kh = float(strike_info[0]), float(strike_info[1])
        flat  = (digital_call(S, Kl, T, r, atm_iv) -
                 digital_call(S, Kh, T, r, atm_iv))
        return (flat,
                smile.bracket_price(S, Kl, Kh, r),
                smile.iv_strike(S, (Kl + Kh) / 2, r) * 100,
                None, Kl, Kh)


def _build(asset, label, kind, expiry_label, days, book,
           fair_flat, fair_skew, sigma_k, deribit_cost,
           K=None, K_lo=None, K_hi=None, token_id="") -> Signal:
    direction = "BUY" if fair_skew > book.mid else "SELL"
    side      = "buy" if direction == "BUY" else "sell"

    edge, eff_mid = {}, {}
    for n in config.NOTIONAL_SIZES:
        eff        = book.effective_price(side, float(n))
        eff_mid[n] = round(eff, 4) if eff is not None else None
        edge[n]    = compute_edge_cents(fair_skew, eff,
                                        deribit_cost, direction)

    net_1k = edge.get(1_000)
    if net_1k is None or net_1k < config.MIN_EDGE_CENTS:
        direction = "PASS"
        conf = 0.0
    else:
        conf = min(net_1k / 6.0, 1.0)

    return Signal(
        asset=asset, contract=label, kind=kind,
        expiry_label=expiry_label, days_to_exp=float(days),
        poly_bid=round(book.best_bid, 4),
        poly_ask=round(book.best_ask, 4),
        poly_mid=round(book.mid, 4),
        fair_flat=round(fair_flat, 4),
        fair_skew=round(fair_skew, 4),
        sigma_k=round(sigma_k, 1),
        edge=edge, eff_mid=eff_mid,
        deribit_cost=deribit_cost,
        direction=direction,
        confidence=round(conf, 3),
        K=K, K_lo=K_lo, K_hi=K_hi,
        token_id=token_id,
    )


def _sort(sigs):
    return sorted(sigs, key=lambda s: (
        s.direction == "PASS",
        -abs(s.edge.get(1_000) or 0),
    ))


def _hedge_cost(asset: str, days: int, S: float, K: float,
                sigma_K: float, deribit: object = None,
                K_lo: float = None, K_hi: float = None) -> float:
    """
    Real hedge cost in cents per $1 digital notional.

    We replicate the digital with a call spread C(K-ε/2) - C(K+ε/2).
    The entry cost is the bid-ask spread on each leg, measured in IV.

    cost_per_leg = (bid_ask_iv / 2) * vega_vanilla * 100  [cents]
    hedge_cost   = (cost_lo + cost_hi) / eps               [cents per $1]

    Args:
        asset    : "ETH" or "BTC"
        days     : days to expiry
        S        : spot price
        K        : central strike (K_lo+K_hi)/2 for brackets, K for above/below
        sigma_K  : IV at K as fraction (e.g. 0.68)
        deribit  : DeribitFeed instance for live IV spreads (None → use fallback)
    """
    import numpy as np
    from scipy.stats import norm

    # For brackets: natural epsilon = bracket_width/4, but no wider than config eps
    # This prevents vega blowup when bracket is narrow vs underlying price
    if K_lo is not None and K_hi is not None:
        bracket_width = K_hi - K_lo
        eps = min(config.CALL_SPREAD_EPS.get(asset, 50.0),
                  max(bracket_width / 4, 10.0))
    else:
        eps = config.CALL_SPREAD_EPS.get(asset, 50.0)
    T     = max(days, 1) / 365.0
    r     = config.RISK_FREE_RATE
    sigma = max(sigma_K / 100.0, 0.05)   # sigma_k stored as %, convert to fraction

    def vega_vanilla(strike: float) -> float:
        """Black-Scholes vega of a vanilla call."""
        if T < 1e-6 or strike <= 0:
            return 0.0
        d1 = (np.log(S / strike) + (r + 0.5 * sigma**2) * T) / (sigma * np.sqrt(T))
        return float(S * norm.pdf(d1) * np.sqrt(T))

    def single_digital_cost(centre: float) -> float:
        """Hedge cost for one digital at given centre strike."""
        leg_lo = centre - eps / 2
        leg_hi = centre + eps / 2
        v_lo   = vega_vanilla(leg_lo)
        v_hi   = vega_vanilla(leg_hi)
        if deribit is not None and hasattr(deribit, "iv_spread_at"):
            sp_lo = deribit.iv_spread_at(asset, days, leg_lo)
            sp_hi = deribit.iv_spread_at(asset, days, leg_hi)
        else:
            # Realistic Deribit IV bid-ask fallback (annualised vol pp):
            # ETH: 0.8pp, BTC: 0.3pp (BTC market makers tighter)
            default_sp = {"ETH": 0.008, "BTC": 0.003}.get(asset, 0.008)
            sp_lo = sp_hi = default_sp
        return ((sp_lo / 2) * v_lo + (sp_hi / 2) * v_hi) * 100 / eps

    if K_lo is not None and K_hi is not None:
        # Bracket: two digitals → two call spreads
        cost = single_digital_cost(K_lo) + single_digital_cost(K_hi)
    else:
        # Above or below: one digital → one call spread
        cost = single_digital_cost(K)

    # Sanity bounds: 0.05¢ – 20¢ per $1 notional
    # (long-dated ATM hedges can legitimately cost 5-15¢)
    return round(float(np.clip(cost, 0.001, 20.0)), 3)
