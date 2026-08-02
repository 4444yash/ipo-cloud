import sqlite3
import numpy as np
import pandas as pd
import joblib
import sys

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

import requests  # <--- NEW: Needed to talk to the API
import json
import os
from datetime import datetime
from tensorflow.keras.models import load_model

# ======================
# CONFIG
# ======================

# Raw data source (Created by the scraper in the previous step)
DB_PATH = "data/ipo_ml_withsme.db"
MODEL_PATH = "ipo_dl_model.h5"
SCALER_PATH = "scaler.pkl"

# 👇 REPLACE THIS WITH YOUR ACTUAL RAILWAY APP URL OR USE ENVIRONMENT VARIABLES
API_URL = os.getenv("API_URL", "http://localhost:8000/upload_predictions")

NTFY_TOPIC = os.getenv("NTFY_TOPIC", "ipo_alerts_my_portfolio")  # Change this to whatever word you want!

PROB_THRESHOLD = 0.70
GMP_MIN = 5.0
GMP_AUTO_INVEST = 15.0

# ======================
# LOAD MODEL
# ======================

if not os.path.exists(MODEL_PATH) or not os.path.exists(SCALER_PATH):
    print(f"❌ Error: Model or scaler file not found")
    exit()


model = load_model(MODEL_PATH)
scaler = joblib.load(SCALER_PATH)
print("✅ Model and Scaler loaded")

# ======================
# LOAD RAW DATA (From Local Scraper)
# ======================

conn = sqlite3.connect(DB_PATH)

# Get all unlisted IPOs (both active and closed-but-not-yet-listed)
query = """
SELECT *
FROM ipo_raw_data
WHERE is_listed = 0
"""

try:
    df = pd.read_sql(query, conn)
except Exception as e:
    print(f"⚠️ Database error (Table might not exist yet): {e}")
    conn.close()
    exit()

conn.close()

print(f"✅ Total unlisted IPOs loaded: {len(df)}")

if df.empty:
    print("⚠️ No IPO data found for today. Exiting.")
    exit()

# ======================
# PREPROCESSING & CLEANING
# ======================

# Remove listed or closed IPOs that we should no longer track as 'Live'
# Logic: We already filtered by is_listed = 0 in SQL, but we keep this as a double-safety
listed_patterns = [
    r"L@", r"Listed", r"listed"
]
pattern = "|".join(listed_patterns)
df = df[~df["ipo_name"].str.contains(pattern, regex=True, na=False)]

# Define timezone for date-based checks
from datetime import timezone, timedelta
ist_tz = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(timezone.utc).astimezone(ist_tz)

# Secondary safety net: exclude IPOs whose listing date has passed, or close date was 5+ days ago
def is_already_listed(row):
    if row.get("is_listed") == 1 or (pd.notna(row.get("listing_price")) and row.get("listing_price") is not None and row.get("listing_price") != ''):
        return True
    
    listing_date_str = row.get("listing_date")
    if pd.notna(listing_date_str) and isinstance(listing_date_str, str):
        clean_date = listing_date_str.strip().split("\n")[0].strip()
        clean_date = clean_date.split(" ")[0].strip()
        if clean_date:
            try:
                parsed = datetime.strptime(clean_date, "%d-%b")
                listing_dt = parsed.replace(year=now_ist.year)
                if now_ist.month in [1, 2] and parsed.month in [11, 12]:
                    listing_dt = listing_dt.replace(year=now_ist.year - 1)
                elif now_ist.month in [11, 12] and parsed.month in [1, 2]:
                    listing_dt = listing_dt.replace(year=now_ist.year + 1)
                
                if (now_ist.date() - listing_dt.date()).days >= 1:
                    return True
            except:
                pass

    close_date_str = row.get("close_date")
    if pd.notna(close_date_str) and isinstance(close_date_str, str):
        clean_close = close_date_str.strip().split("\n")[0].strip()
        clean_close = clean_close.split(" ")[0].strip()
        if clean_close:
            try:
                parsed_close = datetime.strptime(clean_close, "%d-%b")
                close_dt = parsed_close.replace(year=now_ist.year)
                if now_ist.month in [1, 2] and parsed_close.month in [11, 12]:
                    close_dt = close_dt.replace(year=now_ist.year - 1)
                elif now_ist.month in [11, 12] and parsed_close.month in [1, 2]:
                    close_dt = close_dt.replace(year=now_ist.year + 1)
                
                if (now_ist.date() - close_dt.date()).days >= 8:
                    return True
            except:
                pass
    return False

