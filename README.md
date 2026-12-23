# Global Edge

A free dashboard that ranks currencies, FX pairs, indices, commodities and crypto from Strong Buy to Strong Sell, and shows why.
It runs on GitHub: a scheduled job collects public data and GitHub Pages serves one page. **Analysis, not advice.**

## Set up (GitHub website only)

1. **New repository**, choose **Public**, create it.
2. **Add file > Upload files**, drag in everything from this folder, including `.github`, and commit. This starts a first run that turns red because Pages is not on yet: ignore it. If `.github` is hidden on your computer, show hidden files first, or use **Add file > Create new file**, name it `.github/workflows/update.yml` and paste its text.
3. **Settings > Pages > Source: GitHub Actions**.
4. **Actions > Update dashboard > Run workflow**. Wait for the green tick.
5. Open `https://<your-name>.github.io/<repository>/` (also shown under Settings > Pages).
6. On your phone, use the browser menu and choose **Add to Home screen**.

**Anyone with the link can see the page, and anyone can see the repository.** Put nothing private in it.

Optional retail positioning: **Settings > Secrets and variables > Actions > New repository secret**, add `MYFXBOOK_EMAIL` and `MYFXBOOK_PASSWORD`. Without them, small-trader futures positions are used.

## Change how it scores

- **On one device:** the Settings tab (weights, label thresholds, hidden instruments). "Copy link with my settings" carries them to another device.
- **For every device:** Settings > "Copy as settings file", open `config/settings.json` on GitHub, press the pencil, paste, commit. `options_contrarian` can only be changed in this file. A device with its own settings keeps them until you press Reset there.

## What the score means

| Score (default) | Label |
|---|---|
| +5 and up | Strong Buy |
| +2 to under +5 | Buy |
| between -2 and +2 | Neutral |
| -2 down to above -5 | Sell |
| -5 and down | Strong Sell |

Factors give points, points are averaged in each category, categories are weighted. A factor without data is left out, never counted as neutral. Australian retail sales are always missing: OECD stopped updating them in 2025. Put/call shows from the first day but is scored only once 20 earlier days are stored; until then it is missing and lowers coverage. **Coverage** shows how much of what applies to that market had data (a category no source can ever cover, such as options on the Germany 40, does not count); under 60% is marked "low data".

## Track record and live chart

**Data > Track record** shows whether the calls came true. A call is a market turning Buy or Sell; it is entered at the first close after that day and measured 5, 10 and 20 sessions later, beside every market over the same days. It only counts days the dashboard actually stored (about 400), takes off no costs, and says "too early to judge" under 30 finished calls. Changing weights or thresholds in the settings file starts a new count.

**Show live chart** on a market's page loads TradingView's free chart, only when tapped. Scores do not use it.

## Where the data comes from

The 1-day change is Yahoo's own quote, not the gap between two daily bars. Metals, oil, gas and the US 10-year note use futures prices that join one contract to the next: the change at a rollover can distort their 5 and 20-day change, trend, momentum and seasonality, most of all for natural gas and oil.

The job runs four times on weekdays and once on Saturday; the sources themselves change at their own pace.

| Data | Source (credit) | Changes |
|---|---|---|
| Prices, options | Yahoo Finance | daily |
| Futures positions | CFTC Commitments of Traders | weekly, Friday US time |
| Economies | OECD | monthly or quarterly |
| Euro area inflation and unemployment | Eurostat | monthly |
| US yields, inflation, jobs | FRED, Federal Reserve Bank of St. Louis | daily or monthly |
| Calendar | Forex Factory | weekly list |
| Geopolitical risk | Caldara & Iacoviello, GPR index (CC BY) | daily series, published in batches |
| Crypto fear & greed | alternative.me | daily |
| Retail (optional) | Myfxbook | daily |

Font: Archivo, SIL Open Font License (`site/font-LICENSE.txt`).

## When something fails

- Tap the "sources fresh" line on the first screen. It shows each source, its newest date and what went wrong. "Partial" means the source answered but something the scores expect is missing; the note names it. One failed source never stops the rest.
- Most failures clear on the next run. Run the workflow again if you are in a hurry.
- A banner saying the data is old means runs are not finishing: open **Actions**, open the red run and read the failed step. GitHub also pauses schedules in a repository with no activity for 60 days; if that happens, press **Enable workflow** there.
- A red run saying state could not be committed means the page updated but that run's history was not saved.

## For whoever edits the code

Raise `RULES` in `collector/scoring.py` when a code change alters scores. `python -m pytest` runs the tests. `python -m collector.sample` writes made-up data. `python tools/make_preview.py preview.html` makes a one-file preview from the sample.
