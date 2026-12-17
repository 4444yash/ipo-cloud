"""Daily IPO scraper.

investorgain renders its report tables with Next.js and embeds the full row data as
JSON (`initialTableResponse.reportTableData`) in the page. Reading that JSON is far
more robust than reading visible <td> columns by position: on 2026-12-17 the site
dropped the visible GMP column, every positional index shifted by one, and the old
scraper silently stored price as subscription, size as price, lost anchor status, etc.

Fetch order: plain HTTPS (fast, no browser) -> headless Chrome fallback.
The scraper validates the schema and exits non-zero if it no longer recognises the
page, so a future layout change fails loudly instead of corrupting the database.
"""
import html as html_lib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime

import requests

from ipo_core import (
    DB_PATH, configure_stdout, format_day_mon, json_safe_records, name_key,
    normalize_ipo_name, now_ist, parse_day_mon, parse_iso_date, post_json, to_float,
)

configure_stdout()

LIVE_URL = "https://www.investorgain.com/report/ipo-gmp-live/331/"
TRACKER_URL = "https://www.investorgain.com/report/ipo-gmp-performance-tracker/377/"
HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

# Keys we rely on. If the site renames them we stop rather than store garbage.
# GMP ("~gmp_percent_calc") is deliberately optional: SEBI has told regulated entities to stop
# publishing GMP, so it may disappear. Without it the predictor falls back to its no-GMP model.
LIVE_REQUIRED_KEYS = {"~id", "~ipo_name", "Price (₹)", "Sub", "IPO Size",
                      "Lot", "Anchor", "~Srt_Close", "~ipo_status1", "~ipo_category1"}
TRACKER_REQUIRED_KEYS = {"~id", "IPO", "Listing Dt", "Listing Price", "Price"}


class ScrapeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Fetching + JSON extraction
# ---------------------------------------------------------------------------

def _fetch_http(url, attempts=3):
    last = None
    for i in range(attempts):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=30)
            if resp.status_code == 200 and "reportTableData" in resp.text:
                return resp.text
            last = f"HTTP {resp.status_code}, {len(resp.text)} bytes"
        except Exception as e:
            last = str(e)
        time.sleep(2 * (i + 1))
    print(f"[WARN] Plain HTTP fetch failed for {url}: {last}")
    return None


def _fetch_selenium(url):
    print("[*] Falling back to headless Chrome...")
    import os
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    opts = Options()
    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--window-size=1920,1080", f"user-agent={HTTP_HEADERS['User-Agent']}"):
        opts.add_argument(arg)
    if os.getenv("CHROME_BIN"):
        opts.binary_location = os.getenv("CHROME_BIN")
    service = Service(executable_path=os.getenv("CHROMEDRIVER_PATH")) if os.getenv("CHROMEDRIVER_PATH") else None
    driver = webdriver.Chrome(service=service, options=opts) if service else webdriver.Chrome(options=opts)
    try:
        driver.get(url)
        for _ in range(20):
            if "reportTableData" in driver.page_source:
                break
            time.sleep(1)
        return driver.page_source
    finally:
        driver.quit()


def fetch_html(url):
    html = _fetch_http(url)
    if html is None:
        try:
            html = _fetch_selenium(url)
        except Exception as e:
            raise ScrapeError(f"Could not fetch {url} via HTTP or Chrome: {e}")
    return html


_FLIGHT_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')


def extract_table_records(html):
    """Pull `reportTableData` (list of row dicts) out of the Next.js flight payload."""
    chunks = _FLIGHT_RE.findall(html)
    flight = "".join(json.loads(c) for c in chunks) if chunks else html
    marker = '"reportTableData":'
    k = flight.find(marker)
    if k < 0:
        raise ScrapeError("reportTableData not found in page - investorgain layout changed again")
    records, _ = json.JSONDecoder().raw_decode(flight[k + len(marker):].lstrip())
    if not isinstance(records, list):
        raise ScrapeError("reportTableData is not a list")
    return records


