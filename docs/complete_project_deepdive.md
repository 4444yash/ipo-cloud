> **Note (Dec 2026):** this deep-dive describes the original design (Selenium column scraping, Keras model,
> unauthenticated upload endpoints, `GET /add-vip-key`). Those were replaced; see `README.md` and
> `docs/architecture.md` for the current system.

# IPO Predictor Dashboard — Complete A-Z Technical Deep Dive

> **What is this document?** This is an exhaustive, interview-ready reference covering every detail of the IPO Predictor project: the business problem it solves, how every line of code works, why each technology was chosen, the system architecture, the data pipeline, the ML model, the frontend, the deployment strategy, and the current vulnerabilities. If a question can be asked about this project, the answer is in this document.

---

## Table of Contents

1. [The Business Problem & What This Project Does](#1-the-business-problem--what-this-project-does)
2. [High-Level System Architecture](#2-high-level-system-architecture)
3. [Technology Stack & Why Each Was Chosen](#3-technology-stack--why-each-was-chosen)
4. [The Data Pipeline — Step by Step](#4-the-data-pipeline--step-by-step)
5. [Module 1: The Web Scraper](#5-module-1-the-web-scraper)
6. [Module 2: The ML Prediction Engine](#6-module-2-the-ml-prediction-engine)
7. [Module 3: The Historical Scorer](#7-module-3-the-historical-scorer)
8. [Module 4: The Market Mood Meter](#8-module-4-the-market-mood-meter)
9. [Module 5: The Pipeline Orchestrator](#9-module-5-the-pipeline-orchestrator)
10. [Module 6: The Web Server](#10-module-6-the-web-server)
11. [Module 7: The Frontend Dashboard](#11-module-7-the-frontend-dashboard)
12. [Module 8: The Model Training Script](#12-module-8-the-model-training-script)
13. [Database Schema — Every Table, Every Column](#13-database-schema--every-table-every-column)
14. [The VIP Paywall System](#14-the-vip-paywall-system)
15. [Push Notification System (ntfy)](#15-push-notification-system-ntfy)
16. [Deployment Architecture](#16-deployment-architecture)
17. [Environment Variables & Configuration](#17-environment-variables--configuration)
18. [IPO Lifecycle — How an IPO Moves Through the System](#18-ipo-lifecycle--how-an-ipo-moves-through-the-system)
19. [Key Business Rules & Decision Logic](#19-key-business-rules--decision-logic)
20. [Date Parsing & Edge Cases](#20-date-parsing--edge-cases)
21. [Current Vulnerabilities & Security Concerns](#21-current-vulnerabilities--security-concerns)
22. [Known Limitations & Technical Debt](#22-known-limitations--technical-debt)
23. [File-by-File Reference](#23-file-by-file-reference)
24. [Glossary of Terms](#24-glossary-of-terms)

---

## 1. The Business Problem & What This Project Does

### The Problem
In India, Initial Public Offerings (IPOs) are a popular retail investment vehicle. Hundreds of thousands of retail investors apply for IPOs every week. The challenge is: **which IPOs should you apply to, and which should you skip?**

The grey market (unofficial secondary market) gives early signals through the **GMP (Grey Market Premium)** — the price at which IPO shares are trading before official listing. Combined with subscription data (how many times the IPO is oversubscribed), these signals can predict whether an IPO will list at a profit or loss.

### What This Project Does
This project is an **end-to-end automated IPO prediction system** that:

1. **Scrapes** live IPO data (GMP, subscription rates, prices, dates) from investorgain.com every 3 hours using Selenium.
2. **Feeds** this data into a pre-trained **TensorFlow Deep Learning neural network** that predicts whether each IPO will list at a gain or loss.
3. **Generates** an INVEST or SKIP signal for each active IPO based on a hybrid rule-based + ML approach.
4. **Sends push notifications** via ntfy.sh when an INVEST-worthy IPO is closing today.
5. **Displays** everything on a premium, mobile-responsive web dashboard with dark/light mode, animated gauges, interactive charts, and a freemium paywall.
6. **Tracks historical accuracy** by comparing past predictions against actual listing-day gains, displaying a scorecard.
7. **Shows market mood** via a Fear & Greed gauge computed from Nifty 50 and India VIX data.

### The Business Model
The project implements a **freemium paywall**:
- **Free users** see basic IPO data (price, size, dates, GMP) but the ML prediction scores and INVEST/SKIP labels are locked.
- **Paid users** (via UPI/GPay) receive an access key that unlocks the full neural network predictions, AI scores, and detailed analysis.

> **Note:** The paywall is currently **temporarily disabled** (`is_vip = True` hardcoded) for a public demo/review phase.

---

## 2. High-Level System Architecture

The system is split into two independent deployment units that communicate over HTTP:

```
+-----------------------------------------------------------+
|              GITHUB ACTIONS (Every 3 Hours)                |
|                                                            |
|  dail_scarper.py --> Local SQLite (ephemeral)               |
|       |                    |                               |
|       v                    v                               |
|  ipo_predicition.py <-- reads scraped data                 |
|       |                                                    |
|       +--> POST /upload_predictions ----+                  |
|       +--> POST /upload_gmp_history ----|                  |
|                                         |                  |
|  historical_scorer.py ---+              |                  |
|       +--> POST /upload_scorecard ------|                  |
|                                         |                  |
|  market_meter.py --------+              |                  |
|       +--> POST /upload_market_meter ---+                  |
|                                         |                  |
+-----------------------------------------|------------------+
                                          | HTTPS
+-----------------------------------------v------------------+
|              RAILWAY (Always Running)                       |
|                                                            |
|  app.py (FastAPI) --> Persistent SQLite DB                  |
|       |                                                    |
|       +--> GET /today, /scorecard_data,                    |
|            /market_meter_data, /gmp_history                |
|       |                                                    |
|       v                                                    |
|  index.html (Dashboard) <-- User's Browser                 |
+------------------------------------------------------------+
```

### Why This Architecture?

**Problem:** Railway's free/hobby tier gives you one persistent service. Running a Selenium-based scraper inside that service would eat RAM, crash the server, and create timeouts.

**Solution:** Separate the **compute-heavy pipeline** (scraper + ML inference) from the **lightweight web server**:
- The **scraper + predictor** run on GitHub Actions (free, unlimited compute time, pre-installed Chrome).
- The **web server** runs on Railway (always online, serves users, receives data via POST endpoints).
- Communication happens over standard HTTP POST requests carrying JSON payloads.

This is essentially a **serverless ETL pipeline** feeding a **persistent API server**.

---

## 3. Technology Stack & Why Each Was Chosen

| Technology | Where Used | Why This Specifically |
|:---|:---|:---|
| **Python 3.9** | Everywhere | De facto language for ML/data projects. Version 3.9 chosen for TensorFlow 2.13 compatibility. |
| **TensorFlow 2.13 / Keras** | Prediction, scoring, training | Industry-standard DL framework. Keras Sequential API chosen for simplicity — the model is a small feed-forward network. |
| **Selenium + Chrome** | dail_scarper.py | The source website renders its IPO table via JavaScript. BeautifulSoup/requests would get empty HTML. Selenium drives a real headless Chrome browser. |
| **FastAPI** | app.py | Async-native Python web framework. Chosen over Flask for: automatic OpenAPI docs, native async support, better performance. |
| **Uvicorn** | Web server runner | ASGI server required by FastAPI. Lightweight, production-grade. |
| **SQLite** | Database | Zero-configuration, file-based database. Perfect for a single-server deployment with one write source. |
| **Pandas** | Data manipulation everywhere | Standard tabular data library for DB reads, JSON serialization, feature engineering. |
| **NumPy** | Feature engineering | Required for log1p transforms. Pinned to 1.24.3 because TF 2.13 is incompatible with NumPy 2.x. |
| **scikit-learn** | StandardScaler | Pre-trained scaler normalizes features. Pinned to 1.3.2 to match the scaler's pickle format. |
| **yfinance** | market_meter.py | Free Yahoo Finance API wrapper. Fetches Nifty 50 and India VIX without API keys. |
| **Chart.js** | Frontend detail modal | Lightweight, responsive charting library for GMP history time-series chart. |
| **Jinja2** | Template rendering | FastAPI's template engine. Injects the upi_id server-side variable into the HTML. |
| **ntfy.sh** | Push notifications | Free, open-source push notification service. No signup required. |
| **GitHub Actions** | CI/CD pipeline runner | Free compute for running the scraper on a cron schedule. Pre-installed Chrome. |
| **Railway** | Web hosting | PaaS for deploying the FastAPI server. Supports Docker, auto-deploy from GitHub. |
| **Inter (Google Font)** | Frontend typography | Clean, modern sans-serif font. Industry standard for dashboards. |

### Why NOT These Alternatives?

| Rejected Alternative | Why Not |
|:---|:---|
| **Flask** instead of FastAPI | No native async, no auto-generated API docs, slower. |
| **PostgreSQL** instead of SQLite | Overkill for single-writer, single-reader. Adds hosting costs. |
| **BeautifulSoup** instead of Selenium | Source site renders data via JS. BS4 gets empty tables. |
| **PyTorch** instead of TensorFlow | Model is a simple 3-layer feedforward. Keras Sequential is more concise. |
| **React/Vue/Next.js** | Dashboard is a single page with ~2000 lines. Full SPA framework adds unnecessary complexity. |
| **Tailwind CSS** | Adds build tooling complexity. Vanilla CSS with CSS variables is simpler. |

---

## 4. The Data Pipeline — Step by Step

The pipeline runs every 3 hours via GitHub Actions cron (`13 */3 * * *`). It executes 4 steps sequentially via `run_pipeline.py`:

```
Step 1: dail_scarper.py      -> Scrapes live IPO data, updates local SQLite, pushes GMP snapshots
Step 2: ipo_predicition.py   -> Loads data, runs ML inference, sends predictions, sends ntfy alerts
Step 3: historical_scorer.py -> Retroactively scores past predictions against actual results
Step 4: market_meter.py      -> Fetches Nifty 50 & VIX, computes Fear/Greed score, pushes to API
```

### Error Handling Strategy
- Steps 1-2 are **critical**: if either fails, the pipeline halts with `sys.exit(1)`.
- Steps 3-4 are **non-critical**: if they fail, a warning is printed but the pipeline continues.

---

## 5. Module 1: The Web Scraper

**File:** `dail_scarper.py` (518 lines)

### What It Does
1. Launches a headless Chrome browser via Selenium.
2. Navigates to `https://www.investorgain.com/report/ipo-gmp-live/331/`.
3. Waits for the JavaScript-rendered `#reportTable` to load.
4. Parses every row extracting: IPO name, GMP, subscription rate, price, size, lot size, dates, anchor status, listing price, listed status.
5. Upserts this data into the local `ipo_raw_data` SQLite table.
6. Appends a GMP snapshot to `ipo_gmp_history` (for the detail-modal chart).
7. Pushes the GMP history snapshot to the API server via HTTP POST.
8. Scrapes the **performance tracker** page to update listing prices for already-listed IPOs.
9. Runs a date-based safety net to auto-mark IPOs as listed if their listing date has passed.

### Key Functions

#### `get_driver()`
Initializes Chrome in headless mode with anti-detection measures:
- Custom user-agent string to avoid bot detection.
- `--disable-blink-features=AutomationControlled` to hide Selenium fingerprints.
- Supports `CHROME_BIN` and `CHROMEDRIVER_PATH` environment variables for cloud environments.
- Falls back to `webdriver_manager` auto-download if no path is specified.

#### `clean_number(text)`
A robust number parser that strips currency symbols, commas, and text artifacts:
```python
"₹1,234.56" -> 1234.56
"12.5 (some text)" -> 12.5
"" -> 0.0
```

#### `scrape_daily_ipos()`
The core scraper function. Key parsing details:

- **GMP parsing**: Handles negative GMP values like `-₹10` or `₹ -10`. Uses regex `(-?)\s*₹?\s*(-?\d+)` to capture the sign and value separately.
- **IPO Type detection**: Uses a **3-layer heuristic** to classify SME vs Mainboard:
  1. Check if "SME" appears in the IPO name.
  2. Check if the IPO's href URL contains `/sme-ipo/`.
  3. Financial rule: if `lot_size * ipo_price >= 80,000` or `lot_size >= 500`, classify as SME.
- **Listed status detection**: Checks for `L@<price>` pattern in the name cell and the word "Listed".

#### `upsert_ipos(ipo_rows)`
Performs an **upsert** (INSERT or UPDATE) for each scraped IPO:
- GMP is updated only if the new value is non-zero (prevents overwriting valid GMP with 0).
- `is_listed` uses `max(new, old)` — once listed, it stays listed (irreversible).
- Listing price follows the same logic — once set, it's not overwritten with NULL.
- Also records a GMP history snapshot for each non-listed IPO.

#### `update_listed_status_from_tracker(driver)`
Scrapes the **performance tracker** page to find listing prices for IPOs that have already listed.
- Strips exchange/category suffixes from names (e.g., "Company BSE SME" -> "Company") for fuzzy matching.
- Uses exact match first, then falls back to case-insensitive LIKE query.

#### `auto_mark_listed_by_date()`
A **safety net** for IPOs the scraper missed:
- If `listing_date` was 1+ days ago -> mark as listed.
- If `close_date` was 8+ days ago (accounting for weekends) -> mark as listed.
- Handles year boundary edge cases (December listing checked in January).

---

## 6. Module 2: The ML Prediction Engine

**File:** `ipo_predicition.py` (327 lines)

### What It Does
1. Loads the pre-trained TensorFlow model (`ipo_dl_model.h5`) and StandardScaler (`scaler.pkl`).
2. Queries local SQLite for all unlisted IPOs (`is_listed = 0`).
3. Applies multiple filtering layers to remove already-listed IPOs.
4. Engineers features and runs neural network inference.
5. Applies hybrid decision logic (rules + ML) to generate INVEST/SKIP signals.
6. Determines which IPOs are "active" vs "closed" (for the Recently Closed tab).
7. Sends push notifications for INVEST signals on closing day.
8. POSTs the final predictions to the API server.

### Feature Engineering

From the raw scraped data, 7 features are engineered:

| Feature | Formula | Why |
|:---|:---|:---|
| `gmp_pct` | `(gmp / ipo_price) * 100` | Normalizes GMP relative to price. A ₹50 GMP on a ₹200 stock (25%) is much stronger than ₹50 on a ₹2000 stock (2.5%). |
| `subscription_x` | Raw scraped value | Direct demand signal. |
| `log_subscription` | `log(1 + subscription_x)` | Log transform reduces impact of extreme outliers (some IPOs get 100x+). |
| `ipo_size_cr` | Raw scraped value (in Crores) | Larger IPOs have more supply, harder to sustain post-listing price. |
| `log_ipo_size` | `log(1 + ipo_size_cr)` | Same outlier dampening rationale. |
| `ipo_price` | Raw scraped value | Higher-priced IPOs have different retail participation patterns. |
| `has_anchor` | Binary (0 or 1) | Anchor investor presence signals institutional confidence. |

### Decision Logic — The Hybrid Approach

The system uses a **hybrid rule-based + ML** approach:

```
IF has_anchor AND gmp_pct >= 15%:
    -> INVEST (auto-invest, regardless of ML score)

ELSE IF has_anchor AND gmp_pct >= 5% AND ML_probability >= 70%:
    -> INVEST (ML-confirmed invest)

ELSE:
    -> SKIP
```

**Why not pure ML?**
- GMP >= 15% IPOs almost always list positively. A simple rule handles this.
- The ML model is most valuable in the **gray zone** (GMP 5-15%) where outcome is uncertain.
- The `has_anchor` gate ensures we only recommend IPOs with institutional backing.

### IPO Status Classification

Each IPO is classified as `"active"` or `"closed"`:
- Parse the `close_date` string (format: "DD-Mon", e.g., "18-Jun").
- If current IST time > close_date at 5:00 PM IST -> status = "closed".
- The 5 PM cutoff accounts for the fact that IPO bidding closes at 5 PM IST on the final day.
- Closed IPOs appear under the "Recently Closed" tab on the dashboard.

### Triple-Layer Listed IPO Filtering

The prediction engine applies **three independent filters**:

1. **SQL Filter:** `WHERE is_listed = 0` in the database query.
2. **Name Pattern Filter:** Regex removes any IPO whose name contains `L@`, `Listed`, or `listed`.
3. **Date-Based Filter (`is_already_listed()`):**
   - If `listing_date` was 1+ days ago -> exclude.
   - If `close_date` was 8+ days ago -> exclude.
   - If `listing_price` is set -> exclude.

### JSON Safety

Before sending data to the API, all float values are sanitized:
```python
def _safe(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return 0
    return v
```
This prevents NaN and Infinity values from breaking JSON serialization.

---

## 7. Module 3: The Historical Scorer

**File:** `historical_scorer.py` (170 lines)

### What It Does
Retroactively evaluates past predictions by comparing what the model **would have recommended** against what **actually happened** on listing day.

### How It Works
1. Queries the DB for the last 200 listed IPOs with known listing prices.
2. Re-runs the same feature engineering and ML inference on their historical data.
3. Applies the same INVEST/SKIP decision rules.
4. Computes `actual_gain_pct = ((listing_price - ipo_price) / ipo_price) * 100`.
5. Marks each prediction as `was_correct = 1` if: model said INVEST AND actual gain was positive.
6. Computes **INVEST Precision**: Of all IPOs the model said INVEST on, what % actually gained?
7. Sends the top 15 most recent scored IPOs to the API for the dashboard scorecard section.

### Why Precision, Not Accuracy?
- Users care about: "When the model says INVEST, how often is it right?"
- Overall accuracy would be misleadingly high because SKIP signals are easy to get right.
- Precision directly answers the trust question.

---

## 8. Module 4: The Market Mood Meter

**File:** `market_meter.py` (119 lines)

### Score Calculation Formula

```
base_score = 100 - (India_VIX * 3.5)
momentum_boost = Nifty_daily_change_% * 20
final_score = clamp(base_score + momentum_boost, 0, 100)
```

**Why this formula?**
- **VIX** is the primary fear indicator. VIX 10 = calm/greedy. VIX 25+ = fearful/volatile. The 3.5 multiplier maps VIX 10 -> score 65 (greed), VIX 25 -> score 12.5 (extreme fear).
- **Nifty daily change** adds momentum. +1% adds 20 points (greed), -1% removes 20 points (fear).

### Mood Labels

| Score Range | Label | Color |
|:---|:---|:---|
| 0-25 | Extreme Fear | #ef4444 (Red) |
| 26-45 | Fear | #f97316 (Orange) |
| 46-55 | Neutral | #eab308 (Yellow) |
| 56-75 | Greed | #84cc16 (Light Green) |
| 76-100 | Extreme Greed | #22c55e (Green) |

---

## 9. Module 5: The Pipeline Orchestrator

**File:** `run_pipeline.py` (85 lines)

A simple sequential orchestrator that runs all 4 pipeline steps using `os.system()`.

### Why `os.system()` Instead of Direct Imports?
- Each script was developed as a standalone `python script.py` command.
- `os.system()` preserves the exact same execution environment (separate process, clean import state).
- Direct imports would create circular dependency issues (module-level code runs on import).
- Process isolation — if TensorFlow crashes, it doesn't take down the orchestrator.

### Daemon Mode
`python run_pipeline.py --daemon` uses the `schedule` library to run daily at 3:00 PM IST.

---

## 10. Module 6: The Web Server

**File:** `app.py` (290 lines)

### Endpoints Reference

| Method | Endpoint | Purpose | Auth |
|:---|:---|:---|:---|
| GET | `/` | Serves the dashboard HTML | None |
| GET | `/today` | Returns current predictions JSON | Optional VIP key |
| GET | `/scorecard_data` | Returns historical scorecard JSON | None |
| GET | `/market_meter_data` | Returns market mood data JSON | None |
| GET | `/gmp_history?ipo_name=X` | Returns GMP time-series for one IPO | None |
| GET | `/add-vip-key?admin_pass=X&key=Y` | Creates a VIP access key | Admin password |
| POST | `/upload_predictions` | Receives predictions from pipeline | None |
| POST | `/upload_scorecard` | Receives scorecard from pipeline | None |
| POST | `/upload_market_meter` | Receives market meter from pipeline | None |
| POST | `/upload_gmp_history` | Appends GMP history snapshots | None |
| POST | `/refresh-pipeline` | Triggers pipeline as background task | None |

### Database Initialization (`init_db()`)
Called at module level on import. Creates all tables if they don't exist and runs **dynamic column migration** using `PRAGMA table_info` to detect missing columns and add them via `ALTER TABLE`.

### Upload Endpoints — Replace vs Append
- `upload_predictions`, `upload_scorecard`, `upload_market_meter`: Use `if_exists="replace"` — entire table replaced each pipeline run.
- `upload_gmp_history`: Uses `if_exists="append"` — history rows accumulate over time for the chart.

### Manual Refresh (`/refresh-pipeline`)
Triggers the full pipeline as a **FastAPI background task** and returns immediately.

---

## 11. Module 7: The Frontend Dashboard

**File:** `templates/index.html` (2130 lines)

### Architecture: Single-File SPA
The entire frontend is a **single HTML file** containing CSS (~1100 lines), HTML structure (~600 lines), and JavaScript (~700 lines).

**Why single-file?** FastAPI serves it via Jinja2. No build tools, no bundling, no asset pipeline.

### CSS Design System
CSS variables enable dark/light mode switching. `:root` defines dark theme colors, `body.theme-light` overrides them. Theme toggles by adding/removing the class and persisting to localStorage.

### Mobile Responsiveness
Two breakpoints handle mobile adaptation:
- **768px:** Header stacks vertically, filter tabs become horizontally scrollable, modal becomes bottom-drawer.
- **480px:** Stats bar switches to single-column, modal metric pairs collapse.

### Key JavaScript Functions

- **`loadData()`**: Fetches `/today?key=<vip_key>`, detects LOCKED state, updates stats bar, stores data in `allIpos` array.
- **`onFilterChange()`**: Client-side filtering (tab, search, sort) and re-rendering.
- **`makeCard(ipo, index)`**: Generates HTML for one IPO card with AI score ring, badges, metrics, dates.
- **`showModal(index)`**: Opens detail modal with all metrics, AI verdict text, GMP chart, smart bidding tip.
- **`generateAIVerdict(ipo)`**: Generates dynamic natural-language AI analysis with strength/risk factors.
- **`loadGmpHistoryChart(ipo)`**: Renders Chart.js time-series with vertical milestone markers.
- **Auto-refresh**: Every 5 minutes via `setInterval`.

---

## 12. Module 8: The Model Training Script

**File:** `train_dl.py` (271 lines)

### This Script Is NOT Part of the Production Pipeline
It was used **once** to train the model. The trained artifacts (`ipo_dl_model.h5`, `scaler.pkl`) are committed to the repo.

### Model Architecture

```
Sequential([
    Dense(32, activation='relu', input_shape=(7,)),
    Dropout(0.2),
    Dense(16, activation='relu'),
    Dropout(0.2),
    Dense(1, activation='sigmoid')
])
```

- **Loss:** Binary cross-entropy.
- **Optimizer:** Adam.
- **Early stopping:** Monitors val_loss, patience=10, restores best weights.
- **Train/Test Split:** 80/20, `shuffle=False` (preserves temporal ordering to avoid look-ahead bias).

### Target Variable
```python
df["target"] = (df["listing_gain_pct"] > 0).astype(int)
```
Binary: 1 if IPO listed at a gain, 0 otherwise.

The script includes a sensitivity analysis that tests different GMP and probability thresholds to find optimal decision boundaries. This is how the production thresholds (`GMP_MIN=5%`, `PROB_THRESHOLD=70%`, `GMP_AUTO_INVEST=15%`) were determined.

---

## 13. Database Schema — Every Table, Every Column

### Table: `ipo_raw_data` (Local scraper DB)

| Column | Type | Description |
|:---|:---|:---|
| `id` | INTEGER PK | Auto-increment row ID |
| `ipo_name` | TEXT UNIQUE | IPO name (join key) |
| `gmp` | REAL | Grey Market Premium in Rupees per share |
| `subscription_x` | REAL | Subscription multiples (e.g., 3.5x) |
| `ipo_price` | REAL | Issue price per share in Rupees |
| `ipo_size_cr` | REAL | Total issue size in Crores |
| `lot_size` | INTEGER | Shares per retail lot |
| `listing_date` | TEXT | Expected listing date ("DD-Mon" format) |
| `has_anchor` | INTEGER | 1 = anchor investors present, 0 = no |
| `listing_price` | REAL | Actual listing-day price (NULL if not yet listed) |
| `is_listed` | INTEGER | 0 = not listed, 1 = listed on exchange |
| `open_date` | TEXT | Bidding open date ("DD-Mon") |
| `close_date` | TEXT | Bidding close date ("DD-Mon") |
| `ipo_type` | TEXT | "Mainboard" or "SME" |
| `scraped_at` | TIMESTAMP | When the record was last updated |

### Table: `ipo_predictions` (Production API DB)

| Column | Type | Description |
|:---|:---|:---|
| `ipo_name` | TEXT | IPO name |
| `predicted_probability` | REAL | ML model confidence (0.0 to 1.0) |
| `gmp_pct` | REAL | GMP as percentage of issue price |
| `final_decision` | INTEGER | 1 = INVEST, 0 = SKIP |
| `decision_label` | TEXT | "INVEST", "SKIP", or "LOCKED" |
| `predicted_at` | TEXT | ISO timestamp of prediction |
| `listing_date` | TEXT | Expected listing date |
| `subscription_x` | REAL | Subscription rate |
| `open_date` | TEXT | Bidding open date |
| `close_date` | TEXT | Bidding close date |
| `ipo_type` | TEXT | "Mainboard" or "SME" |
| `status` | TEXT | "active" or "closed" |

### Table: `ipo_scorecard` (Production API DB)

Same columns as ipo_predictions PLUS:

| Column | Type | Description |
|:---|:---|:---|
| `actual_gain_pct` | REAL | Actual listing day gain/loss % |
| `actual_outcome` | TEXT | "GAIN" or "LOSS" |
| `was_correct` | INTEGER | 1 if model said INVEST and IPO gained |
| `model_accuracy` | REAL | Overall INVEST precision % |

### Table: `market_meter` (Production API DB)

| Column | Type | Description |
|:---|:---|:---|
| `score` | INTEGER | Fear & Greed score (0-100) |
| `mood_label` | TEXT | "Extreme Fear" to "Extreme Greed" |
| `color` | TEXT | Hex color code for the mood |
| `nifty_price` | REAL | Current Nifty 50 index value |
| `nifty_change_pct` | REAL | Nifty 50 daily % change |
| `vix_value` | REAL | India VIX value |
| `updated_at` | TEXT | ISO timestamp |

### Table: `vip_keys` (Production API DB)

| Column | Type | Description |
|:---|:---|:---|
| `key` | TEXT PK | The VIP access key string |
| `notes` | TEXT | Admin notes (e.g., "Paid via GPay") |
| `created_at` | TEXT | Auto-generated creation timestamp |

### Table: `ipo_gmp_history` (Both DBs)

| Column | Type | Description |
|:---|:---|:---|
| `id` | INTEGER PK | Auto-increment |
| `ipo_name` | TEXT | IPO name (indexed) |
| `gmp` | REAL | GMP in Rupees at this snapshot |
| `gmp_pct` | REAL | GMP % at this snapshot |
| `subscription_x` | REAL | Subscription rate at this snapshot |
| `ipo_price` | REAL | Issue price |
| `scraped_at` | TEXT | Timestamp of this snapshot |

---

## 14. The VIP Paywall System

### How It Works (When Enabled)

1. **User visits dashboard** -> frontend calls `GET /today?key=` (no key).
2. **Server receives request** -> `check_vip_key(None)` returns `False`.
3. **Server redacts data** before sending:
   ```python
   df["decision_label"] = "LOCKED"
   df["predicted_probability"] = 0.0
   df["final_decision"] = 0
   ```
4. **Frontend detects LOCKED** -> shows paywall banner with UPI ID and key input.
5. **User pays** (external, via GPay/UPI) -> contacts admin.
6. **Admin activates key** via `GET /add-vip-key?admin_pass=X&key=VIP-USER-123`.
7. **User enters key** in dashboard -> stored in `localStorage('vip_key')`.
8. **Next data load** -> `GET /today?key=VIP-USER-123` -> server validates -> sends full data.

### Security Design
- Redaction happens **server-side** — the locked data never reaches the browser.
- The admin endpoint requires a password (`ADMIN_PASS` env var).
- Keys are stored as plaintext in SQLite (see vulnerabilities section).

### Current State
**Temporarily disabled** for public demo. Line 106 in app.py:
```python
is_vip = True  # check_vip_key(key)  # Temporarily disabled
```

---

## 15. Push Notification System (ntfy)

### How It Works
1. The prediction engine checks which INVEST-rated IPOs have `close_date` matching today.
2. For each such IPO not already in `data/sent_alerts.txt`:
   - Sends a POST to `https://ntfy.sh/<NTFY_TOPIC>` with the alert message.
   - Records the IPO name in `sent_alerts.txt` to prevent duplicate alerts.
3. Anyone subscribed to the ntfy topic receives a push notification.

### Alert Format
```
INVEST ALERT: Company Name Ltd
GMP: 18.5%
Prob: 85%
Price: Rs 350
(Closes today!)
```

### Why Only on Closing Day?
Alerting before the last day would be premature — GMP and subscription data are most reliable on the final day of bidding.

---

## 16. Deployment Architecture

### Railway (Web Server)
- **Build:** Nixpacks detects Python, installs dependencies.
- **Config:** `nixpacks.toml` specifies Chromium and Chromedriver packages.
- **Start command:** `uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}`.
- **Database:** SQLite file on Railway's filesystem. Needs a **volume** at `/app/data` for persistence across deploys.

### GitHub Actions (Pipeline)
- **Trigger:** Cron `13 */3 * * *` (every 3 hours at minute 13) + manual dispatch.
- **Runner:** `ubuntu-latest` (Chrome pre-installed).
- **Dependencies:** Cached via pip.
- **Secrets required:** `API_URL`, optionally `NTFY_TOPIC`.

### Dockerfile (Alternative)
For deployments where Nixpacks isn't available:
- Base: `python:3.9-slim`
- Installs: Chromium + Chromedriver via `apt-get`
- Sets `CHROME_BIN` and `CHROMEDRIVER_PATH` environment variables.

---

## 17. Environment Variables & Configuration

| Variable | Used In | Default | Description |
|:---|:---|:---|:---|
| `API_URL` | All pipeline scripts | `http://localhost:8000/upload_predictions` | Production API endpoint |
| `ADMIN_PASS` | app.py | `GPayAdminPass123` | Password for VIP key creation |
| `UPI_ID` | app.py | `yourname@upi` | UPI ID on paywall banner |
| `NTFY_TOPIC` | ipo_predicition.py | `ipo_alerts_my_portfolio` | ntfy.sh push notification topic |
| `CHROME_BIN` | dail_scarper.py | Auto-detect | Path to Chrome binary |
| `CHROMEDRIVER_PATH` | dail_scarper.py | Auto-detect | Path to ChromeDriver binary |
| `PORT` | Dockerfile CMD | `8080` | Web server port |

---

## 18. IPO Lifecycle — How an IPO Moves Through the System

```
Day 1-3: BIDDING OPEN
  - Scraper picks up the IPO from investorgain.com
  - Inserted into ipo_raw_data (is_listed=0)
  - GMP history snapshots recorded every 3 hours
  - ML model classifies as INVEST or SKIP
  - Status: "active" -> appears in main dashboard grid

Day 3 at 5:01 PM IST: BIDDING CLOSED
  - get_ipo_status() returns "closed"
  - IPO moves to "Recently Closed" tab
  - GMP is FROZEN (last pre-close value preserved)
  - If INVEST signal: ntfy push notification sent (one-time)
  - Smart Tip changes to "Listing Day Panic Warning"

Day 6-8: LISTING DAY
  - Performance tracker scraper finds the listing price
  - ipo_raw_data updated: is_listed=1, listing_price=X
  - OR auto_mark_listed_by_date() triggers after 8 days past close
  - IPO disappears from predictions (filtered by is_listed=0)
  - Historical scorer picks it up for the scorecard

Post-Listing:
  - historical_scorer.py re-evaluates the prediction
  - Compares predicted INVEST/SKIP vs actual GAIN/LOSS
  - Appears in "Past Performance Scorecard" on dashboard
  - Contributes to overall INVEST accuracy metric
```

---

## 19. Key Business Rules & Decision Logic

### GMP Freezing
After bidding closes (5 PM IST on close_date), the GMP value is **not updated** — the prediction engine's date filter removes closed IPOs from new scrapes, and `upsert_ipos()` preserves old GMP when new value is 0.

### SME Classification Heuristic
Three-layer check (any match = SME):
1. Name contains "SME" (case-insensitive).
2. URL href contains `/sme-ipo/`.
3. `lot_size * ipo_price >= 80,000` OR `lot_size >= 500`.

### Anchor Investor Gate
The INVEST signal **requires** `has_anchor = 1`. IPOs without institutional backing are automatically SKIP regardless of GMP or ML score.

### Demand Meter Categories

| Subscription Rate | Label |
|:---|:---|
| >= 25x | Extreme Demand |
| >= 10x | Very High Demand |
| >= 3x | High Demand |
| >= 1.1x | Healthy Demand |
| >= 0.9x | Fully Subscribed |
| < 0.9x | Under-subscribed |

---

## 20. Date Parsing & Edge Cases

All dates from the scraper come in **"DD-Mon" format** (e.g., "18-Jun", "2-Jul"). The year is never provided.

### Year Inference Logic
```python
parsed = datetime.strptime(clean_date, "%d-%b")
listing_dt = parsed.replace(year=now.year)

# Handle year boundary:
if now.month in [1, 2] and parsed.month in [11, 12]:
    listing_dt = listing_dt.replace(year=now.year - 1)   # Dec IPO checked in Jan
elif now.month in [11, 12] and parsed.month in [1, 2]:
    listing_dt = listing_dt.replace(year=now.year + 1)   # Jan IPO checked in Dec
```

This logic appears in **4 different files**. It's duplicated rather than shared because each file runs in a separate process.

### The 8-Day Close Date Safety Net
IPOs typically list 3-6 business days after close. The 8-day threshold accounts for:
- 3 days for allotment processing
- 2 possible weekend days
- 1-2 buffer days for holidays

---

## 21. Current Vulnerabilities & Security Concerns

### CRITICAL

1. **Unauthenticated POST Endpoints**
   - `POST /upload_predictions`, `/upload_scorecard`, `/upload_market_meter`, `/upload_gmp_history` have **zero authentication**.
   - Anyone who discovers these URLs can overwrite all dashboard data with arbitrary JSON.
   - **Fix:** Add an API key or bearer token to all POST endpoints.

2. **Admin Endpoint Uses GET with Password in URL**
   - `GET /add-vip-key?admin_pass=X&key=Y` exposes the admin password in URL query strings, which appear in browser history, server logs, and proxy logs.
   - **Fix:** Change to POST with the password in the request body or headers.

3. **Default Admin Password Committed to Code**
   - `GPayAdminPass123` is the default `ADMIN_PASS` value, visible in the public GitHub source code.
   - **Fix:** Remove the default; require the env var to be set.

### MEDIUM

4. **SQLite Single-Writer Bottleneck**
   - SQLite allows only one writer at a time. If two pipeline runs overlap, writes can fail with "database is locked."
   - **Fix:** Use WAL mode: `conn.execute("PRAGMA journal_mode=WAL")`.

5. **No Rate Limiting**
   - All endpoints are unrate-limited. A malicious user can hammer `/today` or `/refresh-pipeline`.
   - **Fix:** Add rate limiting middleware (e.g., `slowapi`).

6. **VIP Keys Stored in Plaintext**
   - VIP keys are stored as raw text in SQLite.
   - **Fix:** Hash keys with bcrypt before storing; compare hashes on validation.

7. **No HTTPS Certificate Pinning on Pipeline HTTP Calls**
   - Pipeline POSTs data over HTTPS (Railway provides TLS), but no certificate pinning or mTLS.

### LOW

8. **Frontend LocalStorage Key**
   - VIP key in localStorage is readable by any JavaScript on the page. Low XSS risk since there are no third-party scripts.

9. **Ephemeral SQLite on Railway**
   - Unless a persistent volume is mounted, deploys will wipe the database.
   - **Fix:** Mount a volume at `/app/data`.

10. **Pipeline Trigger from Dashboard**
    - `/refresh-pipeline` runs subprocess on the web server. Requires Chrome installed on Railway.

---

## 22. Known Limitations & Technical Debt

1. **Duplicated Date Parsing Logic**: The "DD-Mon" year-inference code is copy-pasted across 4 files. Should be in a shared utility module.

2. **No Automated Tests**: Zero unit tests, integration tests, or end-to-end tests.

3. **Model Staleness**: The ML model was trained once. No automated retraining pipeline. Accuracy will degrade over time.

4. **No Database Migrations System**: Schema changes via ad-hoc ALTER TABLE commands. Should use Alembic or similar.

5. **Hardcoded Scraper Selectors**: Depends on `#reportTable` and column index positions. If investorgain.com redesigns their table, the scraper breaks silently.

6. **No Health Check Endpoint**: No `/health` endpoint for monitoring.

7. **`page_source.html` Committed**: A 224KB debug HTML dump is committed to the repo. Should be in .gitignore.

8. **Scratch Scripts in Repo**: 8 debug scripts in `scratch/` are not gitignored.

9. **UTF-8 Reconfigure Boilerplate**: Every Python file starts with `sys.stdout.reconfigure(encoding='utf-8')`. Should be handled once at entry point.

10. **No CORS Configuration**: No CORS middleware. Would break if frontend were hosted separately.

---

## 23. File-by-File Reference

| File | Lines | Size | Role |
|:---|:---|:---|:---|
| app.py | 290 | 9.9 KB | FastAPI web server with all API endpoints |
| dail_scarper.py | 518 | 21.9 KB | Selenium scraper for live IPO data + performance tracker |
| ipo_predicition.py | 327 | 11.4 KB | ML prediction engine + ntfy alerts |
| historical_scorer.py | 170 | 5.2 KB | Historical accuracy scorer + scorecard generator |
| market_meter.py | 119 | 3.7 KB | Nifty 50 + VIX fear/greed meter |
| run_pipeline.py | 85 | 2.5 KB | Sequential pipeline orchestrator |
| train_dl.py | 271 | 7.1 KB | One-time model training script (not in production) |
| templates/index.html | 2130 | 68.6 KB | Full frontend dashboard (CSS + HTML + JS) |
| Dockerfile | 25 | 755 B | Docker container for Railway deployment |
| nixpacks.toml | 6 | 176 B | Nixpacks build config for Railway |
| .github/workflows/run_pipeline.yml | 41 | 1.4 KB | GitHub Actions cron workflow |
| requirements.txt | 16 | 195 B | Combined pip dependencies |
| requirements-scraper.txt | 12 | 151 B | Pipeline-only dependencies |
| requirements-web.txt | 6 | 52 B | Web server-only dependencies |
| ipo_dl_model.h5 | - | 41 KB | Trained TensorFlow model (HDF5 format) |
| ipo_dl_model.keras | - | 38 KB | Same model in newer Keras format |
| scaler.pkl | - | 1.2 KB | Pre-trained StandardScaler (joblib pickle) |

---

## 24. Glossary of Terms

| Term | Definition |
|:---|:---|
| **IPO** | Initial Public Offering — when a company sells shares to the public for the first time. |
| **GMP** | Grey Market Premium — the unofficial price at which IPO shares trade before listing. A GMP of Rs 50 means the grey market expects shares to list Rs 50 above issue price. |
| **Subscription Rate (x)** | How many times the IPO is oversubscribed. 3x means 3 times more applications than available shares. |
| **Lot Size** | Minimum number of shares you must buy. Retail investors apply in multiples of the lot size. |
| **Anchor Investors** | Institutional investors allocated shares before the public offering. Their participation signals confidence. |
| **Mainboard IPO** | Large company IPO on the main exchange. Typically Rs 15,000 minimum investment. |
| **SME IPO** | Small and Medium Enterprise IPO. Higher minimum investment (Rs 1.2L+), lower liquidity, higher risk. |
| **Listing Day** | The first day IPO shares trade on the stock exchange. |
| **Listing Gain** | Percentage difference between listing price and issue price. Positive = profit. |
| **Cut-off Price** | Selecting this means you agree to pay whatever the final issue price is. Required for oversubscribed IPOs. |
| **VIX** | India VIX measures expected market volatility. High VIX = fearful/volatile. Low VIX = calm/greedy. |
| **ntfy** | Open-source push notification service. No account needed. |
| **Nixpacks** | Railway's build system that auto-detects project type and builds without a Dockerfile. |
| **ASGI** | Asynchronous Server Gateway Interface — Python standard for async web servers. |
| **WAL** | Write-Ahead Logging — SQLite mode allowing concurrent reads while writing. |

---

*This document was generated from a complete reading of every source file in the repository. Last updated: August 2026.*
