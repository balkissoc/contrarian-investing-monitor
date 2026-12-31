"""Forward test of every rule, side by side, from the first tradable close.

Each episode is measured several ways: from its first signal, from the first day it met
the original candidate rule (the control), and from the first day it met the V2 rule.
Returns are compared with the A300 ETF and with an equal-weighted universe using the
company list recorded on the signal date. Today's facts are never backfilled.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from research import SETTINGS, write_json

HORIZONS = {"5d": ("sessions", 5), "20d": ("sessions", 20), "60d": ("sessions", 60), "12m": ("months", 12), "24m": ("months", 24), "36m": ("months", 36)}
MEASURES = ("net_return", "benchmark", "excess", "equal_weight", "excess_ew")
COHORT_COLUMNS = ["cohort", "ticker", "signal_date", "signal_type", "settings_version", "research_lane", "attention_score", "v2_tier", "v2_score", "cause", "panic_lane", "entry_date", "entry_raw_close", "latest_date", "status", "entry_rule", "cost_bps"] + [f"{m}_{h}_pct" for h in HORIZONS for m in MEASURES]
FOCUS = {"priority", "review"}
# Events whose holding periods overlap are not independent. Resample whole blocks at
# least as long as the holding period, and give no verdict on fewer than six blocks.
BLOCK_WEEKS = {"5d": 1, "20d": 4, "60d": 13, "12m": 52, "24m": 104, "36m": 156}
MIN_BLOCKS, MIN_EVENTS = 6, 50


def episodes(log: pd.DataFrame) -> list[pd.DataFrame]:
    """Group a company's signals when they are no more than the configured gap apart."""
    out = []
    if log.empty:
        return out
    for _, rows in log.groupby("ticker"):
        # Sorting keeps the type known on the first day; there is no hindsight upgrade.
        rows = rows.assign(_day=pd.to_datetime(rows["signal_date"], errors="coerce")).dropna(subset=["_day"])
        rows = rows.sort_values(["_day", "signal_type"], kind="stable").drop_duplicates("_day")
        if rows.empty:
            continue
        gap = rows["_day"].diff().dt.days > SETTINGS["episode_gap_days"]
        if "settings_version_at_signal" in rows:
            # Restart at the rule change, so old and new rules begin counting together.
            current = rows["settings_version_at_signal"].fillna("") == SETTINGS["version"]
            gap |= current & ~current.shift(fill_value=False)
        number = gap.cumsum()
        out.extend(group.drop(columns="_day") for _, group in rows.groupby(number))
    return out


def event_anchors(log: pd.DataFrame) -> list[dict]:
    return [group.iloc[0].to_dict() for group in episodes(log)]


def cohort_anchors(log: pd.DataFrame) -> list[dict]:
    """First day each rule was met. An upgraded near miss counts as a candidate from the upgrade."""
    out = []
    for group in episodes(log):
        out.append({**group.iloc[0].to_dict(), "cohort": "episode_start"})
        hit = group[group["signal_type"] == "candidate"]
        if len(hit):
            out.append({**hit.iloc[0].to_dict(), "cohort": "control_candidate"})
        if "v2_tier_at_signal" in group:
            hit = group[group["v2_tier_at_signal"].isin(FOCUS)]
            if len(hit):
                out.append({**hit.iloc[0].to_dict(), "cohort": "v2_focus"})
    return out


def net_return(start: float, end: float) -> float:
    half_cost = SETTINGS["simulation_round_trip_cost_bps"] / 20000
    return (end * (1 - half_cost) / (start * (1 + half_cost)) - 1) * 100


def price_panel(histories: dict) -> pd.DataFrame:
    return pd.DataFrame({t: h[1] for t, h in histories.items() if t != SETTINGS["market_benchmark"]}).sort_index() if histories else pd.DataFrame()


def load_members(reports_dir) -> dict[str, list[str]]:
    """Company lists as they stood on each scan date."""
    out = {}
    for path in sorted(reports_dir.glob("universe_20*.csv")):
        try:
            out[path.stem.replace("universe_", "")] = pd.read_csv(path)["ticker"].astype(str).tolist()
        except (OSError, ValueError, KeyError):
            continue
    return out


