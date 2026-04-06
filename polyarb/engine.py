"""
engine.py — Black-Scholes + vol smile + liquidity math

Ключевое исправление:
  SVISmile хранит параметры raw SVI в пространстве total variance w(k).
  w(k) = σ²·T  →  σ(k) = √(w(k)/T)
  
  Preset params должны храниться как σ_ATM (annualised vol), а НЕ как w.
  Конвертация: a_w = σ_ATM² · T  (зависит от T!)
  
  Поэтому from_preset(asset, T) теперь строит params правильно:
  масштабирует preset σ_ATM под конкретный T.
"""
from __future__ import annotations
import numpy as np
from scipy.stats import norm
from dataclasses import dataclass, field
from typing import Literal, Optional


# ── Black-Scholes primitives ──────────────────────────────────

def _d1d2(S, K, T, r, sigma):
    d1 = (np.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * np.sqrt(T))
    return d1, d1 - sigma * np.sqrt(T)

def bs_call(S, K, T, r, sigma) -> float:
    if T <= 1e-6: return float(max(S - K, 0.0))
    d1, d2 = _d1d2(S, K, T, r, sigma)
    return float(S * norm.cdf(d1) - K * np.exp(-r * T) * norm.cdf(d2))

def digital_call(S, K, T, r, sigma) -> float:
    """Cash-or-nothing call: $1 if S_T > K"""
    if T <= 1e-6: return 1.0 if S > K else 0.0
    _, d2 = _d1d2(S, K, T, r, sigma)
    return float(np.exp(-r * T) * norm.cdf(d2))

def digital_put(S, K, T, r, sigma) -> float:
    """Cash-or-nothing put: $1 if S_T < K"""
    return float(np.exp(-r * T) - digital_call(S, K, T, r, sigma))


# ── Vol smile ─────────────────────────────────────────────────

class SVISmile:
    """
    Raw SVI parameterisation in total-variance space.
    
    w(k) = a + b·[ρ(k−m) + √((k−m)²+sv²)]    where k = ln(K/F)
    σ(k) = √(w(k) / T)
    
    IMPORTANT: a, b are in total-variance units (dimensionless, ~σ²·T).
    For T=30D=0.0822yr and σ_ATM=65%: a ≈ 0.65²·0.0822 ≈ 0.0347
    
    from_preset() takes σ_ATM (annualised, as fraction) and converts correctly.
    """

    # ATM implied vols as fractions (e.g. 0.65 = 65%)
    # These are CORRECT annualised vols, not total variance
    PRESET_VOLS = {
        "ETH": dict(sigma_atm=0.680, rho=-0.35, m=0.04, sv=0.32, b_ratio=0.45),
        "BTC": dict(sigma_atm=0.610, rho=-0.28, m=0.03, sv=0.28, b_ratio=0.40),
    }

    def __init__(self, T: float, sigma_atm: float,
                 a: float, b: float, rho: float, m: float, sv: float):
        """
        T         : time to expiry in years
        sigma_atm : ATM implied vol (annualised fraction, e.g. 0.65)
        a, b      : SVI total-variance params (in w-space, already scaled by T)
        rho, m, sv: shape params
        """
        self.T         = max(T, 1e-8)
        self.sigma_atm = sigma_atm
        self.a, self.b = a, b
        self.rho, self.m, self.sv = rho, m, sv

    @classmethod
    def from_atm_vol(cls, asset: str, T: float,
                     sigma_atm: float) -> "SVISmile":
        """
        Build smile from a single ATM vol + shape params from preset.
        This is the correct fallback when Deribit chain isn't available.
        
        w_ATM = sigma_atm² · T
        a = w_ATM · (1 - b_ratio)   (ATM level minus wing contribution)
        b = w_ATM · b_ratio / sv    (slope, normalised)
        """
        preset = cls.PRESET_VOLS.get(asset, cls.PRESET_VOLS["ETH"])
        w_atm  = sigma_atm**2 * T

        # SVI at k=0 (ATM): w(0) = a + b·[ρ(0-m) + √(m²+sv²)]
        # We want w(0) = w_atm, with shape from preset
        rho = preset["rho"]
        m   = preset["m"]
        sv  = preset["sv"]
        br  = preset["b_ratio"]

        # wing term at ATM (k=0)
        wing_at_atm = rho * (0 - m) + np.sqrt(m**2 + sv**2)

        # choose b such that b_ratio of w_atm comes from wings
        # w_atm = a + b * wing_at_atm
        # b = (w_atm * br) / wing_at_atm
        b = (w_atm * br) / max(wing_at_atm, 1e-8)
        a = max(w_atm - b * wing_at_atm, 1e-10)

        return cls(T, sigma_atm, a=a, b=b, rho=rho, m=m, sv=sv)

    @classmethod
    def from_preset(cls, asset: str, T: float) -> "SVISmile":
        """Fallback: use hardcoded ATM vol with correct T scaling."""
        sigma_atm = cls.PRESET_VOLS.get(asset, cls.PRESET_VOLS["ETH"])["sigma_atm"]
        return cls.from_atm_vol(asset, T, sigma_atm)

    @classmethod
    def calibrate(cls, T: float, strikes: list[float], ivs: list[float],
                  F: float, asset: str = "ETH") -> "SVISmile":
        """
        Fit SVI to (strike, annualised_iv) pairs from Deribit.
        ivs are annualised fractions (e.g. 0.685 for 68.5%).
        """
        from scipy.optimize import minimize

        k_arr = np.log(np.array(strikes) / F)
        w_mkt = (np.array(ivs) ** 2) * T    # total variance

        def loss(p):
            a, b, rho, m, sv = p
            if b <= 0 or abs(rho) >= 0.999 or sv <= 0 or a <= 0:
                return 1e8
            w = a + b * (rho * (k_arr - m) + np.sqrt((k_arr - m)**2 + sv**2))
            if np.any(w <= 0):
                return 1e8
            return float(np.sum((w - w_mkt)**2))

        # Initial guess: build from ATM vol
        sigma_atm_est = float(np.interp(0.0, k_arr, ivs))
        w0 = sigma_atm_est**2 * T

        # SVI wing at k=0 with default shape
        rho0, m0, sv0 = -0.30, 0.04, 0.30
        wing0 = rho0 * (0 - m0) + np.sqrt(m0**2 + sv0**2)
        b0    = w0 * 0.4 / max(wing0, 1e-8)
        a0    = max(w0 - b0 * wing0, 1e-10)

        x0     = [a0, b0, rho0, m0, sv0]
        bounds = [(1e-8, w0*5), (1e-8, w0*10),
                  (-0.999, 0.999), (-1.5, 1.5), (1e-4, 2)]

        try:
            res = minimize(loss, x0, bounds=bounds, method="L-BFGS-B",
                           options={"maxiter": 500, "ftol": 1e-14})
            if res.fun < 1e-6:
                a, b, rho, m, sv = res.x
                # Verify σ_ATM from calibrated params
                w_atm_cal = a + b*(rho*(0-m) + np.sqrt(m**2+sv**2))
                sigma_atm_cal = float(np.sqrt(max(w_atm_cal, 1e-10) / T))
                return cls(T, sigma_atm_cal, a=a, b=b, rho=rho, m=m, sv=sv)
        except Exception:
            pass

        return cls.from_preset(asset, T)

    # ── Vol queries ───────────────────────────────────────────

    def total_var(self, k: float) -> float:
        """w(k) — total variance at log-moneyness k."""
        return max(
            self.a + self.b * (
                self.rho * (k - self.m) +
                np.sqrt((k - self.m)**2 + self.sv**2)
            ), 1e-10
        )

    def iv(self, k: float) -> float:
        """Annualised implied vol at log-moneyness k."""
        return float(np.sqrt(self.total_var(k) / self.T))

    def iv_strike(self, S: float, K: float, r: float) -> float:
        """Annualised implied vol at strike K."""
        F = S * np.exp(r * self.T)
        return self.iv(np.log(K / F))

    # ── Digital pricers ───────────────────────────────────────

    def digital_call_price(self, S, K, r):
        return digital_call(S, K, self.T, r, self.iv_strike(S, K, r))

    def digital_put_price(self, S, K, r):
        return digital_put(S, K, self.T, r, self.iv_strike(S, K, r))

    def bracket_price(self, S, K_lo, K_hi, r):
        return (self.digital_call_price(S, K_lo, r)
                - self.digital_call_price(S, K_hi, r))

    def smile_data(self, S, r, n=30):
        F  = S * np.exp(r * self.T)
        ks = np.linspace(-1.2, 0.8, n)
        return ([float(F * np.exp(k)) for k in ks],
                [self.iv(k) * 100 for k in ks])


