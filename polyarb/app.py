"""
app.py — Dash dashboard  v5
Run:  python app.py          (sim)
      python app.py --live   (real APIs)

Click fix: each row has a hidden html.Button as first cell child.
  Buttons are reliable click sources in Dash unlike html.Tr.
  Pattern-matching Input({"type":"row-btn","index":ALL}, "n_clicks").

REFRESH_MS fix: interval property updated every tick by reading .env file.
"""
from __future__ import annotations
import sys, logging, os

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(name)-10s %(levelname)s  %(message)s")
log = logging.getLogger("app")

import dash
from dash import dcc, html, Input, Output, State, ALL, ctx
import plotly.graph_objects as go
import numpy as np

from audit import CsvAuditLogger
from feeds import SimFeed, DeribitFeed, PolymarketFeed, MarketSnapshot
from scanner import Scanner
import config

LIVE = "--live" in sys.argv
snapshot = MarketSnapshot()
audit = CsvAuditLogger(config.CSV_AUDIT_DIR, config.CSV_AUDIT_ENABLED)
if LIVE:
    log.info("LIVE mode")
    scanner = Scanner(snapshot, deribit=DeribitFeed(), polymarket=PolymarketFeed())
else:
    log.info("SIM mode")
    scanner = Scanner(snapshot, sim=SimFeed())
scanner.start()

app = dash.Dash(__name__, title="Arb Scanner", suppress_callback_exceptions=True)

# ── Tokens ────────────────────────────────────────────────────
BG0, BG1, BG2      = "#0d0f14", "#13161e", "#191c27"
BDR, BDR2          = "#252836", "#2e3348"
TEXT, TEXT2, TEXT3 = "#c8ccda", "#6b7190", "#3a3f5c"
BLUE, GREEN, RED    = "#4a8fff", "#3ecf8e", "#ff5c5c"
AMBER, CYAN         = "#f5a623", "#22d3ee"
MONO = "'IBM Plex Mono','Fira Mono',monospace"
SANS = "'IBM Plex Sans','Inter',sans-serif"

CHART_BASE = dict(
    paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor=BG2,
    font=dict(family=MONO, size=10, color=TEXT2),
    margin=dict(l=38, r=8, t=6, b=28),
    xaxis=dict(gridcolor=BDR, zeroline=False, linecolor=BDR, tickfont=dict(size=9)),
    yaxis=dict(gridcolor=BDR, zeroline=False, linecolor=BDR, tickfont=dict(size=9)),
)

# ── State ─────────────────────────────────────────────────────
_filter   = ["ALL"]
_sort_by  = ["edge_1k"]
_selected = [0]      # persists across ticks; written by row_clicked only

def _get_refresh_ms() -> int:
    """Read REFRESH_INTERVAL_MS from .env file directly (no cache)."""
    env_file = os.path.join(os.path.dirname(__file__), ".env")
    try:
        for line in open(env_file):
            line = line.strip()
            if line.startswith("REFRESH_INTERVAL_MS"):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                return max(int(val), 1000)
    except Exception:
        pass
    return int(os.getenv("REFRESH_INTERVAL_MS", str(config.REFRESH_MS)))

# ── Strike helpers ────────────────────────────────────────────
def _k(v):
    if v is None: return "?"
    if v >= 1000 and v % 1000 == 0: return f"${v/1000:.0f}k"
    if v >= 1000: return f"${v:,.0f}"
    return f"${v:.0f}"

def _strike_label(s: dict) -> str:
    kind = s.get("kind", "")
    if kind == "bracket": return f"{_k(s.get('K_lo'))}–{_k(s.get('K_hi'))}"
    if kind == "below":   return f"< {_k(s.get('K'))}"
    if kind == "above":   return f"> {_k(s.get('K'))}"
    return ""

def _contract_display(s: dict) -> str:
    return f"{s.get('asset','')} {_strike_label(s)}  ·  {s.get('expiry_label','')}"

