"""Server-rendered research context and browser-local notebook shell."""
from __future__ import annotations

import html
import json
from pathlib import Path

import pandas as pd

from charts import portfolio_chart
from research import ROOT, SETTINGS, read_json


def clean(value) -> str:
    return "" if value is None or (not isinstance(value, (list, dict)) and pd.isna(value)) else str(value)


def esc(value) -> str:
    return html.escape(clean(value), quote=True)


def number(value, suffix="", digits=1) -> str:
    try:
        return f"{float(value):,.{digits}f}{suffix}" if pd.notna(value) else "Not available"
    except (ValueError, TypeError):
        return "Not available"


def card_context(row) -> str:
    if not clean(row.get("settings_version")):
        return '<p class="research-incomplete">Research enrichment awaits the next scan.</p>'
    lane = clean(row.get("research_lane")).replace("_", " ").title()
    alert = clean(row.get("alert_status")) or "Not assessed"
    market = clean(row.get("market_context")).replace("_", " ")
    status = clean(row.get("fundamental_status"))
    liquidity = clean(row.get("liquidity_gate")).replace("_", " ") or "unknown"
    currency = clean(row.get("fundamental_currency")) or "Currency unknown"
    missing = esc(row.get("required_information"))
    facts = "".join(f'<div><span>{label}</span><strong>{number(row.get(field), digits=0)}</strong></div>' for label, field in (("Net income", "net_income"), ("Free cash flow", "free_cash_flow"), ("Cash", "total_cash"), ("Total debt", "total_debt")))
    return f'''<div class="research-context"><div class="badge-row"><span class="event-badge {esc(alert)}">{esc(alert.title())}</span><span>{esc(lane)}</span><strong>Research incomplete</strong></div>
      <p class="footnote">{esc(row.get('alert_reason'))}</p><div class="context-grid"><div><span>3 / 6 / 12 months</span><strong>{number(row.get('three_month_pct'), '%')} / {number(row.get('six_month_pct'), '%')} / {number(row.get('twelve_month_pct'), '%')}</strong></div>
      <div><span>5D / 20D vs market</span><strong>{number(row.get('market_relative_five_day_pp'), ' pp')} / {number(row.get('market_relative_twenty_day_pp'), ' pp')}</strong></div>
      <div><span>1D / 5D / 20D volatility units</span><strong>{number(row.get('one_day_z'), 'σ')} / {number(row.get('five_day_z'), 'σ')} / {number(row.get('twenty_day_z'), 'σ')}</strong></div>
      <div><span>Median daily turnover · approx.</span><strong>A${number(row.get('median_turnover_20d_aud'), digits=0)}</strong></div></div>
      <p class="footnote">Market: {esc(market)} · Prices: {esc(row.get('price_freshness'))} · Liquidity: {esc(liquidity)}</p>
      <details><summary>Financial evidence and sector context</summary><p>Yahoo snapshot · {esc(currency)} · latest reported quarter {esc(row.get('fundamental_period')) or 'unknown'} · retrieved {esc(row.get('fundamental_fetched')) or 'unavailable'} ({esc(status)}). Earnings/cash flow are provider aggregates; cash/debt are balance-sheet snapshots. Verify periods and accounting in filings.</p>
      <div class="context-grid">{facts}</div><p>Sector: {esc(row.get('sector')) or 'unknown'} · {esc(row.get('industry'))}. 5D / 20D relative to {esc(row.get('sector_benchmark')) or 'unavailable'}: {number(row.get('sector_relative_five_day_pp'), ' pp')} / {number(row.get('sector_relative_twenty_day_pp'), ' pp')}. Sector indices exclude dividends; this approximate comparison includes stock distributions and is not alpha.</p>
      <p><strong>Investigation:</strong> {esc(row.get('investigation_flags')) or 'No automated issues recorded; mandatory evidence is still missing.'}</p><p><strong>Required information:</strong> {missing}</p></details>
      <button class="research-open button" type="button" data-research-ticker="{esc(row.get('ticker'))}">Research this company</button></div>'''


def field(key: str, label: str, kind="text", default="") -> str:
    control = f'<textarea id="r-{key}" name="{key}" rows="2"></textarea>' if kind == "textarea" else f'<input id="r-{key}" name="{key}" type="{kind}" value="{esc(default)}" {"step=any" if kind == "number" else ""}>'
    return f'<label for="r-{key}">{label}{control}</label>'


