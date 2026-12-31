import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

import announcements as ann
import contrarian
import market_time
import portfolio_sim
import quality
import research
import strategy_v2
import validation

SYDNEY = ZoneInfo("Australia/Sydney")
LIMITS = {"1D": (-7, -4), "5D": (-12, -8), "20D": (-20, -15)}
VERSION = research.SETTINGS["version"]


class CompletedSessionTests(unittest.TestCase):
    def setUp(self):
        dates = pd.DatetimeIndex(["2026-12-28", "2026-12-29", "2026-12-30"]).tz_localize("Australia/Sydney")
        self.history = pd.DataFrame({"Close": [10, 11, 8]}, index=dates)

    def test_part_day_bar_is_dropped_while_the_market_is_open(self):
        midday = datetime(2026, 12, 30, 13, 19, tzinfo=SYDNEY)
        self.assertEqual(market_time.completed(self.history, midday)["Close"].tolist(), [10, 11])

    def test_bar_is_kept_only_once_the_closing_auction_is_final(self):
        self.assertEqual(len(market_time.completed(self.history, datetime(2026, 12, 30, 16, 5, tzinfo=SYDNEY))), 2)
        self.assertEqual(len(market_time.completed(self.history, datetime(2026, 12, 30, 17, 0, tzinfo=SYDNEY))), 3)

    def test_cutoff_follows_sydney_not_the_runner_clock(self):
        # 07:30 UTC is 18:30 in Sydney daylight time; 05:00 UTC is 16:00.
        utc = ZoneInfo("UTC")
        self.assertEqual(len(market_time.completed(self.history, datetime(2026, 12, 30, 7, 30, tzinfo=utc))), 3)
        self.assertEqual(len(market_time.completed(self.history, datetime(2026, 12, 30, 5, 0, tzinfo=utc))), 2)


def statements(**changes):
    dates = pd.to_datetime(["2026-06-30", "2025-06-30", "2024-06-30"])
    income = pd.DataFrame({"Net Income": [120, 100, 90], "Total Revenue": [1100, 1000, 950], "Gross Profit": [550, 480, 450]}, index=dates).T
    balance = pd.DataFrame({"Total Assets": [1000, 1000, 1000], "Long Term Debt": [100, 150, 200], "Current Assets": [300, 250, 240], "Current Liabilities": [150, 150, 150], "Ordinary Shares Number": [50, 50, 50]}, index=dates).T
    cash = pd.DataFrame({"Operating Cash Flow": [160, 130, 120]}, index=dates).T
    for (frame, name), values in changes.items():
        {"income": income, "balance": balance, "cash": cash}[frame].loc[name] = values
    return income.astype(float), balance.astype(float), cash.astype(float)


