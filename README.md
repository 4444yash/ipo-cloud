# IPO Predictor Dashboard

Scrapes live IPO grey-market premium (GMP), subscription and anchor data from investorgain,
scores each IPO's chance of listing above its issue price, sends closing-day INVEST alerts via
ntfy, and serves a dashboard with an honest track record.

```
GitHub Actions (every 3h)                                  Railway (always on)
  dail_scarper.py   investorgain JSON -> SQLite              app.py (FastAPI)
  ipo_predicition.py  model + rule -> alerts, predictions ─►   /today, /scorecard_data, ...
  historical_scorer.py  grade past calls             ─────►   (writes need X-Pipeline-Token)
  market_meter.py   Nifty + VIX mood                 ─────►   templates/index.html
  -> commits data/ipo_ml_withsme.db
```

## Quick start (local)

```bash
pip install -r requirements-dev.txt        # Python 3.11 recommended
python -m pytest                           # 45 tests, offline

# terminal 1: web app
export PIPELINE_TOKEN=dev-token ADMIN_PASS=dev-admin
python -m uvicorn app:app --port 8000

# terminal 2: one pipeline run against it (NTFY_DISABLED=1 = no real push notifications)
export API_URL=http://localhost:8000 PIPELINE_TOKEN=dev-token NTFY_DISABLED=1
python run_pipeline.py
```

Retrain the model (walk-forward evaluated; refuses to save if it doesn't beat GMP-only ranking):

```bash
python train_model.py --dry-run   # evaluate only
python train_model.py             # writes model/ipo_model.joblib + model/ipo_model_metrics.json
```

## How the signal works

* **Scraper**: reads the JSON that investorgain embeds in its Next.js pages (`reportTableData`),
  not visible table columns, matching IPOs by investorgain's stable `~id`. It validates the
  schema and exits non-zero if the page changes, instead of storing shifted columns.
* **Goal**: protect money. A successful INVEST is one that does **not lose money** at listing
  (listing price ≥ issue price). Coverage matters too, since retail allotment is a lottery.
* **Model**: two logistic regressions predicting "no loss" (`ipo_model.py`): one on GMP %, log
  subscription, log issue size, anchor book and SME flag, and one without GMP, used automatically
  for any IPO whose GMP is not published (SEBI has told regulated entities to stop showing GMP).
  Trained on the project's own listed IPOs using the GMP/subscription known at the closing-day
  alert cutoff where history exists.
* **Rule (mainboard)**: INVEST if anchor book AND GMP is not negative AND any of: GMP ≥ 15%;
  5% ≤ GMP < 15% with no-loss probability ≥ 0.70; subscription ≥ 10x. Without GMP only the
  subscription route remains.
* **Rule (SME, stricter)**: INVEST only if anchor book AND GMP ≥ 25% AND subscription ≥ 10x.
  No published GMP means an SME is never INVEST. SME cards and alerts carry a risk warning.
  Every call carries a one-line reason shown on the dashboard and in the alert.
* **Alerts**: only on the closing day, weekdays, before 16:30 IST; de-duplicated per IPO + close date.
* **Scorecard**: grades the call actually logged before bidding closed (`prediction_log`), or a
  walk-forward backtest for older IPOs, clearly labelled. Headline: % of INVEST calls that did
  not lose money, with a 95% range.

Walk-forward results (Dec 2026, 217 IPOs evaluated; "flat" = listed exactly at issue price):

| | Calls | Listed higher | Flat (0%) | Listed lower | Worst |
|---|---|---|---|---|---|
| All IPOs, no filter (mainboard / SME) | 94 / 123 | 71% / 56% | 11% / 17% | 18% / 27% | −38% / −20% |
| INVEST, mainboard | 53 (~9/month) | 86.8% | 11.3% | 1.9% | −10.1% |
| INVEST, SME | 15 (~2.5/month) | 100% | 0% | 0% | +46.6% |
| INVEST, all | 68 (~11/month) | 89.7% | 8.8% | 1.5% | −10.1% |

No-loss rate 98.5% (95% range 92–100%). The SME sample is small (15 calls; 95% range 80–100%).
See `legacy/keras_model/README.md` for why
the previous neural network was retired.

## Configuration

**Railway (web service)**

| Variable | Purpose |
| --- | --- |
| `PIPELINE_TOKEN` | Shared secret the pipeline sends as `X-Pipeline-Token`. Required; upload endpoints are disabled without it. |
| `ADMIN_PASS` | Secret for `/admin/vip-keys` (header `X-Admin-Pass`). No default; admin API disabled without it. |
| `PAYWALL_ENABLED` | `true` to hide probabilities/labels from non-VIP visitors. Default `false`. |
| `UPI_ID` | Shown on the paywall banner (only when the paywall is enabled). |

Mount a Railway volume at `/app/data` so VIP keys and alert history survive redeploys.

**GitHub Actions secrets**

| Secret | Purpose |
| --- | --- |
| `API_URL` | Web service base URL, e.g. `https://your-app.up.railway.app` (the old `.../upload_predictions` form also works) |
| `PIPELINE_TOKEN` | Same value as on Railway |
| `NTFY_TOPIC` | Topic for INVEST alerts. Use a hard-to-guess name, or a reserved topic + `NTFY_TOKEN` |
| `NTFY_TOKEN` | Optional ntfy access token (so only you can publish to the topic) |
| `ADMIN_NTFY_TOPIC` | Optional topic that receives a push when a pipeline step fails |

## Layout

```
app.py                 FastAPI web service (read API, token-protected write API, admin API)
dail_scarper.py        investorgain scraper (live table + performance tracker)
ipo_predicition.py     live scoring, alerts, prediction log, publish
historical_scorer.py   track record
market_meter.py        Nifty/VIX mood meter
run_pipeline.py        runs the four steps, alerts the admin on failure
ipo_core.py            shared config, API client, dates, names, ntfy
ipo_model.py           features, decision rule, point-in-time dataset
train_model.py         reproducible training + evaluation
model/                 trained model + metrics
templates/index.html   dashboard
tests/                 pytest suite (fixtures are real investorgain payloads)
tools/                 one-off maintenance scripts
legacy/keras_model/    retired TensorFlow model, kept for reference
```

---

Not investment advice. GMP is an unofficial grey-market indicator. Charging for buy/sell
signals in India may require SEBI Research Analyst registration; check before enabling the paywall.