def check_schema(records, required, label):
    if not records:
        raise ScrapeError(f"{label}: page returned 0 rows")
    missing = required - set(records[0].keys())
    if missing:
        raise ScrapeError(f"{label}: expected keys missing {sorted(missing)}; "
                          f"keys now present: {sorted(records[0].keys())}")


def strip_html(text):
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _anchor_flag(cell):
    cell = html_lib.unescape(str(cell or ""))
    if "✅" in cell or "&#9989;" in cell:
        return 1
    if "❌" in cell or "&#10060;" in cell:
        return 0
    return None


def _price(cell):
    """Issue price; for a band like '95 - 100' the upper end is the cut-off price."""
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", strip_html(cell).replace(",", ""))]
    return max(nums) if nums else None


# ---------------------------------------------------------------------------
# Row parsing
# ---------------------------------------------------------------------------

def parse_live_record(r):
    ig_id = int(r["~id"])
    name_text = strip_html(r.get("Name", ""))
    name = (r.get("~ipo_name") or "").strip() or normalize_ipo_name(name_text)
    category = f"{r.get('~ipo_category1', '')} {r.get('~IPO_Category', '')}".upper()
    is_sme = "SME" in category or " SME" in name_text.upper()

    price = _price(r.get("Price (₹)"))
    gmp_pct = to_float(r.get("~gmp_percent_calc"))
    gmp = round(gmp_pct * price / 100.0, 2) if (gmp_pct is not None and price) else None

    status = str(r.get("~ipo_status1") or "").upper()
    lp_match = re.search(r"L@\s*(\d+(?:\.\d+)?)", name_text)
    listing_price = float(lp_match.group(1)) if lp_match else None
    is_listed = 1 if (status.startswith("L") or listing_price) else 0

    open_dt = parse_iso_date(r.get("~Srt_Open"))
    close_dt = parse_iso_date(r.get("~Srt_Close"))
    listing_dt = parse_iso_date(r.get("~Str_Listing"))

    return {
        "ig_id": ig_id,
        "ipo_name": name,
        "gmp": gmp,
        "gmp_pct": round(gmp_pct, 2) if gmp_pct is not None else None,
        "max_gmp": to_float(r.get("~max_gmp1")),
        "subscription_x": to_float(strip_html(r.get("Sub"))),
        "ipo_price": price or 0.0,
        "ipo_size_cr": to_float(strip_html(r.get("IPO Size"))),
        "lot_size": int(to_float(strip_html(r.get("Lot"))) or 0),
        "has_anchor": _anchor_flag(r.get("Anchor")),
        "listing_price": listing_price,
        "is_listed": is_listed,
        "ig_status": status,
        "ipo_type": "SME" if is_sme else "Mainboard",
        "open_dt": open_dt.isoformat() if open_dt else None,
        "close_dt": close_dt.isoformat() if close_dt else None,
        "listing_dt": listing_dt.isoformat() if listing_dt else None,
        # Legacy 'DD-Mon' strings kept for the dashboard / older code paths
        "open_date": format_day_mon(open_dt) or strip_html(r.get("Open")),
        "close_date": format_day_mon(close_dt) or strip_html(r.get("Close")),
        "listing_date": format_day_mon(listing_dt) or strip_html(r.get("Listing")),
    }


def parse_tracker_record(r):
    name_html = re.sub(r'<span class="badge[^"]*"[^>]*>.*?</span>', "", str(r.get("IPO", "")))
    name = strip_html(name_html)
    listing_dt = None
    raw_ld = strip_html(r.get("Listing Dt"))
    for fmt in ("%d-%b-%y", "%d-%b-%Y"):
        try:
            listing_dt = datetime.strptime(raw_ld, fmt).date()
            break
        except ValueError:
            pass
    symbol_parts = [p.strip() for p in strip_html(r.get("Symbol")).split(",") if p.strip()]
    nse_symbol = next((p for p in symbol_parts if not p.isdigit()), None)
    return {
        "ig_id": int(r["~id"]),
        "ipo_name": name,
        "ipo_type": "SME" if "SME" in str(r.get("~IPO_Category", "")).upper() else "Mainboard",
        "listing_dt": listing_dt.isoformat() if listing_dt else None,
        "listing_date": format_day_mon(listing_dt),
        "listing_price": to_float(strip_html(r.get("Listing Price"))),
        "listing_day_close": to_float(strip_html(r.get("Listing Day Close"))),
        "ipo_price": to_float(strip_html(r.get("Price"))),
        "subscription_x": to_float(strip_html(r.get("Sub"))),
        "ipo_size_cr": to_float(strip_html(r.get("Size"))),
        "nse_symbol": nse_symbol,
    }


