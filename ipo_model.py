"""Model features, decision rule and point-in-time dataset construction.

Shared by train_model.py (training + evaluation), ipo_predicition.py (live signals)
and historical_scorer.py (track record), so the three can never disagree.

Objective: a successful INVEST is one that did NOT lose money at listing
(listing price >= issue price). The rule aims for a high no-loss rate while still
flagging enough IPOs to apply to, since retail allotment is a lottery.
"""
import os

import numpy as np
import pandas as pd

from ipo_core import MODEL_PATH, resolve_date

FEATURES_WITH_GMP = ["gmp_pct", "log_sub", "log_size", "has_anchor", "is_sme"]
FEATURES_NO_GMP = ["log_sub", "log_size", "has_anchor", "is_sme"]
FEATURES = FEATURES_WITH_GMP  # all columns build_features produces

# Decision rule.
# MAINBOARD: INVEST if anchor book, GMP (when known) not negative, and any of:
#   * GMP >= 15%
#   * 5% <= GMP < 15% and model no-loss probability >= 0.70
#   * subscription >= 10x  (official exchange data; keeps working if GMP stops being published)
#   Walk-forward Jun-Dec 2026: 53 picks, 98.1% no loss (87% positive, 11% flat), worst -10%.
# SME (stricter: small companies, large minimum application, thin trading):
#   INVEST only if anchor book AND GMP >= 25% AND subscription >= 10x - both the grey market and
#   real demand must be strong. No GMP published -> never INVEST an SME.
#   Walk-forward: 15 picks, all listed positive, in both the earlier and the later half of the data
#   (the old rule took 37 SME picks: 91.9% no loss, worst -20%).
PROB_THRESHOLD = 0.70
GMP_MIN = 5.0
GMP_AUTO_INVEST = 15.0
SUB_STRONG = 10.0
SME_GMP_MIN = 25.0
SME_SUB_MIN = 10.0

# Alerts fire by 16:30 IST on the closing day = 11:00 UTC; history is stored in UTC.
PIT_CUTOFF_UTC_HOURS = 11


def build_features(df, gmp_col="gmp_pct", sub_col="subscription_x"):
    """Model matrix. Missing subscription (IPO not open yet) counts as 0x demand.
    Missing GMP becomes 0 here, but rows without GMP are scored by the no-GMP model."""
    sub = pd.to_numeric(df[sub_col], errors="coerce").fillna(0).clip(lower=0)
    size = pd.to_numeric(df["ipo_size_cr"], errors="coerce").fillna(0).clip(lower=0)
    return pd.DataFrame({
        "gmp_pct": pd.to_numeric(df[gmp_col], errors="coerce").fillna(0).clip(-50, 200),
        "log_sub": np.log1p(sub),
        "log_size": np.log1p(size),
        "has_anchor": pd.to_numeric(df["has_anchor"], errors="coerce").fillna(0).clip(0, 1),
        "is_sme": (df["ipo_type"].astype(str).str.upper() == "SME").astype(int),
    }, index=df.index)[FEATURES]


def _arr(values, fill=np.nan):
    return np.asarray(pd.to_numeric(pd.Series(list(values)), errors="coerce").fillna(fill), dtype=float)


def is_sme_type(ipo_type):
    return np.array([str(t).strip().upper() == "SME" for t in ipo_type], dtype=bool)


def decide(gmp_pct, has_anchor, prob, subscription, ipo_type):
    """Vectorised decision rule; returns an int array (1 = INVEST). GMP may be NaN (unavailable)."""
    gmp = _arr(gmp_pct)
    anchor = _arr(has_anchor, 0) == 1
    prob = _arr(prob, 0)
    sub = _arr(subscription, 0)
    sme = is_sme_type(ipo_type)
    known = ~np.isnan(gmp)
    g = np.where(known, gmp, -999.0)
    gmp_route = (g >= GMP_AUTO_INVEST) | ((g >= GMP_MIN) & (prob >= PROB_THRESHOLD))
    sub_route = sub >= SUB_STRONG
    veto = known & (gmp < 0)
    mainboard_ok = ~veto & (gmp_route | sub_route)
    sme_ok = (g >= SME_GMP_MIN) & (sub >= SME_SUB_MIN)
    return (anchor & np.where(sme, sme_ok, mainboard_ok)).astype(int)


