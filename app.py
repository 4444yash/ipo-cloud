from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
import sqlite3
import subprocess
import pandas as pd
import os
import json

app = FastAPI()
templates = Jinja2Templates(directory="templates")

# KEEP THIS: The API still needs a place to save what it receives
# Ensure your API service has a volume mounted at /app/data
DB_PATH = "data/ipo_ml_withsme.db" 

# Create the table if it doesn't exist (First run setup)
def init_db():
    if not os.path.exists(os.path.dirname(DB_PATH)):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    
    conn = sqlite3.connect(DB_PATH)
    # Basic table structure if empty
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ipo_predictions (
            ipo_name TEXT,
            predicted_probability REAL,
            gmp_pct REAL,
            final_decision INTEGER,
            decision_label TEXT,
            predicted_at TEXT,
            listing_date TEXT,
            subscription_x REAL,
            open_date TEXT,
            close_date TEXT,
            ipo_type TEXT,
            status TEXT
        )
    """)
    
    # Auto-migration for existing databases
    cursor = conn.cursor()
    cols = [row[1] for row in cursor.execute("PRAGMA table_info(ipo_predictions)").fetchall()]
    if "status" not in cols:
        conn.execute("ALTER TABLE ipo_predictions ADD COLUMN status TEXT")
        conn.commit()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_meter (
            score INTEGER,
            mood_label TEXT,
            color TEXT,
            nifty_price REAL,
            nifty_change_pct REAL,
            vix_value REAL,
            updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS vip_keys (
            key TEXT PRIMARY KEY,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # 👇 Persistent log of push alerts sent so container restarts do not cause duplicate notifications
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sent_alerts (
            clean_name TEXT NOT NULL,
            close_date TEXT NOT NULL,
            ipo_name TEXT,
            sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (clean_name, close_date)
        )
    """)
    # 👇 NEW: Append-only GMP history so the detail-modal chart can show how GMP
    # moved over the life of each IPO.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ipo_gmp_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ipo_name TEXT NOT NULL,
            gmp REAL,
            gmp_pct REAL,
            subscription_x REAL,
            ipo_price REAL,
            scraped_at TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_gmp_history_ipo_name ON ipo_gmp_history(ipo_name)")
    conn.commit()
    conn.close()

init_db()

# Helper to verify key status
def check_vip_key(key: str) -> bool:
    if not key:
        return False
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM vip_keys WHERE key = ?", (key.strip(),))
    row = cursor.fetchone()
    conn.close()
    return row is not None

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    upi_id = os.getenv("UPI_ID", "yourname@upi")
    return templates.TemplateResponse("index.html", {"request": request, "upi_id": upi_id})

@app.get("/today")
def today_predictions(key: str = None):
    if not os.path.exists(DB_PATH):
        return {"error": "Database not initialized yet"}
    
    is_vip = True  # check_vip_key(key)  # Temporarily disabled to allow free public demo
    conn = sqlite3.connect(DB_PATH)
    try:
        # Get the latest predictions
        df = pd.read_sql("SELECT * FROM ipo_predictions ORDER BY predicted_probability DESC", conn)
        df = df.fillna("") # 👇 Clean NaN/None values for safe JSON serialization
        
        # 👇 NEW: If not a valid VIP, redact key ML signal columns for Freemium paywall
        if not is_vip and not df.empty:
            df["decision_label"] = "LOCKED"
            df["predicted_probability"] = 0.0
            df["final_decision"] = 0
            
        return df.to_dict(orient="records")
    except Exception as e:
        return {"error": str(e)}
    finally:
        conn.close()

# 👇 NEW: Secure admin route to dynamically add GPay-purchased access keys
@app.get("/add-vip-key")
def add_vip_key(admin_pass: str, key: str, notes: str = ""):
    required_pass = os.getenv("ADMIN_PASS", "GPayAdminPass123")
    if admin_pass != required_pass:
        return {"status": "error", "message": "Unauthorized: Incorrect admin_pass"}
        
    if not key or len(key.strip()) < 3:
        return {"status": "error", "message": "Invalid key format"}
        
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("INSERT OR REPLACE INTO vip_keys (key, notes) VALUES (?, ?)", (key.strip(), notes.strip()))
        conn.commit()
        return {"status": "success", "message": f"Access Key '{key}' successfully activated!"}
    except Exception as e:
        return {"status": "error", "message": f"Database error: {e}"}
    finally:
        conn.close()

@app.get("/scorecard_data")
def scorecard_data():
    if not os.path.exists(DB_PATH):
        return {"error": "Database not initialized yet"}
    
    conn = sqlite3.connect(DB_PATH)
    try:
        # Get the latest scorecard
        df = pd.read_sql("SELECT * FROM ipo_scorecard", conn)
        return df.to_dict(orient="records")
    except Exception as e:
        return {"error": str(e)}
    finally:
        conn.close()