def members_on(members: dict[str, list[str]], day: str) -> list[str]:
    """Latest list on or before the date; the first recorded list for earlier signals."""
    if not members:
        return []
    earlier = [d for d in members if d <= day]
    return members[max(earlier) if earlier else min(members)]


def equal_weight_return(panel: pd.DataFrame, tickers: list[str], entry, end) -> float | None:
    if panel.empty or entry not in panel.index or end not in panel.index:
        return None
    columns = [t for t in tickers if t in panel.columns]
    pair = panel.loc[[entry, end], columns]
    pair = pair.loc[:, pair.notna().all()]
    if not columns or pair.shape[1] < max(100, .8 * len(tickers)):
        return None
    half_cost = SETTINGS["simulation_round_trip_cost_bps"] / 20000
    return float((pair.loc[end] * (1 - half_cost) / (pair.loc[entry] * (1 + half_cost)) - 1).mean() * 100)


def measure_event(row: dict, histories: dict, today: str, panel: pd.DataFrame | None = None, members: dict | None = None) -> dict:
    result = {
        "cohort": row.get("cohort", "episode_start"),
        "ticker": row["ticker"], "signal_date": row["signal_date"], "signal_type": row["signal_type"],
        "settings_version": row.get("settings_version_at_signal", ""), "research_lane": row.get("research_lane_at_signal", ""),
        "attention_score": row.get("attention_score_at_signal", ""), "v2_tier": row.get("v2_tier_at_signal", ""),
        "v2_score": row.get("v2_score_at_signal", ""), "cause": row.get("cause_at_signal", ""),
        "panic_lane": row.get("market_context_at_signal") == "systemic_selloff", "status": "history_unavailable",
        "entry_rule": "First available close strictly after scan date; observation only",
        "cost_bps": SETTINGS["simulation_round_trip_cost_bps"],
    }
    history = histories.get(row["ticker"])
    if history is None:
        return result
    raw, adjusted = history
    adjusted = adjusted[(adjusted > 0) & (adjusted.index <= pd.Timestamp(today))]
    possible = adjusted[adjusted.index > pd.Timestamp(row["signal_date"])]
    if possible.empty:
        result["status"] = "awaiting_entry"
        return result
    entry = possible.index[0]
    if (entry - pd.Timestamp(row["signal_date"])).days > 7 or entry not in raw.index:
        result["status"] = "entry_gap_requires_review"
        return result
    result.update(entry_date=entry.date().isoformat(), entry_raw_close=float(raw.loc[entry]), latest_date=adjusted.index[-1].date().isoformat())
    result["status"] = "current" if (pd.Timestamp(today) - adjusted.index[-1]).days <= 5 else "stale_history"
    benchmark = histories.get(SETTINGS["market_benchmark"])
    benchmark = benchmark[1] if benchmark else pd.Series(dtype=float)
    tickers = members_on(members or {}, str(row["signal_date"]))
    for label, (unit, length) in HORIZONS.items():
        if unit == "sessions":
            if len(possible) <= length:
                continue
            end = possible.index[length]
        else:
            target = entry + pd.DateOffset(months=length)
            eligible = possible[possible.index >= target]
            if eligible.empty:
                continue
            end = eligible.index[0]
            if (end - target).days > 7:
                continue
        ret = net_return(float(adjusted.loc[entry]), float(adjusted.loc[end]))
        result[f"net_return_{label}_pct"] = round(ret, 4)
        if entry in benchmark.index and end in benchmark.index and benchmark.loc[entry] > 0:
            bench = net_return(float(benchmark.loc[entry]), float(benchmark.loc[end]))
            result[f"benchmark_{label}_pct"] = round(bench, 4)
            result[f"excess_{label}_pct"] = round(ret - bench, 4)
        equal = equal_weight_return(panel, tickers, entry, end) if panel is not None else None
        if equal is not None:
            result[f"equal_weight_{label}_pct"] = round(equal, 4)
            result[f"excess_ew_{label}_pct"] = round(ret - equal, 4)
    return result