# ── Layout helpers ────────────────────────────────────────────
def metric_cell(label, vid, sub="", last=False):
    return html.Div([
        html.Div(label, style={"fontSize": 9, "color": TEXT2,
                               "textTransform": "uppercase",
                               "letterSpacing": ".05em", "marginBottom": 2}),
        html.Div(id=vid, style={"fontFamily": MONO, "fontSize": 16, "fontWeight": 500}),
        html.Div(sub,   style={"fontSize": 9, "color": TEXT3, "marginTop": 1}),
    ], style={"padding": "9px 16px",
              "borderRight": "none" if last else f"1px solid {BDR}",
              "minWidth": 110, "flex": "1"})

def sidebar_card(title, cid):
    return html.Div([
        html.Div(title, style={"fontSize": 9, "fontWeight": 500, "color": TEXT2,
                               "textTransform": "uppercase", "letterSpacing": ".05em",
                               "padding": "7px 12px 4px",
                               "borderBottom": f"1px solid {BDR}"}),
        html.Div(id=cid, style={"padding": "8px 12px"}),
    ], style={"background": BG1, "border": f"1px solid {BDR}",
              "borderRadius": 6, "marginBottom": 10})

# ── Layout ────────────────────────────────────────────────────
app.layout = html.Div([
    dcc.Interval(id="tick", interval=config.REFRESH_MS, n_intervals=0),
    dcc.Store(id="sel-idx", data=0),

    # Top bar
    html.Div([
        html.Span("◈  ARB SCANNER", style={
            "fontFamily": MONO, "fontSize": 13, "fontWeight": 500,
            "color": BLUE, "letterSpacing": ".07em"}),
        html.Div([
            html.Span("●", style={"color": GREEN, "fontSize": 8, "marginRight": 7}),
            html.Span(id="ts", style={"fontFamily": MONO, "fontSize": 11, "color": TEXT2}),
            html.Span("  LIVE" if LIVE else "  SIM",
                      style={"fontFamily": MONO, "fontSize": 10,
                             "color": AMBER, "marginLeft": 10}),
        ], style={"display": "flex", "alignItems": "center"}),
    ], style={"background": BG1, "borderBottom": f"1px solid {BDR}",
              "padding": "9px 20px", "display": "flex",
              "justifyContent": "space-between", "alignItems": "center"}),

    # Metric bar
    html.Div([
        metric_cell("ETH Spot",   "eth-spot",  "index"),
        metric_cell("ETH ATM IV", "eth-iv",    "30D"),
        metric_cell("ETH Skew",   "eth-skew",  "25Δ RR"),
        metric_cell("BTC Spot",   "btc-spot",  "index"),
        metric_cell("BTC ATM IV", "btc-iv",    "30D"),
        metric_cell("BTC Skew",   "btc-skew",  "25Δ RR"),
        html.Div([
            html.Div("Signals", style={"fontSize": 9, "color": TEXT2,
                                       "textTransform": "uppercase",
                                       "letterSpacing": ".05em", "marginBottom": 2}),
            html.Div(id="n-sigs", style={"fontFamily": MONO, "fontSize": 16,
                                          "fontWeight": 500, "color": CYAN}),
        ], style={"padding": "9px 16px", "minWidth": 80, "flex": "0 0 80px"}),
    ], style={"background": BG1, "borderBottom": f"1px solid {BDR}",
              "display": "flex", "overflowX": "auto"}),

    # Body
    html.Div([
        # Table panel
        html.Div([
            html.Div([
                html.Span("Opportunity Scanner", style={
                    "fontSize": 10, "color": TEXT2,
                    "textTransform": "uppercase", "letterSpacing": ".05em"}),
                html.Div([
                    html.Div([
                        html.Button(lbl, id=f"f-{lbl.lower()}", n_clicks=0,
                            style={"fontFamily": MONO, "fontSize": 10,
                                   "padding": "3px 10px", "borderRadius": 4,
                                   "border": f"1px solid {BLUE if lbl == 'ALL' else BDR2}",
                                   "background": BLUE if lbl == "ALL" else "transparent",
                                   "color": "#fff" if lbl == "ALL" else TEXT2,
                                   "cursor": "pointer", "marginLeft": 4})
                        for lbl in ["ALL","ETH","BTC","Above","Below","Bracket"]
                    ], style={"display": "flex"}),
                    html.Div([
                        html.Button("Net $1k", id="sort-edge-1k", n_clicks=0,
                            style={"fontFamily": MONO, "fontSize": 10,
                                   "padding": "3px 10px", "borderRadius": 4,
                                   "border": f"1px solid {BLUE}",
                                   "background": BLUE, "color": "#fff",
                                   "cursor": "pointer", "marginLeft": 10}),
                        html.Button("Expiry", id="sort-expiry", n_clicks=0,
                            style={"fontFamily": MONO, "fontSize": 10,
                                   "padding": "3px 10px", "borderRadius": 4,
                                   "border": f"1px solid {BDR2}",
                                   "background": "transparent", "color": TEXT2,
                                   "cursor": "pointer", "marginLeft": 4}),
                    ], style={"display": "flex"}),
                ], style={"display": "flex"}),
            ], style={"display": "flex", "justifyContent": "space-between",
                      "alignItems": "center", "padding": "9px 14px 8px",
                      "borderBottom": f"1px solid {BDR}"}),
            html.Div(id="table", style={"overflowY": "auto", "flex": 1}),
        ], style={"flex": 1, "display": "flex", "flexDirection": "column",
                  "overflow": "hidden", "borderRight": f"1px solid {BDR}"}),

        # Sidebar
        html.Div([
            sidebar_card("Selected Contract", "detail"),
            sidebar_card("Liquidity Depth",   "liq"),
            html.Div([
                html.Div("Vol Smile · 30D", style={
                    "fontSize": 9, "color": TEXT2, "textTransform": "uppercase",
                    "letterSpacing": ".05em", "padding": "7px 12px 3px"}),
                dcc.Graph(id="smile", config={"displayModeBar": False},
                          style={"height": 135}),
            ], style={"background": BG1, "border": f"1px solid {BDR}",
                      "borderRadius": 6, "marginBottom": 10}),
            html.Div([
                html.Div("Term Structure ATM IV", style={
                    "fontSize": 9, "color": TEXT2, "textTransform": "uppercase",
                    "letterSpacing": ".05em", "padding": "7px 12px 3px"}),
                dcc.Graph(id="term", config={"displayModeBar": False},
                          style={"height": 120}),
            ], style={"background": BG1, "border": f"1px solid {BDR}",
                      "borderRadius": 6}),
        ], style={"width": 300, "padding": 10, "overflowY": "auto", "flexShrink": 0}),
    ], style={"display": "flex", "flex": 1, "overflow": "hidden", "background": BG0}),

    # Bottom bar
    html.Div([
        html.Span(id="status-bar",
                  style={"fontFamily": MONO, "fontSize": 9, "color": TEXT3}),
    ], style={"background": BG1, "borderTop": f"1px solid {BDR}",
              "padding": "5px 20px"}),

], style={"display": "flex", "flexDirection": "column", "height": "100vh",
          "overflow": "hidden", "fontFamily": SANS, "fontSize": 13,
          "color": TEXT, "background": BG0})


