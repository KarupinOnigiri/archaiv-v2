"""Check the contract between the sidebar, HTMX and authenticated views."""
from tests.test_monitoring import enable_monitoring
from tests.test_reservations import enable_reservations


BOOST = {"HX-Request": "true", "HX-Boosted": "true", "HX-Target": "main-content"}


def test_only_boosted_sidebar_visits_skip_the_shell(as_admin, conn):
    enable_monitoring(conn)
    enable_reservations(conn)
    client, *_ = as_admin
    for path in ("/", "/assets", "/members", "/staff", "/transactions", "/reservations",
                 "/monitoring", "/requests", "/reports", "/feedback", "/audit-log", "/system"):
        result = client.get(path, headers=BOOST)
        assert result.status_code == 200, path
        assert result.cache_control.no_store
        assert "HX-Boosted" in result.vary
        html = result.get_data(as_text=True)
        for marker in ('<title>', '<nav id="sidebar-nav"', '<div id="content-header"', '<main id="main-content"'):
            assert html.count(marker) == 1, (path, marker)
        for marker in ('id="sidebar-account"', 'id="logout-confirm-modal"', 'js/ui.min.js', '<body'):
            assert marker not in html, (path, marker)
    for headers in ({}, {"HX-Request": "true"}, dict(BOOST, **{"HX-History-Restore-Request": "true"})):
        assert b'id="sidebar-account"' in client.get("/assets", headers=headers).data


def test_boost_cannot_bypass_role_or_login(client, as_tool_keeper, second_client):
    assert client.get("/staff", headers=BOOST).status_code == 403
    assert second_client.get("/assets", headers=BOOST).status_code in (302, 401)


def test_modal_shells_skip_account_queries(as_admin, monkeypatch):
    import app
    client, *_ = as_admin

    def unused(*args, **kwargs):
        raise AssertionError("Unexpected shell lookup")

    monkeypatch.setattr(app, "get_feature_flags", unused)
    for path in ("/api/v1/checkout-sessions/start-form?client_id=desk", "/api/v1/transactions/return-scan-form"):
        assert b"<dialog" in client.get(path).data


def test_badges_use_page_counts_and_refresh_between_requests(as_admin, conn, asset_id, member_id, monkeypatch):
    import app
    client, *_ = as_admin
    with monkeypatch.context() as patch:
        def redundant_lookup(*args):
            raise AssertionError("Repeated inventory query")
        patch.setattr(app, "get_maintenance_badge_counts", redundant_lookup)
        assert client.get("/assets", headers=BOOST).status_code == 200
    before = client.get("/transactions", headers=BOOST).data
    conn.execute("INSERT INTO transactions(asset_id, member_id) VALUES (?,?)", (asset_id, member_id))
    conn.commit()
    after = client.get("/transactions", headers=BOOST).data
    assert b'nav-count' in after
    assert after.split(b"</nav>")[0] != before.split(b"</nav>")[0]
