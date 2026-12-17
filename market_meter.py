"""Market mood meter (0-100) from Nifty 50 daily move and India VIX.

A simple heuristic, not a model: VIX 10 -> ~65, VIX 25 -> ~12, +/-1% Nifty -> +/-20 points.
If live data can't be fetched we publish nothing (the dashboard keeps the last real reading)
instead of inventing placeholder numbers.
"""
import math
import sys
from datetime import datetime, timezone

from ipo_core import configure_stdout, post_json

configure_stdout()


def _num(x):
    x = float(x)
    if math.isnan(x) or math.isinf(x):
        raise ValueError("not a finite number")
    return x


def fetch_market():
    import yfinance as yf
    hist = yf.Ticker("^NSEI").history(period="5d")
    if len(hist) < 2:
        raise RuntimeError("Nifty history unavailable")
    nifty, prev = _num(hist["Close"].iloc[-1]), _num(hist["Close"].iloc[-2])
    vix_hist = yf.Ticker("^INDIAVIX").history(period="5d")
    if len(vix_hist) < 1:
        raise RuntimeError("India VIX unavailable")
    return nifty, (nifty - prev) / prev * 100, _num(vix_hist["Close"].iloc[-1])


def score_market(nifty_change_pct, vix):
    score = max(0.0, min(100.0, 100 - vix * 3.5 + nifty_change_pct * 20))
    for limit, mood, color in [(25, "Extreme Fear", "#ef4444"), (45, "Fear", "#f97316"),
                               (55, "Neutral", "#eab308"), (75, "Greed", "#84cc16")]:
        if score <= limit:
            return score, mood, color
    return score, "Extreme Greed", "#22c55e"


def main():
    try:
        nifty, change, vix = fetch_market()
    except Exception as e:
        print(f"❌ Market data unavailable, not publishing: {e}")
        return 1
    score, mood, color = score_market(change, vix)
    print(f"📉 NIFTY 50 {nifty:.2f} ({change:+.2f}%) | VIX {vix:.2f} -> {score:.0f}/100 {mood}")
    payload = [{
        "score": round(score), "mood_label": mood, "color": color,
        "nifty_price": round(nifty, 2), "nifty_change_pct": round(change, 2), "vix_value": round(vix, 2),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }]
    return 0 if post_json("upload_market_meter", payload) else 1


if __name__ == "__main__":
    sys.exit(main())
