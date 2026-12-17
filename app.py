"""IPO Predictor web service.

Read endpoints are public. Every endpoint that writes data requires the pipeline's shared
secret in the `X-Pipeline-Token` header (env PIPELINE_TOKEN); admin endpoints require
`X-Admin-Pass` (env ADMIN_PASS). If a secret is not configured, the endpoints it guards
are disabled rather than left open.

Environment:
  PIPELINE_TOKEN   shared secret for /upload_* , /record_sent_alert, /sent_alerts
  ADMIN_PASS       admin secret for /admin/vip-keys (no default)
  PAYWALL_ENABLED  "true" to redact model output for non-VIP visitors (default: false)
  UPI_ID           shown on the paywall banner when the paywall is enabled
  IPO_DB_PATH      SQLite path (default data/ipo_ml_withsme.db)
"""
import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import closing

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

DB_PATH = os.getenv("IPO_DB_PATH", "data/ipo_ml_withsme.db")
MAX_ROWS = 2000

app = FastAPI(title="IPO Predictor", docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory="templates")

# ---------------------------------------------------------------------------
# Fixed schemas for the tables the pipeline publishes. Uploaded rows are reduced to
# these columns and coerced to these types, so a request can't reshape the database.
# ---------------------------------------------------------------------------
REAL, INT, TEXT = "REAL", "INTEGER", "TEXT"
SCHEMAS = {
    "ipo_predictions": {
        "ipo_name": TEXT, "ig_id": INT, "gmp": REAL, "gmp_pct": REAL, "max_gmp": REAL,
        "subscription_x": REAL, "ipo_price": REAL, "ipo_size_cr": REAL, "lot_size": INT,
        "has_anchor": INT, "ipo_type": TEXT, "ig_status": TEXT, "status": TEXT,
        "open_date": TEXT, "close_date": TEXT, "listing_date": TEXT,
        "open_dt": TEXT, "close_dt": TEXT, "listing_dt": TEXT,
        "predicted_probability": REAL, "final_decision": INT, "decision_label": TEXT,
        "decision_reason": TEXT, "predicted_at": TEXT, "model_version": TEXT,
    },
    "ipo_scorecard": {
        "ipo_name": TEXT, "ig_id": INT, "ipo_type": TEXT, "listing_date": TEXT, "ipo_price": REAL,
        "listing_price": REAL, "gmp_pct": REAL, "has_anchor": INT, "predicted_probability": REAL,
        "decision_label": TEXT, "actual_gain_pct": REAL, "actual_outcome": TEXT, "was_correct": INT,
        "outcome_label": TEXT, "source": TEXT, "is_point_in_time": INT, "model_accuracy": REAL,
        "graded_ipos": INT, "live_calls": INT, "invest_calls": INT, "invest_win_rate": REAL,
        "invest_loss_rate": REAL, "invest_avg_gain": REAL, "all_ipos_avg_gain": REAL, "missed_gains": INT,
        "invest_no_loss_rate": REAL, "invest_no_loss_ci_low": REAL, "invest_no_loss_ci_high": REAL,
        "invest_worst_loss": REAL, "invest_picks_per_month": REAL, "skip_avoided_losses": INT,
        "invest_positive_rate": REAL, "invest_flat_rate": REAL,
        "mb_invest_calls": INT, "mb_no_loss_rate": REAL, "mb_positive_rate": REAL, "mb_flat_rate": REAL,
        "mb_loss_rate": REAL, "sme_invest_calls": INT, "sme_no_loss_rate": REAL, "sme_positive_rate": REAL,
        "sme_flat_rate": REAL, "sme_loss_rate": REAL,
    },
    "market_meter": {
        "score": INT, "mood_label": TEXT, "color": TEXT, "nifty_price": REAL,
        "nifty_change_pct": REAL, "vix_value": REAL, "updated_at": TEXT,
    },
}
HISTORY_COLUMNS = {"ipo_name": TEXT, "gmp": REAL, "gmp_pct": REAL, "subscription_x": REAL,
                   "ipo_price": REAL, "scraped_at": TEXT}