class QualityTests(unittest.TestCase):
    def test_strong_company_passes_all_nine_tests(self):
        result = quality.f_score(*statements())
        self.assertEqual((result["f_score"], result["f_score_tests"]), (9, 9))
        self.assertEqual(result["f_score_period"], "2026-06-30")

    def test_column_order_does_not_change_the_score(self):
        self.assertEqual(quality.f_score(*(f[f.columns[::-1]] for f in statements()))["f_score"], 9)

    def test_dilution_and_weak_cash_flow_lose_points(self):
        frames = statements(**{})
        frames[1].loc["Ordinary Shares Number"] = [60, 50, 50]
        frames[2].loc["Operating Cash Flow"] = [-10, 130, 120]
        self.assertEqual(quality.f_score(*frames)["f_score"], 6)

    def test_missing_lines_reduce_tests_and_are_never_passes(self):
        income, balance, cash = statements()
        result = quality.f_score(income.drop("Gross Profit"), balance.drop("Long Term Debt"), cash)
        self.assertEqual((result["f_score"], result["f_score_tests"]), (7, 7))
        self.assertIn("? Gross margin rising", result["f_score_detail"])
        self.assertEqual(quality.f_score(pd.DataFrame(), balance, cash), {})

    def test_direct_method_cash_flow_is_recognised(self):
        income, balance, cash = statements()
        cash = cash.rename(index={"Operating Cash Flow": "Cash Flowsfromusedin Operating Activities Direct"})
        self.assertEqual(quality.f_score(income, balance, cash)["f_score_tests"], 9)

    def test_revenue_and_margin_fall_back_to_equivalent_lines(self):
        income, balance, cash = statements()
        income = income.rename(index={"Total Revenue": "Operating Revenue"}).drop("Gross Profit")
        income.loc["Cost Of Revenue"] = [550.0, 520, 500]
        result = quality.f_score(income, balance, cash)
        self.assertEqual((result["f_score"], result["f_score_tests"]), (9, 9))

    def test_years_are_never_compared_across_different_lines(self):
        income, balance, cash = statements()
        balance.loc["Long Term Debt", balance.columns[1]] = float("nan")
        balance.loc["Long Term Debt And Capital Lease Obligation"] = [300.0, 200, 200]
        self.assertIn("✗ Debt ratio not rising", quality.f_score(income, balance, cash)["f_score_detail"])

    def test_old_or_incomplete_cached_scores_are_recalculated(self):
        for cached, calls in (({"f_score_tests": 9, "f_score_method": quality.F_SCORE_METHOD}, 0), ({"f_score_tests": 9}, 1), ({"f_score_tests": 5, "f_score_method": quality.F_SCORE_METHOD}, 1)):
            entry = {"sector": "Technology", "fundamental_fetched": "2026-12-31", "f_score_fetched": "2026-12-27", **cached}
            with patch.object(research, "FUNDAMENTALS", {"AAA.AX": entry}), patch.object(research, "write_json"), patch.object(research, "fetch_f_score", return_value={}) as fetch:
                research.fundamental_snapshot(None, "AAA.AX", "2026-12-31")
            self.assertEqual(fetch.call_count, calls, cached)

    def test_foreign_statements_are_converted_before_comparing_with_aud_value(self):
        row = {"sector": "Energy", "market_cap_aud_approx": 1500, "net_income": 100, "free_cash_flow": 100, "ebitda": 200, "total_debt": 100, "total_cash": 0}
        result = quality.valuation(row, 1.5)
        self.assertEqual((result["pe_ratio"], result["fcf_yield_pct"], result["ev_ebitda"]), (10.0, 10.0, 5.5))
        self.assertEqual(result["valuation_band"], "cheap")
        self.assertEqual(quality.valuation(row, None)["valuation_band"], "unknown")

    def test_losses_never_look_cheap_and_banks_are_not_scored(self):
        row = {"sector": "Technology", "market_cap_aud_approx": 100, "net_income": -50, "free_cash_flow": -5, "ebitda": -1, "total_debt": 0, "total_cash": 10}
        self.assertEqual(quality.valuation(row, 1)["valuation_band"], "not_cheap")
        self.assertEqual(quality.valuation({**row, "sector": "Financial Services"}, 1)["valuation_band"], "specialist")


def item(date, headline, sensitive=True, key=None, kind=""):
    return {"date": date, "headline": headline, "type": kind, "sensitive": sensitive, "key": key or headline}


def explain(items=(), news=(), covered="2026-11-01", status="fetched", stock=-20, peers=-2, market=-1):
    return ann.classify(ticker="AAA.AX", company="Aardvark Mining Limited", entry={"items": list(items), "covered_from": covered, "status": status}, news=list(news), start="2026-12-01", end="2026-12-30", stock_move=stock, peer_move=peers, market_move=market)["cause"]


