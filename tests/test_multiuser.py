"""Two staff browsers sharing one isolated database, including concurrent writes."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tests.conftest import login_as, make_member
from tests.test_reservations import enable_reservations, START, END
from tests.test_transactions import start_session, add_item, barcode_of


def race(first, second):
    ready = Barrier(2, timeout=10)

    def run(action):
        ready.wait()
        return action().status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        return sorted(pool.map(run, [first, second]))


def test_one_asset_two_checkouts(as_admin, second_client, in_charge_id, conn,
                                 department_id, member_id, asset_id):
    first, csrf, _ = as_admin
    other = login_as(second_client, conn, in_charge_id)
    second_member = make_member(conn, department_id)
    code = barcode_of(conn, "assets", asset_id)

    def open_cart(client, token, member):
        response = start_session(client, token, barcode_of(conn, "members", member))
        assert response.status_code == 201
        return response.get_json()["checkout_session_id"]

    a = open_cart(first, csrf, member_id)
    b = open_cart(second_client, other, second_member)
    assert race(lambda: add_item(first, csrf, a, code),
                lambda: add_item(second_client, other, b, code)) == [201, 409]
    assert conn.execute("SELECT COUNT(*) FROM checkout_session_items WHERE asset_id=?", (asset_id,)).fetchone()[0] == 1
    assert conn.execute("SELECT status FROM assets WHERE id=?", (asset_id,)).fetchone()[0] == "reserved"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_overlapping_group_bookings_are_atomic(as_admin, second_client, in_charge_id,
                                               conn, asset_id, category_id, member_id):
    from tests.conftest import make_asset

    enable_reservations(conn)
    first, csrf, _ = as_admin
    other = login_as(second_client, conn, in_charge_id)
    left, right = make_asset(conn, category_id), make_asset(conn, category_id)

    def book(client, token, extra):
        return client.post("/api/v1/reservations",
                           json=dict(asset_ids=[extra, asset_id], member_id=member_id, start_at=START, end_at=END),
                           headers={"X-CSRF-Token": token})

    assert race(lambda: book(first, csrf, left), lambda: book(second_client, other, right)) == [201, 409]
    rows = conn.execute("SELECT group_id, asset_id FROM reservations").fetchall()
    assert len(rows) == 2 and rows[0][0] == rows[1][0] and rows[0][0]
    assert asset_id in {r[1] for r in rows}


def test_staff_sessions_are_isolated(as_admin, second_client, in_charge_id, conn):
    first, csrf, _ = as_admin
    other = login_as(second_client, conn, in_charge_id)
    assert second_client.post("/api/v1/logout", headers={"X-CSRF-Token": csrf}).status_code == 403
    assert second_client.get("/api/v1/system-health").status_code == 403
    assert second_client.post("/api/v1/logout", headers={"X-CSRF-Token": other}).status_code == 200
    assert second_client.get("/api/v1/transactions/table").status_code == 401
    assert first.get("/api/v1/transactions/table").status_code == 200
