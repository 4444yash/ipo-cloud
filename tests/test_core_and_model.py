from datetime import date, datetime

import pandas as pd
import pytest

import ipo_core as core
import ipo_model as m
from ipo_predicition import is_alert_window


@pytest.mark.parametrize("raw,expected", [
    ("Highness Microelectronics BSE SME CAllotted", "Highness Microelectronics"),
    ("Vedant Poly Fabs NSE SMEL@94.00 (0%)", "Vedant Poly Fabs"),
    ("Citius Transnet InvIT IPO", "Citius Transnet"),
    ("Tmc Transformers (India)", "Tmc Transformers (India)"),
    ("Safety Controls BSE SME CT", "Safety Controls"),
])
def test_normalize_ipo_name(raw, expected):
    assert core.normalize_ipo_name(raw) == expected


def test_parse_day_mon_year_rollover():
    assert core.parse_day_mon("30-Dec", date(2027, 1, 3)) == date(2026, 12, 30)
    assert core.parse_day_mon("2-Jan", date(2026, 12, 28)) == date(2027, 1, 2)
    assert core.parse_day_mon("15-Jun", date(2026, 6, 1)) == date(2026, 6, 15)


def test_parse_day_mon_leap_day():
    # strptime('29-Feb', '%d-%b') fails (defaults to 1900); this must not.
    assert core.parse_day_mon("29-Feb", date(2028, 3, 1)) == date(2028, 2, 29)


def test_to_float():
    assert core.to_float("₹1,234.5 Cr") == 1234.5
    assert core.to_float("64.52x") == 64.52
    assert core.to_float("-") is None and core.to_float(float("nan")) is None


def test_api_url_accepts_legacy_and_base(monkeypatch):
    monkeypatch.setenv("API_URL", "https://x.up.railway.app/upload_predictions")
    assert core.api_url("upload_scorecard") == "https://x.up.railway.app/upload_scorecard"
    monkeypatch.setenv("API_URL", "https://x.up.railway.app/")
    assert core.api_url("/sent_alerts") == "https://x.up.railway.app/sent_alerts"


def test_ntfy_title_is_latin1_safe(monkeypatch):
    sent = {}

    class Resp:
        def raise_for_status(self):
            pass

    def fake_post(url, data, headers, timeout):
        headers["Title"].encode("latin-1")  # would raise for emoji
        sent.update(url=url, headers=headers)
        return Resp()

    import requests
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.delenv("NTFY_DISABLED", raising=False)
    monkeypatch.setenv("NTFY_TOKEN", "tk")
    assert core.send_ntfy("topic", "🟢 INVEST: Acme", "body ₹") is True
    assert sent["headers"]["Authorization"] == "Bearer tk"


def test_decision_rule_mainboard():
    nan = float("nan")
    gmp =    [20,   20,   10,   10,   3,    3,    nan,  nan,  -2,   14]
    anchor = [1,    0,    1,    1,    1,    1,    1,    1,    1,    1]
    prob =   [0.1,  0.99, 0.75, 0.65, 0.99, 0.2,  0.9,  0.9,  0.99, 0.69]
    sub =    [0,    50,   0,    0,    0,    12,   12,   3,    40,   9.9]
    assert list(m.decide(gmp, anchor, prob, sub, ["Mainboard"] * 10)) == [1, 0, 1, 0, 0, 1, 1, 0, 0, 0]


def test_decision_rule_sme_is_stricter():
    nan = float("nan")
    gmp =    [30,   30,   20,   10,   nan,  30,   25]
    anchor = [1,    0,    1,    1,    1,    1,    1]
    prob =   [0.99, 0.99, 0.99, 0.99, 0.99, 0.99, 0.5]
    sub =    [15,   50,   200,  200,  500,  5,    10]
    assert list(m.decide(gmp, anchor, prob, sub, ["SME"] * 7)) == [1, 0, 0, 0, 0, 0, 1]
    # the same numbers on a mainboard IPO would mostly be INVEST
    assert list(m.decide(gmp, anchor, prob, sub, ["Mainboard"] * 7)) == [1, 0, 1, 1, 1, 1, 1]