def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _create_table(conn, table, schema):
    cols = ", ".join(f'"{c}" {t}' for c, t in schema.items())
    conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({cols})")


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as conn:
        for table, schema in SCHEMAS.items():
            existing = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            if existing and existing != list(schema):
                # These are caches fully re-published every pipeline run; rebuild on schema change.
                conn.execute(f"DROP TABLE {table}")
            _create_table(conn, table, schema)
        conn.execute("""CREATE TABLE IF NOT EXISTS vip_keys (
            key TEXT PRIMARY KEY, notes TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        vip_cols = [r[1] for r in conn.execute("PRAGMA table_info(vip_keys)")]
        if "expires_at" not in vip_cols:
            conn.execute("ALTER TABLE vip_keys ADD COLUMN expires_at TEXT")
        # Migrate any plaintext keys to hashes (the 'key' column now stores sha256:<hex>)
        for (k,) in conn.execute("SELECT key FROM vip_keys WHERE key NOT LIKE 'sha256:%'").fetchall():
            conn.execute("UPDATE OR IGNORE vip_keys SET key = ? WHERE key = ?", (hash_key(k), k))
        conn.execute("""CREATE TABLE IF NOT EXISTS sent_alerts (
            clean_name TEXT NOT NULL, close_date TEXT NOT NULL, ipo_name TEXT,
            sent_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (clean_name, close_date))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS ipo_gmp_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ipo_name TEXT NOT NULL, gmp REAL, gmp_pct REAL,
            subscription_x REAL, ipo_price REAL, scraped_at TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_gmp_history_ipo_name ON ipo_gmp_history(ipo_name)")
        conn.commit()


def hash_key(key):
    return "sha256:" + hashlib.sha256(key.strip().encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def _check_secret(env_name, supplied):
    expected = os.getenv(env_name, "")
    if not expected:
        raise HTTPException(503, f"{env_name} is not configured on the server")
    if not supplied or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "Unauthorized")


def require_pipeline(x_pipeline_token: str = Header(None)):
    _check_secret("PIPELINE_TOKEN", x_pipeline_token)


def require_admin(x_admin_pass: str = Header(None)):
    _check_secret("ADMIN_PASS", x_admin_pass)


def paywall_enabled():
    return os.getenv("PAYWALL_ENABLED", "false").lower() in ("1", "true", "yes")


def check_vip_key(key):
    if not key or len(key) > 200:
        return False
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT 1 FROM vip_keys WHERE key = ? AND (expires_at IS NULL OR expires_at > datetime('now'))",
            (hash_key(key),)).fetchone()
    return row is not None


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


init_db()


# ---------------------------------------------------------------------------
# Upload helpers
# ---------------------------------------------------------------------------

def _coerce(value, typ):
    if value is None or value == "":
        return None
    try:
        if typ == REAL:
            return float(value)
        if typ == INT:
            return int(float(value))
        return str(value)[:500]
    except (TypeError, ValueError):
        return None


def _clean_rows(data, schema):
    if not isinstance(data, list) or len(data) > MAX_ROWS or not all(isinstance(r, dict) for r in data):
        raise HTTPException(422, f"Expected a JSON array of at most {MAX_ROWS} objects")
    return [tuple(_coerce(r.get(c), t) for c, t in schema.items()) for r in data]


def _replace_table(table, rows):
    schema = SCHEMAS[table]
    cols = ", ".join(f'"{c}"' for c in schema)
    with closing(db()) as conn:
        with conn:  # one transaction: readers never see a half-written table
            conn.execute(f"DELETE FROM {table}")
            conn.executemany(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' for _ in schema)})", rows)


def _rows(sql, params=()):
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ---------------------------------------------------------------------------
# Public pages & read API
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {
        "request": request,
        "upi_id": os.getenv("UPI_ID", ""),
        "paywall_enabled": paywall_enabled(),
    })


@app.get("/today")
def today_predictions(key: str = None):
    rows = _rows("SELECT * FROM ipo_predictions ORDER BY predicted_probability DESC")
    if paywall_enabled() and rows and not check_vip_key(key):
        for r in rows:
            r.update(decision_label="LOCKED", predicted_probability=None, final_decision=None, decision_reason=None)
    return rows


@app.get("/scorecard_data")
def scorecard_data():
    return _rows("SELECT * FROM ipo_scorecard")


@app.get("/market_meter_data")
def market_meter_data():
    return _rows("SELECT * FROM market_meter")


@app.get("/gmp_history")
def gmp_history(ipo_name: str):
    return _rows("SELECT gmp, gmp_pct, subscription_x, ipo_price, scraped_at FROM ipo_gmp_history "
                 "WHERE ipo_name = ? ORDER BY scraped_at ASC", (ipo_name[:200],))


@app.get("/status")
def status():
    """Data freshness, for the dashboard's staleness banner and uptime monitors."""
    pred = _rows("SELECT MAX(predicted_at) AS t, COUNT(*) AS n, MAX(model_version) AS v FROM ipo_predictions")[0]
    meter = _rows("SELECT MAX(updated_at) AS t FROM market_meter")[0]
    return {"predictions_updated_at": pred["t"], "live_ipos": pred["n"], "model_version": pred["v"],
            "market_meter_updated_at": meter["t"], "paywall_enabled": paywall_enabled()}


@app.get("/health")
def health():
    return {"ok": True}


# ---------------------------------------------------------------------------
# Pipeline write API (token protected)
# ---------------------------------------------------------------------------

