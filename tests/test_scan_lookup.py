from services.scan_lookup import scan_query, scanned_asset
from tests.conftest import make_asset


def test_scans_use_indexes_and_preserve_decimal_matches(conn, category_id):
    first = make_asset(conn, category_id, rfid_id="ABCDe12345")
    second = make_asset(conn, category_id, rfid_id="0000E12345")
    barcode = conn.execute("SELECT barcode_id FROM assets WHERE id=?", (first,)).fetchone()[0]
    for code in (barcode.lower(), "abcde12345", "14754629", "00014754629"):
        assert scanned_asset(conn, code, category=True)["id"] == first
    sql, params = scan_query("14754629")
    plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params))
    assert "idx_active_tag_suffix" in plan
    conn.execute("UPDATE assets SET deleted_at=datetime('now') WHERE id=?", (first,))
    assert scanned_asset(conn, "14754629")["id"] == second
    assert scanned_asset(conn, barcode) is None
    assert scanned_asset(conn, "9" * 5000) is None
