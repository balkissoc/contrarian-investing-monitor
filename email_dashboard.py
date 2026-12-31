from __future__ import annotations

import csv
import html
import os
import re
import smtplib
from email.message import EmailMessage
from pathlib import Path

SUMMARY_PATH = Path("reports/latest_summary.md")
CANDIDATES_PATH = Path("reports/latest_candidates.csv")
NEAR_MISSES_PATH = Path("reports/latest_near_misses.csv")
DASHBOARD_URL = os.getenv(
    "DASHBOARD_URL",
    "https://balkissoc.github.io/contrarian-investing-monitor/",
)
EMAIL_FROM = os.getenv("EMAIL_FROM") or os.getenv("SMTP_USERNAME")
EMAIL_TO = os.getenv("EMAIL_TO") or EMAIL_FROM
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME")
# Google displays App Passwords in grouped form. Remove all whitespace, including
# non-breaking spaces that can be introduced when copying from a phone/browser.
SMTP_PASSWORD = re.sub(r"\s+", "", os.getenv("SMTP_PASSWORD", ""))


def extract(text: str, label: str, default: str = "—") -> str:
    match = re.search(rf"^{re.escape(label)}:\s*(.+)$", text, flags=re.MULTILINE)
    return match.group(1).strip() if match else default


def read_rows() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for path in (CANDIDATES_PATH, NEAR_MISSES_PATH):
        if path.exists():
            with path.open(encoding="utf-8", newline="") as handle:
                rows.extend(csv.DictReader(handle))
    return rows


def focus_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """New or changed companies on the focus list, best first."""
    order = {"priority": 0, "review": 1}
    chosen = [r for r in rows if r.get("v2_tier") in order and r.get("alert_status") in {"new", "changed"}]
    return sorted(chosen, key=lambda r: (order[r["v2_tier"]], -float(r.get("v2_score") or 0)))


SPANS = {"1D": "1 day", "5D": "5 days", "20D": "20 days"}


def describe(row: dict[str, str]) -> tuple[str, str]:
    fall = {"1D": "one_day_pct", "5D": "five_day_pct", "20D": "twenty_day_pct"}.get(row.get("peer_window", ""), "twenty_day_pct")
    name = f"{row.get('ticker', '').replace('.AX', '')} {row.get('company', '')}"
    return name, f"{float(row.get(fall) or 0):+.1f}% over {SPANS.get(row.get('peer_window', ''), '20 days')}. {row.get('cause_label', '')}. {row.get('v2_reason', '')}."


def main() -> None:
    if not SUMMARY_PATH.exists():
        raise FileNotFoundError(f"Missing summary: {SUMMARY_PATH}")
    if not SMTP_USERNAME or not SMTP_PASSWORD or not EMAIL_FROM or not EMAIL_TO:
        print("Email skipped: add the SMTP_USERNAME and SMTP_PASSWORD repository secrets.")
        return

    text = SUMMARY_PATH.read_text(encoding="utf-8")
    run_time = extract(text, "Run time")
    scanned = extract(text, "Watchlist scanned")
    rows = read_rows()
    fresh = focus_rows(rows)
    on_list = sum(row.get("v2_tier") in {"priority", "review"} for row in rows)
    noun = "company" if len(fresh) == 1 else "companies"
    subject = f"Contrarian Monitor: {len(fresh)} new or changed {noun} to research" if fresh else "Contrarian Monitor: nothing new to research"
    intro = f"{scanned} companies scanned, {len(rows)} flagged, {on_list} on the focus list."
    items = [describe(row) for row in fresh[:8]]
    listing = "\n".join(f"- {name}: {detail}" for name, detail in items) or "No new or materially changed companies today."
    plain = f"""{intro}

{listing}

Dashboard: {DASHBOARD_URL}

Closing prices only. Scan completed {run_time}. Research aide only: check ASX announcements, debt, cash flow and valuation before any decision.
"""
    safe_url = html.escape(DASHBOARD_URL, quote=True)
    cells = "".join(f'<tr><td style="padding:10px 0;border-bottom:1px solid #e5e7eb"><strong>{html.escape(name)}</strong><br><span style="color:#475569">{html.escape(detail)}</span></td></tr>' for name, detail in items) or '<tr><td style="padding:10px 0">No new or materially changed companies today.</td></tr>'
    html_body = f"""<!doctype html>
<html><body style="font-family:Arial,sans-serif;color:#102033;line-height:1.5"><div style="max-width:620px;margin:auto;padding:24px">
<p style="margin:0 0 8px">{html.escape(intro)}</p><table style="width:100%;border-collapse:collapse;margin-bottom:20px">{cells}</table>
<p><a href="{safe_url}" style="display:inline-block;background:#0f2f4c;color:white;text-decoration:none;font-weight:bold;padding:12px 18px;border-radius:8px">Open the dashboard</a></p>
<p style="font-size:12px;color:#64748b">Closing prices only. Scan completed {html.escape(run_time)}. Research aide only: check ASX announcements, debt, cash flow and valuation before any decision.</p>
</div></body></html>"""

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = EMAIL_FROM
    message["To"] = EMAIL_TO
    message.set_content(plain)
    message.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
        server.starttls()
        server.login(SMTP_USERNAME, SMTP_PASSWORD)
        server.send_message(message)

    print("Dashboard email sent.")


if __name__ == "__main__":
    main()
