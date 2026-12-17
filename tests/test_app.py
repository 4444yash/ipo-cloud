"""Security behaviour of the web service."""
import importlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

TOKEN = "test-pipeline-token"
ADMIN = "test-admin-pass"


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "web.db"
    # an old database with a plaintext VIP key, as currently deployed
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE vip_keys (key TEXT PRIMARY KEY, notes TEXT, created_at TEXT)")
        c.execute("INSERT INTO vip_keys (key, notes) VALUES ('OLD-PLAINTEXT-KEY', 'legacy')")
    monkeypatch.setenv("IPO_DB_PATH", str(db))
    monkeypatch.setenv("PIPELINE_TOKEN", TOKEN)
    monkeypatch.setenv("ADMIN_PASS", ADMIN)
    monkeypatch.delenv("PAYWALL_ENABLED", raising=False)
    import app as app_module
    importlib.reload(app_module)
    with TestClient(app_module.app) as c:
        c.db_path = db
        yield c


AUTH = {"X-Pipeline-Token": TOKEN}
ROW = {"ipo_name": "Acme", "gmp_pct": 20.0, "predicted_probability": 0.9, "decision_label": "INVEST",
       "has_anchor": 1, "predicted_at": "2026-12-17T10:00:00+00:00"}


@pytest.mark.parametrize("path,body", [
    ("/upload_predictions", []), ("/upload_scorecard", [ROW]), ("/upload_market_meter", [{"score": 1}]),
    ("/upload_gmp_history", []), ("/record_sent_alert", {"clean_name": "a", "close_date": "1-Jan"}),
])
def test_writes_require_token(client, path, body):
    assert client.post(path, json=body).status_code == 401
    assert client.post(path, json=body, headers={"X-Pipeline-Token": "wrong"}).status_code == 401


def test_sent_alerts_requires_token(client):
    assert client.get("/sent_alerts").status_code == 401
    assert client.get("/sent_alerts", headers=AUTH).status_code == 200


def test_writes_disabled_when_token_unset(client, monkeypatch):
    monkeypatch.delenv("PIPELINE_TOKEN")
    assert client.post("/upload_predictions", json=[], headers=AUTH).status_code == 503


def test_upload_and_read_predictions(client):
    evil = dict(ROW, ipo_name="<img src=x onerror=alert(1)>", injected_column="x")
    r = client.post("/upload_predictions", json=[evil], headers=AUTH)
    assert r.status_code == 200
    rows = client.get("/today").json()
    assert rows[0]["ipo_name"] == evil["ipo_name"]  # stored verbatim; the frontend escapes it
    assert "injected_column" not in rows[0]
    cols = [c[1] for c in sqlite3.connect(client.db_path).execute("PRAGMA table_info(ipo_predictions)")]
    assert "injected_column" not in cols


def test_rejects_non_list_payload(client):
    assert client.post("/upload_predictions", json={"a": 1}, headers=AUTH).status_code == 422


def test_refresh_pipeline_endpoint_removed(client):
    assert client.post("/refresh-pipeline").status_code in (404, 405)


def test_old_admin_get_route_removed(client):
    r = client.get("/add-vip-key", params={"admin_pass": "GPayAdminPass123", "key": "hack"})
    assert r.status_code == 404


def test_paywall(client, monkeypatch):
    client.post("/upload_predictions", json=[ROW], headers=AUTH)
    assert client.get("/today").json()[0]["decision_label"] == "INVEST"  # paywall off by default
    monkeypatch.setenv("PAYWALL_ENABLED", "true")
    locked = client.get("/today").json()[0]
    assert locked["decision_label"] == "LOCKED" and locked["predicted_probability"] is None
    # legacy plaintext key was migrated to a hash and still works
    assert client.get("/today", params={"key": "OLD-PLAINTEXT-KEY"}).json()[0]["decision_label"] == "INVEST"
    stored = sqlite3.connect(client.db_path).execute("SELECT key FROM vip_keys").fetchall()
    assert all(k[0].startswith("sha256:") for k in stored)


def test_admin_creates_and_revokes_keys(client, monkeypatch):
    monkeypatch.setenv("PAYWALL_ENABLED", "true")
    client.post("/upload_predictions", json=[ROW], headers=AUTH)
    assert client.post("/admin/vip-keys", json={}).status_code == 401
    created = client.post("/admin/vip-keys", json={"notes": "paid", "days": 30}, headers={"X-Admin-Pass": ADMIN}).json()
    key = created["key"]
    assert client.get("/today", params={"key": key}).json()[0]["decision_label"] == "INVEST"
    client.request("DELETE", "/admin/vip-keys", json={"key": key}, headers={"X-Admin-Pass": ADMIN})
    assert client.get("/today", params={"key": key}).json()[0]["decision_label"] == "LOCKED"


def test_admin_disabled_without_password(client, monkeypatch):
    monkeypatch.delenv("ADMIN_PASS")
    assert client.post("/admin/vip-keys", json={}, headers={"X-Admin-Pass": ""}).status_code == 503


def test_gmp_history_replace_semantics(client):
    rows = [{"ipo_name": "Acme", "gmp": 0, "gmp_pct": 0, "ipo_price": 3409, "scraped_at": "2026-12-17 05:54:00"}]
    client.post("/upload_gmp_history", json=rows, headers=AUTH)  # legacy append (bad point)
    good = [{"ipo_name": "Acme", "gmp": 26.5, "gmp_pct": 27.0, "ipo_price": 98, "scraped_at": "2026-12-17 14:00:00"}]
    client.post("/upload_gmp_history", json={"ipo_names": ["Acme"], "rows": good}, headers=AUTH)
    hist = client.get("/gmp_history", params={"ipo_name": "Acme"}).json()
    assert len(hist) == 1 and hist[0]["gmp"] == 26.5


def test_security_headers_and_status(client):
    r = client.get("/status")
    assert r.status_code == 200 and r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"


def test_home_hides_paywall_by_default(client):
    html = client.get("/").text
    assert 'id="paywall-banner"' not in html and "UPI ID" not in html
    assert "const PAYWALL_ENABLED = false" in html


def test_home_shows_paywall_when_enabled(client, monkeypatch):
    monkeypatch.setenv("PAYWALL_ENABLED", "true")
    monkeypatch.setenv("UPI_ID", "shop@upi")
    html = client.get("/").text
    assert 'id="paywall-banner"' in html and "shop@upi" in html and "const PAYWALL_ENABLED = true" in html
