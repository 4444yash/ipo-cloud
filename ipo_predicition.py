import sqlite3
import numpy as np
import pandas as pd
import joblib
import sys
import re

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

NTFY_TOPIC = os.getenv("NTFY_TOPIC", "ipo_alerts_v2")  # Change this to whatever word you want!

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

# Helper: extract clean "DD-Mon" date regardless of attached text or badges (e.g. "15-OctGMP: 88")
def extract_date_str(d):
    if not d or not isinstance(d, str):
        return None
    clean = d.strip().split("\n")[0].strip()
    m = re.search(r"(\d{1,2}-[A-Za-z]{3})", clean)
    if m:
        return m.group(1)
    return None

# Helper: normalize IPO names by stripping dynamic exchange and status suffixes
def normalize_ipo_name(name):
    if not name or not isinstance(name, str):
        return ""
    clean = str(name).strip()
    clean = re.sub(r"L@\d+(\.\d+)?", "", clean)
    clean = re.sub(r"\([^)]*\)", "", clean)
    clean = clean.split("\n")[0].strip()
    changed = True
    while changed:
        changed = False
        for s in [" CAllotted", " Allotted", " BSE SME", " NSE SME", " BSE", " NSE", " SME", " IPO", " InvIT"]:
            if clean.endswith(s):
                clean = clean[:-len(s)].strip()
                changed = True
    return clean.strip()

# Define timezone for date-based checks
from datetime import timezone, timedelta
ist_tz = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(timezone.utc).astimezone(ist_tz)

# Secondary safety net: exclude IPOs whose listing date has passed, or close date was 5+ days ago
def is_already_listed(row):
    if row.get("is_listed") == 1 or (pd.notna(row.get("listing_price")) and row.get("listing_price") is not None and row.get("listing_price") != ''):
        return True
    
    listing_date_str = row.get("listing_date")
    clean_date = extract_date_str(listing_date_str)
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
    clean_close = extract_date_str(close_date_str)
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
    clean_date = extract_date_str(close_date_str)
    if not clean_date:
        return "active"
    try:
        parsed_date = datetime.strptime(clean_date, "%d-%b")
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

# Checks whether a given close_date string ("DD-Mon") falls on today's IST calendar date
# AND retail bidding is currently active (before 16:30 IST on the closing day).
# Used to gate ntfy alerts so they fire exactly on the closing day during active bidding.
def is_closing_today(close_date_str):
    # Stock exchanges (NSE / BSE) are strictly closed on weekends (Saturday=5, Sunday=6)
    if now_ist.weekday() >= 5:
        return False

    clean_date = extract_date_str(close_date_str)
    if not clean_date:
        return False
    try:
        parsed_date = datetime.strptime(clean_date, "%d-%b")
        close_year = now_ist.year
        if now_ist.month in [1, 2] and parsed_date.month in [11, 12]:
            close_year = now_ist.year - 1
        elif now_ist.month in [11, 12] and parsed_date.month in [1, 2]:
            close_year = now_ist.year + 1
        
        is_same_day = (
            parsed_date.month == now_ist.month and 
            parsed_date.day == now_ist.day and 
            close_year == now_ist.year
        )
        if not is_same_day:
            return False

        # Closing day alerts should ONLY be sent while retail bidding is open!
        # Retail bidding closes at 17:00 IST. We cut off alerts at 16:30 IST.
        cutoff_dt = datetime(
            year=close_year,
            month=parsed_date.month,
            day=parsed_date.day,
            hour=16,
            minute=30,
            second=0,
            tzinfo=ist_tz
        )
        return now_ist <= cutoff_dt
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
    os.makedirs(os.path.dirname(ALERTS_FILE), exist_ok=True)
    open(ALERTS_FILE, "w").close()

# 1. Ensure SQLite sent_alerts table exists locally
local_sent_keys = set()
try:
    conn_alerts = sqlite3.connect(DB_PATH)
    conn_alerts.execute("""
        CREATE TABLE IF NOT EXISTS sent_alerts (
            clean_name TEXT NOT NULL,
            close_date TEXT NOT NULL,
            ipo_name TEXT,
            sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (clean_name, close_date)
        )
    """)
    conn_alerts.commit()
    local_rows = conn_alerts.execute("SELECT clean_name, close_date FROM sent_alerts").fetchall()
    conn_alerts.close()
    local_sent_keys = {(r[0], r[1]) for r in local_rows}