def decision_reason(gmp_pct, has_anchor, prob, subscription, ipo_type):
    """One plain-language line per IPO explaining the call (shown to users and in alerts)."""
    out = []
    for g, a, p, s, sme in zip(_arr(gmp_pct), _arr(has_anchor, 0), _arr(prob, 0), _arr(subscription, 0),
                               is_sme_type(ipo_type)):
        known = not np.isnan(g)
        if a != 1:
            out.append("No anchor investors - skipped for safety")
        elif known and g < 0:
            out.append(f"Grey market below issue price ({g:.0f}%)")
        elif sme:
            if known and g >= SME_GMP_MIN and s >= SME_SUB_MIN:
                out.append(f"Anchor-backed SME passing the stricter SME bar: premium {g:.0f}% and {s:.0f}x subscribed")
            elif not known:
                out.append(f"SME with no published GMP - skipped (SME needs GMP {SME_GMP_MIN:.0f}%+ and "
                           f"{SME_SUB_MIN:.0f}x+ subscription)")
            else:
                out.append(f"SME bar not met: needs GMP {SME_GMP_MIN:.0f}%+ and {SME_SUB_MIN:.0f}x+ subscription "
                           f"(now {g:.0f}%, {s:.1f}x)")
        elif known and g >= GMP_AUTO_INVEST:
            out.append(f"Anchor-backed, strong grey-market premium ({g:.0f}%)")
        elif s >= SUB_STRONG:
            out.append(f"Anchor-backed, heavily subscribed ({s:.0f}x)")
        elif known and g >= GMP_MIN and p >= PROB_THRESHOLD:
            out.append(f"Anchor-backed, moderate premium ({g:.0f}%) with high model confidence")
        elif not known:
            out.append(f"No GMP published; subscription {s:.1f}x is below {SUB_STRONG:.0f}x")
        else:
            out.append(f"Premium {g:.0f}% and subscription {s:.1f}x are not strong enough yet")
    return out


def make_estimator():
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return make_pipeline(StandardScaler(), LogisticRegression(C=1.0, max_iter=1000))


def load_model(path=MODEL_PATH):
    import joblib
    if not os.path.exists(path):
        raise FileNotFoundError(f"Model file not found: {path} (run: python train_model.py)")
    bundle = joblib.load(path)
    models = bundle.get("models", {})
    if set(models) != {"with_gmp", "no_gmp"} or bundle.get("target") != "no_loss":
        raise ValueError("Model file is from an older version; retrain with: python train_model.py")
    return bundle


def predict_proba(bundle, X, gmp_available):
    """No-loss probability per row: the GMP model where GMP is known, else the no-GMP model."""
    gmp_available = np.asarray(gmp_available, dtype=bool)
    p = bundle["models"]["no_gmp"].predict_proba(X[FEATURES_NO_GMP])[:, 1]
    if gmp_available.any():
        p = p.copy()
        p[gmp_available] = bundle["models"]["with_gmp"].predict_proba(X.loc[gmp_available, FEATURES_WITH_GMP])[:, 1]
    return p