class CauseTests(unittest.TestCase):
    def test_official_filings_set_the_cause(self):
        self.assertEqual(explain([item("2026-12-10", "FY27 Guidance Update")]), "earnings")
        self.assertEqual(explain([item("2026-12-10", "Takeover proposal withdrawn")]), "deal_break")
        self.assertEqual(explain([item("2026-12-10", "Results of Annual General Meeting", False)]), "no_news")
        self.assertEqual(explain([item("2026-11-02", "FY27 Guidance Update")]), "no_news")

    def test_worst_filing_wins(self):
        self.assertEqual(explain([item("2026-12-10", "Quarterly report"), item("2026-12-11", "Appointment of voluntary administrators")]), "distress")

    def test_no_news_needs_complete_coverage(self):
        self.assertEqual(explain(covered="2026-12-15"), "unknown")
        self.assertEqual(explain(status="unavailable"), "unknown")

    def test_empty_feed_is_not_evidence_of_no_news(self):
        self.assertEqual(ann.update_store({}, "AAA.AX", [], "2026-12-30")["covered_from"], "2026-12-30")

    def test_shared_falls_are_attributed_to_market_then_sector(self):
        self.assertEqual(explain(market=-12, peers=-15), "market_move")
        self.assertEqual(explain(peers=-12), "sector_move")

    def test_round_ups_and_other_companies_are_ignored(self):
        self.assertEqual(explain(news=["6 ASX shares facing class action risk", "Class action launched against Wombat Ltd"]), "no_news")
        self.assertEqual(explain(news=["Aardvark hit with class action"]), "legal")
        self.assertEqual(contrarian.identify_avoid_flags("6 ASX stocks receiving analyst downgrades | Trump administration backs Aardvark", "AAA.AX", "Aardvark Mining"), "administration")
        self.assertEqual(contrarian.identify_avoid_flags("Which ASX shares just got a downgrade", "AAA.AX", "Aardvark Mining"), "")

    def test_changed_feed_format_is_a_failure_not_no_news(self):
        self.assertIsNone(ann.parse_feed({"data": {"rows": []}}))
        self.assertIsNone(ann.parse_feed({"data": {"items": [{"title": "x"}]}}))
        parsed = ann.parse_feed({"data": {"items": [{"date": "2026-09-15T22:55:24.000Z", "headline": "Update", "isPriceSensitive": True, "documentKey": "k", "announcementType": "OTHER"}]}})
        self.assertEqual(parsed[0]["date"], "2026-09-16")  # Sydney date, not UTC

    def test_five_item_feed_builds_continuous_coverage_only_when_fetches_overlap(self):
        store = {}
        first = [item(f"2026-12-0{d}", "x", key=f"a{d}") for d in range(1, 6)]
        self.assertEqual(ann.update_store(store, "AAA.AX", first, "2026-12-05")["covered_from"], "2026-12-01")
        overlap = [first[-1], *(item(f"2026-12-1{d}", "x", key=f"b{d}") for d in range(4))]
        self.assertEqual(ann.update_store(store, "AAA.AX", overlap, "2026-12-14")["covered_from"], "2026-12-01")
        gap = [item(f"2026-12-2{d}", "x", key=f"c{d}") for d in range(5)]
        self.assertEqual(ann.update_store(store, "AAA.AX", gap, "2026-12-24")["covered_from"], "2026-12-20")


def signal(**changes):
    row = {"ticker": "AAA.AX", "company": "Aardvark Mining Limited", "signal_type": "candidate", "price_date": "2026-12-30", "one_day_pct": -1.0, "five_day_pct": -5.0, "twenty_day_pct": -25.0,
           "research_lane": "core_research", "sector": "Technology", "market_context": "no_systemic_trigger", "f_score": 7, "f_score_tests": 9, "valuation_band": "cheap", "valuation_passes": 3, "valuation_known": 3,
           "liquidity_gate": "screen_pass_only", "price_freshness": "recent", "news_headlines": ""}
    return {**row, **changes}


def enrich(rows, peers=-3.0, items=()):
    marks = {f"P{i}.AX": {"date": "2026-12-30", "ret1": 0.0, "ret5": 0.0, "ret20": peers} for i in range(60)}
    marks.update({r["ticker"]: {"date": "2026-12-30", "ret1": r["one_day_pct"], "ret5": r["five_day_pct"], "ret20": r["twenty_day_pct"]} for r in rows})
    with tempfile.TemporaryDirectory() as directory:
        return strategy_v2.enrich(pd.DataFrame(rows), marks, "2026-12-30", limits=LIMITS, sectors={t: "Technology" for t in marks}, fetch=lambda code: [item("2026-11-01", "Investor day", False), *items], store_path=Path(directory) / "a.json")


