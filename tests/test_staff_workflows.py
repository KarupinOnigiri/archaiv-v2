"""Repeated scans, competing staff and role boundaries on disposable databases."""
import pytest

from tests.conftest import login_as, make_asset
from tests.test_multiuser import race
from tests.test_reservations import START, END, enable_reservations
from tests.test_transactions import add_item, barcode_of, finish, start_session


def test_scan_bursts_and_competing_returns(as_admin, second_client, in_charge_id,
                                           conn, asset_id, member_id):
    client, csrf, admin = as_admin
    other = login_as(second_client, conn, in_charge_id)
    tag = "45494D00E00C00ABCDE12345"
    conn.execute("UPDATE assets SET rfid_id=? WHERE id=?", (tag, asset_id))
    conn.commit()
    barcode = barcode_of(conn, "assets", asset_id)
    member = barcode_of(conn, "members", member_id)
    for cycle in range(4):
        cart = start_session(client, csrf, member).get_json()["checkout_session_id"]
        assert add_item(client, csrf, cart, tag[:8]).status_code == 404
        codes = [barcode, tag, "14754629"]
        assert add_item(client, csrf, cart, codes[cycle % 3]).status_code == 201
        for code in codes * 3:
            duplicate = add_item(client, csrf, cart, code)
            assert duplicate.status_code == 409
            assert duplicate.get_json()["code"] == "already_in_cart"
        assert finish(client, csrf, cart).status_code == 201
        assert finish(client, csrf, cart).status_code in (400, 404, 409)
        loans = conn.execute("SELECT id FROM transactions WHERE checkout_session_id=?", (cart,)).fetchall()
        assert len(loans) == 1
        url = f"/api/v1/transactions/{loans[0][0]}/return"
        assert race(lambda: client.post(url, json={}, headers={"X-CSRF-Token": csrf}),
                    lambda: second_client.post(url, json={}, headers={"X-CSRF-Token": other})) == [200, 400]
        rows = conn.execute("SELECT status, time_in, returned_by_staff_id FROM transactions").fetchall()
        assert len(rows) == cycle + 1
        assert all(status == "returned" and stamp and staff in (admin, in_charge_id)
                   for status, stamp, staff in rows)
        assert conn.execute("SELECT status FROM assets WHERE id=?", (asset_id,)).fetchone()[0] == "available"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_group_booking_retry_keeps_other_tools_free(as_admin, conn, asset_id, category_id, member_id):
    enable_reservations(conn)
    client, csrf, _ = as_admin
    extra, spare = make_asset(conn, category_id), make_asset(conn, category_id)

    def reserve(ids):
        return client.post("/api/v1/reservations", headers={"X-CSRF-Token": csrf},
                           json=dict(asset_ids=ids, member_id=member_id, start_at=START, end_at=END))

    assert reserve([asset_id, extra]).status_code == 201
    assert reserve([extra, asset_id]).status_code == 409
    assert reserve([spare, extra]).status_code == 409
    assert reserve([spare]).status_code == 201
    assert conn.execute("SELECT count(*), count(DISTINCT asset_id) FROM reservations").fetchone()[:] == (3, 3)
    assert {row[0] for row in conn.execute("SELECT status FROM assets")} == {"available"}


@pytest.mark.parametrize("fixture,admin,supervisor", [
    ("as_admin", True, True),
    ("as_in_charge", False, True),
    ("as_tool_keeper", False, False),
])
def test_staff_access_matrix(request, fixture, admin, supervisor):
    client, csrf, _ = request.getfixturevalue(fixture)
    for page in ("/assets", "/transactions", "/members", "/reports"):
        assert client.get(page).status_code == 200, page
    for page in ("/system", "/barcodes"):
        assert client.get(page).status_code == (200 if supervisor else 403), page
    for page in ("/staff", "/feedback", "/api/v1/system-health", "/api/v1/backup-settings/manage-form"):
        assert client.get(page).status_code == (200 if admin else 403), page
    if not admin:
        response = client.post("/api/v1/backup-settings/update", json={},
                               headers={"X-CSRF-Token": csrf})
        assert response.status_code == 403