def choice(key, label, options) -> str:
    return f'<label for="r-{key}">{label}<select id="r-{key}" name="{key}">' + ''.join(f'<option value="{esc(value)}">{esc(text)}</option>' for value, text in options) + '</select></label>'


def workspace(signals: pd.DataFrame) -> str:
    s = SETTINGS
    options = [("unclassified_missing_data", "Unclassified — missing evidence"), ("core_research", "Core — established business"), ("cyclical_research", "Cyclical — normalise the cycle"), ("turnaround_research", "Turnaround — restricted allocation"), ("sector_specialist", "Bank / property / specialist")]
    verify = [("unknown", "Not checked"), ("pass", "Checked against evidence"), ("fail", "Verified concern")]
    funding = ''.join(field(k, label, "number") for k, label in (("cash", "Usable cash now"), ("facilities", "Committed, drawable facilities"), ("debtDue", "Debt due within 24 months"), ("stressOcf", "Annual stressed operating cash flow, after interest, before capex"), ("capex", "Committed capex over 24 months"), ("buffer", "Minimum cash buffer")))
    scenarios = ''.join(field(k, label, "number", value) for k, label, value in (("entry", "Assumed entry price A$", ""), ("bear", "Bear terminal price A$", ""), ("base", "Base terminal price A$", ""), ("bull", "Bull terminal price A$", ""), ("dividend", "Annual cash dividend per share A$", ""), ("years", "Scenario horizon in years", "1"), ("costBps", "Round-trip spread / slippage cost, basis points", s["simulation_round_trip_cost_bps"])))
    # Only the fields used by the notebook; do not duplicate all news/report data in HTML.
    fields = [name for name in ("ticker", "company", "last_price", "research_lane") if name in signals]
    signals_data = json.loads(signals[fields].to_json(orient="records"))
    payload = {"settings": s, "signals": signals_data, "marks": read_json(ROOT / "reports/latest_prices.json")}
    encoded = json.dumps(payload, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'''<section class="panel research-workspace" id="research"><div class="panel-head"><div><h2>Research &amp; decision workspace</h2><p>Find the expectation that is wrong. Prove the business can survive. Price the outcome per share.</p></div></div>
      <p>Record the evidence before any decision. The model portfolio starts with A${s['model_capital_aud']:,.0f} and aims to beat the equal-weighted universe after costs. Valuations are tested against a {s['annual_target_pct']:g}% a year hurdle: an assumed {s['assumed_market_return_pct']:g}% market return plus a {s['required_excess_pct']:g}% margin. Neither is a forecast.</p>
      <details id="research-notebook"><summary>Open private research notebook and scenario calculator</summary><p>Notes and the paper portfolio stay in this browser on this device. They are not sent to GitHub. Export a backup before clearing browser data or changing devices. Anyone using this browser profile can read them.</p>
      <div class="notebook-actions"><button type="button" id="research-export" class="button">Export notebook</button><label class="button">Import notebook<input type="file" id="research-import" accept="application/json,.json"></label></div><p id="research-storage" role="status"></p>
      <form id="research-form"><div class="research-form-grid">{field('ticker', 'ASX ticker, e.g. FMG.AX')}{choice('lane', 'Research lane', options)}</div><button type="button" id="research-load" class="button">Load company notes</button>
      <fieldset><legend>1. What is the market getting wrong?</legend><div class="research-form-grid">{field('thesis', 'Investment thesis and event', 'textarea')}{field('expectations', 'Market expectation versus your evidence', 'textarea')}{field('source', 'Official ASX announcement / company filing URL', 'url')}{field('evidenceDate', 'Financial evidence checked as of', 'date')}{field('exposures', 'Shared exposures, comma separated: China, iron ore, fuel…')}{choice('liquidity', 'Liquidity and intended order size checked', verify)}</div></fieldset>
      <fieldset><legend>2. Can it survive the adverse case?</legend><p>Enter all funding values in the same currency and units, e.g. USD millions. An aggregate cash surplus cannot prove cash is available when each debt falls due. Do not double-count debt service or capex.</p><div class="research-form-grid">{field('currency', 'Funding currency and units')}{funding}{choice('covenants', 'Covenants', verify + [('na', 'No covenants — evidenced')])}{choice('governance', 'Governance and solvency evidence', verify)}{choice('timeline', 'Funding sufficient at every maturity date', verify)}{field('fundingNotes', 'Maturity schedule, covenants, facility restrictions and stress assumptions', 'textarea')}{field('sectorNotes', 'Mid-cycle prices / cost curve, or bank capital / property FFO and LTV', 'textarea')}{field('turnaround', 'Turnaround funding, milestones and diluted share count', 'textarea')}</div></fieldset>
      <fieldset><legend>3. Is the return worth the risk?</legend><div class="research-form-grid">{scenarios}{field('valuationBasis', 'Normalised earnings / cash flow, multiple, dilution and sources supporting each scenario', 'textarea')}{field('catalyst', 'Measurable catalyst and milestones', 'textarea')}{field('reviewDate', 'Next review date', 'date')}{field('falsify', 'What evidence would make you sell or abandon the thesis?', 'textarea')}</div><p class="footnote">Dividend cash is held to the end with no reinvestment. Costs apply to entry and exit prices. Flat brokerage belongs in the paper ledger. A multi-year average says nothing about any single year.</p></fieldset>
      <div id="research-calculation" aria-live="polite"></div><button type="submit" class="button primary">Save dated research review</button></form>
      <details class="research-rules"><summary>Buying, adding and selling rules</summary><ul><li>Core initial position: {s['initial_position_pct']}% (A${s['model_capital_aud'] * s['initial_position_pct'] / 100:,.0f}); normal researched position: 8–{s['normal_position_pct']}%; single-company review ceiling: {s['max_position_pct']}%.</li><li>Turnarounds: maximum {s['turnaround_position_pct']}% each and {s['turnaround_total_pct']}% combined, with a funded path to recovery. Cyclicals require normalised commodity assumptions; banks and property need sector measures.</li><li>Re-underwrite before adding. A lower price alone is insufficient. Review shared economic exposure above {s['shared_exposure_review_pct']}%. Maximum {s['max_holdings']} holdings is a ceiling, not a target. No leverage.</li><li>Sell or reduce when the thesis fails, financing risk rises or expected return becomes inadequate. A planned holding period over one year does not oblige holding a broken thesis.</li></ul></details>
      <section id="paper-portfolio"><h3>Forward paper portfolio</h3><p>Illustrative orders only. Queue an order after saving a complete research review; it uses the first later market close seen when this dashboard is reopened. If you return late, the fill is late. No broker connection or actual trades.</p><div class="research-form-grid"><label>Action<select id="paper-side"><option>BUY</option><option>SELL</option></select></label><label>Whole shares<input type="number" id="paper-units" min="1" step="1"></label><label>Brokerage per order A$<input type="number" id="paper-fee" value="5" min="0" step="any"></label><label>Slippage per side (bps)<input type="number" id="paper-slippage" value="20" min="0" step="any"></label><label>Decision / sell reason<input id="paper-reason"></label></div><button type="button" id="paper-order" class="button">Queue paper order for selected company</button><div id="paper-status" role="status"></div><div id="paper-results"></div><p class="footnote">Distributions are credited on the provider's ex-date, with no franking credits or reinvestment. Splits use provider events. These assumptions differ from actual brokerage cash timing. Missing or stale held-share prices suppress portfolio return. Drawdown uses observed visits, not every trading day. Paper history is private and editable via import; it is not independently verified.</p></section></details>
      <details><summary>Risk / trap scan and required information</summary><ul><li>Growing demand can coexist with oversupply. Test the supply curve and producer economics.</li><li>A temporary conflict or restriction can still leave lasting debt, dilution or lost earnings.</li><li>The previous share-price high is not fair value. Value each scenario using normalised cash flow and the future share count.</li><li>News keywords and AI opinions cannot clear a company for investment. Verify allegations, dates and official disclosures.</li></ul><p>Required for a decision: the official filing, maturity-by-maturity funding test, evidence-based valuation and falsification conditions. Your old trades are not needed. A rigorous historical test additionally needs archived company lists and financial reports exactly as they were known on each decision date. Today's information must never be inserted into old decisions.</p><p>The broader A$100m+ experiment is configured separately and disabled until a researched watchlist is supplied. It cannot populate the main candidate queue. <a href="reports/experimental_candidates.csv">Experimental observations</a>. The hybrid and all numerical limits are hypotheses to test, not proven optimal settings.</p></details></section><script type="application/json" id="research-data">{encoded}</script>'''


def result_cell(result: dict, label: str) -> str:
    if not result or not result.get("events"):
        return f'<td class="num" data-label="{label}">—<small>No results yet</small></td>'
    spread = f"{result['low_pp']:+.1f} to {result['high_pp']:+.1f}" if result.get("low_pp") is not None else result["verdict"]
    return f'<td class="num" data-label="{label}"><strong>{result["mean_pp"]:+.1f} pts</strong><small>{esc(spread)}</small><small>{result["events"]} events, {result["beat_pct"]:.0f}% ahead</small></td>'


def validation_panel() -> str:
    data = read_json(ROOT / "reports/validation_summary.json")
    groups = data.get("groups")
    if not groups:
        return '''<section class="panel" id="validation"><div class="panel-head"><div><h2>Is it working?</h2><p>The forward test of the new rules starts with the next scan.</p></div></div><p>The original rules showed no edge over the market before this update. Those results stay on record but are kept separate, because many came from part-day prices.</p></section>'''
    focus = next(g for g in groups if g["key"] == "v2_focus")["horizons"]["20d"]
    control = next(g for g in groups if g["key"] == "control")["horizons"]["20d"]
    headline = {"Ahead of benchmark": "The new rules are ahead of the benchmark so far", "Behind benchmark": "The new rules are behind the benchmark", "No clear difference": "No clear edge yet"}.get(focus["verdict"], "Too early to tell")
    if focus["events"]:
        lead = f"New rules {focus['mean_pp']:+.1f} points and original rules {control['mean_pp']:+.1f} points against the equal-weighted universe after 20 sessions." if control["events"] else f"New rules {focus['mean_pp']:+.1f} points against the equal-weighted universe after 20 sessions."
    else:
        lead = "Results appear 20 trading sessions after the first signals under the new rules."
    rows = "".join(f'<tr><th scope="row">{esc(g["label"])}<small>{g["signals"]} signals</small></th>{result_cell(g["horizons"]["20d"], "20 sessions")}{result_cell(g["horizons"]["60d"], "60 sessions")}{result_cell(g["horizons"]["12m"], "12 months")}</tr>' for g in groups if g["signals"])
    portfolios = read_json(ROOT / "reports/portfolio_sim.json")
    runs = portfolios.get("runs", {})
    live = runs.get("live", {})
    name = "live" if len(live.get("dates", [])) >= 20 else "before_fix" if "before_fix" in runs else "live"
    run, chart = runs.get(name), ""
    if run and len(run["dates"]) >= 2:
        title = "If you had held each rule" if name == "live" else "Original rules before the price fix"
        note = "" if name == "live" else " The new rules join this chart after 20 sessions. These signals include part-day prices, so this is background only."
        stats = "".join(f'<tr><th scope="row">{esc(l["label"])}</th><td class="num">{l["return_pct"]:+.1f}%</td><td class="num">{number(l.get("max_drawdown_pct"), "%") if "max_drawdown_pct" in l else "—"}</td><td class="num">{number(l.get("average_invested_pct"), "%", 0) if "average_invested_pct" in l else "—"}</td><td class="num">{l.get("taken", "—")}</td><td class="num">{l.get("missed", "—")}</td></tr>' for l in run["lines"])
        chart = f'''<h3>{title}</h3><p class="footnote">{portfolios["slots"]} equal positions, each held for {portfolios["hold_sessions"]} sessions, after {portfolios["cost_bps"] / 100:.1f}% round-trip costs. Benchmarks carry no trading costs.{note}</p>{portfolio_chart(run)}
          <details class="raw"><summary>Portfolio figures</summary><div class="table-wrap"><table class="rules"><thead><tr><th>Portfolio</th><th class="num">Return</th><th class="num">Largest fall</th><th class="num">Average invested</th><th class="num">Bought</th><th class="num">Missed, no room</th></tr></thead><tbody>{stats}</tbody></table></div></details>'''
    return f'''<section class="panel" id="validation"><div class="panel-head"><div><h2>{headline}</h2><p>{lead}</p></div></div>{chart}
      <h3 class="spaced">Average return above the equal-weighted universe</h3><div class="table-wrap"><table class="rules results"><thead><tr><th>Rule</th><th class="num">After 20 sessions</th><th class="num">After 60 sessions</th><th class="num">After 12 months</th></tr></thead><tbody>{rows}</tbody></table></div>
      <p class="footnote">Ranges are 95% intervals that allow for overlapping events. No range or verdict appears before {data["minimum_events"]} events across {data["minimum_blocks"]} separate periods. Entry is the first close after the signal, and both sides carry the same {SETTINGS["simulation_round_trip_cost_bps"] / 100:.1f}% cost. {data["unavailable_or_stale"]} histories are unavailable or stale and stay counted as missing.</p></section>'''
