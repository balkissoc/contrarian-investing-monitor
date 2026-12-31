from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
from charts import price_line
from research import read_json
from research_ui import card_context, workspace, validation_panel
from strategy_v2 import FOCUS, TIERS

from monitor_metrics import attention_band, attention_score, risk_gate

REPORTS_DIR = Path("reports")
SUMMARY_PATH = REPORTS_DIR / "latest_summary.md"
CANDIDATES_PATH = REPORTS_DIR / "latest_candidates.csv"
NEAR_MISSES_PATH = REPORTS_DIR / "latest_near_misses.csv"
PERFORMANCE_PATH = REPORTS_DIR / "performance_log.csv"
DASHBOARD_PATH = Path("index.html")
HISTORY_PATH = REPORTS_DIR / "price_history.json"


def esc(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass
    return html.escape(str(value))


def as_float(value: Any) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def fmt_price(value: Any) -> str:
    number = as_float(value)
    return "—" if number is None else f"A${number:,.2f}"


def fmt_pct(value: Any) -> str:
    number = as_float(value)
    return "—" if number is None else f"{number:+.2f}%"


def fmt_market_cap(value: Any) -> str:
    number = as_float(value)
    if number is None:
        return "Unverified"
    if number >= 1_000_000_000:
        return f"A${number / 1_000_000_000:.2f}b"
    if number >= 1_000_000:
        return f"A${number / 1_000_000:.0f}m"
    return f"A${number:,.0f}"


def fmt_int(value: Any) -> str:
    number = as_float(value)
    return "—" if number is None else f"{int(number):,}"


def fmt_date(value: Any) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return "—"
    return pd.Timestamp(parsed).strftime("%d %b %Y")


def read_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except Exception:
        return pd.DataFrame()


def parse_summary() -> dict[str, Any]:
    text = SUMMARY_PATH.read_text(encoding="utf-8") if SUMMARY_PATH.exists() else ""

    def capture(pattern: str, default: str = "") -> str:
        match = re.search(pattern, text, flags=re.MULTILINE)
        return match.group(1).strip() if match else default

    def capture_int(pattern: str, default: int = 0) -> int:
        raw = capture(pattern)
        try:
            return int(raw.replace(",", ""))
        except Exception:
            return default

    thresholds = {
        "min_market_cap": capture(r"^- Minimum market capitalisation:\s*A\$([\d,]+)", "500,000,000"),
        "candidate_1d": capture(r"^- Candidate 1-day fall:\s*([-\d.]+)%", "-7"),
        "candidate_5d": capture(r"^- Candidate 5-day fall:\s*([-\d.]+)%", "-12"),
        "candidate_20d": capture(r"^- Candidate 20-day fall:\s*([-\d.]+)%", "-20"),
        "near_1d": capture(r"^- Near-miss 1-day fall:\s*([-\d.]+)%", "-4"),
        "near_5d": capture(r"^- Near-miss 5-day fall:\s*([-\d.]+)%", "-8"),
        "near_20d": capture(r"^- Near-miss 20-day fall:\s*([-\d.]+)%", "-15"),
    }

    status_counts: dict[str, int] = {}
    status_match = re.search(r"## Scan status\s*(.*?)(?:\n## |\Z)", text, flags=re.DOTALL)
    if status_match:
        for key, count in re.findall(r"^-\s*([^:]+):\s*(\d+)\s*$", status_match.group(1), flags=re.MULTILINE):
            status_counts[key.strip()] = int(count)

    return {
        "run_time": capture(r"^Run time:\s*(.+)$", "Unknown"),
        "total_scanned": capture_int(r"^Watchlist scanned:\s*(\d+)$"),
        "candidates": capture_int(r"^Candidates found:\s*(\d+)$"),
        "near_misses": capture_int(r"^Near misses found:\s*(\d+)$"),
        "thresholds": thresholds,
        "status_counts": status_counts,
    }


def run_timestamp(value: str) -> pd.Timestamp | None:
    for fmt in ("%d %b %Y %H:%M:%S AWST", "%Y-%m-%d %H:%M:%S UTC"):
        try:
            parsed = pd.Timestamp(pd.to_datetime(value, format=fmt, errors="raise"))
            if fmt.endswith("UTC"):
                parsed = parsed.tz_localize("UTC").tz_convert("Australia/Perth")
            else:
                parsed = parsed.tz_localize("Australia/Perth")
            return parsed
        except Exception:
            continue
    return None


def display_run_time(value: str) -> str:
    parsed = run_timestamp(value)
    return parsed.strftime("%d %b %Y, %H:%M AWST") if parsed is not None else value


def freshness_banner(value: str) -> str:
    parsed = run_timestamp(value)
    if parsed is None:
        return '<div class="coverage-warning" role="status">Scan freshness is unknown. Check the latest workflow run before relying on these results.</div>'
    stale = pd.Timestamp.now(tz="UTC") - parsed > pd.Timedelta(hours=96)
    return f'<div class="coverage-warning" role="status" data-freshness-at="{parsed.isoformat()}" {"" if stale else "hidden"}><strong>Stale scan.</strong> The last scan is more than 96 hours old. These are historical signals; check the workflow before relying on them.</div>'


def split_pipe(value: Any, *, keep_empty: bool = False) -> list[str]:
    text = str(value or "")
    if text.lower() == "nan":
        return []
    return [part.strip() for part in text.split("|") if keep_empty or part.strip()]


def safe_external_url(value: Any) -> str:
    text = str(value or "").strip()
    if text.startswith(("https://", "http://")):
        return html.escape(text, quote=True)
    return ""


def classification_label(value: Any) -> str:
    text = str(value or "").strip().replace("_", " ")
    if not text or text.lower() in {"nan", "not run", "not run limit reached"}:
        return ""
    return text.title()


def prepare_signals(df: pd.DataFrame, thresholds: dict[str, str]) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    candidate_thresholds = (
        float(thresholds["candidate_1d"]),
        float(thresholds["candidate_5d"]),
        float(thresholds["candidate_20d"]),
    )
    out["dashboard_score"] = out.apply(
        lambda row: attention_score(
            row.get("one_day_pct"), row.get("five_day_pct"), row.get("twenty_day_pct"),
            row.get("volume_spike_vs_20d"), candidate_thresholds=candidate_thresholds,
        ), axis=1,
    )
    out["dashboard_band"] = out["dashboard_score"].map(attention_band)
    gates = out.apply(
        lambda row: risk_gate(
            row.get("avoid_flags"), row.get("market_cap_aud_approx"),
            row.get("openai_classification"), row.get("news_headlines"),
        ), axis=1,
    )
    out["dashboard_gate"] = [gate[0] for gate in gates]
    out["dashboard_gate_label"] = [gate[1] for gate in gates]
    out = out.sort_values(
        ["dashboard_score", "one_day_pct", "five_day_pct", "twenty_day_pct"],
        ascending=[False, True, True, True], na_position="last",
    ).reset_index(drop=True)
    out["dashboard_rank"] = range(1, len(out) + 1)
    return out


def signal_history_map(performance: pd.DataFrame) -> dict[str, dict[str, Any]]:
    if performance.empty or "ticker" not in performance.columns:
        return {}
    perf = performance.copy()
    perf["signal_date_dt"] = pd.to_datetime(perf.get("signal_date"), errors="coerce")
    result: dict[str, dict[str, Any]] = {}
    for ticker, group in perf.groupby(perf["ticker"].astype(str)):
        dates = group["signal_date_dt"].dropna().sort_values().drop_duplicates()
        if not dates.empty:
            result[ticker] = {"first_date": dates.iloc[0], "last_date": dates.iloc[-1], "signal_days": len(dates)}
    return result


def movement_chip(label: str, value: Any) -> str:
    number = as_float(value)
    if number is None:
        tone = "neutral"
    elif number <= -15:
        tone = "severe"
    elif number <= -7:
        tone = "warning"
    elif number < 0:
        tone = "soft-warning"
    else:
        tone = "positive"
    return f'<div class="movement-chip {tone}"><span>{esc(label)}</span><strong>{fmt_pct(number)}</strong></div>'


def headline_details(row: pd.Series) -> str:
    headlines = split_pipe(row.get("news_headlines", ""))
    sources = split_pipe(row.get("news_sources", ""), keep_empty=True)
    urls = split_pipe(row.get("news_urls", ""), keep_empty=True)
    published = split_pipe(row.get("news_published", ""), keep_empty=True)
    if not headlines:
        return '<p class="context-note">No recent news context was returned. Check official ASX announcements manually.</p>'
    items: list[str] = []
    for index, title in enumerate(headlines[:5]):
        source = sources[index] if index < len(sources) else ""
        url = safe_external_url(urls[index]) if index < len(urls) else ""
        title_html = f'<a href="{url}" target="_blank" rel="noopener noreferrer">{esc(title)}</a>' if url else esc(title)
        date = fmt_date(published[index]) if index < len(published) and published[index] else ""
        attribution = " · ".join(value for value in (source, date) if value and value != "—")
        source_html = f'<span>{esc(attribution)}</span>' if attribution else ""
        items.append(f"<li>{title_html}{source_html}</li>")
    return f'<details class="signal-details"><summary>News context ({len(headlines)})</summary><ul>{"".join(items)}</ul></details>'


GATES = {"pass": "Strong", "borderline": "Borderline", "partial": "Profitable; score pending", "fail": "Weak", "specialist": "Specialist check", "unknown": "Not established"}
SPANS = {"1D": "1 day", "5D": "5 days", "20D": "20 days"}
BANDS = {"cheap": "Cheap", "mixed": "Mixed", "not_cheap": "Not cheap", "specialist": "Specialist check", "unknown": "Not established"}


def clean(value: Any) -> str:
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in {"nan", "none"} else text


def pp(value: Any) -> str:
    number = as_float(value)
    return "—" if number is None else f"{number:+.1f} pts"


def strength(row: pd.Series) -> tuple[str, str]:
    """Label plus the evidence behind it."""
    gate = clean(row.get("quality_gate"))
    if not gate:
        lane = clean(row.get("research_lane"))
        gate = {"turnaround_research": "fail", "sector_specialist": "specialist", "core_research": "partial", "cyclical_research": "partial"}.get(lane, "unknown")
    score, tests = as_float(row.get("f_score")), as_float(row.get("f_score_tests"))
    if clean(row.get("research_lane")) == "turnaround_research":
        return "Weak", "Loss or cash burn"
    if score is not None and tests:
        if gate == "partial":
            return "Profitable; too few tests", f"{score:.0f} of {tests:.0f} tests passed, 7 needed"
        return GATES[gate], f"{score:.0f} of {tests:.0f} tests passed"
    return GATES[gate], ""


def checks(row: pd.Series) -> str:
    """Four equal checks, with what each one found."""
    if not clean(row.get("v2_tier")):
        return ""
    pe, fcf, ev = as_float(row.get("pe_ratio")), as_float(row.get("fcf_yield_pct")), as_float(row.get("ev_ebitda"))
    multiples = " · ".join(text for text in (f"P/E {pe:.1f}" if pe is not None else "", f"free cash flow yield {fcf:.1f}%" if fcf is not None else "", f"EV/EBITDA {ev:.1f}" if ev is not None else "") if text) or "Multiples unavailable"
    label, evidence = strength(row)
    detail = clean(row.get("f_score_detail"))
    url = safe_external_url(clean(row.get("cause_url")))
    found = esc(clean(row.get("cause_evidence")))
    found = f'<a href="{url}" target="_blank" rel="noopener noreferrer">{found}</a>' if url else found
    peers = f"{pp(row.get('peer_relative_pp'))} against the median of {fmt_int(row.get('peer_count'))} {esc(clean(row.get('peer_basis')))} peers over {SPANS.get(clean(row.get('peer_window')), '')}" if as_float(row.get("peer_relative_pp")) is not None else f"No comparison: {esc(clean(row.get('peer_basis')))}"
    rows = (
        ("Financial strength", "v2_quality_points", f"{esc(label)}{'. ' + esc(evidence) if evidence else ''}" + (f"<small>{esc(detail)}<br>Year to {fmt_date(row.get('f_score_period'))}</small>" if detail else "")),
        ("Valuation", "v2_value_points", f"{esc(BANDS.get(clean(row.get('valuation_band')), 'Not established'))}. {esc(multiples)}<small>{esc(clean(row.get('valuation_note')))}</small>"),
        ("Fall against sector", "v2_peer_points", peers),
        ("Likely cause", "v2_cause_points", f"{esc(clean(row.get('cause_label')))}<small>{esc(clean(row.get('cause_source')))}: {found}</small>"),
    )
    body = "".join(f'<tr><th scope="row">{name}</th><td>{text}</td><td class="num">{as_float(row.get(points)) or 0:.0f} / 25</td></tr>' for name, points, text in rows)
    return f'<div class="table-wrap"><table class="checks"><thead><tr><th>Check</th><th>What it found</th><th class="num">Points</th></tr></thead><tbody>{body}</tbody></table></div>'


def signal_rows(df: pd.DataFrame, performance: pd.DataFrame, charts: dict) -> str:
    history = signal_history_map(performance)
    out: list[str] = []
    for _, row in df.iterrows():
        full = clean(row.get("ticker")); ticker = full.replace(".AX", ""); company = clean(row.get("company"))
        near = clean(row.get("signal_type")) == "near_miss"
        tier = clean(row.get("v2_tier")) or "pending"
        window = clean(row.get("peer_window")) or max((("1D", as_float(row.get("one_day_pct")) or 0, 7), ("5D", as_float(row.get("five_day_pct")) or 0, 12), ("20D", as_float(row.get("twenty_day_pct")) or 0, 20)), key=lambda w: -w[1] / w[2])[0]
        fall = row.get({"1D": "one_day_pct", "5D": "five_day_pct", "20D": "twenty_day_pct"}[window])
        relative = row.get("peer_relative_pp")
        if as_float(relative) is None and tier == "pending":
            relative = row.get({"5D": "sector_relative_five_day_pp", "20D": "sector_relative_twenty_day_pp"}.get(window, ""))
        label, evidence = strength(row)
        cause = clean(row.get("cause_label")) or "Checked from next scan"
        band = BANDS.get(clean(row.get("valuation_band")), "Checked from next scan" if tier == "pending" else "Not established")
        score = as_float(row.get("v2_score"))
        shared = as_float(row.get("sector_flag_count")) or 0
        alert = clean(row.get("alert_status"))
        record = history.get(full, {}); first = record.get("first_date")
        volume = as_float(row.get("volume_spike_vs_20d")); cap = as_float(row.get("market_cap_aud_approx"))
        flags = clean(row.get("avoid_flags"))
        rationale = clean(row.get("openai_rationale")); rationale = "" if "not run" in rationale.lower() else rationale
        ai = classification_label(row.get("openai_classification"))
        asx_url = f"https://www.asx.com.au/markets/company/{quote(ticker.lower())}"; yahoo_url = f"https://au.finance.yahoo.com/quote/{quote(full)}"
        searchable = " ".join((ticker, company, cause, clean(row.get("sector")), clean(row.get("industry")), flags)).lower()
        notes = []
        if shared >= 2:
            notes.append(f"{shared:.0f} companies from {esc(clean(row.get('sector')))} are flagged today. Check for one shared cause before treating them as separate ideas.")
        if clean(row.get("panic_lane")) == "True":
            notes.append("Market-wide sell-off: measured as its own group.")
        if flags:
            notes.append(f"Headline terms to verify: {esc(flags)}.")
        out.append(f"""<tr class="signal-row" id="signal-{esc(ticker.lower())}" data-tier="{esc(tier)}" data-search="{html.escape(searchable, quote=True)}" data-score="{score if score is not None else -1:.0f}" data-attention="{as_float(row.get('dashboard_score')) or 0:.0f}" data-fall="{as_float(fall) or 0}" data-relative="{as_float(relative) or 0}" data-ticker="{esc(ticker)}" data-fresh="{'1' if alert in {'new', 'changed'} else '0'}">
          <td class="c-company"><button type="button" class="expand" aria-expanded="false" aria-controls="detail-{esc(ticker.lower())}"><strong>{esc(ticker)}</strong><span>{esc(company)}</span></button><div class="tags"><span class="tier {esc(tier)}">{esc(TIERS.get(tier, 'Awaiting scan'))}</span><span class="kind">{'Near miss' if near else 'Candidate'}</span>{f'<span class="fresh">{esc(alert.title())}</span>' if alert in {'new', 'changed'} else ''}</div></td>
          <td class="c-chart">{price_line(charts.get(full), label=ticker)}</td>
          <td class="c-fall num" data-label="Fall"><strong>{fmt_pct(fall)}</strong><small>over {SPANS[window]}</small></td>
          <td class="c-peer num" data-label="Against sector"><strong>{pp(relative)}</strong></td>
          <td class="c-cause" data-label="Likely cause">{esc(cause)}</td>
          <td class="c-strength" data-label="Financial strength">{esc(label)}{f'<small>{esc(evidence)}</small>' if evidence else ''}</td>
          <td class="c-value" data-label="Valuation">{esc(band)}</td>
          <td class="c-score num" data-label="Score"><strong>{'—' if score is None else f'{score:.0f}'}</strong></td></tr>
        <tr class="signal-detail" id="detail-{esc(ticker.lower())}" hidden><td colspan="8"><div class="detail">
          <p class="detail-reason"><strong>{esc(TIERS.get(tier, 'Awaiting the next scan'))}.</strong> {esc(clean(row.get('v2_reason')) or 'The new checks run with the next scan.')}</p>{''.join(f'<p class="notice">{n}</p>' for n in notes)}{checks(row)}
          <div class="facts"><div><span>Price</span><strong>{fmt_price(row.get('last_price'))}</strong></div><div><span>Market value</span><strong>{fmt_market_cap(cap)}</strong></div><div><span>Volume</span><strong>{'—' if volume is None else f'{volume:.2f}× 20-day average'}</strong></div><div><span>1 / 5 / 20 days</span><strong>{fmt_pct(row.get('one_day_pct'))} / {fmt_pct(row.get('five_day_pct'))} / {fmt_pct(row.get('twenty_day_pct'))}</strong></div><div><span>Original attention score</span><strong>{as_float(row.get('dashboard_score')) or 0:.0f} / 100</strong></div><div><span>First flagged</span><strong>{fmt_date(first) if first is not None else '—'} · {int(record.get('signal_days', 0) or 0)} scan days</strong></div></div>
          <p class="footnote">Prices for {fmt_date(row.get('price_date'))}. Trigger: {esc(clean(row.get('trigger')))}.</p>{f'<p class="rationale">AI opinion, not evidence: {esc(ai)}. {esc(rationale)}</p>' if ai and rationale else ''}{headline_details(row)}{card_context(row)}
          <div class="source-actions"><a href="{asx_url}" target="_blank" rel="noopener noreferrer">ASX company and announcements ↗</a><a href="{yahoo_url}" target="_blank" rel="noopener noreferrer">Price history ↗</a></div></div></td></tr>""")
    return "".join(out)


def decision_section(signals: pd.DataFrame, performance: pd.DataFrame) -> str:
    charts = read_json(HISTORY_PATH)
    if signals.empty:
        return '<section class="panel" id="decisions"><div class="empty-state good"><strong>No qualifying falls today</strong><span>No company reached the price thresholds.</span></div></section>'
    tiers = signals.get("v2_tier", pd.Series("", index=signals.index)).map(clean)
    counts = tiers.value_counts()
    focus = int(tiers.isin(FOCUS).sum()); ready = bool((tiers != "").any())
    order = {"priority": 0, "review": 1, "specialist": 2, "watch": 3, "excluded": 4}
    sort = pd.DataFrame({"tier": tiers.map(order).fillna(5), "score": -pd.to_numeric(signals.get("v2_score", pd.Series(0, index=signals.index)), errors="coerce").fillna(0), "attention": -signals["dashboard_score"]})
    signals = signals.loc[sort.sort_values(["tier", "score", "attention"]).index]
    tabs = [("focus", "Focus list", focus), ("specialist", "Banks and property", int(counts.get("specialist", 0))), ("watch", "Watch", int(counts.get("watch", 0))), ("excluded", "Excluded", int(counts.get("excluded", 0))), ("all", "All", len(signals))]
    start = "focus" if focus else "all"
    buttons = "".join(f'<button type="button" data-tier-tab="{key}" aria-pressed="{"true" if key == start else "false"}">{label} <span>{count}</span></button>' for key, label, count in tabs)
    if not ready:
        title, text = f"{len(signals)} companies flagged", "Quality, valuation, sector and cause checks appear after the next scan."
    elif focus:
        title, text = f"{focus} {'company' if focus == 1 else 'companies'} worth researching", f"{int(counts.get('priority', 0))} pass all four checks. {len(signals) - focus} more were flagged but set aside."
    else:
        title, text = "Nothing on the focus list today", f"{len(signals)} companies fell far enough to be flagged; none passed the new checks."
    return f"""<section class="panel" id="decisions"><div class="panel-head"><div><h2>{title}</h2><p>{text}</p></div></div>
      <div class="table-tools"><div class="tabs" role="group" aria-label="Filter by tier">{buttons}</div><label>Search<input type="search" id="signal-search" placeholder="Name or cause"></label><label>Sort by<select id="signal-sort"><option value="default">Tier and score</option><option value="fall">Largest fall</option><option value="relative">Largest fall against sector</option><option value="attention">Original attention score</option><option value="ticker">Ticker</option></select></label><label class="check"><input type="checkbox" id="signal-fresh"> New or changed only</label></div>
      <table class="signals"><thead><tr><th>Company</th><th>12 months</th><th class="num">Fall</th><th class="num">Against sector</th><th>Likely cause</th><th>Financial strength</th><th>Valuation</th><th class="num">Score</th></tr></thead><tbody data-signal-body>{signal_rows(signals, performance, charts)}</tbody></table>
      <p id="signal-status" class="result-status" aria-live="polite"></p><p class="footnote">Select a company for the evidence. The score adds four equal checks and has not been validated. It ranks research time and does not recommend a purchase.</p></section>"""


def build_episodes(performance: pd.DataFrame, *, gap_days: int = 7) -> pd.DataFrame:
    if performance.empty or "ticker" not in performance.columns:
        return pd.DataFrame()
    perf = performance.copy()
    perf["signal_date_dt"] = pd.to_datetime(perf.get("signal_date"), errors="coerce")
    perf = perf.dropna(subset=["signal_date_dt"]).sort_values(["ticker", "signal_date_dt"])
    if perf.empty:
        return pd.DataFrame()

    episode_numbers = pd.Series(index=perf.index, dtype="int64")
    for _, group in perf.groupby("ticker", sort=False):
        episode = 0
        prior_date: pd.Timestamp | None = None
        for index, signal_date in group["signal_date_dt"].items():
            if prior_date is None or (signal_date - prior_date).days > gap_days:
                episode += 1
            episode_numbers.at[index] = episode
            prior_date = signal_date
    perf["episode"] = episode_numbers.astype(int)

    rows: list[dict[str, Any]] = []
    for (ticker, episode), group in perf.groupby(["ticker", "episode"], sort=False):
        group = group.sort_values("signal_date_dt")
        anchor, latest = group.iloc[0], group.iloc[-1]
        current_price, signal_price = as_float(anchor.get("current_price")), as_float(anchor.get("signal_price"))
        stored_return = as_float(anchor.get("return_pct"))
        sessions = as_float(anchor.get("trading_sessions_since_signal"))
        history_status = str(anchor.get("history_status", "legacy"))
        if history_status == "refreshed" and sessions is not None and stored_return is not None:
            current_return = stored_return
        elif history_status == "legacy" and current_price is not None and signal_price not in {None, 0}:
            current_return = (current_price / signal_price - 1) * 100
        else:
            current_return = None
        rows.append({
            "ticker": ticker, "company": str(latest.get("company", "") or ""), "episode": episode,
            "signal_date": anchor.get("signal_date", ""), "price_date": anchor.get("price_date", ""),
            "signal_type": "candidate" if (group["signal_type"].astype(str) == "candidate").any() else "near_miss",
            "signal_price": signal_price, "current_price": current_price, "current_return_pct": current_return,
            "days_since_signal": as_float(anchor.get("days_since_signal")), "trading_sessions_since_signal": sessions,
            "return_5d_pct": as_float(anchor.get("return_5d_pct")), "return_20d_pct": as_float(anchor.get("return_20d_pct")),
            "return_60d_pct": as_float(anchor.get("return_60d_pct")), "signal_days": int(group["signal_date_dt"].nunique()),
            "last_checked": anchor.get("last_checked", ""),
            "current_price_date": anchor.get("current_price_date", ""),
            "history_status": history_status,
        })
    return pd.DataFrame(rows)


def horizon_table(episodes: pd.DataFrame) -> str:
    rows: list[str] = []
    refreshed = episodes[episodes["history_status"] == "refreshed"]
    for label, column in (("5 sessions", "return_5d_pct"), ("20 sessions", "return_20d_pct"), ("60 sessions", "return_60d_pct")):
        values = pd.to_numeric(refreshed.get(column, pd.Series(dtype=float)), errors="coerce").dropna()
        if values.empty:
            reason = "Awaiting history refresh" if refreshed.empty else "Not mature / incomplete"
            rows.append(f'<tr><td><strong>{label}</strong></td><td>0</td><td>—</td><td>—</td><td>{reason}</td></tr>')
        else:
            rows.append(f'<tr><td><strong>{label}</strong></td><td>{len(values)}</td><td>{fmt_pct(values.median())}</td><td>{fmt_pct(values.mean())}</td><td>{(values > 0).mean() * 100:.0f}%</td></tr>')
    return '<div class="cohort-block"><h3>Fixed-horizon outcomes</h3><p>Distinct sell-off episodes measured after the same number of ASX trading sessions.</p><div class="table-wrap"><table><thead><tr><th>Horizon</th><th>Episodes</th><th>Median</th><th>Average</th><th>Positive</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div></div>"


def performance_section(performance: pd.DataFrame) -> tuple[str, str, int]:
    episodes = build_episodes(performance)
    if episodes.empty:
        empty = '<div class="empty-state"><div class="empty-icon">↗</div><strong>No performance history yet</strong><span>Outcomes will appear after signals mature.</span></div>'
        return "", empty, 0

    sessions = pd.to_numeric(episodes.get("trading_sessions_since_signal"), errors="coerce")
    refreshed = episodes["history_status"] == "refreshed"
    mature = episodes[(sessions >= 5) & refreshed].copy()
    mature_returns = pd.to_numeric(mature.get("current_return_pct"), errors="coerce").dropna()
    positive_rate = float((mature_returns > 0).mean() * 100) if not mature_returns.empty else None
    median_return = float(mature_returns.median()) if not mature_returns.empty else None
    average_return = float(mature_returns.mean()) if not mature_returns.empty else None
    metrics = f"""<div class="mini-metrics"><div><span>Distinct episodes</span><strong>{len(episodes)}</strong><small>{len(performance)} daily observations deduplicated</small></div>
      <div><span>Mature episodes</span><strong>{len(mature_returns)}</strong><small>Refreshed; at least 5 sessions</small></div>
      <div><span>Positive at last close</span><strong>{'—' if positive_rate is None else f'{positive_rate:.0f}%'} </strong><small>Among mature episodes</small></div>
      <div><span>Median return</span><strong>{fmt_pct(median_return)}</strong><small>Average {fmt_pct(average_return)}</small></div></div>"""

    recent = episodes.sort_values(["signal_date", "ticker"], ascending=[False, True]).head(15)
    rows: list[str] = []
    for _, row in recent.iterrows():
        ret = as_float(row.get("current_return_pct")); tone = "positive" if ret is not None and ret >= 0 else "negative"
        ticker = str(row.get("ticker", "") or "").replace(".AX", "")
        rows.append(f'<tr><td><strong>{esc(ticker)}</strong><span class="subtext">{esc(row.get("company", ""))}</span></td><td>{fmt_date(row.get("signal_date"))}</td><td><span class="type-pill">{esc(str(row.get("signal_type", "")).replace("_", " ").title())}</span></td><td>{fmt_price(row.get("signal_price"))}</td><td class="return-cell {tone}"><strong>{fmt_pct(ret)}</strong></td><td>{fmt_int(row.get("trading_sessions_since_signal"))}</td><td>{fmt_int(row.get("signal_days"))}</td></tr>')
    excluded = int((~refreshed).sum())
    warning = f'<p class="coverage-warning">{excluded} episodes await a successful adjusted-history refresh and are excluded from aggregate outcomes. Legacy table returns, where shown, are price-only estimates.</p>' if excluded else ""
    as_of = pd.to_datetime(episodes.loc[refreshed, "current_price_date"], errors="coerce").dropna()
    dates_note = f' Latest available return dates: {fmt_date(as_of.min())}–{fmt_date(as_of.max())}.' if not as_of.empty else ""
    table = warning + horizon_table(episodes) + '<div class="cohort-block"><h3>Recent distinct episodes</h3><div class="table-wrap"><table class="performance-table"><thead><tr><th>Share</th><th>First signal</th><th>Peak type</th><th>Signal price</th><th>Return at last close</th><th>Sessions</th><th>Signal days</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div><p class="footnote">Signals for the same ticker separated by no more than seven calendar days are grouped into one episode; this does not make episodes statistically independent. Aggregates use adjusted closes after a successful refresh. Legacy anchor dates are inferred from the signal date. Returns exclude fees and are descriptive, not a tradable back-test or benchmark-relative result.' + dates_note + '</p></div>'
    return metrics, table, len(episodes)


CSS = """
*{box-sizing:border-box}:root{--ink:#122033;--muted:#65758a;--line:#dce4ed;--panel:#fff;--bg:#f2f5f9;--green:#137657;--green-bg:#eaf7f1;--amber:#a76006;--amber-bg:#fff5df;--red:#bd3341;--red-bg:#fff0f2;--violet:#6e4bd3;--slate:#edf2f7;--shadow:0 10px 28px rgba(25,43,65,.08)}html{scroll-behavior:smooth}body{margin:0;font-family:Inter,ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:var(--bg);color:var(--ink);line-height:1.45}a{color:inherit}[hidden]{display:none!important}.topbar{background:radial-gradient(circle at 88% 20%,#1c7190 0,transparent 32%),linear-gradient(125deg,#091a30,#123a5e 68%,#13506a);color:#fff;padding:28px 0 72px}.container{width:min(1220px,calc(100% - 32px));margin:0 auto}.brand-row{display:flex;justify-content:space-between;gap:24px;align-items:flex-start}.brand{display:flex;gap:14px;align-items:center}.logo{width:50px;height:50px;border-radius:15px;display:grid;place-items:center;background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.18);font-size:24px}.brand h1{margin:0;font-size:clamp(25px,4vw,38px);letter-spacing:-.045em}.brand p{margin:5px 0 0;color:#c9d8e7}.header-meta{text-align:right;color:#c9d8e7;font-size:12px}.header-meta strong{display:block;color:#fff;font-size:14px;margin-top:4px}.header-meta span{display:block;margin-top:2px}.top-nav{display:flex;justify-content:flex-end;gap:8px;margin-top:12px}.top-nav a{text-decoration:none;padding:5px 8px;border-radius:7px;color:#d9e7f2;font-size:13px}.top-nav a:hover{background:rgba(255,255,255,.1)}.dashboard{margin-top:-45px;padding-bottom:46px}.hero{border-radius:19px;padding:22px 24px;display:grid;grid-template-columns:auto 1fr auto;gap:18px;align-items:center;box-shadow:0 15px 38px rgba(12,30,51,.16);border:1px solid var(--line);background:#fff}.hero-icon{width:52px;height:52px;border-radius:50%;display:grid;place-items:center;font-size:25px;font-weight:850}.hero.alert .hero-icon{color:var(--red);background:var(--red-bg)}.hero.watch .hero-icon{color:var(--amber);background:var(--amber-bg)}.hero.clear .hero-icon{color:var(--green);background:var(--green-bg)}.hero h2{margin:0 0 3px;font-size:21px}.hero p{margin:0;color:var(--muted)}.hero-priority{min-width:180px;border-left:1px solid var(--line);padding-left:20px}.hero-priority span,.hero-priority small{display:block;color:var(--muted);font-size:13px}.hero-priority strong{display:block;font-size:19px;margin:2px 0}.hero-priority a{text-decoration:none}.coverage-warning{margin-top:14px;padding:13px 16px;border-radius:12px;background:var(--amber-bg);color:#70440a;border:1px solid #f1d493;font-size:13px}.kpi-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:16px 0}.kpi{background:#fff;border:1px solid var(--line);border-radius:15px;padding:16px;box-shadow:0 4px 14px rgba(22,42,66,.04)}.kpi span{display:block;color:var(--muted);font-size:12px;font-weight:850;text-transform:uppercase;letter-spacing:.075em}.kpi strong{display:block;margin-top:5px;font-size:28px;letter-spacing:-.04em}.kpi small{display:block;margin-top:3px;color:var(--muted);font-size:13px}.kpi.accent strong{color:var(--red)}.kpi.watch strong{color:var(--amber)}.kpi.priority strong{color:#17638a}.kpi.issue strong{color:var(--violet)}.layout{display:grid;grid-template-columns:minmax(0,1.85fr) minmax(290px,.72fr);gap:16px;align-items:start}.panel{background:#fff;border:1px solid var(--line);border-radius:16px;padding:20px;margin-bottom:16px;box-shadow:0 4px 14px rgba(22,42,66,.035)}.panel-head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;margin-bottom:15px}.panel h2{margin:0;font-size:19px;letter-spacing:-.015em}.panel-head p,.cohort-block>p{margin:4px 0 0;color:var(--muted);font-size:12px}.section-count{font-weight:850;font-size:12px;padding:6px 9px;border-radius:999px;background:var(--slate);color:#41556b}.filter-bar{display:grid;grid-template-columns:1.25fr 1fr .9fr;gap:9px;padding:11px;background:#f7f9fc;border:1px solid #e6ecf2;border-radius:12px;margin-bottom:8px}.filter-bar label>span{display:block;font-size:12px;text-transform:uppercase;letter-spacing:.07em;font-weight:850;color:var(--muted);margin:0 0 4px 2px}.filter-bar input,.filter-bar select{width:100%;border:1px solid #ccd7e3;border-radius:9px;background:#fff;padding:9px 10px;color:var(--ink);font:inherit;font-size:12px;min-height:38px}.filter-bar input:focus,.filter-bar select:focus,.show-more:focus{outline:3px solid rgba(23,99,138,.2);border-color:#17638a}.result-status{min-height:22px;text-align:right;color:var(--muted);font-size:13px;padding:2px}.signal-grid{display:grid;gap:12px}.signal-card{border:1px solid var(--line);border-left:5px solid var(--red);border-radius:14px;padding:16px;background:#fff;transition:box-shadow .18s ease,transform .18s ease}.signal-card:hover{box-shadow:var(--shadow);transform:translateY(-1px)}.signal-card.near{border-left-color:var(--amber)}.signal-card-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start}.signal-identity{min-width:0}.eyebrow{font-size:12px;color:var(--muted);font-weight:850;letter-spacing:.085em}.signal-card h3{margin:3px 0 0;font-size:19px}.signal-card h3>a{text-decoration:none}.signal-card h3>a:hover{text-decoration:underline}.signal-card h3 span{font-size:13px;font-weight:550;color:var(--muted);margin-left:4px}.signal-identity p{margin:3px 0 0;color:var(--muted);font-size:12px}.attention-score{width:58px;height:58px;flex:0 0 58px;border-radius:50%;display:grid;place-content:center;text-align:center;background:linear-gradient(#fff,#fff) padding-box,linear-gradient(145deg,#1c7393,#79b5c9) border-box;border:4px solid transparent}.attention-score strong{font-size:20px;line-height:17px}.attention-score span{font-size:12px;color:var(--muted)}.badge-row{display:flex;flex-wrap:wrap;gap:6px;margin-top:11px}.attention-band,.risk-gate,.classification,.type-pill{display:inline-flex;padding:5px 8px;border-radius:999px;font-size:12px;font-weight:780}.attention-band{background:#e8f2f8;color:#135578}.risk-gate.clear{background:var(--green-bg);color:#176b4c}.risk-gate.warning{background:var(--red-bg);color:#9f2632}.classification{background:#f0edff;color:#5b42aa}.risk-detail{display:block;margin-top:7px;color:#9f2632;font-size:13px;font-weight:650}.signal-key-data,.movement-row{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.signal-key-data{margin:13px 0 8px}.signal-key-data>div{background:#f8fafc;border:1px solid #e7edf4;padding:9px 10px;border-radius:10px}.signal-key-data span,.movement-chip span{display:block;color:var(--muted);font-size:12px;font-weight:850;text-transform:uppercase;letter-spacing:.035em}.movement-chip{padding:9px 10px;border-radius:10px;background:var(--slate)}.movement-chip strong{display:block;margin-top:2px;font-size:15px}.movement-chip.severe{background:#ffe8eb;color:#a61f2c}.movement-chip.warning{background:#fff0e3;color:#a55300}.movement-chip.soft-warning{background:#fff8e8;color:#856000}.movement-chip.positive{background:var(--green-bg);color:var(--green)}.trigger-line{display:flex;gap:8px;align-items:center;margin-top:11px;font-size:13px}.trigger-line span{color:var(--muted)}.rationale{margin:11px 0 0;padding:9px 11px;border-left:3px solid #9db5d1;background:#f7f9fc;color:#42556a;font-size:12px}.signal-details{margin-top:9px;font-size:13px;color:#42556a}.signal-details summary{cursor:pointer;font-weight:750}.signal-details ul{padding-left:18px;margin:8px 0 0}.signal-details li{margin:6px 0}.signal-details li span{display:block;color:var(--muted);font-size:12px}.context-note{margin:9px 0 0;color:var(--muted);font-size:12px}.source-actions{display:flex;flex-wrap:wrap;gap:14px;margin-top:11px;padding-top:10px;border-top:1px solid #edf1f5}.source-actions a{color:#245f87;font-size:12px;font-weight:750;text-decoration:none}.source-actions a:hover{text-decoration:underline}.show-more{width:100%;margin-top:12px;border:1px solid #cbd7e3;background:#f8fafc;color:#31556f;border-radius:10px;padding:10px;font-weight:800;cursor:pointer}.empty-state{padding:27px 18px;text-align:center;border:1px dashed #ccd7e2;border-radius:14px;background:#fafcfe;color:var(--muted)}.empty-state.good{background:#f4fbf7;border-color:#b8ddca}.empty-state strong,.empty-state span{display:block}.empty-state strong{color:var(--ink);margin:7px 0 4px}.empty-icon{font-size:27px;color:var(--green)}.status-row{margin:11px 0}.status-label{display:flex;justify-content:space-between;gap:12px;font-size:13px;color:#465b70;margin-bottom:5px}.status-track{height:7px;background:#edf2f7;border-radius:999px;overflow:hidden}.status-fill{height:100%;border-radius:999px;background:#8ba0b5}.status-fill.bad{background:#9368c6}.status-fill.signal{background:var(--amber)}.threshold-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}.threshold-card{padding:12px;border-radius:11px;background:#f8fafc;border:1px solid #e5ebf1}.threshold-card span,.threshold-card small,.threshold-card em{display:block}.threshold-card span{color:var(--muted);font-size:12px;font-weight:850;letter-spacing:.08em}.threshold-card strong{display:block;font-size:20px;margin:2px 0}.threshold-card small{font-size:12px}.threshold-card em{font-size:12px;color:var(--muted);font-style:normal;margin-top:3px}.method-list{margin:0;padding-left:17px;color:#42556a;font-size:13px}.method-list li{margin:7px 0}.methodology-details summary{cursor:pointer;font-size:13px;font-weight:800;color:#31556f}.methodology-details p{font-size:12px;color:var(--muted)}.mini-metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:9px;margin-bottom:15px}.mini-metrics>div{padding:12px;background:#f8fafc;border:1px solid #e5ebf1;border-radius:11px}.mini-metrics span{display:block;font-size:12px;color:var(--muted);font-weight:850;text-transform:uppercase}.mini-metrics strong{display:block;margin-top:3px;font-size:19px}.mini-metrics small{display:block;margin-top:3px;color:var(--muted);font-size:12px}.cohort-block{margin-top:16px}.cohort-block h3{margin:0;font-size:14px}.table-wrap{overflow-x:auto;margin-top:8px}table{width:100%;border-collapse:collapse}th{text-align:left;padding:9px 8px;font-size:12px;text-transform:uppercase;color:var(--muted);letter-spacing:.055em;border-bottom:1px solid var(--line);white-space:nowrap}td{padding:10px 8px;border-bottom:1px solid #edf1f5;font-size:13px;vertical-align:middle}.subtext{display:block;color:var(--muted);font-size:12px;margin-top:2px;max-width:150px}.return-cell.positive>strong{color:var(--green)}.return-cell.negative>strong{color:var(--red)}.type-pill{background:var(--slate);color:#475b70}.footnote,.disclaimer{color:var(--muted);font-size:12px;line-height:1.55}.actions{display:flex;flex-wrap:wrap;gap:7px}.button{display:inline-flex;text-decoration:none;font-size:13px;font-weight:800;border-radius:9px;padding:8px 10px;background:#e9f1ff;color:#24559e}.button.primary{background:#245f87;color:#fff}details.raw{margin-top:8px}details.raw summary{cursor:pointer;color:#42556a;font-weight:700;font-size:13px}.footer{text-align:center;color:var(--muted);font-size:12px;padding-top:10px}@media(max-width:960px){.kpi-grid{grid-template-columns:repeat(3,1fr)}.layout{grid-template-columns:1fr}.mini-metrics{grid-template-columns:repeat(2,1fr)}.top-nav{display:none}}@media(max-width:640px){.container{width:min(100% - 20px,1220px)}.topbar{padding-top:20px}.brand-row{display:block}.header-meta{text-align:left;margin:15px 0 0 64px}.hero{grid-template-columns:auto 1fr;padding:17px}.hero-priority{grid-column:2;border-left:0;padding-left:0}.kpi-grid{grid-template-columns:repeat(2,1fr)}.kpi:last-child{grid-column:1/-1}.panel{padding:15px}.filter-bar{grid-template-columns:1fr}.signal-key-data,.movement-row{grid-template-columns:1fr 1fr}.signal-key-data>div:last-child,.movement-row>div:last-child{grid-column:1/-1}.signal-card h3 span{display:block;margin:2px 0 0}.mini-metrics{grid-template-columns:1fr 1fr}.threshold-grid{grid-template-columns:1fr 1fr}}@media(max-width:390px){.brand{align-items:flex-start}.logo{width:44px;height:44px}.header-meta{margin-left:58px}.kpi-grid,.mini-metrics{grid-template-columns:1fr}.kpi:last-child{grid-column:auto}.signal-key-data,.movement-row{grid-template-columns:1fr}.signal-key-data>div:last-child,.movement-row>div:last-child{grid-column:auto}}
.topbar{padding:22px 0;background:#0f2f4c}.brand-row{align-items:center}.brand-row h1{margin:0;font-size:clamp(22px,3vw,30px);letter-spacing:-.02em}.brand-row p{margin:4px 0 0;color:#c9d8e7;font-size:14px}.top-nav{margin:0}.top-nav a{font-size:14px;padding:8px 10px}.dashboard{margin-top:20px}.panel{min-width:0;box-shadow:none;border-radius:12px}.panel h2{font-size:21px}.panel h3{margin:0 0 8px;font-size:15px}.panel-head{align-items:flex-start}.panel-head p{font-size:14px}.coverage-warning{margin:0 0 14px}.num{text-align:right}
.table-tools{display:flex;flex-wrap:wrap;gap:10px 12px;align-items:flex-end;margin-bottom:10px}.table-tools label{font-size:12px;color:var(--muted);display:grid;gap:4px}.table-tools input[type=search],.table-tools select{font:inherit;font-size:14px;color:var(--ink);padding:8px 10px;border:1px solid #bccad8;border-radius:8px;background:#fff;min-height:40px}.table-tools .check{display:flex;align-items:center;gap:7px;min-height:40px;font-size:14px;color:var(--ink)}.tabs{display:flex;flex-wrap:wrap;gap:6px;margin-right:auto}.tabs button{font:inherit;font-size:14px;min-height:40px;padding:8px 12px;border:1px solid #bccad8;border-radius:8px;background:#fff;color:var(--ink);cursor:pointer}.tabs button span{color:var(--muted);margin-left:3px}.tabs button[aria-pressed=true]{background:#0f2f4c;border-color:#0f2f4c;color:#fff}.tabs button[aria-pressed=true] span{color:#c9d8e7}
.signals th,.signals td{font-size:14px}.signals th{font-size:12px;text-transform:none;letter-spacing:0;font-weight:600}.signals th.num,.checks th.num,.method-grid th.num,.rules th.num{text-align:right}.signals td{vertical-align:top;padding:12px 8px}.signals small,.checks small{display:block;color:var(--muted);font-size:12px;margin-top:2px}.signal-row{cursor:pointer}.signal-row:hover td{background:#f7f9fc}.expand{all:unset;cursor:pointer;display:block}.expand strong{font-size:16px}.expand strong::before{content:"";display:inline-block;border:5px solid transparent;border-left-color:#65758a;margin-right:4px;transition:transform .15s}.expand[aria-expanded=true] strong::before{transform:rotate(90deg) translateX(3px)}.expand span{display:block;color:var(--muted);font-size:13px;margin-left:14px;max-width:210px}.expand:focus-visible,.tabs button:focus-visible{outline:3px solid #3973aa;outline-offset:2px;border-radius:6px}.tags{display:flex;flex-wrap:wrap;gap:5px;margin:6px 0 0 14px}.tags span{font-size:12px;padding:2px 7px;border-radius:5px;background:var(--slate);color:#41556b}.tags .tier{font-weight:650}.tags .priority{background:#0f5c40;color:#fff}.tags .review{background:#dcefe7;color:#0f5c40}.tags .excluded{background:#fbe6e8;color:#96222e}.tags .fresh{background:#fff0cb;color:#724a00}.spark{display:block}.no-chart{font-size:12px;color:var(--muted)}
.signal-detail>td{background:#f7f9fc;padding:0}.detail{padding:16px 18px;font-size:14px}.detail p{margin:0 0 10px}.detail .notice{border-left:3px solid #bd831c;padding:6px 10px;background:#fff7e3}.checks th,.checks td{font-size:14px;text-transform:none;letter-spacing:0;vertical-align:top}.facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:14px 0}.facts span{display:block;font-size:12px;color:var(--muted)}.result-status{text-align:left;font-size:13px}.source-actions a{font-size:14px}.footnote{font-size:12px}
.method-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:26px}.method-list{font-size:14px}.method-grid td,.method-grid th,.rules td,.rules th{font-size:14px;text-transform:none;letter-spacing:0}.rules td small{display:block;color:var(--muted);font-size:12px}.spaced{margin-top:22px!important}#validation .num,.rules .num{text-align:right}.rules th small{display:block;font-weight:400;font-size:12px;color:var(--muted)}.rules tbody th{color:var(--ink)}#signal-search{width:190px}#signal-sort{width:180px}.chart-legend{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:14px;margin:12px 0 6px}.chart-legend i,.chart-tip i{display:inline-block;width:12px;height:3px;border-radius:2px;margin-right:6px;vertical-align:middle}.line-chart{position:relative}.line-chart .narrow{display:none}.checks td.num{white-space:nowrap}.line-chart .wide{display:block}.line-chart svg{width:100%;height:auto}.line-chart text{font-size:12px;fill:#65758a}.chart-tip{position:absolute;top:8px;background:#fff;border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:13px;box-shadow:var(--shadow);pointer-events:none}.chart-tip span{display:block;white-space:nowrap}
@media(max-width:960px){.top-nav{display:flex}.method-grid{grid-template-columns:1fr}}
@media(max-width:760px){.brand-row{display:block}.top-nav{justify-content:flex-start;margin:10px 0 0 -10px}.signals thead{display:none}.signals,.signals tbody{display:block}.signal-row:not([hidden]){display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 14px;padding:14px 0;border-bottom:1px solid var(--line)}.signal-row:hover td{background:none}.signal-row td{display:block;padding:0;border:0;text-align:left}.signal-row td[data-label]::before{content:attr(data-label);display:block;font-size:12px;color:var(--muted)}.signal-row .c-company{grid-column:1/-1}.signal-row .c-chart{display:none}.expand span{max-width:none}.signal-detail:not([hidden]),.signal-detail>td{display:block}.detail{padding:14px 12px}.facts{grid-template-columns:repeat(2,minmax(0,1fr))}.tabs{margin:0}.table-tools label:not(.check){flex:1 1 140px}.table-tools input[type=search],.table-tools select{width:100%}.line-chart .wide{display:none}.line-chart .narrow{display:block}#signal-search{width:100%}.results thead{display:none}.results,.results tbody{display:block}.results tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;padding:12px 0;border-bottom:1px solid var(--line)}#validation .results th,#validation .results td{padding:0;border:0;text-align:left}.results th{grid-column:1/-1}.results td::before{content:attr(data-label);display:block;font-size:12px;color:var(--muted)}}
"""


JAVASCRIPT = """
document.querySelectorAll('[data-freshness-at]').forEach((banner) => {
  const check = () => { banner.hidden = Date.now() - Date.parse(banner.dataset.freshnessAt) <= 96 * 60 * 60 * 1000; };
  check(); setInterval(check, 60000);
});
(() => {
  const body = document.querySelector('[data-signal-body]');
  if (!body) return;
  const rows = [...body.querySelectorAll('.signal-row')];
  const detail = (row) => document.getElementById(row.id.replace('signal-', 'detail-'));
  const button = (row) => row.querySelector('.expand');
  const tabs = [...document.querySelectorAll('[data-tier-tab]')];
  const search = document.getElementById('signal-search'), sort = document.getElementById('signal-sort'), fresh = document.getElementById('signal-fresh');
  const original = new Map(rows.map((row, index) => [row, index]));
  const compare = { default: (a, b) => original.get(a) - original.get(b), fall: (a, b) => a.dataset.fall - b.dataset.fall, relative: (a, b) => a.dataset.relative - b.dataset.relative, attention: (a, b) => b.dataset.attention - a.dataset.attention, ticker: (a, b) => a.dataset.ticker.localeCompare(b.dataset.ticker) };
  const toggle = (row, open) => { button(row).setAttribute('aria-expanded', String(open)); detail(row).hidden = !open; };
  const inTier = (row, tier) => tier === 'all' || (tier === 'focus' ? ['priority', 'review'].includes(row.dataset.tier) : row.dataset.tier === tier);
  const render = () => {
    const tier = tabs.find((tab) => tab.getAttribute('aria-pressed') === 'true').dataset.tierTab;
    const query = search.value.trim().toLowerCase();
    let shown = 0;
    [...rows].sort(compare[sort.value]).forEach((row) => {
      const visible = inTier(row, tier) && (!query || row.dataset.search.includes(query)) && (!fresh.checked || row.dataset.fresh === '1');
      body.append(row, detail(row)); row.hidden = !visible; shown += visible;
      detail(row).hidden = !visible || button(row).getAttribute('aria-expanded') !== 'true';
    });
    document.getElementById('signal-status').textContent = shown ? `Showing ${shown} of ${rows.length}` : 'No companies match these filters';
  };
  tabs.forEach((tab) => tab.addEventListener('click', () => { tabs.forEach((other) => other.setAttribute('aria-pressed', String(other === tab))); render(); }));
  search.addEventListener('input', render); sort.addEventListener('change', render); fresh.addEventListener('change', render);
  rows.forEach((row) => row.addEventListener('click', (event) => { if (!event.target.closest('a')) toggle(row, detail(row).hidden); }));
  render();
  const target = location.hash && document.querySelector(`.signal-row${CSS.escape ? '#' + CSS.escape(location.hash.slice(1)) : ''}`);
  if (target) { tabs.at(-1).click(); toggle(target, true); target.scrollIntoView(); }
})();
document.querySelectorAll('[data-line-chart]').forEach((chart) => {
  const data = JSON.parse(chart.dataset.lineChart), tip = chart.querySelector('.chart-tip');
  const hide = () => { chart.querySelectorAll('.crosshair').forEach((hair) => hair.setAttribute('visibility', 'hidden')); tip.hidden = true; };
  chart.addEventListener('pointermove', (event) => {
    const svg = [...chart.querySelectorAll('svg')].find((item) => item.getBoundingClientRect().width), hair = svg.querySelector('.crosshair');
    const left = Number(svg.dataset.left), plot = Number(svg.dataset.plot), box = svg.getBoundingClientRect(), scale = svg.dataset.width / box.width;
    const index = Math.max(0, Math.min(data.dates.length - 1, Math.round(((event.clientX - box.left) * scale - left) / plot * (data.dates.length - 1))));
    const x = left + index * plot / (data.dates.length - 1);
    hair.setAttribute('x1', x); hair.setAttribute('x2', x); hair.setAttribute('visibility', 'visible');
    tip.replaceChildren(); const day = document.createElement('strong'); day.textContent = data.dates[index]; tip.append(day);
    data.lines.forEach((line) => { const item = document.createElement('span'), key = document.createElement('i'); key.style.background = line.color; const value = line.values[index]; item.append(key, `${line.label} ${value > 0 ? '+' : ''}${value.toFixed(1)}%`); tip.append(item); });
    tip.hidden = false; const px = x / scale; tip.style.left = `${Math.max(0, Math.min(px + 12, box.width - tip.offsetWidth))}px`;
  });
  chart.addEventListener('pointerleave', hide);
});
"""


def build_dashboard() -> str:
    summary = parse_summary(); thresholds: dict[str, str] = summary["thresholds"]
    candidates = prepare_signals(read_csv(CANDIDATES_PATH), thresholds)
    near_misses = prepare_signals(read_csv(NEAR_MISSES_PATH), thresholds)
    performance = read_csv(PERFORMANCE_PATH)
    total = int(summary["total_scanned"]); candidate_count = len(candidates); near_count = len(near_misses)
    status_counts: dict[str, int] = summary["status_counts"]; denominator = max(total, 1)
    frames = [frame for frame in (candidates, near_misses) if not frame.empty]
    signals = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    bad = {"market_cap_unavailable", "insufficient_price_history", "insufficient_close_history", "error"}
    issues = sum(int(status_counts.get(key, 0)) for key in bad)
    labels = {"candidate": "Candidates", "near_miss": "Near misses", "no_price_drop_trigger": "No qualifying fall", "market_cap_unavailable": "Market value unavailable", "below_market_cap_threshold": "Below size limit", "insufficient_price_history": "Too little price history", "insufficient_close_history": "Too little price history", "error": "Data error"}
    status_html = "".join(f'<div class="status-row"><div class="status-label"><span>{esc(labels.get(key, key))}</span><strong>{count}</strong></div><div class="status-track"><div class="status-fill {"bad" if key in bad else "signal" if key in {"candidate", "near_miss"} else "muted"}" style="width:{min(100.0, count / denominator * 100):.1f}%"></div></div></div>' for key, count in sorted(status_counts.items(), key=lambda item: item[1], reverse=True))
    warnings = ""
    if total < 250:
        warnings += f'<div class="coverage-warning"><strong>Reduced universe.</strong> Only {total} companies were loaded; 250 to 380 are expected.</div>'
    elif issues:
        warnings += f'<div class="coverage-warning"><strong>Partial data.</strong> {issues} {"company" if issues == 1 else "companies"} could not be fully assessed.</div>'
    if candidate_count != summary["candidates"] or near_count != summary["near_misses"]:
        warnings += '<div class="coverage-warning"><strong>Report mismatch.</strong> The results differ from the scan summary. Do not read missing results as an all-clear.</div>'
    warnings += freshness_banner(str(summary["run_time"]))
    dates = pd.to_datetime(signals.get("price_date", pd.Series(dtype=str)), errors="coerce").dropna()
    session = fmt_date(dates.max()) if len(dates) else "not recorded"
    # Results from before the completed-session rule may hold part-day prices.
    price_label = "Closing prices for" if "v2_tier" in signals and signals["v2_tier"].notna().any() else "Prices recorded"
    metrics, table, episode_count = performance_section(performance)
    cap = fmt_market_cap(as_float(str(thresholds["min_market_cap"]).replace(",", "")))
    limits = "".join(f'<tr><th scope="row">{name}</th><td class="num">{esc(thresholds["candidate_" + key])}%</td><td class="num">{esc(thresholds["near_" + key])}%</td></tr>' for name, key in (("1 day", "1d"), ("5 days", "5d"), ("20 days", "20d")))
    repo = "https://github.com/balkissoc/contrarian-investing-monitor"
    return f'''<!doctype html><html lang="en-AU"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light"><meta name="description" content="ASX contrarian research with quality, valuation and cause checks, and a public forward test."><title>Contrarian Investing Monitor</title><style>{CSS}</style><link rel="stylesheet" href="assets/research.css?v=4"></head><body>
  <header class="topbar"><div class="container brand-row"><div><h1>Contrarian Investing Monitor</h1><p>{price_label} {esc(session)} · {total} ASX companies scanned · updated {esc(display_run_time(str(summary["run_time"])))}</p></div><nav class="top-nav" aria-label="Sections"><a href="#decisions">Today</a><a href="#validation">Results</a><a href="#research">Research</a><a href="#method">Method</a></nav></div></header>
  <main class="container dashboard">{warnings}{decision_section(signals, performance)}{validation_panel()}{workspace(signals)}
    <section class="panel" id="method"><div class="panel-head"><div><h2>Method and scan health</h2><p>How companies are flagged, and whether the last scan was complete.</p></div></div>
      <div class="method-grid"><div><h3>Price triggers</h3><table><thead><tr><th>Fall over</th><th class="num">Candidate</th><th class="num">Near miss</th></tr></thead><tbody>{limits}</tbody></table><p class="footnote">Minimum market value {cap}. Only completed trading sessions are used.</p></div>
      <div><h3>New checks</h3><ol class="method-list"><li>Profitable, generating cash and passing the financial strength tests.</li><li>Cheap on at least two of three trailing multiples.</li><li>Down more than sector peers.</li><li>No adverse company news found.</li></ol><p class="footnote">Loss-making companies are excluded. Banks and property are listed separately because these tests do not suit them.</p></div>
      <div><h3>Last scan</h3>{status_html or '<p>No scan status available.</p>'}</div></div>
      <details class="raw" id="performance"><summary>Original daily signal record ({episode_count} episodes)</summary><p class="footnote">Includes signals taken from part-day prices before the fix. Descriptive only.</p>{metrics}{table}</details>
      <details class="raw"><summary>Data files and controls</summary><div class="actions"><a class="button" href="{repo}/actions/workflows/daily.yml">Run a scan</a><a class="button" href="reports/latest_candidates.csv">Candidates CSV</a><a class="button" href="reports/latest_near_misses.csv">Near misses CSV</a><a class="button" href="reports/event_validation.csv">Forward test CSV</a><a class="button" href="reports/performance_log.csv">Signal log CSV</a><a class="button" href="{repo}/tree/main/reports">All reports</a></div></details>
      <p class="footnote"><strong>Research aide only.</strong> It finds unusual price falls and does not recommend securities. Before acting, check ASX announcements, debt maturities, cash flow, governance and valuation.</p></section></main><script>{JAVASCRIPT}</script><script src="assets/research_core.js?v=4"></script><script src="assets/research.js?v=4"></script></body></html>'''


def main() -> None:
    DASHBOARD_PATH.write_text(build_dashboard(), encoding="utf-8")
    print(f"Updated graphical dashboard: {DASHBOARD_PATH}")


if __name__ == "__main__":
    main()
