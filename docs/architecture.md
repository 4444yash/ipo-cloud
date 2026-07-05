# System Architecture & Technical Specifications

This document outlines the architecture, data pipeline flow, machine learning model specifications, and database schema for the IPO Predictor application.

---

## ── SYSTEM ARCHITECTURE DIAGRAM ──

The system runs in a hybrid structure: the **Web App** is hosted persistently (e.g. Railway) to serve users, while the **Data Pipeline** is run periodically (every 3 hours) on GitHub Actions to keep the server lightweight and free from memory footprint.

```mermaid
graph TD
    subgraph GitHub Actions Pipeline (Every 3 Hours)
        A[dail_scarper.py Scraper] -->|Scrapes Live GMP / Subs| B[(SQLite Raw Data)]
        C[market_meter.py] -->|Fetches Nifty 50 & VIX| B
        A -->|Scrapes Listings Prices| D[historical_scorer.py]
        D -->|Calculates Accuracy| B
        B -->|Reads Data| E[ipo_predicition.py ML]
        E -->|TensorFlow Neural Net| F{INVEST Signal?}
        F -->|Yes| G[ntfy.sh Alerts]
        F -->|No / Yes| H[POST JSON payload]
    end

    subgraph Live Production Server (FastAPI on Railway)
        H -->|/upload_predictions| I[app.py API Endpoint]
        I -->|Replaces Table| J[(Production SQLite)]
        K[User Browser] -->|GET /today?key=xyz| L[Freemium Paywall Check]
        L -->|Authorized| M[Returns Full ML predictions]
        L -->|Locked| N[Returns Redacted ML predictions]
        M --> K
        N --> K
    end
```

---

## ── CORE MODULES ──

### 1. Data Collection Scraper (`dail_scarper.py`)
- **Scraper Engine**: Utilizes Selenium Chrome Driver in Headless mode with robust connection retries.
- **Data Source**: Scrapes live IPO table rows (GMT, Subscription rates, Prices, Sizes, Dates) from `investorgain.com`.
- **Auto-Listing Safety Net**: Contains a date-based safety script `auto_mark_listed_by_date()` that automatically flags IPOs as `is_listed = 1` in the database once their listing date (or close date + 8 days) has passed.

### 2. Machine Learning Predictor (`ipo_predicition.py`)
- **Model Framework**: Dense Feed-Forward Artificial Neural Network (ANN) built and saved in Keras/TensorFlow.
- **Scaler**: Pre-trained `StandardScaler` loaded from `scaler.pkl`.
- **Features Extracted**:
  - `gmp_pct` (Grey Market Premium % over issue price)
  - `subscription_x` (Bidding subscription rate)
  - `log_subscription`
  - `ipo_size_cr` (Issue size in Crores)
  - `log_ipo_size`
  - `ipo_price` (Cut-off share price)
  - `has_anchor` (Binary indicator of anchor segment existence)
- **Decision Engine**:
  - Automatically flags **INVEST** if the GMP % is $\ge 15\%$, or if GMP is $\ge 5\%$ AND the model's confidence rating is $\ge 70\%$. Otherwise, flags **SKIP**.

### 3. Historical Scorer (`historical_scorer.py`)
- Periodically matches ML predictions against listing gains in the performance tracker.
- Calculates **Overall Model Accuracy** based strictly on the percentage of recommended "INVEST" predictions that generated a positive actual return on listing day.

### 4. Market Mood Meter (`market_meter.py`)
- Uses `yfinance` to fetch the Nifty 50 Index current price and daily gain/loss, alongside the India VIX index value.
- Computes a fear-and-greed style Market Mood Score ($0$ to $100$) to inform investment risks.

---

## ── DATABASE SCHEMA ──

The application uses SQLite as its primary database. The schema consists of four principal tables:

### 1. `ipo_raw_data`
Stores raw metadata scraped from the active IPO trackers.
* `ipo_name` (TEXT, UNIQUE): Name of the IPO.
* `gmp` (REAL): GMP price per share in Rupees.
* `subscription_x` (REAL): Subscription multiples.
* `ipo_price` (REAL): Issue share price.
* `ipo_size_cr` (REAL): Total capital size.
* `lot_size` (INTEGER): Retail lot size.
* `listing_date` (TEXT): Expected listing date.
* `has_anchor` (INTEGER): `1` if anchor book present, `0` otherwise.
* `open_date` / `close_date` (TEXT): Bidding window timelines.
* `is_listed` (INTEGER): Binary flag if listed on exchanges (`1` = Yes).
* `listing_price` (REAL): First-day listings share price.
* `scraped_at` (TIMESTAMP): Date record was created.

### 2. `ipo_predictions`
Stores predictions uploaded by the ML pipeline to serve the frontend.
* `ipo_name` (TEXT)
* `predicted_probability` (REAL): ML confidence percentage.
* `gmp_pct` (REAL)
* `final_decision` (INTEGER): `1` for INVEST, `0` for SKIP.
* `decision_label` (TEXT)
* `predicted_at` (TEXT)
* `status` (TEXT): `"active"` or `"closed"`.

### 3. `ipo_scorecard`
Stores historical scoreboard entries to build the past performance layout.
* `ipo_name` (TEXT)
* `decision_label` (TEXT)
* `actual_gain_pct` (REAL)
* `was_correct` (INTEGER): `1` if model verdict matches outcomes.
* `model_accuracy` (REAL): Running accuracy percentage.

### 4. `vip_keys`
Stores manually activated access codes for premium features.
* `key` (TEXT, PRIMARY KEY): The secret unlock key.
* `notes` (TEXT)
* `created_at` (TIMESTAMP)