def listed_dataset(conn):
    """Listed IPOs with outcome + point-in-time features.

    gmp_pct_pit / sub_pit: last GMP-history reading at or before the closing-day alert cutoff,
    i.e. what the product actually knew when it had to make the call. Falls back to the final
    pre-listing values for IPOs older than the GMP history.
    """
    df = pd.read_sql(
        "SELECT * FROM ipo_raw_data WHERE is_listed = 1 AND listing_price > 0 "
        "AND ipo_price > 0 AND ipo_price < 10000", conn)  # REIT/InvIT units (Rs 1L+) are not retail IPOs
    if df.empty:
        return df
    ref = pd.to_datetime(df["scraped_at"], errors="coerce")
    df["listing_day"] = [resolve_date(a, b, r.date() if pd.notna(r) else None)
                         for a, b, r in zip(df["listing_dt"], df["listing_date"], ref)]
    df["close_day"] = [resolve_date(a, b, r.date() if pd.notna(r) else None)
                       for a, b, r in zip(df["close_dt"], df["close_date"], ref)]
    df = df[df["listing_day"].notna()].copy()
    df["actual_gain_pct"] = (df["listing_price"] - df["ipo_price"]) / df["ipo_price"] * 100
    df["target"] = (df["actual_gain_pct"] >= 0).astype(int)  # no loss
    df["gmp_pct_final"] = df["gmp"] / df["ipo_price"] * 100

    hist = pd.read_sql("SELECT ipo_name, gmp_pct, subscription_x, scraped_at FROM ipo_gmp_history", conn)
    hist["ts"] = pd.to_datetime(hist["scraped_at"], errors="coerce")
    hist = hist.dropna(subset=["ts"]).sort_values("ts")
    by_name = {k: g for k, g in hist.groupby("ipo_name")}
    pit_gmp, pit_sub, has_pit = [], [], []
    for name, close_day in zip(df["ipo_name"], df["close_day"]):
        h = by_name.get(name)
        if h is not None and close_day is not None:
            h = h[h["ts"] <= pd.Timestamp(close_day) + pd.Timedelta(hours=PIT_CUTOFF_UTC_HOURS)]
        if h is None or close_day is None or not len(h):
            pit_gmp.append(np.nan); pit_sub.append(np.nan); has_pit.append(0)
            continue
        pit_gmp.append(h["gmp_pct"].iloc[-1]); pit_sub.append(h["subscription_x"].iloc[-1]); has_pit.append(1)
    df["gmp_pct_pit"], df["sub_pit"], df["is_point_in_time"] = pit_gmp, pit_sub, has_pit
    df["gmp_pct_model"] = df["gmp_pct_pit"].fillna(df["gmp_pct_final"])
    df["sub_model"] = df["sub_pit"].fillna(df["subscription_x"])
    return df.sort_values("listing_day").reset_index(drop=True)


def walk_forward_proba(df, min_train=60):
    """Out-of-sample no-loss probability for each row, from models trained only on IPOs that listed
    before it. Uses the GMP model when that IPO had GMP, otherwise the no-GMP model."""
    X = build_features(df, "gmp_pct_model", "sub_model")
    y = df["target"].values
    has_gmp = df["gmp_pct_model"].notna().values
    days = df["listing_day"].values
    proba = np.full(len(df), np.nan)
    for i in range(len(df)):
        train = days < days[i]
        cols = FEATURES_WITH_GMP if has_gmp[i] else FEATURES_NO_GMP
        if has_gmp[i]:
            train = train & has_gmp
        if train.sum() < min_train or len(set(y[train])) < 2:
            continue
        est = make_estimator().fit(X.loc[train, cols], y[train])
        proba[i] = est.predict_proba(X.iloc[[i]][cols])[:, 1][0]
    return proba


def outcome_breakdown(gains):
    """Positive / flat (listed exactly at issue price) / loss split of listing gains, in %."""
    g = np.asarray(gains, dtype=float)
    n = len(g)
    if n == 0:
        return {"picks": 0, "positive_pct": None, "flat_pct": None, "loss_pct": None, "no_loss_pct": None}
    flat = np.abs(g) < 0.005
    return {"picks": int(n),
            "positive_pct": round(float(np.mean((g > 0) & ~flat)) * 100, 1),
            "flat_pct": round(float(np.mean(flat)) * 100, 1),
            "loss_pct": round(float(np.mean((g < 0) & ~flat)) * 100, 1),
            "no_loss_pct": round(float(np.mean((g > 0) | flat)) * 100, 1)}


def wilson_interval(successes, n, z=1.96):
    """95% confidence interval for a rate; honest error bars for small pick counts."""
    if n == 0:
        return (None, None)
    p = successes / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (float(c - h), float(c + h))
