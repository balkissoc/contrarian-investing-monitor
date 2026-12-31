"""Piotroski F-score and valuation from the provider's annual statements.

Missing inputs never score a point and are always counted, so thin data cannot look
like financial strength. Neither measure is meaningful for banks, insurers or property.
"""
from __future__ import annotations

import pandas as pd
import yfinance as yf

from monitor_metrics import as_number
from research_settings import SETTINGS

QUALITY_FIELDS = ["f_score", "f_score_tests", "f_score_detail", "f_score_period", "f_score_fetched"]
VALUE_FIELDS = ["pe_ratio", "fcf_yield_pct", "ev_ebitda", "valuation_passes", "valuation_known", "valuation_band", "valuation_note"]
FX: dict[str, float | None] = {}


def _line(frame: pd.DataFrame, names: tuple[str, ...], position: int) -> float | None:
    if frame is None or frame.empty or position >= frame.shape[1]:
        return None
    for name in names:
        if name in frame.index:
            value = frame.loc[name]
            value = value.iloc[0] if isinstance(value, pd.DataFrame) else value
            number = as_number(value.iloc[position])
            if number is not None:
                return number
    return None


def f_score(income: pd.DataFrame, balance: pd.DataFrame, cash: pd.DataFrame) -> dict:
    """Nine annual tests, newest year first. ROA and turnover use beginning-of-year assets."""
    frames = [f.reindex(sorted(f.columns, reverse=True), axis=1) if f is not None and not f.empty else pd.DataFrame() for f in (income, balance, cash)]
    if any(f.empty for f in frames):
        return {}
    shared = [c for c in frames[0].columns if c in frames[1].columns and c in frames[2].columns]
    if len(shared) < 2 or (shared[0] - shared[1]).days not in range(330, 401):
        return {}
    # Opening assets for the prior year need a third balance date, where one is reported.
    balance_dates = [c for c in frames[1].columns if c <= shared[0]]
    income, cash = frames[0][shared], frames[2][shared]
    balance = frames[1][balance_dates]
    net = [_line(income, ("Net Income", "Net Income Common Stockholders"), i) for i in (0, 1)]
    cfo = _line(cash, ("Operating Cash Flow",), 0)
    assets = [_line(balance, ("Total Assets",), i) for i in (0, 1, 2)]
    debt = [_line(balance, ("Long Term Debt", "Long Term Debt And Capital Lease Obligation"), i) for i in (0, 1)]
    current = [_ratio(_line(balance, ("Current Assets",), i), _line(balance, ("Current Liabilities",), i)) for i in (0, 1)]
    shares = [_line(balance, ("Ordinary Shares Number", "Share Issued"), i) for i in (0, 1)]
    revenue = [_line(income, ("Total Revenue",), i) for i in (0, 1)]
    margin = [_ratio(_line(income, ("Gross Profit",), i), revenue[i]) for i in (0, 1)]
    roa = [_ratio(net[0], assets[1]), _ratio(net[1], assets[2])]
    turnover = [_ratio(revenue[0], assets[1]), _ratio(revenue[1], assets[2])]
    leverage = [_ratio(debt[0], assets[0]), _ratio(debt[1], assets[1])]
    tolerance = 1 + SETTINGS["v2"]["share_issue_tolerance_pct"] / 100
    tests = {
        "Profitable": _test(net[0], 0, lambda a, b: a > b),
        "Cash generative": _test(cfo, 0, lambda a, b: a > b),
        "Return on assets rising": _test(roa[0], roa[1], lambda a, b: a > b),
        "Cash flow exceeds profit": _test(cfo, net[0], lambda a, b: a > b),
        "Debt ratio not rising": _test(leverage[0], leverage[1], lambda a, b: a < b or a == b == 0),
        "Current ratio rising": _test(current[0], current[1], lambda a, b: a > b),
        "No material share issue": _test(shares[0], shares[1], lambda a, b: a <= b * tolerance),
        "Gross margin rising": _test(margin[0], margin[1], lambda a, b: a > b),
        "Asset turnover rising": _test(turnover[0], turnover[1], lambda a, b: a > b),
    }
    known = {name: result for name, result in tests.items() if result is not None}
    detail = "; ".join(f"{'✓' if r else '✗' if r is False else '?'} {name}" for name, r in tests.items())
    return {"f_score": sum(known.values()), "f_score_tests": len(known), "f_score_detail": detail, "f_score_period": pd.Timestamp(shared[0]).date().isoformat()}