# ── Order book ────────────────────────────────────────────────

@dataclass
class Level:
    price: float
    size:  float   # cumulative USD face


@dataclass
class OrderBook:
    bids: list[Level]   # descending price
    asks: list[Level]   # ascending price

    @property
    def best_bid(self): return self.bids[0].price if self.bids else 0.0
    @property
    def best_ask(self): return self.asks[0].price if self.asks else 1.0
    @property
    def mid(self):      return (self.best_bid + self.best_ask) / 2
    @property
    def spread(self):   return self.best_ask - self.best_bid

    def effective_price(self, side: Literal["buy","sell"],
                        notional_usd: float) -> Optional[float]:
        levels = self.asks if side == "buy" else self.bids
        filled, total_cost = 0.0, 0.0
        for lvl in levels:
            if filled >= notional_usd: break
            take = min(lvl.size, notional_usd - filled)
            total_cost += take * lvl.price
            filled += take
        if filled < notional_usd * 0.999:
            return None
        return total_cost / filled

    def depth_usd(self, side: Literal["buy","sell"]) -> float:
        levels = self.asks if side == "buy" else self.bids
        return sum(l.size for l in levels)


# ── Signal ────────────────────────────────────────────────────

@dataclass
class Signal:
    asset:        str
    contract:     str
    kind:         str
    expiry_label: str
    days_to_exp:  float
    poly_bid:     float
    poly_ask:     float
    poly_mid:     float
    fair_flat:    float
    fair_skew:    float
    sigma_k:      float    # in % e.g. 68.5
    edge:         dict = field(default_factory=dict)
    eff_mid:      dict = field(default_factory=dict)
    deribit_cost: float = 0.0
    direction:    str   = "PASS"
    confidence:   float = 0.0
    K:    Optional[float] = None
    K_lo: Optional[float] = None
    K_hi: Optional[float] = None
    token_id: str = ""


# ── Edge ─────────────────────────────────────────────────────

def compute_edge_cents(fair: float, eff_price: Optional[float],
                       deribit_cost_cents: float,
                       direction: str) -> Optional[float]:
    if eff_price is None:
        return None
    gross = (fair - eff_price) * 100 if direction == "BUY" else (eff_price - fair) * 100
    return round(gross - deribit_cost_cents, 2)