# ══════════════════════════════════════════════════════════════
#  Callbacks
# ══════════════════════════════════════════════════════════════

# ── 1. Filter buttons ─────────────────────────────────────────
@app.callback(
    [Output(f"f-{l.lower()}", "style")
     for l in ["ALL","ETH","BTC","Above","Below","Bracket"]],
    [Input(f"f-{l.lower()}", "n_clicks")
     for l in ["ALL","ETH","BTC","Above","Below","Bracket"]],
    prevent_initial_call=True,
)
def set_filter(*_):
    labels = ["ALL","ETH","BTC","Above","Below","Bracket"]
    if ctx.triggered:
        bid = ctx.triggered[0]["prop_id"].split(".")[0]
        _filter[0] = next((l for l in labels if f"f-{l.lower()}" == bid), "ALL")
    return [
        {"fontFamily": MONO, "fontSize": 10, "padding": "3px 10px",
         "borderRadius": 4, "marginLeft": 4, "cursor": "pointer",
         "border":     f"1px solid {BLUE if l == _filter[0] else BDR2}",
         "background": BLUE if l == _filter[0] else "transparent",
         "color":      "#fff" if l == _filter[0] else TEXT2}
        for l in labels
    ]


@app.callback(
    Output("sort-edge-1k", "style"),
    Output("sort-expiry",  "style"),
    Input("sort-edge-1k",  "n_clicks"),
    Input("sort-expiry",   "n_clicks"),
    prevent_initial_call=True,
)
def set_sort(*_):
    if ctx.triggered:
        bid = ctx.triggered[0]["prop_id"].split(".")[0]
        _sort_by[0] = "edge_1k" if bid == "sort-edge-1k" else "expiry"

    def style_for(mode):
        active = _sort_by[0] == mode
        return {
            "fontFamily": MONO, "fontSize": 10, "padding": "3px 10px",
            "borderRadius": 4, "marginLeft": 10 if mode == "edge_1k" else 4,
            "cursor": "pointer",
            "border": f"1px solid {BLUE if active else BDR2}",
            "background": BLUE if active else "transparent",
            "color": "#fff" if active else TEXT2,
        }

    return style_for("edge_1k"), style_for("expiry")