# Filter out listed IPOs
initial_len = len(df)
df = df[~df.apply(is_already_listed, axis=1)]
filtered_len = initial_len - len(df)
if filtered_len > 0:
    print(f"ℹ️ Filtered out {filtered_len} already-listed IPOs based on date logic.")

# Filter out IPOs whose close date has passed (after 5 PM IST on close_date)

def get_ipo_status(close_date_str):
    if not close_date_str or not isinstance(close_date_str, str):
        return "active"
    close_date_str = close_date_str.strip()
    if not close_date_str:
        return "active"
    try:
        parsed_date = datetime.strptime(close_date_str, "%d-%b")
        close_year = now_ist.year
        if now_ist.month in [1, 2] and parsed_date.month in [11, 12]:
            close_year = now_ist.year - 1
        elif now_ist.month in [11, 12] and parsed_date.month in [1, 2]:
            close_year = now_ist.year + 1
        
        close_datetime = datetime(
            year=close_year,
            month=parsed_date.month,
            day=parsed_date.day,
            hour=17,
            minute=0,
            second=0,
            tzinfo=ist_tz
        )
        return "closed" if now_ist > close_datetime else "active"
    except Exception as e:
        print(f"⚠️ Warning: Could not parse close date '{close_date_str}': {e}")
        return "active"

if "close_date" in df.columns:
    df["status"] = df["close_date"].apply(get_ipo_status)
    closed_count = (df["status"] == "closed").sum()
    if closed_count > 0:
        print(f"ℹ️ Found {closed_count} closed IPOs (will be grouped under 'Recently Closed' tab).")
else:
    df["status"] = "active"

# Checks whether a given close_date string ("DD-Mon") falls on today's IST calendar date.
# Used to gate ntfy alerts so they fire exactly on the closing day (not before, not after).
def is_closing_today(close_date_str):
    if not close_date_str or not isinstance(close_date_str, str):
        return False
    close_date_str = close_date_str.strip()
    if not close_date_str:
        return False
    try:
        parsed_date = datetime.strptime(close_date_str, "%d-%b")
        close_year = now_ist.year
        if now_ist.month in [1, 2] and parsed_date.month in [11, 12]:
            close_year = now_ist.year - 1
        elif now_ist.month in [11, 12] and parsed_date.month in [1, 2]:
            close_year = now_ist.year + 1
        return (parsed_date.month == now_ist.month and parsed_date.day == now_ist.day
                and close_year == now_ist.year)
    except Exception:
        return False

if df.empty:
    print("⚠️ No ACTIVE IPOs detected (all are likely listed or closed). Clearing dashboard.")
    try:
        requests.post(API_URL, json=[])
        print("✅ Dashboard cleared successfully.")
    except Exception as e:
        print(f"❌ Failed to clear dashboard: {e}")
    exit()

# Fix Column Names (Safety Check)
if "subscription" in df.columns and "subscription_x" not in df.columns:
    df.rename(columns={"subscription": "subscription_x"}, inplace=True)

# Force Numeric
numeric_cols = ["gmp", "subscription_x", "ipo_price", "ipo_size_cr", "has_anchor"]
for col in numeric_cols:
    df[col] = pd.to_numeric(df[col], errors="coerce")

df = df.dropna(subset=["gmp", "ipo_price", "ipo_size_cr"])
df = df[df["ipo_price"] > 0].copy()