def parse_all(records, parser, label, max_fail_ratio=0.2):
    parsed, failures = [], 0
    for r in records:
        try:
            row = parser(r)
            if row.get("ipo_name"):
                parsed.append(row)
            else:
                failures += 1
        except Exception as e:
            failures += 1
            print(f"[WARN] {label}: could not parse row {r.get('~id')}: {e}")
    if failures > max_fail_ratio * max(len(records), 1):
        raise ScrapeError(f"{label}: {failures}/{len(records)} rows failed to parse")
    return parsed


def blank_gmp_if_withdrawn(rows, min_priced=5):
    """If every priced, unlisted IPO shows 0 / no GMP, the site has stopped publishing it:
    store "unknown" (NULL) rather than a fake 0% premium. Returns True when GMP was withdrawn."""
    open_rows = [r for r in rows if r["ipo_price"] > 0 and not r["is_listed"]]
    if len(open_rows) < min_priced or any(r["gmp_pct"] not in (None, 0) for r in open_rows):
        return False
    for r in rows:
        r["gmp"] = r["gmp_pct"] = None
    print("[WARN] GMP is missing or 0 for every live IPO: treating GMP as unavailable.")
    return True


def sanity_check_live(rows):
    """Catch column-shift style corruption: priced rows must look like plausible IPOs."""
    priced = [r for r in rows if r["ipo_price"] > 0]
    if not priced:
        raise ScrapeError("live: no row has an issue price")
    bad = [r for r in priced if r["lot_size"] <= 0 or r["ipo_price"] > 100000]
    if len(bad) > 0.3 * len(priced):
        raise ScrapeError(f"live: {len(bad)}/{len(priced)} priced rows have implausible lot/price")
    if all(r["has_anchor"] is None for r in rows):
        raise ScrapeError("live: anchor column unreadable for every row")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

NEW_COLUMNS = {
    "listing_price": "REAL", "is_listed": "INTEGER DEFAULT 0", "has_anchor": "INTEGER DEFAULT 0",
    "open_date": "TEXT", "close_date": "TEXT", "ipo_type": "TEXT",
    "ig_id": "INTEGER", "gmp_pct": "REAL", "max_gmp": "REAL", "ig_status": "TEXT",
    "open_dt": "TEXT", "close_dt": "TEXT", "listing_dt": "TEXT",
    "nse_symbol": "TEXT", "listing_day_close": "REAL",
}


def ensure_schema(conn):
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS ipo_raw_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ipo_name TEXT UNIQUE,
        gmp REAL,
        subscription_x REAL,
        ipo_price REAL,
        ipo_size_cr REAL,
        lot_size INTEGER,
        listing_date TEXT,
        scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    cols = {row[1] for row in cur.execute("PRAGMA table_info(ipo_raw_data)")}
    for col, typ in NEW_COLUMNS.items():
        if col not in cols:
            cur.execute(f"ALTER TABLE ipo_raw_data ADD COLUMN {col} {typ}")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_raw_ig_id ON ipo_raw_data(ig_id) WHERE ig_id IS NOT NULL")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS ipo_gmp_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ipo_name TEXT NOT NULL,
        gmp REAL,
        gmp_pct REAL,
        subscription_x REAL,
        ipo_price REAL,
        scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_gmp_history_ipo_name ON ipo_gmp_history(ipo_name)")
    conn.commit()


