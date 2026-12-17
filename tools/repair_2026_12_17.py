"""Report (and optionally purge) GMP-history points corrupted by the 2026-12-17 layout change.

The scraper already runs this purge automatically after re-scraping (see
dail_scarper.purge_layout_change_artifacts); this script lets you inspect it by hand.

Usage:  python tools/repair_2026_12_17.py [--apply]
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dail_scarper import LAYOUT_CHANGE_DAY, purge_layout_change_artifacts  # noqa: E402
from ipo_core import DB_PATH  # noqa: E402

conn = sqlite3.connect(DB_PATH)
n = conn.execute("""
    SELECT COUNT(*) FROM ipo_gmp_history h JOIN ipo_raw_data r ON r.ipo_name = h.ipo_name
    WHERE h.scraped_at >= ? AND COALESCE(h.gmp, 0) = 0 AND r.ig_id IS NOT NULL
      AND ABS(COALESCE(r.ipo_price, 0) - COALESCE(h.ipo_price, 0)) > 0.01""", (LAYOUT_CHANGE_DAY,)).fetchone()[0]
print(f"{n} corrupted GMP-history points found.")
if n and "--apply" in sys.argv:
    purge_layout_change_artifacts(conn)
elif n:
    print("Dry run; pass --apply to delete them.")