class StrategyTests(unittest.TestCase):
    def test_priority_needs_every_check(self):
        row = enrich([signal()]).iloc[0]
        self.assertEqual((row["v2_tier"], row["cause"], row["peer_relative_pp"]), ("priority", "no_news", -22.0))
        for change in ({"f_score": 4}, {"f_score": None}, {"valuation_band": "mixed"}, {"liquidity_gate": "unknown"}, {"research_lane": "cyclical_research"}):
            self.assertEqual(enrich([signal(**change)]).iloc[0]["v2_tier"], "review", change)

    def test_loss_makers_and_weak_companies_are_excluded(self):
        self.assertEqual(enrich([signal(research_lane="turnaround_research")]).iloc[0]["v2_tier"], "excluded")
        self.assertEqual(enrich([signal(f_score=3)]).iloc[0]["v2_tier"], "excluded")
        self.assertEqual(enrich([signal(research_lane="sector_specialist")]).iloc[0]["v2_tier"], "specialist")
        self.assertEqual(enrich([signal(research_lane="unclassified_missing_data")]).iloc[0]["v2_tier"], "watch")

    def test_fall_shared_with_the_sector_is_only_watched(self):
        self.assertEqual(enrich([signal()], peers=-15.0).iloc[0]["v2_tier"], "watch")

    def test_market_panic_is_its_own_lane_and_skips_the_sector_test(self):
        row = enrich([signal(market_context="systemic_selloff")], peers=-15.0).iloc[0]
        self.assertTrue(row["panic_lane"])
        self.assertIn(row["v2_tier"], strategy_v2.FOCUS)

    def test_adverse_news_stops_priority_and_unknowns_score_nothing(self):
        row = enrich([signal()], items=[item("2026-12-10", "Guidance downgrade")]).iloc[0]
        self.assertEqual((row["v2_tier"], row["v2_cause_points"]), ("review", 0))
        empty = enrich([signal(f_score=None, valuation_band="unknown", valuation_passes=None, valuation_known=0)]).iloc[0]
        self.assertEqual((empty["v2_quality_points"], empty["v2_value_points"]), (0, 0))

    def test_shared_sector_events_are_counted(self):
        self.assertEqual(enrich([signal(), signal(ticker="BBB.AX")])["sector_flag_count"].tolist(), [2, 2])


class AlertTests(unittest.TestCase):
    def run_days(self, *days):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            return [research.annotate_alerts(pd.DataFrame([{"ticker": "AAA.AX", "last_price": 100, "attention_score": 50, **day}]), f"2026-12-0{i}", path).iloc[0]["alert_status"] for i, day in enumerate(days, 1)]

    def test_only_material_changes_alert(self):
        near = {"signal_type": "near_miss", "market_context": "no_systemic_trigger", "investigation_flags": ""}
        self.assertEqual(self.run_days(near, {**near, "market_context": "context_unavailable", "investigation_flags": "Price date needs review"}), ["new", "repeat"])
        self.assertEqual(self.run_days(near, {**near, "signal_type": "candidate"}), ["new", "changed"])
        self.assertEqual(self.run_days({**near, "signal_type": "candidate"}, near), ["new", "repeat"])
        self.assertEqual(self.run_days(near, {**near, "market_context": "systemic_selloff"}), ["new", "changed"])


def log_row(day, kind="near_miss", tier="", version=VERSION, ticker="AAA.AX"):
    return {"ticker": ticker, "signal_date": day, "signal_type": kind, "v2_tier_at_signal": tier, "settings_version_at_signal": version}


