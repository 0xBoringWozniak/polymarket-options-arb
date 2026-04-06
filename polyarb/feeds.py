"""
feeds.py — market data layer (final working version)

PolymarketFeed:
  Polymarket создаёт ежедневные neg-risk bracket events по шаблону:
    /event/bitcoin-price-on-{month}-{day}
    /event/ethereum-price-on-{month}-{day}

  API: GET https://gamma-api.polymarket.com/events?slug={slug}
  Ответ содержит event с полем markets[] — список bracket контрактов.

  Мы генерируем slugs на ближайшие N дней и фетчим только активные события.
  Каждый дочерний market — bracket типа "price between X and Y".
"""
from __future__ import annotations

import re, time, logging, threading
from datetime import datetime, timezone, timedelta, date
from typing import Optional
import json

import numpy as np
import requests

from audit import CsvAuditLogger
from engine import SVISmile, OrderBook, Level
import config

log = logging.getLogger("feeds")
audit = CsvAuditLogger(config.CSV_AUDIT_DIR, config.CSV_AUDIT_ENABLED)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _result_len(value) -> int | str:
    try:
        return len(value)
    except Exception:
        return ""


def _parse_tag_dt(tag: str) -> Optional[datetime]:
    try:
        return datetime.strptime(tag.upper(), "%d%b%y")
    except ValueError:
        return None


def _instrument_tag(instrument_name: str) -> str:
    parts = instrument_name.split("-")
    if len(parts) < 4:
        return ""
    return parts[1].upper()


# ══════════════════════════════════════════════════════════════
#  Slug generation helpers
# ══════════════════════════════════════════════════════════════

def _event_slugs(days_ahead: int = 14) -> list[tuple[str, str, date]]:
    """
    Generate (asset, slug, date) tuples for the next N days.
    Pattern: bitcoin-price-on-april-6, ethereum-price-on-april-6
    """
    today = datetime.now(timezone.utc).date()
    slugs = []
    for delta in range(0, days_ahead + 1):
        d = today + timedelta(days=delta)
        # month name lowercase, day without leading zero
        month = d.strftime("%B").lower()   # "april"
        day   = str(d.day)                 # "6" not "06"
        for asset, prefix in [("BTC", "bitcoin"), ("ETH", "ethereum")]:
            slug = f"{prefix}-price-on-{month}-{day}"
            slugs.append((asset, slug, d))
    return slugs


# ══════════════════════════════════════════════════════════════
#  Deribit public REST  (unchanged)
# ══════════════════════════════════════════════════════════════

