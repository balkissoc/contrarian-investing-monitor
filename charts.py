"""Small server-rendered SVG charts. No external library or network request."""
from __future__ import annotations

import html
import json

import pandas as pd

# Fixed colour per entity, never per rank. Order checked for colour-vision separation.
SERIES = {"v2_focus": "#257de0", "control": "#f47230", "equal_weight": "#00b894", "a300": "#f2a600"}


def price_line(history: dict | None, *, width=120, height=36, label="") -> str:
    """Twelve-month price shape with the latest close marked."""
    closes = (history or {}).get("closes") or []
    if len(closes) < 10:
        return '<span class="no-chart">Chart after next scan</span>'
    low, high = min(closes), max(closes)
    span = (high - low) or 1
    points = [(3 + i * (width - 10) / (len(closes) - 1), 4 + (high - v) / span * (height - 8)) for i, v in enumerate(closes)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    change = (closes[-1] / closes[0] - 1) * 100
    text = html.escape(f"{label} price, {history['dates'][0]} to {history['dates'][-1]}: {change:+.0f}%, low {low:,.2f}, high {high:,.2f}", quote=True)
    x, y = points[-1]
    return (f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{text}"><title>{text}</title>'
            f'<polyline points="{path}" fill="none" stroke="#7d90a5" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="#257de0" stroke="#fff" stroke-width="1.5"/></svg>')


def nice_ticks(low: float, high: float) -> list[float]:
    span = max(high - low, 1)
    step = next(s for s in (1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000, 10000) if span / s <= 5)
    first = int(low // step)
    ticks = [first * step]
    while ticks[-1] < high:
        ticks.append(ticks[-1] + step)
    return ticks


def _plot(run: dict, name: str, width: int, height: int, left: int, marks: int) -> str:
    dates, lines = run["dates"], run["lines"]
    values = [v for line in lines for v in line["values"]]
    ticks = nice_ticks(min(values + [0]), max(values + [0]))
    right, top, bottom = 16, 14, 30
    plot_w, plot_h = width - left - right, height - top - bottom
    x = lambda i: left + i * plot_w / (len(dates) - 1)
    y = lambda v: top + (ticks[-1] - v) / (ticks[-1] - ticks[0]) * plot_h
    grid = "".join(f'<line x1="{left}" x2="{width - right}" y1="{y(t):.1f}" y2="{y(t):.1f}" stroke="{"#9aa9b8" if t == 0 else "#e4eaf0"}"/><text x="{left - 8}" y="{y(t) + 4:.1f}" text-anchor="end">{f"{t:+.0f}" if t else "0"}%</text>' for t in ticks)
    spots = sorted({round(k * (len(dates) - 1) / (marks - 1)) for k in range(marks)})
    anchors = {0: "start", len(dates) - 1: "end"}
    axis = "".join(f'<text x="{x(i):.1f}" y="{height - 8}" text-anchor="{anchors.get(i, "middle")}">{pd.Timestamp(dates[i]).strftime("%d %b %y")}</text>' for i in spots)
    drawn = "".join(f'<polyline points="{" ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(line["values"]))}" fill="none" stroke="{SERIES[line["key"]]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>' for line in lines)
    return (f'<svg class="{name}" viewBox="0 0 {width} {height}" data-left="{left}" data-plot="{plot_w}" data-width="{width}" role="img" aria-label="Growth of each rule and benchmark since {html.escape(dates[0])}">'
            f'{grid}{axis}{drawn}<line class="crosshair" y1="{top}" y2="{height - bottom}" stroke="#65758a" visibility="hidden"/></svg>')


def portfolio_chart(run: dict) -> str:
    """Growth of each rule against both benchmarks, drawn once for desktop and once for phones."""
    if len(run["dates"]) < 2:
        return ""
    lines = run["lines"]
    legend = "".join(f'<span><i style="background:{SERIES[line["key"]]}"></i>{html.escape(line["label"])} <strong>{line["values"][-1]:+.1f}%</strong></span>' for line in lines)
    data = html.escape(json.dumps({"dates": [pd.Timestamp(d).strftime("%d %b %Y") for d in run["dates"]], "lines": [{"label": l["label"], "color": SERIES[l["key"]], "values": l["values"]} for l in lines]}), quote=True)
    return f'<div class="chart-legend">{legend}</div><div class="line-chart" data-line-chart="{data}">{_plot(run, "wide", 1180, 340, 48, 5)}{_plot(run, "narrow", 340, 260, 44, 3)}<div class="chart-tip" hidden></div></div>'
