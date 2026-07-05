# IPO Predictor Dashboard

An automated, end-to-end Machine Learning pipeline and web dashboard for predicting IPO listings day gains. It scrapers daily IPO GMP (Grey Market Premium) and subscription trends, feeds the data into a TensorFlow Neural Network model, sends push alerts for "INVEST" signals, and displays them on a mobile-responsive web dashboard with a Freemium paywall.

## 🚀 Quick Start Guide

### 1. Prerequisites
- Python 3.9+
- Google Chrome and Chromedriver (for Selenium scraping)

### 2. Local Setup
Clone the repository and install the dependencies:
```bash
# Install core requirements (scikit-learn, tensorflow, fastapi, uvicorn, selenium)
pip install -r requirements.txt
```

### 3. Running the Web Server
Launch the FastAPI development server:
```bash
python -m uvicorn app:app --port 8000 --reload
```
Open [http://localhost:8000](http://localhost:8000) in your browser to view the dashboard.

### 4. Running the Data Pipeline
To manually run the scraper, prediction engine, scorecard generator, and market mood meter locally:
```bash
python run_pipeline.py
```
To run the pipeline as a background daemon that executes once daily at 3:00 PM:
```bash
python run_pipeline.py --daemon
```

---

## 📂 Project Directory Structure

```
├── app.py                     # FastAPI web server, routes, and VIP key endpoints
├── dail_scarper.py            # Selenium-based scraper for IPO listings and performance tracker
├── ipo_predicition.py         # TensorFlow model prediction engine and ntfy alert trigger
├── historical_scorer.py       # Computes past prediction accuracy and builds scorecard
├── market_meter.py            # Fetches Nifty 50 and VIX data to evaluate market mood
├── run_pipeline.py            # Orchestrator script to run all pipeline steps in sequence
├── ipo_dl_model.h5            # Trained Deep Learning neural network model (HDF5 format)
├── scaler.pkl                 # Pre-trained StandardScaler for ML features scaling
├── templates/
│   └── index.html             # Mobile-responsive glassmorphic dashboard interface
├── data/
│   └── ipo_ml_withsme.db      # SQLite database storing raw scraping, predictions, and scorecard
└── docs/                      # Technical Documentation
    ├── architecture.md        # System architecture, data flow, and database schema
    └── vip_setup.md           # Admin guide for managing the VIP Paywall and Access Keys
```

---

## 🛠️ Environment Variables & Configuration

Configure these environment variables in your deployment hosting (e.g., Railway) or GitHub Secrets:

| Environment Variable | Description | Default / Example |
| :--- | :--- | :--- |
| `API_URL` | Endpoint where predictor posts predictions. | `http://localhost:8000/upload_predictions` |
| `ADMIN_PASS` | Password used to activate new VIP keys via API. | `GPayAdminPass123` |
| `UPI_ID` | UPI ID shown to users on the Paywall banner. | `yourname@upi` |
| `NTFY_TOPIC` | Alerts topic name on ntfy.sh for push notifications. | `ipo_alerts_my_portfolio` |

---

## 🌐 Production Deployment

### 1. Deploy the Web App (Railway)
This project is configured to run out-of-the-box on [Railway](https://railway.app) using the included `Dockerfile` and `nixpacks.toml`:
1. Connect your GitHub repository to Railway.
2. Add your environment variables (`ADMIN_PASS`, `UPI_ID`).
3. Deploy! Railway will automatically install dependencies and start the Uvicorn web server.

### 2. Configure the Pipeline (GitHub Actions)
The scraper and prediction pipeline run on a 3-hour cron schedule inside GitHub Actions.
1. Go to your GitHub repository **Settings > Secrets and variables > Actions**.
2. Add `API_URL` (e.g. `https://your-app.up.railway.app/upload_predictions`).
3. (Optional) Add `NTFY_TOPIC` for push alerts.
4. The workflow in `.github/workflows/run_pipeline.yml` will run automatically every 3 hours, or you can trigger it manually under the **Actions** tab.