class DeribitFeed:
    BASE = "https://www.deribit.com/api/v2"

    def __init__(self):
        self._s = requests.Session()
        self._s.headers.update({"User-Agent": "polyarb/1.0"})
        self._spots:     dict = {}
        self._smiles:    dict = {}
        self._atm_iv:    dict = {}
        self._iv_spreads:dict = {}   # key → {strike: iv_spread}
        self._expiry_tags: dict = {} # asset → [expiry_tag, ...]
        self._lock = threading.Lock()

    def _get(self, method, params={}):
        requested_at = _utc_now_iso()
        try:
            r = self._s.get(f"{self.BASE}/{method}", params=params, timeout=8)
            r.raise_for_status()
            d = r.json()
            if "error" in d:
                raise RuntimeError(d["error"])
            result = d["result"]
            audit.write_row("requests", {
                "requested_at_utc": requested_at,
                "source": "deribit",
                "method": method,
                "params": params,
                "status": "ok",
                "result_len": _result_len(result),
            }, mode="append")
            return result
        except Exception as exc:
            audit.write_row("requests", {
                "requested_at_utc": requested_at,
                "source": "deribit",
                "method": method,
                "params": params,
                "status": "error",
                "error": str(exc),
            }, mode="append")
            raise

    def _option_instruments(self, asset: str) -> list[dict]:
        return self._get("public/get_instruments",
                         {"currency": asset, "kind": "option", "expired": "false"})

    def _discover_expiry_tags_from_names(self, asset: str, names: list[str],
                                         fallback_ts: Optional[int] = None
                                         ) -> tuple[list[str], list[dict]]:
        expiries = {}
        counts = {}
        for name in names:
            parts = name.split("-")
            if len(parts) < 4:
                continue
            tag = parts[1].upper()
            dt = _parse_tag_dt(tag)
            if dt is None:
                continue
            ts = int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)
            if fallback_ts is not None:
                ts = max(ts, fallback_ts)
            expiries[tag] = min(ts, expiries.get(tag, ts))
            counts[tag] = counts.get(tag, 0) + 1
        tags = [tag for tag, _ in sorted(expiries.items(), key=lambda item: item[1])]
        with self._lock:
            self._expiry_tags[asset] = tags
        return tags, [{
            "logged_at_utc": _utc_now_iso(),
            "row_type": "expiry",
            "asset": asset,
            "expiry_tag": tag,
            "expiration_timestamp": expiries[tag],
            "expiration_iso": datetime.fromtimestamp(
                expiries[tag] / 1000, tz=timezone.utc
            ).isoformat(),
            "instrument_count": counts.get(tag, 0),
            "status": "discovered",
        } for tag in tags]

    def _discover_expiry_tags(self, asset: str, instrs: Optional[list[dict]] = None
                              ) -> tuple[list[str], list[dict]]:
        instrs = instrs if instrs is not None else self._option_instruments(asset)
        rows = []
        expiries = {}
        counts = {}
        for inst in instrs:
            name = inst.get("instrument_name", "")
            tag = _instrument_tag(name)
            if not tag:
                continue
            ts  = inst.get("expiration_timestamp")
            if ts is None:
                continue
            expiries[tag] = min(ts, expiries.get(tag, ts))
            counts[tag] = counts.get(tag, 0) + 1
        tags = [tag for tag, _ in sorted(expiries.items(), key=lambda item: item[1])]
        with self._lock:
            self._expiry_tags[asset] = tags
        for tag in tags:
            rows.append({
                "logged_at_utc": _utc_now_iso(),
                "row_type": "expiry",
                "asset": asset,
                "expiry_tag": tag,
                "expiration_timestamp": expiries[tag],
                "expiration_iso": datetime.fromtimestamp(
                    expiries[tag] / 1000, tz=timezone.utc
                ).isoformat(),
                "instrument_count": counts.get(tag, 0),
                "status": "discovered",
            })
        return tags, rows

    def expiry_tags(self, asset: str) -> list[str]:
        with self._lock:
            tags = list(self._expiry_tags.get(asset, []))
        return tags or list(config.DERIBIT_EXPIRIES)

    def _tag_for_days(self, asset: str, days: int) -> str:
        return _d2tag(days, self.expiry_tags(asset))

    def matched_tag(self, asset: str, days: int) -> str:
        return self._tag_for_days(asset, days)

    def poll(self):
        snapshot_rows = []
        for asset in config.ASSETS:
            try:
                spot = self._refresh_spot(asset)
                snapshot_rows.append({
                    "logged_at_utc": _utc_now_iso(),
                    "row_type": "spot",
                    "asset": asset,
                    "index_price": spot,
                })
            except Exception as e:
                log.warning("Deribit spot %s: %s", asset, e)
            try:
                sums = self._get("public/get_book_summary_by_currency",
                                 {"currency": asset, "kind": "option"})
            except Exception as e:
                log.warning("Deribit summaries %s: %s", asset, e)
                sums = None
            try:
                instrs = self._option_instruments(asset)
                tags, expiry_rows = self._discover_expiry_tags(asset, instrs)
                snapshot_rows.extend(expiry_rows)
            except Exception as e:
                log.warning("Deribit expiries %s: %s", asset, e)
                instrs = None
                if sums:
                    tags, expiry_rows = self._discover_expiry_tags_from_names(
                        asset,
                        [s.get("instrument_name", "") for s in sums
                         if s.get("instrument_name", "").endswith("-C")],
                    )
                    for row in expiry_rows:
                        row["status"] = "discovered_from_summary"
                    snapshot_rows.extend(expiry_rows)
                else:
                    tags   = self.expiry_tags(asset)
                    snapshot_rows.extend([{
                        "logged_at_utc": _utc_now_iso(),
                        "row_type": "expiry",
                        "asset": asset,
                        "expiry_tag": tag,
                        "status": "fallback_from_config",
                        "error": str(e),
                    } for tag in tags])
            for tag in tags:
                try:
                    snapshot_rows.extend(
                        self._refresh_chain(asset, tag, instrs=instrs, summaries=sums)
                    )
                except Exception as e:
                    log.debug("Deribit chain %s/%s: %s", asset, tag, e)
        if snapshot_rows:
            audit.write_rows("deribit_snapshot", snapshot_rows, mode="replace")

    def _refresh_spot(self, asset):
        res = self._get("public/get_index_price",
                        {"index_name": f"{asset.lower()}_usd"})
        with self._lock:
            self._spots[asset] = float(res["index_price"])
        return float(res["index_price"])

    def _refresh_chain(self, asset, tag, instrs: Optional[list[dict]] = None,
                       summaries: Optional[list[dict]] = None):
        logged_at = _utc_now_iso()
        instrs = instrs if instrs is not None else self._option_instruments(asset)
        calls = []
        tag_upper = tag.upper()
        if instrs is not None:
            calls = [i for i in instrs
                     if _instrument_tag(i["instrument_name"]) == tag_upper
                     and i["instrument_name"].endswith("-C")]
        if not calls and summaries:
            tag_dt = _parse_tag_dt(tag)
            exp_ts = (int(tag_dt.replace(tzinfo=timezone.utc).timestamp() * 1000)
                      if tag_dt is not None else 0)
            for s in summaries:
                nm = s.get("instrument_name", "")
                if _instrument_tag(nm) != tag_upper or not nm.endswith("-C"):
                    continue
                try:
                    strike = float(nm.split("-")[2])
                except Exception:
                    continue
                calls.append({
                    "instrument_name": nm,
                    "strike": strike,
                    "expiration_timestamp": exp_ts,
                })
        if not calls:
            return [{
                "logged_at_utc": logged_at,
                "row_type": "chain",
                "asset": asset,
                "expiry_tag": tag,
                "status": "no_calls",
            }]

        sums = summaries
        if sums is None:
            try:
                sums = self._get("public/get_book_summary_by_currency",
                                 {"currency": asset, "kind": "option"})
            except Exception:
                sums = []
        iv_map = {s["instrument_name"]: s for s in sums
                  if _instrument_tag(s.get("instrument_name", "")) == tag_upper
                  and s.get("instrument_name", "").endswith("-C")}

        rows = []
        chain_rows = []
        for i in calls:
            nm     = i["instrument_name"]
            strike = float(i["strike"])
            exp_ts = i.get("expiration_timestamp")
            T = max((i.get("expiration_timestamp", 0) / 1000 - time.time())
                    / (365 * 86400), 1 / 365)
            source = ""
            if nm in iv_map:
                rec     = iv_map[nm]
                mark_iv = float(rec.get("mark_iv", 0) or 0) / 100
                bid_iv  = float(rec.get("bid_iv",  0) or 0) / 100
                ask_iv  = float(rec.get("ask_iv",  0) or 0) / 100
                source  = "summary"
                if bid_iv <= 0 or ask_iv <= 0:
                    try:
                        rec     = self._get("public/ticker", {"instrument_name": nm})
                        mark_iv = float(rec.get("mark_iv", mark_iv * 100) or 0) / 100
                        bid_iv  = float(rec.get("bid_iv",  0) or 0) / 100
                        ask_iv  = float(rec.get("ask_iv",  0) or 0) / 100
                        source  = "summary+ticker"
                    except Exception:
                        pass
            else:
                try:
                    rec     = self._get("public/ticker", {"instrument_name": nm})
                    mark_iv = float(rec.get("mark_iv", 0) or 0) / 100
                    bid_iv  = float(rec.get("bid_iv",  0) or 0) / 100
                    ask_iv  = float(rec.get("ask_iv",  0) or 0) / 100
                    source  = "ticker"
                except Exception:
                    chain_rows.append({
                        "logged_at_utc": logged_at,
                        "row_type": "chain",
                        "asset": asset,
                        "expiry_tag": tag,
                        "instrument_name": nm,
                        "strike": strike,
                        "expiration_timestamp": exp_ts,
                        "expiration_iso": (
                            datetime.fromtimestamp(exp_ts / 1000, tz=timezone.utc).isoformat()
                            if exp_ts else ""
                        ),
                        "T_yr": T,
                        "source": "ticker",
                        "status": "ticker_error",
                    })
                    continue
            iv_spread = (ask_iv - bid_iv) if (ask_iv > bid_iv > 0) else 0.02
            status = "used" if mark_iv > 0.05 else "filtered_low_iv"
            chain_rows.append({
                "logged_at_utc": logged_at,
                "row_type": "chain",
                "asset": asset,
                "expiry_tag": tag,
                "instrument_name": nm,
                "strike": strike,
                "expiration_timestamp": exp_ts,
                "expiration_iso": (
                    datetime.fromtimestamp(exp_ts / 1000, tz=timezone.utc).isoformat()
                    if exp_ts else ""
                ),
                "T_yr": T,
                "mark_iv": mark_iv,
                "bid_iv": bid_iv,
                "ask_iv": ask_iv,
                "iv_spread": iv_spread,
                "source": source,
                "status": status,
            })
            if mark_iv > 0.05:
                rows.append({"strike": strike, "mark_iv": mark_iv,
                             "iv_spread": iv_spread, "T_yr": T})

        if not rows:
            return chain_rows

        T_yr = rows[0]["T_yr"]
        S    = self._spots.get(asset, 1) or 1
        F    = S * np.exp(config.RISK_FREE_RATE * T_yr)
        atm  = min(rows, key=lambda x: abs(x["strike"] - S))["mark_iv"]

        try:
            smile = SVISmile.calibrate(T_yr,
                                       [r["strike"]  for r in rows],
                                       [r["mark_iv"] for r in rows],
                                       F, asset=asset)
            # Sanity check: ATM vol should be in 10-300% range
            iv_check = smile.iv(0.0)
            if iv_check < 0.10 or iv_check > 3.0:
                raise ValueError(f"SVI ATM vol out of range: {iv_check:.1%}")
        except Exception as e:
            import logging; logging.getLogger("feeds").debug("SVI calib: %s", e)
            smile = SVISmile.from_atm_vol(asset, T_yr, atm)

        # Build strike → iv_spread map for hedge cost calculation
        iv_spread_map = {r["strike"]: r["iv_spread"] for r in rows}

        key = f"{asset}-{tag}"
        with self._lock:
            self._smiles[key]      = smile
            self._atm_iv[key]      = atm
            self._iv_spreads[key]  = iv_spread_map
        return chain_rows

    def spot(self, asset):
        with self._lock: return self._spots.get(asset)

    def smile(self, asset, days):
        tag = self._tag_for_days(asset, days)
        with self._lock:
            s   = self._smiles.get(f"{asset}-{tag}")
            atm = self._atm_iv.get(f"{asset}-{tag}", 0.68)
        if s is not None:
            return s
        # Fallback: use cached ATM vol if available, else default
        return SVISmile.from_atm_vol(asset, max(days, 1) / 365, atm)

    def atm_iv(self, asset, days):
        tag = self._tag_for_days(asset, days)
        with self._lock:
            return self._atm_iv.get(f"{asset}-{tag}", 0.68)

    def smile_plot_data(self, asset, days):
        return self.smile(asset, days).smile_data(
            self.spot(asset) or 3000, config.RISK_FREE_RATE, n=35)

    def term_structure(self, asset):
        tags = self.expiry_tags(asset)
        with self._lock:
            return [(t, self._atm_iv[f"{asset}-{t}"] * 100)
                    for t in tags
                    if f"{asset}-{t}" in self._atm_iv]

    def iv_spread_at(self, asset: str, days: int, K: float) -> float:
        """
        Return IV bid-ask spread (as fraction) at strike K.
        Used for real hedge cost computation.
        Falls back to 0.02 (2 pp) if not available.
        """
        tag = self._tag_for_days(asset, days)
        with self._lock:
            spread_map = self._iv_spreads.get(f"{asset}-{tag}", {})
        if not spread_map:
            return 0.02
        # Find nearest cached strike
        nearest = min(spread_map.keys(), key=lambda s: abs(s - K))
        raw = spread_map[nearest]
        # Sanity: IV spread should be between 0.5pp and 10pp
        return float(np.clip(raw, 0.005, 0.10))

    def is_ready(self):
        with self._lock: return bool(self._spots)