def find_existing(cur, ig_id, name):
    """Exact matching only: by investorgain id, then exact name, then a unique normalised-name match."""
    row = cur.execute("SELECT id, ipo_name FROM ipo_raw_data WHERE ig_id = ?", (ig_id,)).fetchone()
    if row:
        return row
    row = cur.execute("SELECT id, ipo_name FROM ipo_raw_data WHERE ipo_name = ? AND ig_id IS NULL", (name,)).fetchone()
    if row:
        return row
    key = name_key(name)
    if not key:
        return None
    matches = [r for r in cur.execute("SELECT id, ipo_name FROM ipo_raw_data WHERE ig_id IS NULL")
               if name_key(r[1]) == key]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print(f"[WARN] '{name}' matches {len(matches)} legacy rows; not guessing - inserting new row")
    return None


def _rename(cur, row_id, old_name, new_name):
    if old_name == new_name:
        return old_name
    clash = cur.execute("SELECT 1 FROM ipo_raw_data WHERE ipo_name = ? AND id != ?", (new_name, row_id)).fetchone()
    if clash:
        return old_name
    cur.execute("UPDATE ipo_raw_data SET ipo_name = ? WHERE id = ?", (new_name, row_id))
    cur.execute("UPDATE ipo_gmp_history SET ipo_name = ? WHERE ipo_name = ?", (new_name, old_name))
    return new_name


LIVE_FIELDS = ["gmp", "gmp_pct", "max_gmp", "subscription_x", "ipo_price", "ipo_size_cr", "lot_size",
               "has_anchor", "ig_status", "ipo_type", "open_dt", "close_dt", "listing_dt",
               "open_date", "close_date", "listing_date"]


def upsert_live(conn, rows):
    cur = conn.cursor()
    inserted = updated = history = 0
    for ipo in rows:
        existing = find_existing(cur, ipo["ig_id"], ipo["ipo_name"])
        if existing:
            row_id, old_name = existing
            name = _rename(cur, row_id, old_name, ipo["ipo_name"])
            # GMP is written as scraped - including a genuine 0. (The old code kept the previous
            # non-zero GMP whenever the new value was 0, so a premium that collapsed stayed "positive".)
            sets = ", ".join(f"{f} = ?" for f in LIVE_FIELDS)
            cur.execute(
                f"UPDATE ipo_raw_data SET {sets}, ig_id = ?, "
                f"listing_price = COALESCE(?, listing_price), is_listed = MAX(COALESCE(is_listed,0), ?), "
                f"scraped_at = CURRENT_TIMESTAMP WHERE id = ?",
                [ipo[f] for f in LIVE_FIELDS] + [ipo["ig_id"], ipo["listing_price"], ipo["is_listed"], row_id])
            ipo["ipo_name"] = name
            updated += 1
        else:
            cols = ["ipo_name", "ig_id", "listing_price", "is_listed"] + LIVE_FIELDS
            cur.execute(
                f"INSERT INTO ipo_raw_data ({', '.join(cols)}, scraped_at) "
                f"VALUES ({', '.join('?' for _ in cols)}, CURRENT_TIMESTAMP)",
                [ipo[c] for c in cols])
            inserted += 1

        # Recorded even without GMP: the subscription trail is what the no-GMP model and the
        # point-in-time scorecard use.
        if not ipo["is_listed"] and ipo["ipo_price"] > 0 and (ipo["gmp"] is not None or ipo["subscription_x"] is not None):
            cur.execute(
                "INSERT INTO ipo_gmp_history (ipo_name, gmp, gmp_pct, subscription_x, ipo_price, scraped_at) "
                "VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
                (ipo["ipo_name"], ipo["gmp"], ipo["gmp_pct"], ipo["subscription_x"], ipo["ipo_price"]))
            history += 1
    conn.commit()
    print(f"[OK] Live IPOs: {updated} updated, {inserted} new, {history} GMP history points.")


