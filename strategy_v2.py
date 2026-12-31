"""Version 2 overlay: which price falls deserve research time, and why.

The original price triggers and attention score are untouched and keep running as the
control. V2 adds four checks: business quality, valuation, the fall against sector
peers, and the cause. The four count equally because no weighting has been validated.
"""
from __future__ import annotations

import pandas as pd

import announcements as ann
from monitor_metrics import as_number
from research_settings import SETTINGS

V2_COLUMNS = [
    "v2_tier", "v2_score", "v2_reason", "v2_quality_points", "v2_value_points", "v2_peer_points", "v2_cause_points",
    "quality_gate", "peer_relative_pp", "peer_window", "peer_basis", "peer_count", "sector_flag_count", "panic_lane",
    "cause", "cause_label", "cause_source", "cause_evidence", "cause_url",
    "f_score", "f_score_tests", "f_score_detail", "f_score_period",
    "ebitda", "pe_ratio", "fcf_yield_pct", "ev_ebitda", "valuation_passes", "valuation_known", "valuation_band", "valuation_note",
]
FOCUS = ("priority", "review")
TIERS = {
    "priority": "Priority", "review": "Review", "specialist": "Specialist",
    "watch": "Watch", "excluded": "Excluded",
}
# Falls without adverse company news. Studies disagree on "no news", so this only
# scores points and is reported as its own group; it is never proof of overreaction.
BENIGN = {"market_move", "sector_move", "no_news"}
WINDOWS = {"1D": ("ret1", "one_day_pct", 4), "5D": ("ret5", "five_day_pct", 10), "20D": ("ret20", "twenty_day_pct", 32)}


def main_window(row: dict, limits: dict) -> str:
    """The window in which the fall is largest relative to its candidate threshold."""
    ratios = {name: (as_number(row.get(column)) or 0) / limits[name][0] for name, (_, column, _) in WINDOWS.items()}
    return max(ratios, key=ratios.get)


def peer_move(ticker: str, sector: str, field: str, marks: dict, sectors: dict) -> tuple[float | None, str, int]:
    """Median move of same-sector companies on the same session, excluding this one."""
    date = (marks.get(ticker) or {}).get("date")
    if not sector:
        return None, "sector unknown", 0
    moves = [m[field] for t, m in marks.items() if t != ticker and m.get("date") == date and m.get(field) is not None and sectors.get(t) == sector]
    if len(moves) < SETTINGS["v2"]["min_sector_peers"]:
        return None, "too few sector peers", len(moves)
    return float(pd.Series(moves).median()), sector, len(moves)


def universe_move(ticker: str, field: str, marks: dict) -> float | None:
    date = (marks.get(ticker) or {}).get("date")
    moves = [m[field] for t, m in marks.items() if t != ticker and m.get("date") == date and m.get(field) is not None]
    return float(pd.Series(moves).median()) if len(moves) >= 50 else None


def quality_gate(row: dict) -> str:
    limits = SETTINGS["v2"]
    lane = row.get("research_lane")
    if lane == "sector_specialist":
        return "specialist"
    if lane == "turnaround_research":
        return "fail"
    if lane not in {"core_research", "cyclical_research"}:
        return "unknown"
    score, tests = as_number(row.get("f_score")), as_number(row.get("f_score_tests")) or 0
    if score is None or tests < limits["f_score_min_tests"]:
        return "partial"
    if score <= limits["f_score_fail"]:
        return "fail"
    return "pass" if score >= limits["f_score_pass"] else "borderline"