# ══════════════════════════════════════════════════════════════
#  Polymarket feed — neg-risk bracket events
# ══════════════════════════════════════════════════════════════

class PolymarketFeed:
    """
    Fetches daily BTC/ETH price bracket events from Polymarket.

    Events follow the pattern:
      GET /events?slug=bitcoin-price-on-april-6
    Each event contains 11 bracket markets covering the price range.

    We generate slugs for the next DAYS_AHEAD days and fetch
    all active ones. Cache TTL = 60s (events don't change often).
    """

    GAMMA    = "https://gamma-api.polymarket.com"
    CLOB     = "https://clob.polymarket.com"
    DAYS_AHEAD  = 14
    CACHE_TTL   = 60

    def __init__(self):
        self._s = requests.Session()
        self._s.headers.update({"User-Agent": "polyarb/1.0"})
        self._markets: list[dict] = []
        self._cache_ts: float     = 0.0
        self._lock = threading.Lock()

    def _get(self, url, params={}):
        requested_at = _utc_now_iso()
        try:
            r = self._s.get(url, params=params, timeout=8)
            r.raise_for_status()
            result = r.json()
            audit.write_row("requests", {
                "requested_at_utc": requested_at,
                "source": "polymarket",
                "url": url,
                "params": params,
                "status": "ok",
                "result_len": _result_len(result),
            }, mode="append")
            return result
        except Exception as exc:
            audit.write_row("requests", {
                "requested_at_utc": requested_at,
                "source": "polymarket",
                "url": url,
                "params": params,
                "status": "error",
                "error": str(exc),
            }, mode="append")
            raise

    # ── Market discovery ──────────────────────────────────────

    def fetch_markets(self, force: bool = False) -> list[dict]:
        """
        Returns list of parsed bracket market dicts.
        Each dict has: asset, kind, K_lo, K_hi, days_to_exp,
                       token_id, expiry_label, question,
                       poly_bid, poly_ask (from bestBid/bestAsk)
        """
        now = time.time()
        with self._lock:
            if not force and now - self._cache_ts < self.CACHE_TTL:
                return list(self._markets)

        markets = []
        slugs   = _event_slugs(self.DAYS_AHEAD)
        fetched = 0
        snapshot_rows = []
        logged_at = _utc_now_iso()

        for asset, slug, event_date in slugs:
            try:
                data  = self._get(f"{self.GAMMA}/events",
                                  {"slug": slug})
                items = data if isinstance(data, list) else [data]
                for ev in items:
                    if not isinstance(ev, dict) or not ev.get("id"):
                        continue
                    parsed = _parse_event(ev, asset, event_date)
                    snapshot_rows.append({
                        "logged_at_utc": logged_at,
                        "row_type": "event",
                        "asset": asset,
                        "slug": slug,
                        "event_date": event_date.isoformat(),
                        "event_id": ev.get("id"),
                        "event_title": ev.get("title"),
                        "active": ev.get("active"),
                        "closed": ev.get("closed"),
                        "archived": ev.get("archived"),
                        "raw_markets": len(ev.get("markets", [])),
                        "parsed_markets": len(parsed),
                    })
                    if ev.get("closed") or ev.get("archived"):
                        continue
                    if not ev.get("active"):
                        continue
                    markets.extend(parsed)
                    fetched += 1
            except requests.HTTPError as e:
                if e.response.status_code == 404:
                    pass   # event doesn't exist yet, normal
                else:
                    log.debug("event fetch %s: %s", slug, e)
            except Exception as e:
                log.debug("event fetch %s: %s", slug, e)

        log.info("Polymarket: %d bracket markets from %d events "
                 "(checked %d slugs)",
                 len(markets), fetched, len(slugs))

        with self._lock:
            self._markets  = markets
            self._cache_ts = time.time()

        snapshot_rows.extend([{
            "logged_at_utc": logged_at,
            "row_type": "market",
            **m,
        } for m in markets])
        if snapshot_rows:
            audit.write_rows("polymarket_snapshot", snapshot_rows, mode="replace")

        return markets

    # ── Order book ────────────────────────────────────────────

    def order_book(self, token_id: str) -> Optional[OrderBook]:
        """Public CLOB endpoint — no auth required."""
        if not token_id:
            return None
        try:
            data     = self._get(f"{self.CLOB}/book",
                                 {"token_id": token_id})
            raw_bids = sorted(data.get("bids", []),
                              key=lambda x: -float(x["price"]))
            raw_asks = sorted(data.get("asks", []),
                              key=lambda x:  float(x["price"]))
            return OrderBook(bids=_cum(raw_bids), asks=_cum(raw_asks))
        except Exception as e:
            log.debug("book %s…: %s", token_id[:12], e)
            return None


