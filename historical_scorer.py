"""Honest track record of the INVEST/SKIP signal.

Each listed IPO is graded against the call that was (or would have been) made at the
closing-day alert cutoff:
  * source = "live":     the prediction actually logged by ipo_predicition.py before the cutoff
  * source = "backtest": walk-forward model trained only on IPOs that listed earlier, using the
                         GMP/subscription known at the cutoff (or the final values for IPOs that
                         pre-date the GMP history; those are flagged point_in_time = 0)
The goal is protecting money: an INVEST is correct when the IPO did not lose money at listing
(listing price >= issue price). A SKIP is correct when the IPO listed below issue price.
"""
import sqlite3
import sys

import numpy as np
import pandas as pd

from ipo_core import DB_PATH, configure_stdout, json_safe_records, post_json
from ipo_model import decide, is_sme_type, listed_dataset, outcome_breakdown, walk_forward_proba, wilson_interval

configure_stdout()

DASHBOARD_ROWS = 30


def load_logged_calls(conn):
    try:
        return pd.read_sql("SELECT ig_id, ipo_name, predicted_probability AS logged_prob, "
                           "decision_label AS logged_label, gmp_pct AS logged_gmp FROM prediction_log", conn)
    except Exception:
        return pd.DataFrame(columns=["ig_id", "ipo_name", "logged_prob", "logged_label", "logged_gmp"])


def build_scorecard(conn):
    df = listed_dataset(conn)
    if df.empty:
        return df, {}
    df["bt_prob"] = walk_forward_proba(df)
    df["bt_label"] = np.where(decide(df["gmp_pct_model"], df["has_anchor"], df["bt_prob"], df["sub_model"], df["ipo_type"]) == 1,
                              "INVEST", "SKIP")

    logged = load_logged_calls(conn)
    by_id = {int(r.ig_id): r for r in logged.itertuples() if pd.notna(r.ig_id)}
    by_name = {r.ipo_name: r for r in logged.itertuples()}
    src, prob, label, gmp = [], [], [], []
    for r in df.itertuples():
        hit = by_id.get(int(r.ig_id)) if pd.notna(r.ig_id) else None
        hit = hit or by_name.get(r.ipo_name)
        if hit is not None:
            src.append("live"); prob.append(hit.logged_prob); label.append(hit.logged_label); gmp.append(hit.logged_gmp)
        else:
            src.append("backtest"); prob.append(r.bt_prob); label.append(r.bt_label); gmp.append(r.gmp_pct_model)
    df["source"], df["predicted_probability"], df["decision_label"], df["gmp_pct"] = src, prob, label, gmp
    df = df[df["predicted_probability"].notna()].copy()

    gain = df["actual_gain_pct"]
    df["actual_outcome"] = np.select([gain > 0, gain < 0], ["GAIN", "LOSS"], "FLAT")
    invest = df["decision_label"] == "INVEST"
    df["was_correct"] = ((invest & (gain >= 0)) | (~invest & (gain < 0))).astype(int)
    df["outcome_label"] = np.select(
        [invest & (gain > 0), invest & (gain == 0), invest & (gain < 0),
         ~invest & (gain < 0), ~invest & (gain > 10)],
        ["Correct INVEST", "INVEST - no loss (flat)", "Wrong INVEST", "Correct SKIP (avoided loss)", "Missed gain"],
        "SKIP (small gain)")

    inv = df[invest]
    ok = int((inv["actual_gain_pct"] >= 0).sum())
    lo, hi = wilson_interval(ok, len(inv))
    months = max((df["listing_day"].max() - df["listing_day"].min()).days / 30.4, 1)
    sme = is_sme_type(df["ipo_type"])
    allb, mb, sm = (outcome_breakdown(inv["actual_gain_pct"]), outcome_breakdown(gain[invest & ~sme]),
                    outcome_breakdown(gain[invest & sme]))
    summary = {
        "invest_positive_rate": allb["positive_pct"],
        "invest_flat_rate": allb["flat_pct"],
        "mb_invest_calls": mb["picks"], "mb_no_loss_rate": mb["no_loss_pct"],
        "mb_positive_rate": mb["positive_pct"], "mb_flat_rate": mb["flat_pct"], "mb_loss_rate": mb["loss_pct"],
        "sme_invest_calls": sm["picks"], "sme_no_loss_rate": sm["no_loss_pct"],
        "sme_positive_rate": sm["positive_pct"], "sme_flat_rate": sm["flat_pct"], "sme_loss_rate": sm["loss_pct"],
        "invest_no_loss_rate": round(ok / len(inv) * 100, 1) if len(inv) else None,
        "invest_no_loss_ci_low": round(lo * 100, 1) if lo is not None else None,
        "invest_no_loss_ci_high": round(hi * 100, 1) if hi is not None else None,
        "invest_worst_loss": round(float(inv["actual_gain_pct"].min()), 1) if len(inv) else None,
        "invest_picks_per_month": round(len(inv) / months, 1),
        "skip_avoided_losses": int(((~invest) & (gain < 0)).sum()),
        "graded_ipos": int(len(df)),
        "live_calls": int((df["source"] == "live").sum()),
        "invest_calls": int(len(inv)),
        "invest_win_rate": round(float((inv["actual_gain_pct"] > 0).mean() * 100), 1) if len(inv) else None,
        "invest_loss_rate": round(float((inv["actual_gain_pct"] < 0).mean() * 100), 1) if len(inv) else None,
        "invest_avg_gain": round(float(inv["actual_gain_pct"].mean()), 1) if len(inv) else None,
        "all_ipos_avg_gain": round(float(gain.mean()), 1),
        "missed_gains": int(((~invest) & (gain > 10)).sum()),
    }
    return df, summary


def main():
    conn = sqlite3.connect(DB_PATH)
    try:
        df, summary = build_scorecard(conn)
    finally:
        conn.close()
    if df.empty:
        print("⚠️ No listed IPOs to grade.")
        return 0
    for k, v in summary.items():
        print(f"   {k:18s} {v}")

    recent = df.sort_values("listing_day", ascending=False).head(DASHBOARD_ROWS).copy()
    recent["listing_date"] = [d.strftime("%d-%b-%Y") for d in recent["listing_day"]]
    cols = ["ipo_name", "ig_id", "ipo_type", "listing_date", "ipo_price", "listing_price", "gmp_pct",
            "has_anchor", "predicted_probability", "decision_label", "actual_gain_pct", "actual_outcome",
            "was_correct", "outcome_label", "source", "is_point_in_time"]
    rows = recent[cols].to_dict(orient="records")
    for r in rows:
        r.update(summary)
        r["model_accuracy"] = summary["invest_no_loss_rate"]  # headline: INVEST calls that did not lose money
    return 0 if post_json("upload_scorecard", json_safe_records(rows)) else 1


if __name__ == "__main__":
    sys.exit(main())
