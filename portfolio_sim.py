"""Could the rule actually be held? A simple fixed-slot portfolio, not a trade record.

Equal slots, entry at the first close after the signal, a fixed holding period, cash
earning nothing, no leverage. Signals that arrive when every slot is full are missed,
exactly as they would be in practice. The holding period is a test setting, not advice.
"""
from __future__ import annotations

import pandas as pd

from research import SETTINGS, write_json


def simulate(events: pd.DataFrame, panel: pd.DataFrame, *, start, slots: int, hold: int, cost_bps: float, rank: str) -> dict:
    prices = panel[panel.index >= pd.Timestamp(start)]
    if prices.empty:
        return {}
    half = cost_bps / 20000
    queue: dict = {}
    for _, event in events[events["status"].isin(["current", "stale_history"])].dropna(subset=["entry_date"]).iterrows():
        queue.setdefault(pd.Timestamp(event["entry_date"]), []).append((-(pd.to_numeric(event[rank], errors="coerce") if pd.notna(event[rank]) else 0), event["ticker"]))
    cash, held, nav, invested = 1.0, {}, [], []
    taken = missed = closed = wins = stale = 0
    for day, (date, today) in enumerate(prices.iterrows()):
        for ticker, position in list(held.items()):
            price = today.get(ticker)
            if pd.notna(price):
                position["last"] = float(price)
            else:
                stale += 1  # A halt keeps the last price; it is counted, not hidden.
            if day - position["day"] >= hold and pd.notna(price):
                proceeds = position["units"] * float(price) * (1 - half)
                cash += proceeds
                closed += 1
                wins += proceeds > position["cost"]
                del held[ticker]
        equity = cash + sum(p["units"] * p["last"] for p in held.values())
        for _, ticker in sorted(queue.get(date, [])):
            price = today.get(ticker)
            if ticker in held or pd.isna(price):
                continue
            stake = min(equity / slots, cash)
            if len(held) >= slots or stake < equity / slots * .5:
                missed += 1
                continue
            held[ticker] = {"units": stake / (float(price) * (1 + half)), "last": float(price), "day": day, "cost": stake}
            cash -= stake
            taken += 1
        equity = cash + sum(p["units"] * p["last"] for p in held.values())
        nav.append(equity)
        invested.append(1 - cash / equity)
    series = pd.Series(nav, index=prices.index)
    return {"series": series, "return_pct": round((series.iloc[-1] - 1) * 100, 2), "max_drawdown_pct": round(float((series / series.cummax().clip(lower=1) - 1).min() * 100), 2),
            "average_invested_pct": round(sum(invested) / len(invested) * 100, 1), "taken": taken, "missed": missed, "closed": closed,
            "closed_winners_pct": round(wins / closed * 100, 1) if closed else None, "stale_marks": stale}


def equal_weight_index(panel: pd.DataFrame, members: dict, start) -> pd.Series:
    """Daily-rebalanced mean of the universe recorded on or before each date; no costs."""
    from validation import members_on
    prices = panel[panel.index >= pd.Timestamp(start)]
    moves = prices.pct_change(fill_method=None)
    level, out = 1.0, []
    for date, row in moves.iterrows():
        names = [t for t in members_on(members, date.date().isoformat()) if t in moves.columns]
        change = row[names].mean() if names else float("nan")
        level *= 1 + (float(change) if pd.notna(change) else 0)
        out.append(level)
    return pd.Series(out, index=prices.index)


def update_portfolios(output: pd.DataFrame, histories: dict, panel: pd.DataFrame, members: dict, today: str, reports_dir) -> dict:
    settings = SETTINGS["portfolio"]
    benchmark = histories.get(SETTINGS["market_benchmark"])
    current = output["settings_version"].fillna("") == SETTINGS["version"]
    runs = {}
    if not panel.empty and members and benchmark is not None:
        live = output[current & output["entry_date"].notna()]
        options = dict(slots=settings["slots"], hold=settings["hold_sessions"], cost_bps=SETTINGS["simulation_round_trip_cost_bps"])
        # Stay on the market calendar so a stray provider date cannot add a session.
        panel = panel[panel.index.isin(benchmark[1].index)]
        plans = []
        if len(live):
            begin = live["entry_date"].min()
            plans.append(("live", begin, [("v2_focus", "New rules", output[current & (output["cohort"] == "v2_focus")], "v2_score"),
                                          ("control", "Original rules", output[current & (output["cohort"] == "control_candidate")], "attention_score")]))
        old = output[~current & (output["cohort"] == "control_candidate") & output["entry_date"].notna()]
        if len(old):
            plans.append(("before_fix", old["entry_date"].min(), [("control", "Original rules", old, "attention_score")]))
        for name, begin, rules in plans:
            lines = []
            for key, label, events, rank in rules:
                result = simulate(events, panel, start=begin, rank=rank, **options)
                if result:
                    lines.append({"key": key, "label": label, **result})
            window = panel.index[panel.index >= pd.Timestamp(begin)]
            if not len(window):
                continue
            a300 = benchmark[1].reindex(window).ffill()
            equal = equal_weight_index(panel, members, begin)
            for key, label, series in (("equal_weight", "Equal-weighted universe", equal), ("a300", "A300 ETF", a300 / a300.iloc[0])):
                lines.append({"key": key, "label": label, "series": series, "return_pct": round((float(series.iloc[-1]) - 1) * 100, 2)})
            for line in lines:
                line["values"] = [round((float(v) - 1) * 100, 2) for v in line.pop("series")]
            runs[name] = {"start": begin, "dates": [d.date().isoformat() for d in window], "lines": lines}
    result = {"as_of": today, "slots": settings["slots"], "hold_sessions": settings["hold_sessions"], "cost_bps": SETTINGS["simulation_round_trip_cost_bps"], "runs": runs}
    write_json(reports_dir / "portfolio_sim.json", result)
    return result