def _ratio(a, b):
    return None if a is None or b is None or b <= 0 else a / b


def _test(a, b, rule):
    return None if a is None or b is None else bool(rule(a, b))


def fetch_f_score(stock: yf.Ticker) -> dict:
    try:
        return f_score(stock.income_stmt, stock.balance_sheet, stock.cashflow)
    except Exception as exc:
        print(f"Annual statements unavailable: {type(exc).__name__}")
        return {}


def fx_to_aud(currency: str) -> float | None:
    """Statements in USD, NZD etc. are converted; an unknown currency stays unknown."""
    code = str(currency or "").upper()
    if code == "AUD":
        return 1.0
    if len(code) != 3:
        return None
    if code not in FX:
        try:
            close = yf.Ticker(f"{code}AUD=X").history(period="10d")["Close"].dropna()
            FX[code] = float(close.iloc[-1]) if len(close) and close.iloc[-1] > 0 else None
        except Exception:
            FX[code] = None
    return FX[code]


def valuation(row: dict, rate: float | None) -> dict:
    """Three simple multiples from one market cap, so every input is visible and in AUD."""
    limits = SETTINGS["v2"]["valuation"]
    empty = {"pe_ratio": None, "fcf_yield_pct": None, "ev_ebitda": None, "valuation_passes": None, "valuation_known": 0, "valuation_band": "unknown", "valuation_note": ""}
    if row.get("sector") in {"Financial Services", "Real Estate"}:
        return {**empty, "valuation_band": "specialist", "valuation_note": "Needs bank capital or property asset measures"}
    cap = as_number(row.get("market_cap_aud_approx"))
    if not cap or cap <= 0 or rate is None:
        return {**empty, "valuation_note": "Market value or exchange rate unavailable"}
    net, fcf, ebitda, debt, cash = (as_number(row.get(k)) for k in ("net_income", "free_cash_flow", "ebitda", "total_debt", "total_cash"))
    checks = []
    out = dict(empty)
    if net is not None:
        out["pe_ratio"] = round(cap / (net * rate), 1) if net > 0 else None
        checks.append(net > 0 and cap / (net * rate) <= limits["pe_max"])
    if fcf is not None:
        out["fcf_yield_pct"] = round(fcf * rate / cap * 100, 1)
        checks.append(out["fcf_yield_pct"] >= limits["fcf_yield_min_pct"])
    if None not in (ebitda, debt, cash):
        value = cap + (debt - cash) * rate
        out["ev_ebitda"] = round(value / (ebitda * rate), 1) if ebitda > 0 and value > 0 else None
        checks.append(ebitda > 0 and value / (ebitda * rate) <= limits["ev_ebitda_max"])
    out["valuation_known"], out["valuation_passes"] = len(checks), sum(checks)
    if len(checks) >= 2:
        out["valuation_band"] = "cheap" if sum(checks) >= 2 else "mixed" if sum(checks) == 1 else "not_cheap"
    out["valuation_note"] = {
        "Basic Materials": "Trailing figures; a miner can look cheapest at the top of its cycle",
        "Energy": "Trailing figures; a producer can look cheapest at the top of its cycle",
        "Consumer Cyclical": "Trailing figures; free cash flow is before lease repayments",
        "Consumer Defensive": "Trailing figures; free cash flow is before lease repayments",
    }.get(row.get("sector"), "Trailing figures")
    return out