def summarise(events: pd.DataFrame, horizon: str, column: str = "excess_ew") -> dict:
    """Average excess return with a block-resampled 95% range and a plain verdict."""
    data = events[events["status"] == "current"][["entry_date", f"{column}_{horizon}_pct"]].dropna()
    values = pd.to_numeric(data.iloc[:, 1])
    out = {"events": len(values), "blocks": 0, "mean_pp": None, "median_pp": None, "low_pp": None, "high_pp": None, "beat_pct": None, "verdict": "No results yet"}
    if values.empty:
        return out
    weeks = (pd.to_datetime(data["entry_date"]) - pd.Timestamp("2020-01-06")).dt.days // (7 * BLOCK_WEEKS[horizon])
    blocks = [group.to_numpy(float) for _, group in values.groupby(weeks)]
    out.update(blocks=len(blocks), mean_pp=round(float(values.mean()), 2), median_pp=round(float(values.median()), 2), beat_pct=round(float((values > 0).mean() * 100), 1), verdict="Too early to judge")
    if len(blocks) >= MIN_BLOCKS and len(values) >= MIN_EVENTS:
        random = np.random.default_rng(20270101)
        totals = np.array([[b.sum(), len(b)] for b in blocks])
        picks = totals[random.integers(0, len(blocks), (4000, len(blocks)))].sum(axis=1)
        low, high = np.percentile(picks[:, 0] / picks[:, 1], [2.5, 97.5])
        out.update(low_pp=round(float(low), 2), high_pp=round(float(high), 2), verdict="Ahead of benchmark" if low > 0 else "Behind benchmark" if high < 0 else "No clear difference")
    return out


def rule_groups(output: pd.DataFrame) -> list[tuple[str, str, pd.DataFrame]]:
    now = output["settings_version"].fillna("") == SETTINGS["version"]
    start = output["cohort"] == "episode_start"
    focus, control = output["cohort"] == "v2_focus", output["cohort"] == "control_candidate"
    before = output["settings_version"].fillna("") == SETTINGS["previous_version"]
    normal = ~output["panic_lane"].fillna(False).astype(bool)
    return [
        ("v2_focus", "New rules: focus list", output[now & focus & normal]),
        ("v2_priority", "New rules: priority only", output[now & focus & normal & (output["v2_tier"] == "priority")]),
        ("control", "Original rules: candidates", output[now & control & normal]),
        ("excluded", "What the new rules rejected", output[now & start & normal & (output["v2_tier"] == "excluded")]),
        ("panic", "Market-wide sell-offs", output[now & start & ~normal]),
        ("before_fix", "Before the price fix: candidates", output[before & control]),
    ]


def update_validation(log: pd.DataFrame, histories: dict, today: str, reports_dir) -> pd.DataFrame:
    panel, members = price_panel(histories), load_members(reports_dir)
    rows = [measure_event(row, histories, today, panel, members) for row in cohort_anchors(log)]
    output = pd.DataFrame(rows, columns=COHORT_COLUMNS)
    output.to_csv(reports_dir / "event_validation.csv", index=False)
    starts = output[output["cohort"] == "episode_start"]
    prospective = starts[starts["settings_version"].fillna("") == SETTINGS["version"]]
    summary = {
        "as_of": today, "settings_version": SETTINGS["version"], "benchmark": SETTINGS["market_benchmark"],
        "prospective_events": len(prospective), "legacy_events": len(starts) - len(prospective),
        "unavailable_or_stale": int((~starts["status"].isin(["current", "awaiting_entry"])).sum()),
        "minimum_blocks": MIN_BLOCKS, "minimum_events": MIN_EVENTS,
        "groups": [{"key": key, "label": label, "signals": len(frame),
                    "horizons": {h: summarise(frame, h) for h in HORIZONS},
                    "vs_a300": {h: summarise(frame, h, "excess") for h in ("20d", "60d")}} for key, label, frame in rule_groups(output)],
    }
    write_json(reports_dir / "validation_summary.json", summary)
    from portfolio_sim import update_portfolios
    update_portfolios(output, histories, panel, members, today, reports_dir)
    return output