# ── Event / market parsers ────────────────────────────────────

def _parse_event(ev: dict, asset: str, event_date: date) -> list[dict]:
    """
    Parse one Polymarket neg-risk event into a list of bracket market dicts.
    Each child market is one price bracket.
    """
    today    = datetime.now(timezone.utc).date()
    days     = max((event_date - today).days, 0)
    exp_lbl  = event_date.strftime("%b %-d")   # "Apr 6"

    results = []
    for m in ev.get("markets", []):
        if m.get("closed") or m.get("archived"):
            continue
        if not m.get("active", True):
            continue

        q = m.get("question", "")

        # Parse bracket bounds from question text
        parsed_bracket = _parse_bracket_question(q, asset)
        if parsed_bracket is None:
            continue

        kind, K, K_lo, K_hi = parsed_bracket

        # Token ID — YES token is index 0
        tids_raw = m.get("clobTokenIds", "[]")
        if isinstance(tids_raw, str):
            try:
                tids = json.loads(tids_raw)
            except Exception:
                tids = []
        else:
            tids = tids_raw or []
        token_id = str(tids[0]) if tids else ""
        if not token_id:
            continue

        # Best bid/ask directly from Gamma (saves one CLOB call)
        poly_bid = _safe_float(m.get("bestBid"))
        poly_ask = _safe_float(m.get("bestAsk"))

        # outcomePrices[0] = YES price (mid approximation if no bid/ask)
        outcome_prices = m.get("outcomePrices", "[]")
        if isinstance(outcome_prices, str):
            try:
                outcome_prices = json.loads(outcome_prices)
            except Exception:
                outcome_prices = []
        outcome_mid = _safe_float(outcome_prices[0]) if outcome_prices else None

        results.append(dict(
            asset       = asset,
            question    = q,
            kind        = kind,
            K           = K,
            K_lo        = K_lo,
            K_hi        = K_hi,
            days_to_exp = days,
            expiry_label= exp_lbl,
            token_id    = token_id,
            poly_bid    = poly_bid,
            poly_ask    = poly_ask,
            outcome_mid = outcome_mid,    # fallback if no live book
        ))

    return results


