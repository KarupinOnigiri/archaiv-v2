"""Exercise the real table query on a migrated temporary database."""
from services.transaction_service import get_transactions_table_context


def test_large_history_counts_and_stable_pages(conn, member_id):
    conn.executemany("INSERT INTO assets(asset_id, name, barcode_id) VALUES (?,?,?)",
                     ((f"A{i}", f"Tool-{i}", f"B{i}") for i in range(10000)))
    conn.execute("""INSERT INTO transactions(asset_id, member_id, status, time_out, time_in)
                    SELECT id, ?, 'returned', '2025-01-01 12:00:00', '2025-01-02 12:00:00'
                    FROM assets""", (member_id,))
    conn.commit()

    def listing(offset=0, **filters):
        context, error = get_transactions_table_context(conn, filters, 20, offset)
        assert error is None
        return context

    first = listing()
    second = listing(20, status="returned", member_id=str(member_id))
    assert first["total_count"] == second["total_count"] == 10000
    ids = [r["id"] for page in (first, second) for r in page["transactions"]]
    assert ids == list(range(10000, 9960, -1))
    assert len(listing(9999)["transactions"]) == 1
    assert listing(status="borrowed")["total_count"] == 0
    assert listing(time_out_from="2025-01-02")["total_count"] == 0
    search = listing(q="Tool-9876", status="returned")
    assert search["total_count"] == 1
    assert search["transactions"][0]["asset_name"] == "Tool-9876"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()
