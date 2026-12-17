"""Train the IPO "no loss at listing" models from the project's own database.

    python train_model.py            # evaluate + save model/ipo_model.joblib
    python train_model.py --dry-run  # evaluate only

Two models are trained and shipped together:
  * with_gmp: GMP %, subscription, size, anchor, SME
  * no_gmp:   the same without GMP, used for any IPO whose GMP is not available
              (SEBI has told regulated entities to stop publishing GMP)

Evaluation is walk-forward (each IPO scored by a model trained only on IPOs that listed
before it), on point-in-time features where GMP history exists. The decision rule is also
checked on the most recent half of the data, which nothing was tuned on. The model is only
saved if it beats the "rank by GMP % alone" baseline, so a regression can't ship silently.
"""
import json
import os
import sqlite3
import sys
from datetime import datetime

import joblib
import numpy as np
from sklearn.metrics import brier_score_loss, roc_auc_score

from ipo_core import DB_PATH, MODEL_PATH, configure_stdout
from ipo_model import (FEATURES_NO_GMP, FEATURES_WITH_GMP, build_features, decide, is_sme_type, listed_dataset,
                       make_estimator, outcome_breakdown, walk_forward_proba, wilson_interval)

configure_stdout()


def rule_stats(gains):
    n = int(len(gains))
    ok = int((gains >= 0).sum())
    lo, hi = wilson_interval(ok, n)
    b = outcome_breakdown(gains)
    return {
        "picks": n,
        "positive_pct": b["positive_pct"], "flat_pct": b["flat_pct"], "loss_pct": b["loss_pct"],
        "no_loss_rate": round(ok / n, 3) if n else None,
        "no_loss_ci95": [round(lo, 3), round(hi, 3)] if n else None,
        "avg_gain_pct": round(float(gains.mean()), 2) if n else None,
        "worst_gain_pct": round(float(gains.min()), 2) if n else None,
    }


def evaluate(df):
    proba = walk_forward_proba(df)
    m = ~np.isnan(proba)
    t, p = df[m].reset_index(drop=True), proba[m]
    pit = t["is_point_in_time"].values == 1
    report = {
        "n_train_total": int(len(df)),
        "n_eval": int(m.sum()),
        "target": "listing price >= issue price (no loss)",
        "base_no_loss_rate": round(float(t["target"].mean()), 3),
        "auc_model": round(float(roc_auc_score(t["target"], p)), 3),
        "auc_gmp_only": round(float(roc_auc_score(t["target"], t["gmp_pct_model"])), 3),
        "brier": round(float(brier_score_loss(t["target"], p)), 3),
    }
    if pit.sum() >= 30 and len(set(t["target"][pit])) == 2:
        report["auc_model_point_in_time"] = round(float(roc_auc_score(t["target"][pit], p[pit])), 3)
        report["auc_gmp_only_point_in_time"] = round(float(roc_auc_score(t["target"][pit], t["gmp_pct_model"][pit])), 3)

    invest = decide(t["gmp_pct_model"], t["has_anchor"], p, t["sub_model"], t["ipo_type"]) == 1
    gains = t["actual_gain_pct"]
    sme = is_sme_type(t["ipo_type"])
    months = max((t["listing_day"].max() - t["listing_day"].min()).days / 30.4, 1)
    report["all_ipos_mainboard"] = rule_stats(gains[~sme])
    report["all_ipos_sme"] = rule_stats(gains[sme])
    report["rule_all"] = {**rule_stats(gains[invest]), "picks_per_month": round(invest.sum() / months, 1)}
    report["rule_mainboard"] = {**rule_stats(gains[invest & ~sme]),
                                "picks_per_month": round((invest & ~sme).sum() / months, 1)}
    report["rule_sme"] = {**rule_stats(gains[invest & sme]), "picks_per_month": round((invest & sme).sum() / months, 1)}
    report["rule_point_in_time"] = rule_stats(gains[invest & pit])
    half = len(t) // 2
    later = np.arange(len(t)) >= half
    report["rule_later_half"] = rule_stats(gains[invest & later])

    # Same rule if GMP were never available again: only the subscription route remains.
    no_gmp = decide([np.nan] * len(t), t["has_anchor"], p, t["sub_model"], t["ipo_type"]) == 1
    report["rule_without_gmp"] = rule_stats(gains[no_gmp])
    return report


def fit(df, cols):
    X = build_features(df, "gmp_pct_model", "sub_model")
    est = make_estimator().fit(X[cols], df["target"])
    return est, dict(zip(cols, np.round(est[-1].coef_[0], 3).tolist()))


def main():
    dry = "--dry-run" in sys.argv
    conn = sqlite3.connect(DB_PATH)
    df = listed_dataset(conn)
    conn.close()
    if len(df) < 80:
        print(f"❌ Only {len(df)} labelled IPOs; need at least 80 to train.")
        return 1
    print(f"📚 {len(df)} listed IPOs ({df['is_point_in_time'].sum()} with point-in-time GMP), "
          f"{df['listing_day'].min()} .. {df['listing_day'].max()}")

    report = evaluate(df)
    for k, v in report.items():
        print(f"   {k:28s} {v}")

    if report["auc_model"] <= report["auc_gmp_only"]:
        print("❌ Model does not beat GMP-only ranking; not saving.")
        return 1

    with_gmp, coef_with = fit(df, FEATURES_WITH_GMP)
    no_gmp, coef_without = fit(df, FEATURES_NO_GMP)
    print(f"   coefficients with GMP       {coef_with}")
    print(f"   coefficients without GMP    {coef_without}")
    if dry:
        print("Dry run: model not saved.")
        return 0

    version = datetime.utcnow().strftime("nl-%Y%m%d")
    os.makedirs(os.path.dirname(MODEL_PATH) or ".", exist_ok=True)
    joblib.dump({"models": {"with_gmp": with_gmp, "no_gmp": no_gmp}, "target": "no_loss",
                 "version": version, "trained_at": datetime.utcnow().isoformat() + "Z", "metrics": report},
                MODEL_PATH)
    with open(os.path.splitext(MODEL_PATH)[0] + "_metrics.json", "w") as f:
        json.dump({"version": version, "coefficients_with_gmp": coef_with,
                   "coefficients_without_gmp": coef_without, **report}, f, indent=2, default=str)
    print(f"✅ Saved {MODEL_PATH} ({version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