class ForwardTestTests(unittest.TestCase):
    def test_upgraded_near_miss_is_counted_as_a_candidate_from_the_upgrade(self):
        anchors = validation.cohort_anchors(pd.DataFrame([log_row("2027-01-04"), log_row("2027-01-05", "candidate"), log_row("2027-01-06", "candidate", "review")]))
        self.assertEqual({a["cohort"]: a["signal_date"] for a in anchors}, {"episode_start": "2027-01-04", "control_candidate": "2027-01-05", "v2_focus": "2027-01-06"})

    def test_rule_change_restarts_the_episode_for_both_rules(self):
        anchors = validation.cohort_anchors(pd.DataFrame([log_row("2026-12-30", "candidate", version="2026-09-hybrid-v1"), log_row("2027-01-04", "candidate", "review")]))
        self.assertEqual([a["signal_date"] for a in anchors if a["cohort"] == "control_candidate"], ["2026-12-30", "2027-01-04"])

    def test_equal_weight_uses_the_list_on_the_signal_date(self):
        dates = pd.to_datetime(["2027-01-04", "2027-01-05"])
        panel = pd.DataFrame({f"T{i}": [100, 110 if i < 100 else 300] for i in range(200)}, index=dates)
        members = {"2027-01-01": [f"T{i}" for i in range(100)], "2027-01-05": [f"T{i}" for i in range(200)]}
        self.assertAlmostEqual(validation.equal_weight_return(panel, validation.members_on(members, "2027-01-04"), *dates), validation.net_return(100, 110), places=6)
        self.assertIsNone(validation.equal_weight_return(panel, ["T1", "T2"], *dates))

    def test_no_verdict_without_enough_separate_periods(self):
        def events(weeks, value):
            starts = pd.date_range("2027-01-04", periods=weeks, freq="7D")
            return pd.DataFrame([{"status": "current", "entry_date": d.date().isoformat(), "excess_ew_20d_pct": value + i % 3 - 1} for d in starts for i in range(9)])
        early = validation.summarise(events(8, 5), "20d")
        self.assertEqual((early["verdict"], early["low_pp"]), ("Too early to judge", None))
        self.assertEqual(validation.summarise(events(30, 5), "20d")["verdict"], "Ahead of benchmark")
        self.assertEqual(validation.summarise(events(30, -5), "20d")["verdict"], "Behind benchmark")
        self.assertEqual(validation.summarise(events(30, 0), "20d")["verdict"], "No clear difference")

    def test_portfolio_respects_slots_cash_costs_and_exit(self):
        dates = pd.bdate_range("2027-01-04", periods=8)
        panel = pd.DataFrame({t: [100.0] * 8 for t in "ABC"}, index=dates)
        events = pd.DataFrame([{"ticker": t, "status": "current", "entry_date": dates[0].date().isoformat(), "s": n} for t, n in (("A", 1), ("B", 3), ("C", 2))])
        result = portfolio_sim.simulate(events, panel, start=dates[0], slots=2, hold=5, cost_bps=40, rank="s")
        self.assertEqual((result["taken"], result["missed"], result["closed"]), (2, 1, 2))
        self.assertAlmostEqual(result["return_pct"], validation.net_return(100, 100), delta=.01)

    def test_portfolio_doubles_when_its_only_holding_doubles(self):
        dates = pd.bdate_range("2027-01-04", periods=4)
        panel = pd.DataFrame({"A": [100.0, 100, 200, 200]}, index=dates)
        events = pd.DataFrame([{"ticker": "A", "status": "current", "entry_date": dates[0].date().isoformat(), "s": None}])
        self.assertAlmostEqual(portfolio_sim.simulate(events, panel, start=dates[0], slots=1, hold=2, cost_bps=0, rank="s")["return_pct"], 100)

    def test_same_session_is_logged_once_but_old_rules_never_block_new_ones(self):
        row = {"ticker": "AAA.AX", "company": "A", "signal_type": "candidate", "price_date": "2026-12-30", "last_price": 1.0, "settings_version": VERSION}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "log.csv"
            pd.DataFrame([{"signal_date": "2026-12-30", "price_date": "2026-12-30", "price_date_source": "recorded", "ticker": "AAA.AX", "signal_type": "candidate", "settings_version_at_signal": "2026-09-hybrid-v1"}]).to_csv(path, index=False)
            with patch.object(contrarian, "PERFORMANCE_LOG_PATH", path), patch.object(contrarian, "download_performance_history", return_value={}):
                for day, expected in (("2026-12-31", 2), ("2027-01-01", 2)):  # holiday rerun
                    self.assertEqual(len(contrarian.update_performance_log(day, pd.DataFrame([row]), pd.DataFrame())), expected)


class PrivacyTests(unittest.TestCase):
    def test_no_personal_mailbox_in_code_or_workflows(self):
        root = Path(__file__).resolve().parents[1]
        files = [*root.glob("*.py"), *root.glob("*.md"), *root.glob("*.html"), *(root / ".github").rglob("*.yml"), *(root / "reports").glob("*.log"), *(root / "config").glob("*")]
        self.assertEqual([p.name for p in files if "@" + "gmail.com" in p.read_text(encoding="utf-8")], [])


if __name__ == "__main__":
    unittest.main()
