"""Score live IPOs, send closing-day INVEST alerts, publish predictions to the dashboard."""
import os
import sqlite3
import sys
from datetime import datetime, timezone

import pandas as pd

from ipo_core import (
    ALERT_CUTOFF_HOUR, ALERT_CUTOFF_MINUTE, CLOSE_HOUR, DB_PATH, IST, configure_stdout, get_json,
    json_safe_records, normalize_ipo_name, now_ist, parse_day_mon, parse_iso_date, post_json, send_ntfy,
)
from ipo_model import build_features, decide, decision_reason, load_model, predict_proba

configure_stdout()

NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
STALE_AFTER_DAYS = 3  # rows not seen on the live page for this long are not "live"

# Only these columns are published (the server whitelists the same set).
PUBLISHED_COLUMNS = [
    "ipo_name", "ig_id", "gmp", "gmp_pct", "max_gmp", "subscription_x", "ipo_price", "ipo_size_cr",
    "lot_size", "has_anchor", "ipo_type", "ig_status", "status", "open_date", "close_date",
    "listing_date", "open_dt", "close_dt", "listing_dt", "predicted_probability", "final_decision",
    "decision_label", "decision_reason", "predicted_at", "model_version",
]


def load_live_ipos(conn, now):
    df = pd.read_sql("SELECT * FROM ipo_raw_data WHERE COALESCE(is_listed, 0) = 0", conn)
    if df.empty:
        return df
    seen = pd.to_datetime(df["scraped_at"], errors="coerce")
    fresh_after = pd.Timestamp(now.astimezone(timezone.utc).replace(tzinfo=None)) - pd.Timedelta(days=STALE_AFTER_DAYS)
    df = df[seen >= fresh_after]
    df = df[df["listing_price"].isna() | (df["listing_price"] == 0)]
    for col in ["gmp", "subscription_x", "ipo_price", "ipo_size_cr", "has_anchor", "lot_size"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df[df["ipo_price"] > 0].copy()

    today = now.date()
    df["_close"] = [parse_iso_date(c) or parse_day_mon(s, today) for c, s in zip(df["close_dt"], df["close_date"])]
    df["_listing"] = [parse_iso_date(c) or parse_day_mon(s, today) for c, s in zip(df["listing_dt"], df["listing_date"])]
    # Safety net: drop anything whose listing date has passed
    df = df[[not (l and (today - l).days >= 1) for l in df["_listing"]]].copy()
    df["status"] = ["closed" if (c and now > datetime(c.year, c.month, c.day, CLOSE_HOUR, tzinfo=IST)) else "active"
                    for c in df["_close"]]
    df["gmp_pct"] = df["gmp"] / df["ipo_price"] * 100
    return df


def is_alert_window(close_day, now):
    """True on the closing day (weekday) up to 16:30 IST, while retail bids are still accepted."""
    if not close_day or now.weekday() >= 5 or close_day != now.date():
        return False
    cutoff = datetime(close_day.year, close_day.month, close_day.day, ALERT_CUTOFF_HOUR, ALERT_CUTOFF_MINUTE, tzinfo=IST)
    return now <= cutoff


def already_sent_keys(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS sent_alerts (
        clean_name TEXT NOT NULL, close_date TEXT NOT NULL, ipo_name TEXT,
        sent_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (clean_name, close_date))""")
    keys = {(a, b) for a, b in conn.execute("SELECT clean_name, close_date FROM sent_alerts")}
    remote = get_json("sent_alerts")  # sync across ephemeral runners
    if isinstance(remote, list):
        keys |= {(r.get("clean_name"), r.get("close_date")) for r in remote if isinstance(r, dict)}
    return keys


def send_alerts(conn, df, now):
    sent_keys = already_sent_keys(conn)
    sent = skipped_sent = skipped_window = 0
    for _, row in df[df["decision_label"] == "INVEST"].iterrows():
        if row["status"] == "closed":
            continue
        clean_name = normalize_ipo_name(row["ipo_name"])
        close_key = f"{row['_close'].day}-{row['_close'].strftime('%b')}" if row["_close"] else ""
        key = (clean_name, close_key)
        if key in sent_keys:
            skipped_sent += 1
            continue
        if not is_alert_window(row["_close"], now):
            skipped_window += 1
            continue
        lot_value = (row["lot_size"] or 0) * row["ipo_price"]
        gmp_text = f"{row['gmp_pct']:.1f}%" if pd.notna(row["gmp_pct"]) else "not published"
        msg = (f"INVEST: {clean_name}\n"
               f"Why: {row['decision_reason']}\n"
               f"GMP: {gmp_text}  |  Chance of no loss: {row['predicted_probability']:.0%}\n"
               f"Price: ₹{row['ipo_price']:g}  |  1 lot ≈ ₹{lot_value:,.0f}\n"
               f"Subscription: {row['subscription_x'] or 0:.1f}x\n"
               + ("SME IPO - higher risk: big minimum investment, shares can be hard to sell.\n"
                  if str(row["ipo_type"]).upper() == "SME" else "") +
               "Closes today - apply before 4:30 PM IST")
        result = send_ntfy(NTFY_TOPIC, f"INVEST: {clean_name} (closes today)", msg,
                           priority="high", tags="green_circle,moneybag")
        if result is True:
            conn.execute("INSERT OR REPLACE INTO sent_alerts (clean_name, close_date, ipo_name, sent_at) "
                         "VALUES (?, ?, ?, CURRENT_TIMESTAMP)", (clean_name, close_key, row["ipo_name"]))
            conn.commit()
            post_json("record_sent_alert", {"clean_name": clean_name, "close_date": close_key, "ipo_name": row["ipo_name"]})
            sent_keys.add(key)
            sent += 1
            print(f"   -> Alert sent: {clean_name}")
    print(f"🔔 Alerts: {sent} sent, {skipped_sent} already sent, {skipped_window} INVEST not in closing-day window.")


def log_predictions(conn, df, now):
    """Keep each IPO's latest prediction made before its alert cutoff: the call of record
    that the scorecard later grades against the actual listing."""
    conn.execute("""CREATE TABLE IF NOT EXISTS prediction_log (
        ipo_key TEXT PRIMARY KEY, ig_id INTEGER, ipo_name TEXT, close_dt TEXT,
        gmp_pct REAL, subscription_x REAL, has_anchor INTEGER,
        predicted_probability REAL, decision_label TEXT, model_version TEXT, predicted_at TEXT)""")
    n = 0
    for _, r in df.iterrows():
        c = r["_close"]
        if not c:
            continue
        cutoff = datetime(c.year, c.month, c.day, ALERT_CUTOFF_HOUR, ALERT_CUTOFF_MINUTE, tzinfo=IST)
        if now > cutoff:
            continue
        key = f"id:{int(r['ig_id'])}" if pd.notna(r.get("ig_id")) else f"name:{normalize_ipo_name(r['ipo_name'])}"
        conn.execute("INSERT OR REPLACE INTO prediction_log VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            key, int(r["ig_id"]) if pd.notna(r.get("ig_id")) else None, r["ipo_name"], c.isoformat(),
            float(r["gmp_pct"]) if pd.notna(r["gmp_pct"]) else None, float(r["subscription_x"]) if pd.notna(r["subscription_x"]) else None,
            int(r["has_anchor"]) if pd.notna(r["has_anchor"]) else 0, float(r["predicted_probability"]),
            r["decision_label"], r["model_version"], r["predicted_at"]))
        n += 1
    conn.commit()
    print(f"🗂️ Logged {n} pre-cutoff predictions.")


def main():
    try:
        bundle = load_model()
    except Exception as e:
        print(f"❌ {e}")
        return 1
    print(f"✅ Model {bundle['version']} loaded")

    now = now_ist()
    conn = sqlite3.connect(DB_PATH)
    try:
        df = load_live_ipos(conn, now)
        print(f"✅ {len(df)} live IPOs ({(df['status'] == 'closed').sum() if len(df) else 0} closed, awaiting listing)")

        if df.empty:
            print("⚠️ No live IPOs. Clearing dashboard.")
            return 0 if post_json("upload_predictions", []) else 1

        has_gmp = df["gmp_pct"].notna().values
        if not has_gmp.any():
            print("⚠️ No GMP available for any live IPO: using the no-GMP model and the subscription rule.")
        df["predicted_probability"] = predict_proba(bundle, build_features(df), has_gmp)
        args = (df["gmp_pct"], df["has_anchor"], df["predicted_probability"], df["subscription_x"], df["ipo_type"])
        df["final_decision"] = decide(*args)
        df["decision_reason"] = decision_reason(*args)
        df["decision_label"] = df["final_decision"].map({1: "INVEST", 0: "SKIP"})
        df["predicted_at"] = datetime.now(timezone.utc).isoformat()
        df["model_version"] = bundle["version"]

        for _, r in df.sort_values("predicted_probability", ascending=False).iterrows():
            print(f"   {r['decision_label']:6s} p={r['predicted_probability']:.2f} gmp={r['gmp_pct']:6.1f}% "
                  f"anchor={int(r['has_anchor']) if pd.notna(r['has_anchor']) else '?'} {r['status']:6s} {r['ipo_name']}")

        log_predictions(conn, df, now)
        send_alerts(conn, df, now)
    finally:
        conn.close()

    payload = json_safe_records(df[[c for c in PUBLISHED_COLUMNS if c in df.columns]].to_dict(orient="records"))
    print(f"📡 Publishing {len(payload)} predictions...")
    return 0 if post_json("upload_predictions", payload) else 1


if __name__ == "__main__":
    sys.exit(main())