def test_decision_reason_matches_decision():
    nan = float("nan")
    gmp, anchor = [20, 20, 10, 3, nan, nan, -2, 30, 20, nan], [1, 0, 1, 1, 1, 1, 1, 1, 1, 1]
    prob, sub = [0.1, 0.99, 0.75, 0.2, 0.9, 3, 0.99, 0.9, 0.9, 0.9], [0, 50, 0, 12, 12, 3, 40, 15, 200, 500]
    types = ["Mainboard"] * 7 + ["SME"] * 3
    labels = m.decide(gmp, anchor, prob, sub, types)
    reasons = m.decision_reason(gmp, anchor, prob, sub, types)
    assert [r.startswith("Anchor-backed") for r in reasons] == [bool(x) for x in labels]
    assert "No GMP" in reasons[5] and "below issue price" in reasons[6]
    assert "SME bar not met" in reasons[8] and "no published GMP" in reasons[9]


def test_outcome_breakdown():
    b = m.outcome_breakdown([10.0, 0.0, -5.0, 20.0])
    assert (b["positive_pct"], b["flat_pct"], b["loss_pct"], b["no_loss_pct"]) == (50.0, 25.0, 25.0, 75.0)


def test_alert_window():
    ist = core.IST
    wed = datetime(2026, 12, 23, 14, 43, tzinfo=ist)
    assert is_alert_window(date(2026, 12, 23), wed)
    assert not is_alert_window(date(2026, 12, 23), wed.replace(hour=16, minute=31))
    assert not is_alert_window(date(2026, 12, 24), wed)
    sat = datetime(2026, 12, 26, 10, 0, tzinfo=ist)
    assert not is_alert_window(date(2026, 12, 26), sat)


def test_features_handle_missing_values():
    df = pd.DataFrame({"gmp_pct": [10.0, None], "subscription_x": [None, 5.0], "ipo_size_cr": [100, None],
                       "has_anchor": [1, None], "ipo_type": ["SME", "Mainboard"]})
    X = m.build_features(df)
    assert list(X.columns) == m.FEATURES
    assert not X.isna().any().any()
    assert X["is_sme"].tolist() == [1, 0]


def test_shipped_model_loads_and_is_sane():
    bundle = m.load_model()
    assert bundle["target"] == "no_loss"
    df = pd.DataFrame({"gmp_pct": [40.0, -5.0], "subscription_x": [80.0, 0.5], "ipo_size_cr": [300, 3000],
                       "has_anchor": [1, 0], "ipo_type": ["Mainboard", "Mainboard"]})
    X = m.build_features(df)
    p = m.predict_proba(bundle, X, [True, True])
    assert p[0] > 0.8 > 0.4 > p[1]
    p_no_gmp = m.predict_proba(bundle, X, [False, False])  # GMP withdrawn: subscription/anchor still rank
    assert p_no_gmp[0] > 0.8 and p_no_gmp[1] < p_no_gmp[0]
    metrics = bundle["metrics"]
    assert metrics["auc_model"] > metrics["auc_gmp_only"]
    # The product promise: INVEST calls should rarely lose money, including on data nothing was tuned on.
    assert metrics["rule_all"]["no_loss_rate"] >= 0.9 and metrics["rule_later_half"]["no_loss_rate"] >= 0.9
    assert metrics["rule_mainboard"]["no_loss_rate"] >= 0.95 and metrics["rule_sme"]["no_loss_rate"] >= 0.95


def test_wilson_interval():
    lo, hi = m.wilson_interval(86, 90)
    assert 0.88 < lo < 0.9 and 0.98 < hi < 0.99
    assert m.wilson_interval(0, 0) == (None, None)