except Exception as e:
    pass

# 2. Fetch sent alerts from Railway API to sync across ephemeral cloud containers
api_sent_keys = set()
try:
    sent_api_url = API_URL.replace("upload_predictions", "sent_alerts")
    resp = requests.get(sent_api_url, timeout=5)
    if resp.status_code == 200 and isinstance(resp.json(), list):
        for item in resp.json():
            if item.get("clean_name") and item.get("close_date"):
                api_sent_keys.add((item["clean_name"], item["close_date"]))
except Exception:
    pass

# 3. Read flat file fallback
txt_sent_names = set()
try:
    with open(ALERTS_FILE, "r", encoding="utf-8") as f:
        for line in f.read().splitlines():
            c = normalize_ipo_name(line)
            if c:
                txt_sent_names.add(c)
except Exception:
    pass

already_sent_keys = local_sent_keys.union(api_sent_keys)
already_sent_names = {k[0] for k in already_sent_keys}.union(txt_sent_names)

new_alerts_sent = 0
skipped_not_closing = 0
skipped_already_sent = 0

for _, row in df[df["decision_label"] == "INVEST"].iterrows():
    raw_name = row["ipo_name"]
    clean_name = normalize_ipo_name(raw_name)
    raw_close = row.get("close_date", "")
    clean_close = extract_date_str(raw_close) or ""

    # Do not alert on closed IPOs
    if row.get("status") == "closed":
        continue

    # Deduplication check: key of (clean_name, close_date) or clean_name
    alert_key = (clean_name, clean_close)
    already_sent = (alert_key in already_sent_keys) or (clean_name in already_sent_names)
    closing_today = is_closing_today(raw_close)

    print(f"   🔍 [{clean_name}] Close: '{raw_close}' -> Parsed: '{clean_close}' | Closes Today? {closing_today} | Already Alerted? {already_sent}")

    if already_sent:
        skipped_already_sent += 1
        continue

    # Only alert strictly on the closing day before 4:30 PM IST
    if not closing_today:
        skipped_not_closing += 1
        continue

    msg = (
        f"🟢 INVEST ALERT: {clean_name}\n"
        f"GMP: {row['gmp_pct']:.1f}%\n"
        f"Prob: {row['predicted_probability']:.0%}\n"
        f"Price: ₹{row['ipo_price']}\n"
        f"(Closes today! Bidding ends 4:30 PM)"
    )
    safe_title = f"INVEST ALERT: {clean_name} (Closes Today)".encode("latin-1", "ignore").decode("latin-1")
    headers = {
        "Title": safe_title,
        "Tags": "green_circle,moneybag,chart_with_upwards_trend",
        "Priority": "high",
        "Content-Type": "text/plain; charset=utf-8"
    }
    try:
        ntfy_resp = requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=msg.encode('utf-8'),
            headers=headers,
            timeout=10
        )
        ntfy_resp.raise_for_status()

        # 1. Record in local SQLite
        try:
            c_conn = sqlite3.connect(DB_PATH)
            c_conn.execute(
                "INSERT OR REPLACE INTO sent_alerts (clean_name, close_date, ipo_name, sent_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                (clean_name, clean_close, raw_name)
            )
            c_conn.commit()
            c_conn.close()
        except Exception as dbe:
            print(f"⚠️ Could not record alert in local SQLite: {dbe}")

        # 2. Sync to Railway API so all runners/containers know it was sent
        try:
            record_url = API_URL.replace("upload_predictions", "record_sent_alert")
            requests.post(
                record_url,
                json={"clean_name": clean_name, "close_date": clean_close, "ipo_name": raw_name},
                timeout=5
            )
        except Exception:
            pass

        # 3. Append to text file (fallback)
        try:
            with open(ALERTS_FILE, "a", encoding="utf-8") as f:
                f.write(f"{clean_name}\n")
        except Exception:
            pass

        already_sent_keys.add(alert_key)
        already_sent_names.add(clean_name)
        new_alerts_sent += 1
        print(f"   -> Sent alert for {clean_name} (closing today: {clean_close})")

    except Exception as e:
        print(f"❌ Failed to send alert: {e}")

if new_alerts_sent == 0:
    print(f"   -> No new alerts to send right now. ({skipped_not_closing} INVEST IPO(s) not closing today, {skipped_already_sent} already alerted)")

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