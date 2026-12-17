"""Parser + database behaviour of dail_scarper, against real investorgain payloads (2026-12-17)."""
import sqlite3

import pytest
from conftest import fixture_text

import dail_scarper as s


@pytest.fixture(scope="module")
def live_rows():
    raw = s.extract_table_records(fixture_text("live_2026-12-17.html"))
    s.check_schema(raw, s.LIVE_REQUIRED_KEYS, "live")
    return {r["ipo_name"]: r for r in s.parse_all(raw, s.parse_live_record, "live")}


@pytest.fixture(scope="module")
def tracker_rows():
    raw = s.extract_table_records(fixture_text("tracker_2026-12-17.html"))
    s.check_schema(raw, s.TRACKER_REQUIRED_KEYS, "tracker")
    return {r["ipo_name"]: r for r in s.parse_all(raw, s.parse_tracker_record, "tracker")}


def test_live_mainboard_row(live_rows):
    r = live_rows["Sagar Defence Engineering"]
    assert r["ipo_price"] == 98 and r["lot_size"] == 153 and r["ipo_size_cr"] == 3409.29
    assert r["gmp_pct"] == 27.04 and r["gmp"] == pytest.approx(26.5, abs=0.01)
    assert r["has_anchor"] == 1, "anchor column must be read from the JSON (was broken by the layout change)"
    assert r["ipo_type"] == "Mainboard" and r["is_listed"] == 0
    assert (r["open_dt"], r["close_dt"], r["listing_dt"]) == ("2026-12-22", "2026-12-24", "2026-12-30")
    assert r["close_date"] == "24-Dec"
    assert r["subscription_x"] is None  # '-' before the issue opens


def test_live_sme_without_anchor(live_rows):
    r = live_rows["Maharaja Polyfab"]
    assert r["ipo_type"] == "SME" and r["has_anchor"] == 0 and r["lot_size"] == 1600


def test_live_listed_row_has_listing_price(live_rows):
    r = live_rows["Lalbaba Engineering"]
    assert r["is_listed"] == 1 and r["listing_price"] == 530.05 and r["subscription_x"] == 66.16


def test_unpriced_ipo_has_no_gmp(live_rows):
    r = live_rows["Transline Technologies"]
    assert r["ipo_price"] == 0 and r["gmp"] is None


def test_tracker_row(tracker_rows):
    r = tracker_rows["Social Worth Technologies"]
    assert r["ig_id"] == 2319 and r["listing_price"] == 177.95 and r["listing_dt"] == "2026-12-17"
    assert r["nse_symbol"] == "FIBE"
    sme = tracker_rows["E to E Transportation Infrastructure"]
    assert sme["ipo_type"] == "SME" and sme["listing_day_close"] == 327.8


def test_layout_change_is_detected():
    with pytest.raises(s.ScrapeError):
        s.extract_table_records("<html><table id='reportTable'></table></html>")
    with pytest.raises(s.ScrapeError, match="missing"):
        s.check_schema([{"~id": 1, "Name": "x"}], s.LIVE_REQUIRED_KEYS, "live")


def test_column_shift_sanity_check():
    shifted = [{"ipo_price": 3409.29, "lot_size": 0, "has_anchor": None} for _ in range(5)]
    with pytest.raises(s.ScrapeError):
        s.sanity_check_live(shifted)


def test_scraper_survives_gmp_column_removal():
    """SEBI's advisory may make the site drop GMP entirely; everything else must still parse."""
    raw = s.extract_table_records(fixture_text("live_2026-12-17.html"))
    for r in raw:
        r.pop("~gmp_percent_calc", None)
    s.check_schema(raw, s.LIVE_REQUIRED_KEYS, "live")
    rows = s.parse_all(raw, s.parse_live_record, "live")
    s.sanity_check_live(rows)
    sagar = next(r for r in rows if r["ipo_name"] == "Sagar Defence Engineering")
    assert sagar["gmp"] is None and sagar["has_anchor"] == 1 and sagar["ipo_price"] == 98


def test_all_zero_gmp_is_treated_as_withdrawn():
    rows = [dict(ipo_price=100.0, is_listed=0, gmp=0.0, gmp_pct=0.0) for _ in range(6)]
    assert s.blank_gmp_if_withdrawn(rows) is True
    assert all(r["gmp_pct"] is None and r["gmp"] is None for r in rows)
    rows = [dict(ipo_price=100.0, is_listed=0, gmp=0.0, gmp_pct=0.0) for _ in range(6)]
    rows[0].update(gmp=5.0, gmp_pct=5.0)  # one real GMP -> the zeros are genuine
    assert s.blank_gmp_if_withdrawn(rows) is False and rows[1]["gmp_pct"] == 0.0


# --- database behaviour ---------------------------------------------------

@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    s.ensure_schema(c)
    yield c
    c.close()


