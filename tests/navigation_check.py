"""Optional desktop checks. Run python -m pytest -s tests/navigation_check.py.

The timing sample starts at a programmatic sidebar click and ends two animation
frames after the HTMX swap. One warm-up and six measured visits per route.
Response size is UTF-8 HTML before transport compression. Browser, host load,
test-client connection handling and the small fixture affect these results.
"""
from contextlib import contextmanager
from statistics import median
from threading import Thread
from urllib.parse import urlsplit

import pytest
from werkzeug.serving import make_server


@contextmanager
def running_page(as_admin, channel):
    from playwright.sync_api import sync_playwright

    client, _, _ = as_admin
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    errors = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=channel)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.context.add_cookies([dict(name="session_token", value=client.get_cookie("session_token").value,
                                           url=base)])
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(10000)
            yield page, base
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_navigation(as_admin, asset_id, member_id):
    results = {}
    with running_page(as_admin, "chrome") as (page, base):
        page.goto(base + "/")
        page.evaluate("window.navMarker = true")
        for cycle in range(7):
            for path in ("/assets", "/members", "/transactions"):
                sample = page.evaluate("""path => new Promise(resolve => {
                    const start = performance.now();
                    const old = document.getElementById('main-content');
                    function swapped(e) {
                        if (old.isConnected) return;
                        document.removeEventListener('htmx:afterSwap', swapped);
                        const size = new TextEncoder().encode(e.detail.xhr.responseText).length;
                        requestAnimationFrame(() => requestAnimationFrame(
                            () => resolve([performance.now() - start, size])));
                    }
                    document.addEventListener('htmx:afterSwap', swapped);
                    document.querySelector('#sidebar-nav a[href="' + path + '"]').click();
                    setTimeout(() => resolve(null), 4000);
                })""", path)
                assert sample and page.evaluate("window.navMarker"), path
                assert page.locator('#sidebar-nav [aria-current="page"]').get_attribute("href") == path
                assert page.locator("#content-header").count() == 1
                if cycle:
                    results.setdefault(path, []).append(sample)
        for path, samples in results.items():
            print(path, "median ms and response bytes", [round(median(v), 1) for v in zip(*samples)])


@pytest.mark.parametrize("channel", ["chrome", "msedge"])
def test_interactions(as_admin, asset_id, member_id, conn, channel):
    from tests.test_monitoring import enable_monitoring
    enable_monitoring(conn)
    with running_page(as_admin, channel) as (page, base):
        calls = []
        page.on("request", lambda req: calls.append(urlsplit(req.url).path))
        page.goto(base + "/transactions")
        assert not any(path.endswith("chart.min.js") for path in calls)

        def visit(path):
            link = page.locator(f'#sidebar-nav a[href="{path}"]')
            link.click()
            page.locator(f'#sidebar-nav a[href="{path}"][aria-current="page"]').wait_for()
            page.wait_for_function("!document.querySelector('#main-content.htmx-settling')")
            assert page.locator("#content-header").count() == 1

        for path, prefix in (("/assets", "asset"), ("/members", "member"), ("/staff", "staff")):
            visit(path)
            endpoint = "/api/v1" + path
            assert endpoint not in calls
            table = page.locator(f"#{prefix}-table-container")
            before = table.bounding_box()["y"]
            search = page.locator(f"#{prefix}-search")
            with page.expect_response(lambda r: urlsplit(r.url).path == endpoint):
                search.press_sequentially("AbsentTestRecord")
            page.wait_for_function("location.search.includes('AbsentTestRecord')")
            page.wait_for_function("!document.querySelector('[aria-busy=true], .htmx-settling')")
            assert calls.count(endpoint) == 1
            after = table.bounding_box()["y"]
            assert abs(before - after) <= 1, (path, before, after)

        visit("/transactions")
        page.locator("#return-items-btn").click()
        page.locator("#return-scan-modal input").first.wait_for()
        page.keyboard.press("Escape")
        page.locator("#return-scan-modal").wait_for(state="hidden")
        page.locator("#new-checkout-btn").click()
        page.locator("dialog.checkout-modal[open]").wait_for()
        page.keyboard.press("Escape")
        page.locator("dialog.checkout-modal[open]").wait_for(state="hidden")
        visit("/monitoring")
        page.locator("#monitoring-view-trends-btn").click()
        page.wait_for_function("window.Chart && document.querySelector('#monitoring-trends-view').cachedCharts")
        visit("/")
        page.wait_for_function("window.__dashStatusChart")
        visit("/assets")
        assert sum(p.endswith("chart.min.js") for p in calls) == 1
        page.go_back()
        page.wait_for_function("location.pathname === '/' && window.__dashStatusChart")
        page.go_forward()
        page.locator("#asset-search").wait_for()
        page.evaluate("""() => {
            document.querySelector('#sidebar-nav a[href="/members"]').click();
            document.querySelector('#sidebar-nav a[href="/transactions"]').click();
        }""")
        page.locator("#return-items-btn").wait_for()
        assert page.url == base + "/transactions"