def update_from_tracker(conn, rows):
    """The performance tracker is the authority for listed IPOs (listing price, final subscription)."""
    cur = conn.cursor()
    updated = corrected = 0
    for t in rows:
        if not t["listing_price"]:
            continue
        existing = find_existing(cur, t["ig_id"], t["ipo_name"])
        if not existing:
            continue
        row_id = existing[0]
        old = cur.execute("SELECT listing_price, ipo_price, is_listed FROM ipo_raw_data WHERE id = ?",
                          (row_id,)).fetchone()
        old_lp = old[0]
        if old_lp and abs(old_lp - t["listing_price"]) > 0.005 * t["listing_price"]:
            corrected += 1
            print(f"    -> Corrected listing price for '{existing[1]}': {old_lp} -> {t['listing_price']}")
        cur.execute("""
            UPDATE ipo_raw_data SET
                ig_id = ?, is_listed = 1, listing_price = ?,
                listing_dt = COALESCE(?, listing_dt), listing_date = COALESCE(NULLIF(?, ''), listing_date),
                listing_day_close = COALESCE(?, listing_day_close), nse_symbol = COALESCE(?, nse_symbol),
                ipo_price = COALESCE(?, ipo_price), subscription_x = COALESCE(?, subscription_x),
                ipo_size_cr = COALESCE(?, ipo_size_cr), ipo_type = COALESCE(ipo_type, ?)
            WHERE id = ?""",
            (t["ig_id"], t["listing_price"], t["listing_dt"], t["listing_date"], t["listing_day_close"],
             t["nse_symbol"], t["ipo_price"], t["subscription_x"], t["ipo_size_cr"], t["ipo_type"], row_id))
        if not old[2] or old_lp != t["listing_price"]:
            updated += 1
    conn.commit()
    print(f"[OK] Tracker: {updated} listed IPOs updated ({corrected} listing-price corrections).")


LAYOUT_CHANGE_DAY = "2026-12-17"


def purge_layout_change_artifacts(conn):
    """Delete GMP-history points written by the pre-fix scraper after investorgain's 2026-12-17
    layout change. Signature: GMP read as 0 and 'price' (really the issue size) not matching the
    re-scraped issue price. Idempotent; safe to remove once the history has been cleaned."""
    cur = conn.execute("""
        DELETE FROM ipo_gmp_history
        WHERE scraped_at >= ? AND COALESCE(gmp, 0) = 0
          AND EXISTS (SELECT 1 FROM ipo_raw_data r WHERE r.ipo_name = ipo_gmp_history.ipo_name
                      AND r.ig_id IS NOT NULL AND ABS(COALESCE(r.ipo_price, 0) - COALESCE(ipo_gmp_history.ipo_price, 0)) > 0.01)
    """, (LAYOUT_CHANGE_DAY,))
    conn.commit()
    if cur.rowcount:
        print(f"[OK] Purged {cur.rowcount} corrupted GMP-history points from the {LAYOUT_CHANGE_DAY} layout change.")


def dedupe_legacy_rows(conn):
    """Old name-keyed rows ('X BSE SME', 'X BSE SME CAllotted') duplicate the id-keyed row 'X'.
    Fold them into the canonical row so the scorecard and training data count each IPO once."""
    cur = conn.cursor()
    canonical = {}
    for row_id, name in cur.execute("SELECT id, ipo_name FROM ipo_raw_data WHERE ig_id IS NOT NULL"):
        canonical.setdefault(name_key(name), name)
    removed = 0
    for row_id, name in cur.execute("SELECT id, ipo_name FROM ipo_raw_data WHERE ig_id IS NULL").fetchall():
        target = canonical.get(name_key(name))
        if not target:
            continue
        has_hist = cur.execute("SELECT 1 FROM ipo_gmp_history WHERE ipo_name = ? LIMIT 1", (target,)).fetchone()
        if not has_hist:
            cur.execute("UPDATE ipo_gmp_history SET ipo_name = ? WHERE ipo_name = ?", (target, name))
        else:
            cur.execute("DELETE FROM ipo_gmp_history WHERE ipo_name = ?", (name,))
        cur.execute("DELETE FROM ipo_raw_data WHERE id = ?", (row_id,))
        removed += 1
    conn.commit()
    if removed:
        print(f"[OK] Merged {removed} duplicate legacy rows into their canonical IPO.")


