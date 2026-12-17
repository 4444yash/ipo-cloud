"""Shared helpers for the IPO pipeline (scraper, predictor, scorer, market meter).

Everything that used to be copy-pasted across scripts lives here so that the
rules (date parsing, name normalisation, API auth, decision thresholds) can only
drift in one place.
"""
import math
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

DB_PATH = os.getenv("IPO_DB_PATH", "data/ipo_ml_withsme.db")
MODEL_PATH = os.getenv("IPO_MODEL_PATH", "model/ipo_model.joblib")

# Retail bidding closes 17:00 IST on the closing day; alerts stop at 16:30 IST.
ALERT_CUTOFF_HOUR, ALERT_CUTOFF_MINUTE = 16, 30
CLOSE_HOUR = 17

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def configure_stdout():
    """Windows consoles choke on emoji unless stdout is UTF-8."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def now_ist():
    return datetime.now(timezone.utc).astimezone(IST)


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

def api_base_url():
    """API_URL historically pointed at .../upload_predictions; accept that or a bare base URL."""
    raw = os.getenv("API_URL", "http://localhost:8000").strip().rstrip("/")
    return re.sub(r"/upload_predictions$", "", raw)


def api_url(endpoint):
    return f"{api_base_url()}/{endpoint.lstrip('/')}"


def pipeline_headers():
    token = os.getenv("PIPELINE_TOKEN", "").strip()
    return {"X-Pipeline-Token": token} if token else {}


def post_json(endpoint, payload, timeout=30):
    """POST JSON to the web service. Returns True on HTTP 200, never raises."""
    import requests
    url = api_url(endpoint)
    try:
        resp = requests.post(url, json=payload, headers=pipeline_headers(), timeout=timeout)
    except Exception as e:
        print(f"❌ Could not reach {url}: {e}")
        return False
    if resp.status_code != 200:
        print(f"❌ {url} returned HTTP {resp.status_code}: {resp.text[:300]}")
        return False
    return True


def get_json(endpoint, timeout=15):
    import requests
    try:
        resp = requests.get(api_url(endpoint), headers=pipeline_headers(), timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
        print(f"⚠️ GET {endpoint} returned HTTP {resp.status_code}")
    except Exception as e:
        print(f"⚠️ GET {endpoint} failed: {e}")
    return None


# ---------------------------------------------------------------------------
# Value cleaning
# ---------------------------------------------------------------------------

def to_float(value):
    """'₹1,234.5 Cr' -> 1234.5, '64.52x' -> 64.52, '-' / '' / None -> None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return float(value)
    text = str(value).replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(m.group(0)) if m else None


def json_safe(value):
    """Convert numpy / pandas scalars and NaN/inf into plain JSON-friendly values."""
    if value is None:
        return None
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def json_safe_records(records):
    return [{k: json_safe(v) for k, v in r.items()} for r in records]


# ---------------------------------------------------------------------------
# Names and dates
# ---------------------------------------------------------------------------

_NAME_SUFFIXES = [" CAllotted", " Allotted", " CT", " BSE SME", " NSE SME", " BSE", " NSE", " SME", " IPO", " InvIT"]


def normalize_ipo_name(name):
    """Strip exchange / status decorations so the same IPO always maps to one key."""
    if not name or not isinstance(name, str):
        return ""
    clean = name.split("\n")[0].strip()
    clean = re.sub(r"L@\s*\d+(\.\d+)?", "", clean)
    clean = re.sub(r"\([^)]*%\)", "", clean)  # "(25.6%)" listing-gain badges, keep "(India)"
    clean = re.sub(r"\s+", " ", clean).strip()
    changed = True
    while changed:
        changed = False
        for s in _NAME_SUFFIXES:
            if clean.endswith(s):
                clean = clean[: -len(s)].strip()
                changed = True
    return clean


def name_key(name):
    """Case/punctuation-insensitive key used only for exact (never fuzzy) matching."""
    return re.sub(r"[^a-z0-9]", "", normalize_ipo_name(name).lower())


def parse_iso_date(text):
    if not text:
        return None
    try:
        return datetime.strptime(str(text).strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_day_mon(text, ref=None):
    """Parse 'DD-Mon' (no year) choosing the year that puts it closest to `ref`.

    Handles Dec/Jan rollovers in both directions and 29-Feb (only valid in leap years).
    """
    if not text:
        return None
    m = re.search(r"(\d{1,2})-([A-Za-z]{3})", str(text))
    if not m:
        return None
    day, month = int(m.group(1)), MONTHS.get(m.group(2).lower())
    if not month:
        return None
    ref = ref or now_ist().date()
    if isinstance(ref, datetime):
        ref = ref.date()
    best = None
    for year in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cand = date(year, month, day)
        except ValueError:
            continue
        if best is None or abs((cand - ref).days) < abs((best - ref).days):
            best = cand
    return best


def resolve_date(iso_value, short_value, ref=None):
    """Prefer the ISO date (has the year); fall back to the 'DD-Mon' string."""
    return parse_iso_date(iso_value) or parse_day_mon(short_value, ref)


def format_day_mon(d):
    return f"{d.day}-{d.strftime('%b')}" if d else ""


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

def send_ntfy(topic, title, message, priority="default", tags=""):
    """Send a push via ntfy. Returns True if sent, False on failure, None in dry-run.

    HTTP headers must be latin-1, so the title is stripped of emoji; the body is UTF-8.
    Set NTFY_TOKEN to publish to an access-controlled topic, NTFY_DISABLED=1 for dry runs.
    """
    if not topic:
        return False
    if os.getenv("NTFY_DISABLED", "").lower() in ("1", "true", "yes"):
        print(f"   [dry-run] ntfy -> {topic}: {title}")
        return None
    import requests
    server = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    headers = {
        "Title": title.encode("latin-1", "ignore").decode("latin-1").strip(),
        "Priority": priority,
        "Content-Type": "text/plain; charset=utf-8",
    }
    if tags:
        headers["Tags"] = tags
    token = os.getenv("NTFY_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        resp = requests.post(f"{server}/{topic}", data=message.encode("utf-8"), headers=headers, timeout=10)
        resp.raise_for_status()
        return True
    except Exception as e:
        print(f"❌ ntfy send failed: {e}")
        return False
