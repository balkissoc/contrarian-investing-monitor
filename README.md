# Contrarian Investing Monitor

A daily scan of about 300 ASX companies for sharp price falls. It checks which falls deserve research time, and publicly measures whether the approach works.

It is a research aide. It places no trades and gives no personal financial advice. **No edge has been demonstrated.**

Dashboard: https://balkissoc.github.io/contrarian-investing-monitor/

## Setup after merging version 2

Add these under **Settings > Secrets and variables > Actions**:

| Secret | Needed for | Value |
| --- | --- | --- |
| `SMTP_USERNAME` | Email (**new, required**) | The Gmail address that sends the email |
| `SMTP_PASSWORD` | Email | A Gmail App Password, not the account password |
| `EMAIL_TO` | Optional | Recipient, if different from the sender |
| `OPENFIGI_API_KEY` | Optional | Faster first-time ticker matching |
| `OPENAI_API_KEY` | Optional | AI opinion on headlines; never treated as evidence |

Without the email secrets the scan still runs and the email is skipped.

## How it works

**1. Price triggers.** A company is flagged when it falls far enough over any window. Minimum market value is A$500 million.

| Fall over | Candidate | Near miss |
| --- | ---: | ---: |
| 1 day | -7% | -4% |
| 5 days | -12% | -8% |
| 20 days | -20% | -15% |

Moves of at least three standard deviations are also flagged as near misses. Only completed sessions count: part-day prices are discarded until 16:45 Sydney time, however late the job starts.

**2. Four checks, 25 points each.** They count equally because no weighting has been validated. Unknown data earns nothing.

| Check | Rule |
| --- | --- |
| Financial strength | Positive earnings and free cash flow, then a Piotroski F-score of 5 or more out of 9, with at least 7 tests available |
| Valuation | At least two of: P/E of 15 or less, free cash flow yield of 6% or more, EV/EBITDA of 8 or less |
| Fall against sector | Down more than the median of at least five sector peers by the near-miss threshold |
| Likely cause | No adverse company news, or the sector or whole market explains at least half the fall |

**3. Tiers.**

| Tier | Meaning |
| --- | --- |
| Priority | Passes all four checks |
| Review | Profitable and down against its sector, with points still open |
| Specialist | Banks, insurers and property, which need capital or asset measures |
| Watch | Missing data, or not down enough against its sector |
| Excluded | Loss-making, burning cash, financially weak or facing solvency doubt |

Priority and Review form the **focus list**. Miners and energy producers cannot reach Priority, because trailing earnings can look cheapest at the top of a cycle.

## Is it working?

`reports/event_validation.csv` measures each episode from the first close after the signal, at 5, 20 and 60 sessions and 12, 24 and 36 months. Both sides carry a 0.4% round-trip cost.

- **Control.** The original candidate rule runs alongside the new rules from the same date. Near misses later upgraded to candidates count from the upgrade.
- **Benchmarks.** The main one is an equal-weighted universe using the company list recorded on the signal date. The A300 ETF is also recorded.
- **Ranges.** 95% intervals resample whole blocks of time, because overlapping events are not independent. No verdict appears before 50 events across 6 separate periods.
- **Portfolio test.** Twenty equal positions, each held for 60 sessions, no leverage. Signals that arrive when it is full are counted as missed.
- **Separate groups.** Market-wide sell-offs, rejected companies and results from before the price fix are reported on their own.

Do not adjust the rules to improve past results. To change one, edit `config/research_settings.json`, move the old `version` to `previous_version` and set a new `version`. The forward test then restarts.

### Why version 2 exists

A review of signals from June to December 2026 found that:

- about half the scan days used part-day prices;
- 148 of 791 episodes were upgraded to candidates later but never counted as candidates;
- the signal as a whole showed no edge;
- profitable companies held up better than loss-making ones after a fall. This is one short period and the reason for the quality check, not proof of it.

### Known limits

- Fundamentals come from Yahoo Finance and can be late or wrong. Verify them in company filings.
- The ASX feed returns only five announcements per company. They are saved daily, and the cause stays "not established" until they cover the whole fall. The feed is undocumented and may change. Check ASX's terms before any commercial use.
- Companies that delist may lose their price history. They stay counted as missing.
- There is no historical backtest: that needs point-in-time company lists and accounts, including failed companies.
- Yahoo leaves out some account lines for ASX companies. A missing line removes that test, and the scan log lists which ones.
- The F-score allows 1% growth in shares for staff and dividend plans. The original test allows none.

## Research notebook and paper portfolio

Both are stored in your browser and never uploaded. Export a backup before clearing browser data or changing device, and do not commit exports to this public repository.

The checklist needs an official filing, funding under stress, bear, base and bull values, a catalyst and what would disprove the thesis. The base case must clear 12% a year: an assumed 8% market return plus a 4% margin. Both are settings, not forecasts. Paper orders fill at the first later close seen when the dashboard is opened.

## Schedule

GitHub Actions runs at 15:23 Perth time on weekdays, after the ASX closes. GitHub can start scheduled jobs late. Reruns and holidays do not create duplicate signals.

## Files

| File | Purpose |
| --- | --- |
| `market_time.py` | Discards unfinished sessions |
| `run_monitor.py`, `contrarian.py` | Scan, news and signal log |
| `quality.py` | F-score and valuation |
| `announcements.py` | ASX announcements and likely cause |
| `strategy_v2.py` | Sector comparison, tiers and score |
| `validation.py`, `portfolio_sim.py` | Forward test |
| `dashboard.py`, `research_ui.py`, `charts.py` | Web page |
| `config/research_settings.json` | Every adjustable rule |
| `reports/` | Public results and history |

## Run and test locally

```bash
pip install -r requirements.txt
python universe.py
AUTO_ASX300=false SEND_EMAIL=false python run_monitor.py

python -m unittest discover -s tests -v
node --test tests/research_core.test.cjs
```