def auto_mark_listed_by_date(conn):
    """Safety net for IPOs that dropped off both pages: listing date (or close+8d) in the past."""
    cur = conn.cursor()
    today = now_ist().date()
    marked = 0
    for row_id, name, ldt, ld, cdt, cd, scraped in cur.execute(
            "SELECT id, ipo_name, listing_dt, listing_date, close_dt, close_date, scraped_at "
            "FROM ipo_raw_data WHERE COALESCE(is_listed,0) = 0").fetchall():
        ref = parse_iso_date(scraped) or today
        listing = parse_iso_date(ldt) or parse_day_mon(ld, ref)
        close = parse_iso_date(cdt) or parse_day_mon(cd, ref)
        if (listing and (today - listing).days >= 1) or (not listing and close and (today - close).days >= 8):
            cur.execute("UPDATE ipo_raw_data SET is_listed = 1 WHERE id = ?", (row_id,))
            marked += 1
            print(f"    -> Auto-marked '{name}' as listed (listing={listing}, close={close})")
    conn.commit()
    print(f"[OK] Auto-listed {marked} IPOs by date.")


def push_gmp_history(conn, live_rows):
    """Send the full GMP history of every currently-live IPO. The server replaces those IPOs'
    history wholesale, so the web copy self-heals instead of accumulating bad/duplicate points."""
    names = sorted({r["ipo_name"] for r in live_rows if not r["is_listed"]})
    if not names:
        return
    q = f"SELECT ipo_name, gmp, gmp_pct, subscription_x, ipo_price, scraped_at FROM ipo_gmp_history " \
        f"WHERE ipo_name IN ({','.join('?' for _ in names)}) ORDER BY scraped_at"
    cur = conn.execute(q, names)
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if post_json("upload_gmp_history", {"ipo_names": names, "rows": json_safe_records(rows)}):
        print(f"[OK] Synced GMP history for {len(names)} live IPOs ({len(rows)} points).")


def scrape():
    print(f"[*] Fetching live IPO table: {LIVE_URL}")
    live_raw = extract_table_records(fetch_html(LIVE_URL))
    check_schema(live_raw, LIVE_REQUIRED_KEYS, "live")
    live = parse_all(live_raw, parse_live_record, "live")
    sanity_check_live(live)
    blank_gmp_if_withdrawn(live)
    listed = sum(r["is_listed"] for r in live)
    anchors = sum(1 for r in live if r["has_anchor"])
    print(f"[*] Parsed {len(live)} IPOs ({listed} listed, {anchors} with anchor book).")

    print(f"[*] Fetching performance tracker: {TRACKER_URL}")
    tracker = []
    try:
        tracker_raw = extract_table_records(fetch_html(TRACKER_URL))
        check_schema(tracker_raw, TRACKER_REQUIRED_KEYS, "tracker")
        tracker = parse_all(tracker_raw, parse_tracker_record, "tracker")
        print(f"[*] Parsed {len(tracker)} tracker rows.")
    except ScrapeError as e:
        print(f"[WARN] Tracker unavailable, relying on live page + date safety net: {e}")
    return live, tracker


def main():
    try:
        live, tracker = scrape()
    except ScrapeError as e:
        print(f"[ERR] {e}")
        return 1
    conn = sqlite3.connect(DB_PATH)
    try:
        ensure_schema(conn)
        upsert_live(conn, live)
        if tracker:
            update_from_tracker(conn, tracker)
        dedupe_legacy_rows(conn)
        purge_layout_change_artifacts(conn)
        auto_mark_listed_by_date(conn)
        push_gmp_history(conn, live)
    finally:
        conn.close()
    print(f"[*] Scrape complete at {now_ist():%Y-%m-%d %H:%M} IST.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