def _parse_bracket_question(q: str, asset: str
                             ) -> Optional[tuple[str, Optional[float],
                                                  Optional[float], Optional[float]]]:
    """
    Parse question into (kind, K, K_lo, K_hi).
    Handles:
      "...between $66,000 and $68,000..."  → bracket, K_lo=66000, K_hi=68000
      "...less than $58,000..."            → below,   K=58000
      "...greater than $76,000..."         → above,   K=76000
    Returns None if unparseable.
    """
    # Extract all dollar amounts
    amounts = []
    for ns, ks in re.findall(r"\$([\d,]+(?:\.\d+)?)(k?)\b", q, re.I):
        try:
            v = float(ns.replace(",", ""))
            if ks.lower() == "k":
                v *= 1000
            amounts.append(v)
        except ValueError:
            pass

    if not amounts:
        return None

    ql = q.lower()
    if "between" in ql and len(amounts) >= 2:
        K_lo, K_hi = sorted(amounts[:2])
        return ("bracket", None, K_lo, K_hi)
    elif any(w in ql for w in ("less than", "below", "under")):
        return ("below", amounts[0], None, None)
    elif any(w in ql for w in ("greater than", "above", "over", "more than")):
        return ("above", amounts[0], None, None)
    elif len(amounts) == 1:
        return ("above", amounts[0], None, None)

    return None