def tier(row: dict, near_limit: float) -> tuple[str, str]:
    gate, cause = row["quality_gate"], row["cause"]
    if cause == "distress":
        return "excluded", "Insolvency or solvency doubt reported"
    if gate == "fail":
        return "excluded", "Loss-making or burning cash" if row.get("research_lane") == "turnaround_research" else "Weak financial strength score"
    if gate == "specialist":
        return "specialist", "Bank, insurer or property: needs sector-specific measures"
    if gate == "unknown":
        return "watch", "Earnings or cash flow data missing"
    relative = as_number(row.get("peer_relative_pp"))
    if not row["panic_lane"]:
        if relative is None:
            return "watch", "No reliable sector comparison"
        if relative > near_limit:
            return "watch", "Gap to its sector is below the trigger"
    open_points = []
    if gate != "pass":
        open_points.append("financial strength not confirmed")
    if row.get("valuation_band") != "cheap":
        open_points.append({"unknown": "valuation not established", "mixed": "valuation mixed"}.get(row.get("valuation_band"), "not cheap on trailing figures"))
    if row.get("research_lane") == "cyclical_research":
        open_points.append("needs mid-cycle earnings")
    if cause not in BENIGN:
        open_points.append("cause not established" if cause == "unknown" else f"{row['cause_label'].lower()} to assess")
    if row.get("liquidity_gate") != "screen_pass_only":
        open_points.append("liquidity below floor or unknown")
    if row.get("price_freshness") != "recent":
        open_points.append("price date needs checking")
    if not open_points:
        return "priority", "Passes all four checks; research still required"
    text = "; ".join(open_points)
    return "review", text[0].upper() + text[1:]


def score(row: dict, candidate_limit: float) -> dict:
    """Four equal parts of 25. Anything unknown earns nothing."""
    f, tests = as_number(row.get("f_score")), as_number(row.get("f_score_tests")) or 0
    passes, known = as_number(row.get("valuation_passes")), as_number(row.get("valuation_known")) or 0
    relative = as_number(row.get("peer_relative_pp"))
    points = {
        "v2_quality_points": 25 * f / 9 if f is not None and tests >= SETTINGS["v2"]["f_score_min_tests"] else 0,
        "v2_value_points": 25 * passes / 3 if passes is not None and known >= 2 else 0,
        "v2_peer_points": 25 * min(max(relative / candidate_limit, 0), 1) if relative is not None else 0,
        "v2_cause_points": 25 if row["cause"] in BENIGN else 0,
    }
    points = {k: round(v, 1) for k, v in points.items()}
    return {**points, "v2_score": round(sum(points.values()))}


def enrich(frame: pd.DataFrame, marks: dict, today: str, *, limits: dict, sectors: dict, fetch=ann.fetch_feed, store_path=ann.STORE_PATH) -> pd.DataFrame:
    """Add V2 fields to every flagged company. `limits` maps window to (candidate, near miss)."""
    out = frame.copy()
    for column in V2_COLUMNS:
        if column not in out:
            out[column] = None
    out[V2_COLUMNS] = out[V2_COLUMNS].astype(object)
    store = ann.load_store(store_path)
    if out.empty:
        ann.save_store(store, store_path)
        return out
    sectors = {**sectors, **{str(r["ticker"]): r["sector"] for _, r in out.iterrows() if isinstance(r.get("sector"), str) and r["sector"]}}
    signals = out["signal_type"].isin(["candidate", "near_miss"])
    counts = out.loc[signals, "ticker"].map(sectors).value_counts()
    for index, series in out[signals].iterrows():
        row = {k: (None if not isinstance(v, (list, dict)) and pd.isna(v) else v) for k, v in series.to_dict().items()}
        ticker = str(row["ticker"])
        window = main_window(row, limits)
        field, column, days = WINDOWS[window]
        sector = sectors.get(ticker, "")
        peers, basis, count = peer_move(ticker, sector, field, marks, sectors)
        market = universe_move(ticker, field, marks)
        move = as_number(row.get(column))
        end = str(row.get("price_date") or today)
        start = (pd.Timestamp(end) - pd.Timedelta(days=days)).date().isoformat()
        entry = ann.update_store(store, ticker, fetch(ticker.replace(".AX", "")), today)
        news = [t.strip() for t in str(row.get("news_headlines") or "").split(" | ") if t.strip()]
        row.update(ann.classify(ticker=ticker, company=str(row.get("company") or ""), entry=entry, news=news, start=start, end=end, stock_move=move, peer_move=peers, market_move=market))
        row.update(
            peer_relative_pp=round(move - peers, 2) if move is not None and peers is not None else None,
            peer_window=window, peer_basis=basis, peer_count=count,
            sector_flag_count=int(counts.get(sector, 0)) if sector else 0,
            panic_lane=row.get("market_context") == "systemic_selloff",
        )
        row["quality_gate"] = quality_gate(row)
        row["v2_tier"], row["v2_reason"] = tier(row, limits[window][1])
        row.update(score(row, limits[window][0]))
        for key in V2_COLUMNS:
            out.at[index, key] = row.get(key)
    ann.save_store(store, store_path)
    return out