@app.post("/upload_predictions", dependencies=[Depends(require_pipeline)])
async def upload_predictions(request: Request):
    rows = _clean_rows(await request.json(), SCHEMAS["ipo_predictions"])
    _replace_table("ipo_predictions", rows)
    return {"status": "success", "rows_updated": len(rows)}


@app.post("/upload_scorecard", dependencies=[Depends(require_pipeline)])
async def upload_scorecard(request: Request):
    rows = _clean_rows(await request.json(), SCHEMAS["ipo_scorecard"])
    if not rows:
        raise HTTPException(422, "Empty scorecard")
    _replace_table("ipo_scorecard", rows)
    return {"status": "success", "rows_updated": len(rows)}


@app.post("/upload_market_meter", dependencies=[Depends(require_pipeline)])
async def upload_market_meter(request: Request):
    rows = _clean_rows(await request.json(), SCHEMAS["market_meter"])
    if not rows:
        raise HTTPException(422, "Empty market meter")
    _replace_table("market_meter", rows)
    return {"status": "success", "rows_updated": len(rows)}


@app.post("/upload_gmp_history", dependencies=[Depends(require_pipeline)])
async def upload_gmp_history(request: Request):
    """Body: {"ipo_names": [...], "rows": [...]} - replaces the full history of those IPOs,
    so the web copy self-heals. A bare list is still accepted and appended (legacy)."""
    body = await request.json()
    if isinstance(body, dict):
        names = body.get("ipo_names") or []
        if not isinstance(names, list) or len(names) > 500:
            raise HTTPException(422, "ipo_names must be a list")
        rows = _clean_rows(body.get("rows") or [], HISTORY_COLUMNS)
    else:
        names, rows = [], _clean_rows(body, HISTORY_COLUMNS)
    cols = ", ".join(HISTORY_COLUMNS)
    with closing(db()) as conn:
        with conn:
            if names:
                conn.execute(f"DELETE FROM ipo_gmp_history WHERE ipo_name IN ({','.join('?' for _ in names)})",
                             [str(n) for n in names])
            conn.executemany(f"INSERT INTO ipo_gmp_history ({cols}) VALUES (?, ?, ?, ?, ?, ?)", rows)
    return {"status": "success", "rows_added": len(rows)}


@app.get("/sent_alerts", dependencies=[Depends(require_pipeline)])
def get_sent_alerts():
    return _rows("SELECT clean_name, close_date, ipo_name, sent_at FROM sent_alerts")


@app.post("/record_sent_alert", dependencies=[Depends(require_pipeline)])
async def record_sent_alert(request: Request):
    data = await request.json()
    if not isinstance(data, dict) or not data.get("clean_name") or not data.get("close_date"):
        raise HTTPException(422, "Missing clean_name or close_date")
    with closing(db()) as conn:
        with conn:
            conn.execute("INSERT OR REPLACE INTO sent_alerts (clean_name, close_date, ipo_name, sent_at) "
                         "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                         (str(data["clean_name"])[:200], str(data["close_date"])[:20],
                          str(data.get("ipo_name") or data["clean_name"])[:300]))
    return {"status": "success"}


# ---------------------------------------------------------------------------
# Admin API (X-Admin-Pass header)
# ---------------------------------------------------------------------------

@app.post("/admin/vip-keys", dependencies=[Depends(require_admin)])
async def create_vip_key(request: Request):
    """Body (all optional): {"key": "...", "notes": "...", "days": 30}. Returns the key once;
    only its hash is stored, so it cannot be recovered later."""
    data = await request.json() if (await request.body()) else {}
    key = (data.get("key") or f"VIP-{secrets.token_urlsafe(9)}").strip()
    if len(key) < 8:
        raise HTTPException(422, "Key must be at least 8 characters")
    days = data.get("days")
    expires = None
    if days is not None:
        try:
            expires = f"+{int(days)} days"
        except (TypeError, ValueError):
            raise HTTPException(422, "days must be an integer")
    with closing(db()) as conn:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO vip_keys (key, notes, expires_at) "
                "VALUES (?, ?, CASE WHEN ? IS NULL THEN NULL ELSE datetime('now', ?) END)",
                (hash_key(key), str(data.get("notes") or "")[:300], expires, expires))
    return {"status": "success", "key": key, "expires": f"in {days} days" if expires else "never"}


@app.delete("/admin/vip-keys", dependencies=[Depends(require_admin)])
async def revoke_vip_key(request: Request):
    data = await request.json()
    with closing(db()) as conn:
        with conn:
            n = conn.execute("DELETE FROM vip_keys WHERE key = ?", (hash_key(str(data.get("key", ""))),)).rowcount
    return {"status": "success", "revoked": n}


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse({"status": "error", "error": exc.detail}, status_code=exc.status_code)