def _safe_float(v) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        return f if f > 0 else None
    except (ValueError, TypeError):
        return None


def _cum(raw: list[dict]) -> list[Level]:
    levels, cum = [], 0.0
    for lvl in raw[:15]:
        cum += float(lvl["size"])
        levels.append(Level(float(lvl["price"]), cum))
    return levels


# ══════════════════════════════════════════════════════════════
#  Shared helpers
# ══════════════════════════════════════════════════════════════

def _d2tag(days: int, tags: Optional[list[str]] = None) -> str:
    """Map days-to-expiry → nearest Deribit expiry tag."""
    tags = tags or list(config.DERIBIT_EXPIRIES)
    if not tags:
        raise ValueError("No Deribit expiry tags available")
    target = datetime.utcnow() + timedelta(days=days)
    best, bd = tags[0], float("inf")
    for t in tags:
        try:
            dt = _parse_tag_dt(t)
            if dt is None:
                continue
            diff = abs((dt - target).days)
            if diff < bd:
                bd, best = diff, t
        except ValueError:
            pass
    return best


# ══════════════════════════════════════════════════════════════
#  SimFeed — offline dev/demo, unchanged
# ══════════════════════════════════════════════════════════════

class SimFeed:
    _C = {
        "ETH": [
            ("ETH > $3,500  ·  Apr-25",   "above",   3500,           41,  0.302),
            ("ETH > $3,000  ·  Apr-25",   "above",   3000,           41,  0.638),
            ("ETH > $4,000  ·  Apr-25",   "above",   4000,           41,  0.107),
            ("ETH > $3,500  ·  Jun-25",   "above",   3500,           97,  0.341),
            ("ETH > $5,000  ·  Sep-25",   "above",   5000,          183,  0.144),
            ("ETH < $3,000  ·  Apr-25",   "below",   3000,           41,  0.179),
            ("ETH ∈ $3k–$4k · Apr-25",    "bracket", (3000, 4000),   41,  0.379),
            ("ETH ∈ $3k–$3.5k · Apr-25",  "bracket", (3000, 3500),   41,  0.300),
        ],
        "BTC": [
            ("BTC > $70k  ·  Apr-25",     "above",   70_000,         41,  0.265),
            ("BTC > $80k  ·  Apr-25",     "above",   80_000,         41,  0.095),
            ("BTC > $65k  ·  Jun-25",     "above",   65_000,         97,  0.515),
            ("BTC < $60k  ·  Apr-25",     "below",   60_000,         41,  0.139),
            ("BTC ∈ $60k–$75k · Apr-25",  "bracket", (60_000,75_000),41,  0.385),
        ],
    }
    _SP = {"ETH": 3214., "BTC": 64_800.}
    _IV = {"ETH": 0.682, "BTC": 0.614}
    _SK = {"ETH": -0.38, "BTC": -0.29}

    def __init__(self):
        self._t0  = time.time()
        self._rng = np.random.default_rng(42)

    def _d(self, b, a=0.008):
        t = (time.time() - self._t0) / 60
        return b * (1 + a * np.sin(t * 0.4 + b * 0.001)
                    + 0.003 * float(self._rng.standard_normal()))

    def poll(self): pass
    def spot(self, a):        return round(self._d(self._SP[a], 0.005), 1)
    def atm_iv(self, a, d=30):return float(np.clip(self._d(self._IV[a], 0.015), .25, 1.5))
    def skew_rr(self, a):     return round(self._d(self._SK[a], 0.02), 3)
    def funding(self, a):     return round(self._d(0.05, 0.03), 4)

    def smile(self, a, days):
        T   = max(days, 1) / 365
        iv  = self.atm_iv(a)
        rho = self.skew_rr(a) * 0.92
        smile = SVISmile.from_atm_vol(a, T, iv)
        # Override rho with sim skew
        smile.rho = rho
        return smile

    def order_book(self, base_mid):
        mid    = float(np.clip(self._d(base_mid, 0.020), 0.02, 0.97))
        spread = 0.024 + 0.044 * abs(mid - 0.5)
        b0, a0, tk = mid - spread/2, mid + spread/2, spread * 0.13
        bc = [22_000, 55_000, 100_000, 145_000, 200_000, 270_000]
        ac = [18_000, 48_000,  92_000, 142_000, 198_000, 268_000]
        return OrderBook(
            bids=[Level(max(round(b0 - i*tk, 4), 0.01), float(bc[i]))
                  for i in range(6)],
            asks=[Level(min(round(a0 + i*tk, 4), 0.99), float(ac[i]))
                  for i in range(6)],
        )

    def deribit_cost(self, a, days):
        return round({"ETH": 0.35, "BTC": 0.50}.get(a, 0.40)
                     * max(0.8, 1.4 - days / 130), 2)

    def contracts(self, a): return self._C.get(a, [])

    def smile_plot_data(self, a, days):
        return self.smile(a, days).smile_data(
            self.spot(a), config.RISK_FREE_RATE, n=35)

    def term_structure(self, a):
        iv = self.atm_iv(a)
        return [(l, round(iv * m * 100, 1))
                for l, m in zip(["7D","14D","30D","60D","90D","180D"],
                                [1.17, 1.09, 1.00, 0.94, 0.90, 0.86])]


# ══════════════════════════════════════════════════════════════
#  Thread-safe snapshot
# ══════════════════════════════════════════════════════════════

class MarketSnapshot:
    def __init__(self):
        self._lock = threading.Lock()
        self._data: dict = {"signals": [], "meta": {}}

    def update(self, signals: list, meta: dict):
        with self._lock:
            self._data = {"signals": signals, "meta": meta, "ts": time.time()}

    def read(self) -> dict:
        with self._lock:
            return dict(self._data)