# ── 2. Row click → sel-idx Store ─────────────────────────────
# Uses pattern-matching on {"type":"row-btn","index":N} buttons.
# html.Button is a reliable click source unlike html.Tr.
@app.callback(
    Output("sel-idx", "data"),
    Input({"type": "row-btn", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def row_clicked(n_clicks_list):
    if not ctx.triggered or not ctx.triggered[0]["value"]:
        return _selected[0]
    try:
        idx = ctx.triggered_id["index"]
        _selected[0] = int(idx)
        return _selected[0]
    except Exception:
        return _selected[0]


# ── 3. Dynamic refresh interval ──────────────────────────────
@app.callback(
    Output("tick", "interval"),
    Input("tick",  "n_intervals"),
)
def sync_interval(_):
    return _get_refresh_ms()


# ── 4. Main update (all visible outputs) ─────────────────────
@app.callback(
    Output("eth-spot",    "children"), Output("eth-spot",  "style"),
    Output("eth-iv",      "children"),
    Output("eth-skew",    "children"), Output("eth-skew",  "style"),
    Output("btc-spot",    "children"), Output("btc-spot",  "style"),
    Output("btc-iv",      "children"),
    Output("btc-skew",    "children"), Output("btc-skew",  "style"),
    Output("n-sigs",      "children"),
    Output("ts",          "children"),
    Output("table",       "children"),
    Output("detail",      "children"),
    Output("liq",         "children"),
    Output("smile",       "figure"),
    Output("term",        "figure"),
    Output("status-bar",  "children"),
    Input("tick",         "n_intervals"),
    Input("sel-idx",      "data"),
    Input("sort-edge-1k", "n_clicks"),
    Input("sort-expiry",  "n_clicks"),
    Input("f-all",        "n_clicks"),
    Input("f-eth",        "n_clicks"),
    Input("f-btc",        "n_clicks"),
    Input("f-above",      "n_clicks"),
    Input("f-below",      "n_clicks"),
    Input("f-bracket",    "n_clicks"),
)
def update_all(_, sel_idx, *_controls):
    data  = snapshot.read()
    meta  = data.get("meta", {})
    sigs  = data.get("signals", [])
    eth   = meta.get("ETH", {})
    btc   = meta.get("BTC", {})
    mb    = {"fontFamily": MONO, "fontSize": 16, "fontWeight": 500}

    def fs(v):  return f"${v:,.0f}" if v else "—"
    def fi(v):  return f"{v*100:.1f}%" if v else "—"
    def fsk(v): return f"{v:+.2f}" if v else "—"

    sc = RED if (eth.get("skew_rr") or 0) < 0 else GREEN
    sb = RED if (btc.get("skew_rr") or 0) < 0 else GREEN

    visible = _sort_signals(_apply_filter(sigs, _filter[0]), _sort_by[0])
    # _selected is the authoritative index — sel_idx from Store is secondary
    idx = min(_selected[0], len(visible)-1) if visible else 0
    sel = visible[idx] if visible else {}

    ms  = _get_refresh_ms()
    mode_str = "Deribit REST + Polymarket CLOB" if LIVE else "sim — run with --live"
    status = (f"min edge {config.MIN_EDGE_CENTS}¢  ·  "
              f"sort {_sort_label(_sort_by[0])}  ·  "
              f"showing {len(visible)}/{len(sigs)}  ·  "
              f"refresh {ms//1000}s  ·  {mode_str}")

    audit.write_rows(
        "dashboard_snapshot",
        _dashboard_rows(visible, idx, meta, status),
        mode="replace",
    )

    return (
        fs(eth.get("spot")),  {**mb, "color": BLUE},
        fi(eth.get("atm_iv")),
        fsk(eth.get("skew_rr")), {**mb, "color": sc},
        fs(btc.get("spot")),  {**mb, "color": AMBER},
        fi(btc.get("atm_iv")),
        fsk(btc.get("skew_rr")), {**mb, "color": sb},
        str(len(visible)),
        meta.get("ts", "—"),
        _render_table(visible),
        _render_detail(sel),
        _render_liq(sel),
        _render_smile(meta),
        _render_term(meta),
        status,
    )


# ══════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════

def _apply_filter(sigs, filt):
    if filt == "ETH":     return [s for s in sigs if s.get("asset") == "ETH"]
    if filt == "BTC":     return [s for s in sigs if s.get("asset") == "BTC"]
    if filt == "Above":   return [s for s in sigs if s.get("kind") == "above"]
    if filt == "Below":   return [s for s in sigs if s.get("kind") == "below"]
    if filt == "Bracket": return [s for s in sigs if s.get("kind") == "bracket"]
    return sigs

def _edge_1k_value(s: dict):
    return (s.get("edge") or {}).get(1_000)

def _sort_label(mode: str) -> str:
    return "net edge $1k" if mode == "edge_1k" else "expiry"

def _sort_signals(sigs, mode):
    if mode == "expiry":
        return sorted(
            sigs,
            key=lambda s: (
                s.get("days_to_exp", float("inf")),
                -(_edge_1k_value(s) if _edge_1k_value(s) is not None else float("-inf")),
                s.get("asset", ""),
                s.get("contract", ""),
            ),
        )
    return sorted(
        sigs,
        key=lambda s: (
            _edge_1k_value(s) is None,
            -(_edge_1k_value(s) if _edge_1k_value(s) is not None else float("-inf")),
            s.get("days_to_exp", float("inf")),
            s.get("asset", ""),
            s.get("contract", ""),
        ),
    )


def _dashboard_rows(visible, selected_idx: int, meta: dict, status: str):
    base = {
        "snapshot_ts": meta.get("ts", ""),
        "live_mode": LIVE,
        "filter_mode": _filter[0],
        "sort_mode": _sort_by[0],
        "visible_count": len(visible),
        "status_bar": status,
        "eth_spot": (meta.get("ETH") or {}).get("spot"),
        "eth_atm_iv": (meta.get("ETH") or {}).get("atm_iv"),
        "eth_skew_rr": (meta.get("ETH") or {}).get("skew_rr"),
        "btc_spot": (meta.get("BTC") or {}).get("spot"),
        "btc_atm_iv": (meta.get("BTC") or {}).get("atm_iv"),
        "btc_skew_rr": (meta.get("BTC") or {}).get("skew_rr"),
    }
    if not visible:
        return [base]

    rows = []
    for rank, s in enumerate(visible, start=1):
        rows.append({
            **base,
            "display_rank": rank,
            "selected": rank - 1 == selected_idx,
            "asset": s.get("asset"),
            "contract": s.get("contract"),
            "kind": s.get("kind"),
            "expiry_label": s.get("expiry_label"),
            "days_to_exp": s.get("days_to_exp"),
            "direction": s.get("direction"),
            "strike_label": _strike_label(s),
            "poly_bid": s.get("poly_bid"),
            "poly_ask": s.get("poly_ask"),
            "poly_mid": s.get("poly_mid"),
            "fair_flat": s.get("fair_flat"),
            "fair_skew": s.get("fair_skew"),
            "sigma_k": s.get("sigma_k"),
            "hedge_cost_cents": s.get("deribit_cost"),
            "edge_1k": (s.get("edge") or {}).get(1_000),
            "edge_10k": (s.get("edge") or {}).get(10_000),
            "edge_20k": (s.get("edge") or {}).get(20_000),
            "eff_1k": (s.get("eff_mid") or {}).get(1_000),
            "eff_10k": (s.get("eff_mid") or {}).get(10_000),
            "eff_20k": (s.get("eff_mid") or {}).get(20_000),
            "token_id": s.get("token_id"),
        })
    return rows

def _badge(txt, bg, fg, bdr=None):
    return html.Span(txt, style={
        "background": bg, "color": fg,
        "border": f"1px solid {bdr or fg+'44'}",
        "borderRadius": 3, "padding": "1px 6px",
        "fontSize": 10, "fontWeight": 500, "fontFamily": MONO})

def _edge_col(s):
    rows = []
    for n, lbl in [(1_000,"$1k"),(10_000,"$10k"),(20_000,"$20k")]:
        e   = (s.get("edge")    or {}).get(n)
        eff = (s.get("eff_mid") or {}).get(n)
        if e is None:
            ev = html.Span("n/a", style={"color": TEXT3})
        else:
            col  = GREEN if e > 1 else CYAN if e > 0 else RED
            ev   = html.Span(f"{'+'if e>=0 else''}{e:.1f}¢",
                             style={"color": col, "minWidth": 46,
                                    "display": "inline-block", "textAlign": "right"})
        eff_s = f"  eff {eff*100:.1f}¢" if eff is not None else ""
        rows.append(html.Div([
            html.Span(lbl, style={"color": TEXT3, "minWidth": 30, "fontSize": 10,
                                   "display": "inline-block"}),
            ev,
            html.Span(eff_s, style={"color": TEXT3, "fontSize": 9, "marginLeft": 4}),
        ], style={"display": "flex", "alignItems": "center", "lineHeight": "1.65"}))
    return html.Td(rows, style={"padding": "5px 8px"})


# ── Table ─────────────────────────────────────────────────────

def _render_table(sigs):
    TH = {"fontFamily": MONO, "fontSize": 9, "color": TEXT3,
          "textTransform": "uppercase", "letterSpacing": ".04em",
          "padding": "4px 8px", "fontWeight": 500, "whiteSpace": "nowrap",
          "borderBottom": f"1px solid {BDR}", "background": BG1,
          "position": "sticky", "top": 0, "zIndex": 1}
    TD = {"padding": "5px 8px", "whiteSpace": "nowrap", "verticalAlign": "middle"}

    head = html.Thead(html.Tr([
        html.Th("Asset",    style=TH),
        html.Th("Strike",   style=TH),
        html.Th("Kind",     style=TH),
        html.Th("Expiry",   style=TH),
        html.Th("Poly bid/ask", style=TH),
        html.Th("Fair (skew)",  style=TH),
        html.Th("σ_K",          style=TH),
        html.Th("Edge  $1k / $10k / $20k", style=TH),
        html.Th("Action",   style=TH),
    ]))

    rows = []
    for i, s in enumerate(sigs):
        d     = s.get("direction", "PASS")
        pass_ = d == "PASS"
        is_sel = (i == _selected[0])

        abg, afg = (("rgba(74,143,255,.12)", BLUE)
                    if s.get("asset") == "ETH"
                    else ("rgba(245,166,35,.12)", AMBER))

        dir_b = (_badge("PASS", "rgba(107,113,144,.08)", TEXT3, BDR) if pass_
                 else _badge("BUY",  "rgba(62,207,142,.12)", GREEN) if d == "BUY"
                 else _badge("SELL", "rgba(255,92,92,.12)",  RED))

        bid, ask = s.get("poly_bid", 0), s.get("poly_ask", 0)
        spread = html.Span([
            html.Span(f"{bid*100:.1f}", style={"color": GREEN}),
            html.Span(" / ", style={"color": TEXT3}),
            html.Span(f"{ask*100:.1f}", style={"color": RED}),
            html.Span("¢",  style={"color": TEXT3}),
        ], style={"fontFamily": MONO, "fontSize": 11})

        fs2 = s.get("fair_skew", 0)
        ff2 = s.get("fair_flat", 0)
        fair_cell = html.Span([
            html.Span(f"{fs2*100:.1f}¢", style={"fontFamily": MONO, "fontWeight": 500}),
            html.Span(f" /{ff2*100:.1f}", style={"fontFamily": MONO, "fontSize": 9, "color": TEXT3}),
        ])

        # Invisible button in first cell — reliable click target
        click_btn = html.Button(
            "", n_clicks=0,
            id={"type": "row-btn", "index": i},
            style={"position": "absolute", "inset": 0, "width": "100%",
                   "height": "100%", "opacity": 0, "cursor": "pointer",
                   "border": "none", "background": "none", "padding": 0},
        )

        row_bg = f"rgba(74,143,255,.05)" if is_sel else "transparent"

        rows.append(html.Tr([
            # First cell contains the invisible button overlay
            html.Td([_badge(s.get("asset",""), abg, afg), click_btn],
                    style={**TD, "position": "relative"}),
            html.Td(html.Span(_strike_label(s),
                              style={"fontFamily": MONO, "fontSize": 11, "color": CYAN}),
                    style=TD),
            html.Td(s.get("kind",""),     style={**TD,"color":TEXT2,"fontSize":11}),
            html.Td(s.get("expiry_label",""), style={**TD,"color":TEXT2,"fontSize":11}),
            html.Td(spread,   style=TD),
            html.Td(fair_cell, style=TD),
            html.Td(f"{s.get('sigma_k',0):.1f}%",
                    style={**TD, "fontFamily": MONO, "fontSize": 11}),
            _edge_col(s),
            html.Td(dir_b, style=TD),
        ], style={
            "opacity":    "0.36" if pass_ else "1",
            "background": row_bg,
            "borderBottom": f"1px solid {BDR}",
            "transition": "background .15s",
        }))

    return html.Table([head, html.Tbody(rows)],
                      style={"width": "100%", "borderCollapse": "collapse",
                             "fontSize": 12})


# ── Sidebar ───────────────────────────────────────────────────

def _kv(k, v, vc=None):
    return html.Div([
        html.Span(k, style={"color": TEXT2, "fontSize": 11}),
        html.Span(v, style={"fontFamily": MONO, "fontWeight": 500,
                            "fontSize": 11, "color": vc or TEXT}),
    ], style={"display": "flex", "justifyContent": "space-between",
              "padding": "3px 0", "borderBottom": f"1px solid {BDR}"})

def _detail_direction(s: dict) -> str:
    direction = s.get("direction")
    if direction in {"BUY", "SELL"}:
        return direction
    return "BUY" if s.get("fair_skew", 0) >= s.get("poly_mid", 0) else "SELL"

def _detail_mid_edge_cents(s: dict) -> float:
    fair = s.get("fair_skew", 0)
    mid  = s.get("poly_mid", 0)
    if _detail_direction(s) == "BUY":
        return (fair - mid) * 100
    return (mid - fair) * 100

def _edge_color(edge: float) -> str:
    return GREEN if edge > 1 else CYAN if edge > 0 else RED

def _render_detail(s: dict):
    if not s:
        return html.Div("Click a row to select",
                        style={"color": TEXT3, "fontSize": 11})
    direction = _detail_direction(s)
    mid_edge  = _detail_mid_edge_cents(s)
    net_1k    = (s.get("edge") or {}).get(1_000)
    skadj     = (s.get("fair_skew", 0) - s.get("fair_flat", 0)) * 100
    return [
        _kv("Contract",   _contract_display(s)),
        _kv("Strike",     _strike_label(s),                   CYAN),
        _kv("Action",     direction,
            GREEN if direction == "BUY" else RED if direction == "SELL" else TEXT3),
        _kv("Poly mid",   f"{s.get('poly_mid',0)*100:.2f}¢"),
        _kv("Fair flat",  f"{s.get('fair_flat',0)*100:.2f}¢", TEXT2),
        _kv("Fair+skew",  f"{s.get('fair_skew',0)*100:.2f}¢", BLUE),
        _kv("σ_K",        f"{s.get('sigma_k',0):.1f}%"),
        _kv("Skew adj.",  f"{skadj:+.2f}¢",                   AMBER),
        _kv("Mid edge",   f"{mid_edge:+.2f}¢",                _edge_color(mid_edge)),
        _kv("Hedge cost", f"−{s.get('deribit_cost',0):.2f}¢", TEXT2),
        _kv("Net edge ($1k)",
            f"{net_1k:+.2f}¢" if net_1k is not None else "n/a",
            _edge_color(net_1k) if net_1k is not None else TEXT3),
        _kv("Days",       f"{int(s.get('days_to_exp',0))}d"),
        _kv("Kind",       s.get("kind","")),
    ]

def _render_liq(s: dict):
    if not s:
        return html.Div("Click a row to select",
                        style={"color": TEXT3, "fontSize": 11})
    ed = s.get("edge",    {}) or {}
    em = s.get("eff_mid", {}) or {}
    mx = max((abs(ed.get(n) or 0) for n in config.NOTIONAL_SIZES), default=1) or 1
    out = []
    for n, lbl in [(1_000,"$1k"),(10_000,"$10k"),(20_000,"$20k")]:
        e   = ed.get(n)
        eff = em.get(n)
        pct = int(abs(e) / mx * 100) if e is not None else 0
        bc  = GREEN if (e or 0) > 0 else RED
        ec  = GREEN if (e or 0) > 1 else CYAN if (e or 0) > 0 else RED
        ev  = f"{e:+.1f}¢" if e is not None else "n/a"
        es  = f"eff {eff*100:.1f}¢" if eff else ""
        out += [
            html.Div([
                html.Span(lbl, style={"fontFamily": MONO, "fontSize": 10,
                                       "color": TEXT2, "minWidth": 36,
                                       "display": "inline-block"}),
                html.Div(html.Div(style={
                    "width": f"{pct}%", "height": "100%",
                    "background": bc, "borderRadius": 2, "transition": "width .35s"}),
                    style={"flex": 1, "height": 5, "background": BDR2,
                           "borderRadius": 2, "overflow": "hidden"}),
                html.Span(ev, style={"fontFamily": MONO, "fontSize": 10,
                                     "color": ec, "minWidth": 46,
                                     "textAlign": "right"}),
            ], style={"display": "flex", "alignItems": "center",
                      "gap": 8, "marginBottom": 2}),
            html.Div(es, style={"fontFamily": MONO, "fontSize": 9,
                                 "color": TEXT3, "paddingLeft": 44, "marginBottom": 6}),
        ]
    return out


# ── Charts ────────────────────────────────────────────────────

def _render_smile(meta: dict) -> go.Figure:
    sd  = (meta.get("smile_data") or {}).get("ETH")
    fig = go.Figure(layout=go.Layout(**CHART_BASE))
    if sd:
        strikes, ivs = sd
        fig.add_trace(go.Scatter(x=strikes, y=ivs, mode="lines",
                                 line=dict(color=BLUE, width=1.5), showlegend=False))
        S = (meta.get("ETH") or {}).get("spot")
        if S:
            fig.add_vline(x=S, line_dash="dot", line_color=TEXT3, line_width=1)
    fig.update_layout(yaxis_title="IV %", xaxis_title="Strike")
    return fig

def _render_term(meta: dict) -> go.Figure:
    fig = go.Figure(layout=go.Layout(**CHART_BASE))
    td  = (meta.get("term_data") or {}).get("ETH") or []
    if not td:
        iv0 = (meta.get("ETH") or {}).get("atm_iv", 0.0)
        if iv0:
            td = [(f"{t}D", round(iv0*m*100, 1))
                  for t, m in zip([7,14,30,60,90,180],
                                  [1.18,1.09,1.00,0.94,0.90,0.86])]
    if td:
        fig.add_trace(go.Scatter(
            x=[t[0] for t in td], y=[t[1] for t in td],
            mode="lines+markers",
            line=dict(color=GREEN, width=1.5),
            marker=dict(size=4, color=GREEN),
            showlegend=False))
    fig.update_layout(yaxis_title="IV %")
    return fig


# ── Run ───────────────────────────────────────────────────────
if __name__ == "__main__":
    log.info("→  http://localhost:%d", config.PORT)
    app.run(debug=False, host="0.0.0.0", port=config.PORT)
