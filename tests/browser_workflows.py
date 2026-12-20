"""Optional browser check: python -m pytest tests/browser_workflows.py -q -s.

Requires Playwright plus installed Chrome and Edge. Uses only the pytest database.
"""
from collections import Counter
from threading import Thread

import pytest
from werkzeug.serving import make_server

from tests.test_transactions import barcode_of, finish, start_session
from tests.test_monitoring import enable_monitoring
from tests.test_reservations import enable_reservations


@pytest.mark.parametrize("channel", ["chrome", "msedge"])
def test_responsive_pages(channel, as_admin, conn, asset_id, member_id):
    from playwright.sync_api import sync_playwright

    client, csrf, _ = as_admin
    enable_monitoring(conn)
    enable_reservations(conn)
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    errors = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=channel)
            page = browser.new_page()
            page.context.add_cookies([dict(name="session_token", value=client.get_cookie("session_token").value,
                                           url=base)])
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("https://**", lambda route: route.abort())
            requests = Counter()
            page.on("request", lambda req: requests.update([req.url]) if "/api/" in req.url else None)
            for path in ("/", "/assets", "/transactions", "/reservations", "/members",
                         "/staff", "/monitoring", "/reports", "/audit-log", "/system"):
                requests.clear()
                response = page.goto(base + path)
                assert response.status == 200 and page.url.split("?")[0] == base + path
                page.evaluate("document.fonts.ready")
                for width in (1440, 1040, 820, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    compact = page.locator("#main-content .compact-filter-toolbar").count() > 0
                    notice = width < 768 or (width < 1024 and not compact)
                    assert page.locator(".app-size-notice").is_visible() == notice, (path, width)
                    assert page.locator("#main-content").is_visible() != notice, (path, width)
                    overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
                    if overflow > 1:
                        errors.append((path, width, overflow))
                repeats = {url: n for url, n in requests.items() if n > 1}
                if repeats:
                    errors.append((path, repeats))
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(base + "/assets")
            page.route("**/api/v1/assets**", lambda route: route.fulfill(status=429, json={}))
            search = page.locator("#asset-search")
            with page.expect_response(lambda r: "/api/v1/assets?" in r.url and "Drill" in r.url,
                                      timeout=5000) as limited:
                search.press_sequentially("Drill")
            assert limited.value.status == 429
            page.wait_for_timeout(250)
            toast = page.locator("#toast-container").inner_text()
            assert "Too many requests" in toast, (toast, errors)
            assert search.input_value() == "Drill"

            page.goto(base + "/transactions")
            member = barcode_of(conn, "members", member_id)
            cart = start_session(client, csrf, member).get_json()["checkout_session_id"]
            url = f"/api/v1/checkout-sessions/{cart}/items/add"
            page.context.set_offline(True)
            page.wait_for_function("!navigator.onLine")
            pending = page.evaluate("""async ([url, code, csrf]) => {
                try {
                    await OfflineQueue.queuedFetch(url, {
                        method: 'POST',
                        headers: {'Content-Type':'application/json', 'X-CSRF-Token':csrf},
                        body: JSON.stringify({asset_code: code})
                    })
                } catch (e) {
                    if (!OfflineQueue.isOfflineQueuedError(e)) throw e
                }
                return OfflineQueue.getQueueLength(url)
            }""", [url, barcode_of(conn, "assets", asset_id), csrf])
            assert pending == 1
            assert not conn.execute("SELECT id FROM checkout_session_items").fetchall()
            with page.expect_response(base + url, timeout=10000) as replay:
                page.context.set_offline(False)
            assert replay.value.status == 201
            assert replay.value.request.post_data_json["retry_serialized_only"] is True
            page.wait_for_function("OfflineQueue.getQueueLength() === 0")
            assert [r[0] for r in conn.execute("SELECT asset_id FROM checkout_session_items")] == [asset_id]
            assert finish(client, csrf, cart).status_code == 201
            loan = conn.execute("SELECT id FROM transactions WHERE asset_id=?", (asset_id,)).fetchone()[0]
            # Lose the acknowledgement after the server commits the return.
            batch = "/api/v1/transactions/batch-return"

            def lose_reply(route):
                assert route.fetch().status == 200
                route.abort("failed")

            page.route(base + batch, lose_reply, times=1)
            queued = page.evaluate("""async ([url, id, csrf]) => {
                try {
                    await OfflineQueue.queuedFetch(url, {
                        method: 'POST',
                        headers: {'Content-Type':'application/json', 'X-CSRF-Token':csrf},
                        body: JSON.stringify({transaction_ids:[id], condition_in:'functional'})
                    })
                } catch (e) {
                    return OfflineQueue.isOfflineQueuedError(e)
                }
            }""", [batch, loan, csrf])
            assert queued
            with page.expect_response(base + batch, timeout=10000) as retry:
                page.evaluate("OfflineQueue.drainNow()")
            assert retry.value.json()["skipped"] == [loan]
            page.wait_for_function("OfflineQueue.getQueueLength() === 0")
            assert conn.execute("SELECT status FROM transactions WHERE id=?", (loan,)).fetchone()[0] == "returned"
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
