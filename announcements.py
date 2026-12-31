"""Official ASX announcements, and what most likely caused a fall.

The public ASX feed returns only the five most recent announcements per company, so
results are accumulated in reports/announcements.json. "No company news" is claimed
only when stored coverage spans the whole fall; otherwise the cause stays unknown.
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import requests

from market_time import SYDNEY
from research import ROOT, SETTINGS, read_json, write_json

STORE_PATH = ROOT / "reports/announcements.json"
FEED = "https://asx.api.markitdigital.com/asx-research/1.0/companies/{code}/announcements"
FILE = "https://asx.api.markitdigital.com/asx-research/1.0/file/{key}"
KEEP_DAYS = 120

CAUSES = {
    "distress": "Insolvency or solvency doubt",
    "capital_raising": "Capital raising",
    "deal_break": "Deal withdrawn or failed",
    "earnings": "Results or guidance",
    "legal": "Legal or regulatory",
    "operational": "Operational setback",
    "deal_active": "Takeover activity",
    "company_other": "Other price-sensitive news",
    "market_move": "Whole market fell",
    "sector_move": "Sector fell",
    "no_news": "No company news found",
    "unknown": "Cause not established",
}
COMPANY_NEWS = {"distress", "capital_raising", "deal_break", "earnings", "legal", "operational", "deal_active", "company_other"}

DEAL = r"(?:takeover|scheme|proposal|merger|bid(?:der)?|offer|acquisition|suitor|race for)"
BREAK = r"(?:withdraw\w*|terminat\w*|laps\w*|not proceed\w*|pull(?:s|ed)? out|walk(?:s|ed)? away|abandon\w*|collaps\w*|ceas\w*)"
RULES = [
    ("distress", r"voluntary administration|administrators? appointed|appointment of (?:\w+ ){0,3}(?:administrators?|receivers?|liquidators?)|receivership|insolven\w*|going concern|liquidators?\b"),
    ("capital_raising", r"capital raising|equity raising|entitlement offer|rights issue|share purchase plan|\bplacement\b"),
    ("deal_break", rf"\b{DEAL}\b.*\b{BREAK}|\b{BREAK}\b.*\b{DEAL}\b"),
    ("legal", r"class action|\bASIC\b|\bACCC\b|\bAUSTRAC\b|\bAPRA\b|investigation|court proceedings|statement of claim"),
    ("earnings", r"guidance|trading update|market update|business update|earnings|profit|\bresults?\b|half[- ]year|full[- ]year|quarterly|appendix 4[cde]"),
    ("operational", r"production (?:halt|suspen\w*)|operations suspended|suspension of (?:operations|mining|production)|shutdown|outage|fatality|force majeure|did not meet|clinical hold|incident"),
    ("deal_active", rf"\b(?:takeover|scheme of arrangement|merger|non-binding|indicative proposal)\b"),
]
# News headlines are commentary, so ordinary results chatter does not count as a cause.
NEWS_ONLY = {"distress", "capital_raising", "deal_break", "legal"}
NEWS_WARNING = r"(?:cuts?|lowers?|slash\w*|withdraws?|misses|downgrades?) (?:\w+ ){0,3}(?:guidance|forecast|outlook)|profit warning|guidance (?:cut|downgrade|miss)"
ROUTINE = r"results? of (?:the )?(?:annual |extraordinary )?(?:general )?meeting|director'?s? interest|substantial hold|cleansing|appendix [23]|buy-?back|dividend|proxy|notice of"
LISTICLE = r"\b\d+\s+(?:\w+\s+){0,3}(?:shares|stocks)\b|\bthese\b.*\b(?:shares|stocks)\b|which asx|asx preview|stocks? to (?:buy|watch|sell)|chartwatch|broker(?:s| downgrades)"
GENERIC = {"the", "group", "limited", "ltd", "australia", "australian", "holdings", "resources", "energy", "mining", "corporation", "company", "global", "national", "new", "first", "united", "pacific", "metals", "gold"}


def fetch_feed(code: str) -> list[dict] | None:
    """Return parsed items, or None when the feed could not be read."""
    try:
        response = requests.get(FEED.format(code=code.lower()), headers={"User-Agent": "contrarian-investing-monitor/2.0", "Accept": "application/json"}, timeout=15)
        response.raise_for_status()
        return parse_feed(response.json())
    except Exception as exc:
        print(f"ASX announcements unavailable for {code}: {type(exc).__name__}")
        return None


def parse_feed(payload) -> list[dict] | None:
    body = payload.get("data", payload) if isinstance(payload, dict) else None
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list):
        return None  # A changed format is a failure, never "no news".
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        stamp = pd.to_datetime(item.get("date"), errors="coerce", utc=True)
        headline = str(item.get("headline") or "").strip()
        if pd.isna(stamp) or not headline:
            continue
        kind = item.get("announcementType") or item.get("announcementTypes") or ""
        out.append({
            "date": stamp.tz_convert(SYDNEY).date().isoformat(), "headline": headline,
            "type": "; ".join(map(str, kind)) if isinstance(kind, list) else str(kind),
            "sensitive": item.get("isPriceSensitive") is True, "key": str(item.get("documentKey") or f"{stamp.isoformat()}|{headline}"),
        })
    return None if items and not out else sorted(out, key=lambda x: x["date"], reverse=True)


def update_store(store: dict, ticker: str, items: list[dict] | None, today: str) -> dict:
    """Merge a fetch. Coverage is continuous only when consecutive fetches overlap."""
    entry = store.get(ticker) or {"items": [], "covered_from": "", "fetched": ""}
    if items is None:
        return {**entry, "status": "unavailable"}
    known = {item["key"] for item in entry["items"]}
    floor = (pd.Timestamp(today) - pd.Timedelta(days=KEEP_DAYS)).date().isoformat()
    # A short or empty reply is more likely a feed fault than a company with no history.
    oldest = min((item["date"] for item in items), default=today)
    overlaps = bool(entry["covered_from"]) and any(item["key"] in known for item in items)
    covered = min(oldest, entry["covered_from"]) if overlaps else oldest
    merged = {item["key"]: item for item in [*entry["items"], *items]}
    kept = sorted((item for item in merged.values() if item["date"] >= floor), key=lambda x: x["date"], reverse=True)
    entry = {"items": kept, "covered_from": max(covered, floor), "fetched": today, "status": "fetched"}
    store[ticker] = entry
    return entry


def company_specific(title: str, ticker: str, company: str) -> bool:
    """Ignore round-ups and headlines that never name the company."""
    if re.search(LISTICLE, title, re.I):
        return False
    code = ticker.replace(".AX", "")
    if re.search(rf"\b(?:ASX:\s*)?{re.escape(code)}\b", title):
        return True
    words = [w for w in re.findall(r"[A-Za-z']{4,}", str(company)) if w.lower() not in GENERIC]
    return bool(words) and re.search(rf"\b{re.escape(words[0])}\b", title, re.I) is not None


def _match(text: str, allowed=None) -> str:
    for cause, pattern in RULES:
        if (allowed is None or cause in allowed) and re.search(pattern, text, re.I):
            return cause
    return ""


def classify(*, ticker: str, company: str, entry: dict, news: list[str], start: str, end: str,
             stock_move: float | None, peer_move: float | None, market_move: float | None) -> dict:
    """Explain a fall between two dates. Order: official filing, named news, sector, market."""
    ranked = [cause for cause, _ in RULES] + ["company_other"]
    window = [i for i in entry.get("items", []) if start <= i["date"] <= end and not re.search(ROUTINE, i["headline"], re.I)]
    found = []
    for item in window:
        cause = _match(f"{item['headline']} {item['type'] if item['sensitive'] else ''}")
        # Results or takeover wording counts only when ASX marked the filing price sensitive.
        if cause and (item["sensitive"] or cause in {"distress", "capital_raising", "deal_break"}):
            found.append((cause, item))
        elif item["sensitive"]:
            found.append(("company_other", item))
    if found:
        cause, item = min(found, key=lambda pair: ranked.index(pair[0]))
        return _result(cause, "ASX announcement", f"{item['date']}: {item['headline']}", FILE.format(key=item["key"]) if "|" not in item["key"] else "")
    for title in news:
        if company_specific(title, ticker, company):
            cause = _match(title, NEWS_ONLY) or ("earnings" if re.search(NEWS_WARNING, title, re.I) else "")
            if cause:
                return _result(cause, "News headline; confirm on ASX", title)
    share = SETTINGS["v2"]["explained_share"]
    if stock_move is not None and stock_move < 0:
        if market_move is not None and market_move / stock_move >= share:
            return _result("market_move", "Universe median", f"Universe median {market_move:+.1f}% against {stock_move:+.1f}%")
        if peer_move is not None and peer_move / stock_move >= share:
            return _result("sector_move", "Sector peers", f"Sector median {peer_move:+.1f}% against {stock_move:+.1f}%")
    if entry.get("status") == "fetched" and entry.get("covered_from") and entry["covered_from"] <= start:
        return _result("no_news", "ASX announcements", f"No price-sensitive filing from {start} to {end}")
    return _result("unknown", "Incomplete coverage", "Announcement history does not cover the whole fall; check ASX")


def _result(cause: str, source: str, evidence: str, url: str = "") -> dict:
    return {"cause": cause, "cause_label": CAUSES[cause], "cause_source": source, "cause_evidence": evidence.replace("|", "¦"), "cause_url": url}


def load_store(path: Path = STORE_PATH) -> dict:
    return read_json(path)


def save_store(store: dict, path: Path = STORE_PATH) -> None:
    write_json(path, store)