@app.get("/market_meter_data")
def market_meter_data():
    if not os.path.exists(DB_PATH):
        return {"error": "Database not initialized yet"}
    
    conn = sqlite3.connect(DB_PATH)
    try:
        df = pd.read_sql("SELECT * FROM market_meter", conn)
        return df.to_dict(orient="records")
    except Exception as e:
        return {"error": str(e)}
    finally:
        conn.close()

# 👇 NEW: GMP time series for a single IPO, used to render the detail-modal chart.
@app.get("/gmp_history")
def gmp_history(ipo_name: str):
    if not os.path.exists(DB_PATH):
        return {"error": "Database not initialized yet"}

    conn = sqlite3.connect(DB_PATH)
    try:
        df = pd.read_sql(
            "SELECT gmp, gmp_pct, subscription_x, ipo_price, scraped_at "
            "FROM ipo_gmp_history WHERE ipo_name = ? ORDER BY scraped_at ASC",
            conn, params=(ipo_name,)
        )
        df = df.fillna("")
        return df.to_dict(orient="records")
    except Exception as e:
        return {"error": str(e)}
    finally:
        conn.close()

# 🚀 NEW ENDPOINT: The Scraper sends data here!
@app.post("/upload_predictions")
async def upload_predictions(request: Request):
    try:
        data = await request.json() # Receive JSON data
        
        # Convert JSON back to DataFrame
        df = pd.DataFrame(data)
        
        # Save to the API's local database
        conn = sqlite3.connect(DB_PATH)
        
        if df.empty:
            # Clear the predictions table so dashboard shows "No predictions" properly
            cur = conn.cursor()
            cur.execute("DELETE FROM ipo_predictions")
            conn.commit()
            conn.close()
            return {"status": "success", "message": "Dashboard cleared (no active IPOs)"}

        df.to_sql("ipo_predictions", conn, if_exists="replace", index=False)
        conn.close()
        
        return {"status": "success", "rows_updated": len(df)}
    
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/upload_scorecard")
async def upload_scorecard(request: Request):
    try:
        data = await request.json()
        df = pd.DataFrame(data)
        
        if df.empty:
            return {"message": "No data received"}

        conn = sqlite3.connect(DB_PATH)
        df.to_sql("ipo_scorecard", conn, if_exists="replace", index=False)
        conn.close()
        
        return {"status": "success", "rows_updated": len(df)}
    
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/upload_market_meter")
async def upload_market_meter(request: Request):
    try:
        data = await request.json()
        df = pd.DataFrame(data)
        
        if df.empty:
            return {"message": "No data received"}

        conn = sqlite3.connect(DB_PATH)
        df.to_sql("market_meter", conn, if_exists="replace", index=False)
        conn.close()
        
        return {"status": "success", "rows_updated": len(df)}
    
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/upload_gmp_history")
async def upload_gmp_history(request: Request):
    try:
        data = await request.json()
        df = pd.DataFrame(data)

        if df.empty:
            return {"message": "No data received"}

        # Append-only: unlike the other upload_* routes, history rows accumulate over
        # time rather than replacing the table, so the chart keeps its past points.
        conn = sqlite3.connect(DB_PATH)
        df.to_sql("ipo_gmp_history", conn, if_exists="append", index=False)
        conn.close()

        return {"status": "success", "rows_added": len(df)}

    except Exception as e:
        return {"status": "error", "message": str(e)}

# 👇 Sent alerts API endpoints to synchronize and persist push notification history
@app.get("/sent_alerts")
def get_sent_alerts():
    if not os.path.exists(DB_PATH):
        return []
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute("SELECT clean_name, close_date, ipo_name, sent_at FROM sent_alerts")
        rows = [
            {"clean_name": r[0], "close_date": r[1], "ipo_name": r[2], "sent_at": r[3]}
            for r in cur.fetchall()
        ]
        return rows
    except Exception as e:
        return []
    finally:
        conn.close()

@app.post("/record_sent_alert")
async def record_sent_alert(request: Request):
    try:
        data = await request.json()
        clean_name = data.get("clean_name")
        close_date = data.get("close_date")
        ipo_name = data.get("ipo_name", clean_name)
        if not clean_name or not close_date:
            return {"status": "error", "message": "Missing clean_name or close_date"}
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "INSERT OR REPLACE INTO sent_alerts (clean_name, close_date, ipo_name, sent_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (clean_name, close_date, ipo_name)
        )
        conn.commit()
        conn.close()
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/refresh-pipeline")
async def refresh_pipeline(background_tasks: BackgroundTasks):
    def run_p():
        try:
            print("⏳ Manual Refresh Triggered via API...")
            subprocess.run(["python", "run_pipeline.py"], check=True)
            print("✅ Manual Refresh Complete.")
        except Exception as e:
            print(f"❌ Manual Refresh Failed: {e}")

    background_tasks.add_task(run_p)
    return {"status": "success", "message": "Pipeline started in background"}