# ======================
# FEATURE ENGINEERING
# ======================

df["gmp_pct"] = (df["gmp"] / df["ipo_price"]) * 100
df["log_subscription"] = np.log1p(df["subscription_x"])
df["log_ipo_size"] = np.log1p(df["ipo_size_cr"])

features = [
    "gmp_pct", "subscription_x", "log_subscription", 
    "ipo_size_cr", "log_ipo_size", "ipo_price", "has_anchor"
]

X = df[features]
X_scaled = scaler.transform(X)

# ======================
# MODEL PREDICTION
# ======================

df["predicted_probability"] = model.predict(X_scaled).flatten()

# Decision Logic
df["final_decision"] = 0
# Only consider IPOs with an anchor for investment decisions
df.loc[(df["has_anchor"] == 1) & (df["gmp_pct"] >= GMP_AUTO_INVEST), "final_decision"] = 1
df.loc[
    (df["has_anchor"] == 1) &
    (df["gmp_pct"] >= GMP_MIN) &
    (df["gmp_pct"] < GMP_AUTO_INVEST) &
    (df["predicted_probability"] >= PROB_THRESHOLD),
    "final_decision"
] = 1

df["decision_label"] = df["final_decision"].map({1: "INVEST", 0: "SKIP"})

# Convert timestamps to string for JSON serialization
df["predicted_at"] = datetime.now().isoformat()
df["listing_date"] = df["listing_date"].astype(str) 

# ======================
# PUSH NOTIFICATIONS (NTFY)
# ======================
print("\n🔔 Checking for new INVEST alerts...")
ALERTS_FILE = "data/sent_alerts.txt"
if not os.path.exists(ALERTS_FILE):
    open(ALERTS_FILE, "w").close()

with open(ALERTS_FILE, "r") as f:
    sent_alerts = f.read().splitlines()

new_alerts_sent = 0
closing_today_df = df[df["close_date"].apply(is_closing_today)] if "close_date" in df.columns else df.iloc[0:0]
skipped_not_closing = 0

for _, row in df[df["decision_label"] == "INVEST"].iterrows():
    ipo_name = row["ipo_name"]
    if ipo_name in sent_alerts:
        continue
    # Only alert exactly on the IPO's closing day (not before, not after).
    if ipo_name not in closing_today_df["ipo_name"].values:
        skipped_not_closing += 1
        continue
    msg = f"🟢 INVEST ALERT: {ipo_name}\nGMP: {row['gmp_pct']:.1f}%\nProb: {row['predicted_probability']:.0%}\nPrice: ₹{row['ipo_price']}\n(Closes today!)"
    try:
        requests.post(f"https://ntfy.sh/{NTFY_TOPIC}", data=msg.encode('utf-8'), timeout=10)
        with open(ALERTS_FILE, "a") as f:
            f.write(ipo_name + "\n")
        new_alerts_sent += 1
        print(f"   -> Sent alert for {ipo_name} (closing today)")
    except Exception as e:
        print(f"❌ Failed to send alert: {e}")

if new_alerts_sent == 0:
    print(f"   -> No new alerts to send today. ({skipped_not_closing} INVEST-eligible IPO(s) not closing today)")

# ======================
# SEND TO API (New Logic)
# ======================

print(f"\n📡 Sending {len(df)} predictions to API...")

# Prepare payload
import math

def _safe(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return 0
    return v

payload = [
    {k: _safe(v) for k, v in row.items()}
    for row in df.to_dict(orient="records")
]

try:
    response = requests.post(API_URL, json=payload)

    if response.status_code == 200:
        print("✅ SUCCESS: Data successfully sent to the Website!")
        print("Server Response:", response.json())
    else:
        print(f"❌ FAILED: API Error {response.status_code}")
        print(response.text)

except Exception as e:
    print(f"❌ CONNECTION ERROR: Could not reach API. {e}")
    print(f"   -> Check if '{API_URL}' is correct.")