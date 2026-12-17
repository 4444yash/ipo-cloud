# Architecture

```mermaid
graph TD
    subgraph "GitHub Actions (every 3h, tests first)"
        A[dail_scarper.py] -->|live JSON + tracker JSON| B[(data/ipo_ml_withsme.db)]
        B --> E[ipo_predicition.py]
        E -->|closing day, before 16:30 IST| G[ntfy alert]
        E -->|pre-cutoff calls| B
        B --> D[historical_scorer.py]
        C[market_meter.py]
    end
    subgraph "Railway (FastAPI)"
        I[app.py] --> J[(web SQLite)]
        K[Browser] -->|GET /today /scorecard_data /status| I
    end
    A -->|POST /upload_gmp_history| I
    E -->|POST /upload_predictions| I
    D -->|POST /upload_scorecard| I
    C -->|POST /upload_market_meter| I
```

All POSTs carry `X-Pipeline-Token`; the server whitelists columns and coerces types.

## Scraper (`dail_scarper.py`)

* Fetches `ipo-gmp-live/331` and `ipo-gmp-performance-tracker/377` over HTTPS (headless Chrome
  only as a fallback) and decodes `reportTableData` from the Next.js flight payload.
* Live fields used: `~id`, `~ipo_name`, `~ipo_category1` (SME/IPO), `~ipo_status1` (U/O/C/LP/LN),
  `~gmp_percent_calc`, `~max_gmp1`, `Price (₹)`, `Sub`, `IPO Size`, `Lot`, `Anchor`,
  `~Srt_Open`, `~Srt_Close`, `~Str_Listing` (ISO dates).
* Tracker fields: `~id` (same id space), `Listing Price`, `Listing Day Close`, `Listing Dt`, `Symbol`.
* Validation: required keys present, ≤20% unparseable rows, priced rows have plausible lot/price,
  anchor column readable. Any failure → exit 1 → admin ntfy alert; the DB is not touched.
* Matching: by `ig_id`, then exact name, then a unique normalised-name match. Never `LIKE`.
* GMP is stored exactly as scraped, including real zeros.

## Model (`ipo_model.py`, `train_model.py`)

Target: no loss at listing (listing price ≥ issue price). Two logistic regressions ship in one
bundle: `with_gmp` (`gmp_pct, log1p(subscription), log1p(issue size), has_anchor, is_sme`) and
`no_gmp` (the same minus GMP), chosen per IPO by whether GMP is known. The scraper treats GMP as
optional: a missing `~gmp_percent_calc` key, or 0 for every live priced IPO, is stored as NULL
("not published"), and subscription history keeps being recorded. Decision rule (stricter for SME: anchor + GMP ≥ 25% + subscription ≥ 10x) and reasons live
in `decide()` / `decision_reason()`; `train_model.py` reports the rule's no-loss rate overall, on
point-in-time rows, on the later half of the data, and with GMP removed.
Training rows: listed IPOs (excluding REIT/InvIT units), with GMP/subscription taken at the
closing-day 16:30 IST cutoff from `ipo_gmp_history` when available. Evaluation is walk-forward;
the script refuses to save a model that doesn't beat GMP-only ranking.

## Tables

| Table | Written by | Notes |
| --- | --- | --- |
| `ipo_raw_data` | scraper | one row per IPO; `ig_id` unique; ISO `*_dt` dates; `listing_price`, `nse_symbol` from tracker |
| `ipo_gmp_history` | scraper | GMP/subscription per run while the IPO is unlisted (UTC timestamps) |
| `prediction_log` | predictor | last prediction before each IPO's alert cutoff (the call of record) |
| `sent_alerts` | predictor / web | `(clean_name, close_date)` de-dup key |
| `ipo_predictions`, `ipo_scorecard`, `market_meter` | web | fixed-schema caches, replaced atomically on upload |
| `vip_keys` | web | `sha256:` hashed keys, optional `expires_at` |