def _row(**kw):
    base = dict(ig_id=1, ipo_name="Acme Ltd", gmp=20.0, gmp_pct=20.0, max_gmp=20.0, subscription_x=2.0,
                ipo_price=100.0, ipo_size_cr=50.0, lot_size=150, has_anchor=1, listing_price=None,
                is_listed=0, ig_status="O", ipo_type="Mainboard", open_dt="2026-12-15", close_dt="2026-12-17",
                listing_dt="2026-12-22", open_date="15-Dec", close_date="17-Dec", listing_date="22-Dec")
    base.update(kw)
    return base


def test_gmp_drop_to_zero_is_stored(conn):
    """Regression: the old scraper kept the previous positive GMP when the new one was 0."""
    s.upsert_live(conn, [_row(gmp=20.0, gmp_pct=20.0)])
    s.upsert_live(conn, [_row(gmp=0.0, gmp_pct=0.0)])
    assert conn.execute("SELECT gmp, gmp_pct FROM ipo_raw_data").fetchone() == (0.0, 0.0)
    assert [r[0] for r in conn.execute("SELECT gmp FROM ipo_gmp_history ORDER BY id")] == [20.0, 0.0]


def test_subscription_history_kept_without_gmp(conn):
    s.upsert_live(conn, [_row(gmp=None, gmp_pct=None, subscription_x=12.5)])
    assert conn.execute("SELECT gmp, subscription_x FROM ipo_gmp_history").fetchall() == [(None, 12.5)]


def test_legacy_row_is_matched_and_renamed(conn):
    conn.execute("INSERT INTO ipo_raw_data (ipo_name, gmp, ipo_price) VALUES ('Acme Ltd BSE SME', 5, 100)")
    conn.execute("INSERT INTO ipo_gmp_history (ipo_name, gmp) VALUES ('Acme Ltd BSE SME', 5)")
    s.upsert_live(conn, [_row()])
    assert conn.execute("SELECT COUNT(*), MAX(ipo_name), MAX(ig_id) FROM ipo_raw_data").fetchone() == (1, "Acme Ltd", 1)
    assert conn.execute("SELECT COUNT(*) FROM ipo_gmp_history WHERE ipo_name='Acme Ltd'").fetchone()[0] == 2


def test_ambiguous_names_are_not_fuzzy_matched(conn):
    """The old LIKE '%name%' match could attach one IPO's listing price to another."""
    conn.execute("INSERT INTO ipo_raw_data (ipo_name, ig_id, ipo_price) VALUES ('Tata Capital', 10, 300)")
    s.update_from_tracker(conn, [dict(ig_id=99, ipo_name="Tata", ipo_type="Mainboard", listing_dt="2026-12-01",
                                      listing_date="1-Dec", listing_price=999.0, listing_day_close=None,
                                      ipo_price=None, subscription_x=None, ipo_size_cr=None, nse_symbol=None)])
    assert conn.execute("SELECT listing_price FROM ipo_raw_data").fetchone()[0] is None


def test_tracker_corrects_listing_price_by_id(conn):
    s.upsert_live(conn, [_row(listing_price=90.0, is_listed=1)])
    s.update_from_tracker(conn, [dict(ig_id=1, ipo_name="Acme Ltd", ipo_type="Mainboard", listing_dt="2026-12-22",
                                      listing_date="22-Dec", listing_price=120.0, listing_day_close=125.0,
                                      ipo_price=100.0, subscription_x=45.0, ipo_size_cr=50.0, nse_symbol="ACME")])
    assert conn.execute("SELECT listing_price, subscription_x, nse_symbol, is_listed FROM ipo_raw_data").fetchone() \
        == (120.0, 45.0, "ACME", 1)


def test_dedupe_merges_legacy_duplicates(conn):
    s.upsert_live(conn, [_row()])
    conn.execute("INSERT INTO ipo_raw_data (ipo_name, is_listed) VALUES ('Acme Ltd BSE SME CAllotted', 1)")
    conn.execute("INSERT INTO ipo_raw_data (ipo_name, is_listed) VALUES ('Other Co', 1)")
    s.dedupe_legacy_rows(conn)
    assert sorted(r[0] for r in conn.execute("SELECT ipo_name FROM ipo_raw_data")) == ["Acme Ltd", "Other Co"]


def test_purge_layout_change_artifacts(conn):
    s.upsert_live(conn, [_row()])  # good point: gmp 20, price 100
    conn.execute("INSERT INTO ipo_gmp_history (ipo_name, gmp, ipo_price, scraped_at) "
                 "VALUES ('Acme Ltd', 0, 50.0, '2026-12-17 05:54:00')")   # shifted columns: price = size
    conn.execute("INSERT INTO ipo_gmp_history (ipo_name, gmp, ipo_price, scraped_at) "
                 "VALUES ('Acme Ltd', 0, 100.0, '2026-12-18 05:54:00')")  # genuine zero GMP: kept
    s.purge_layout_change_artifacts(conn)
    assert conn.execute("SELECT COUNT(*) FROM ipo_gmp_history").fetchone()[0] == 2
