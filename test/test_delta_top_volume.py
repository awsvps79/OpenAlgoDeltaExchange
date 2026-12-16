"""Tests for the Delta Exchange top-volume dashboard and its watchlist sync.

Two things are worth pinning here:

- ``/delta-top-volume/api/data`` ranks and shapes Delta's ticker payload
  correctly, and turns an upstream failure into a clean error response rather
  than a 500 with a stack trace.
- ``/delta-top-volume/api/sync-watchlist`` writes into the *same* watchlist
  store the charting terminal's sidebar reads from (``database/
  watchlist_db.py``) - specifically the user's *default* (first) list, the
  one the sidebar shows without the user switching anything - resolving each
  Delta ticker symbol through the master-contract lookup (``get_oa_symbol``)
  rather than storing Delta's raw symbol directly - a symbol that fails to
  resolve must be reported, not silently dropped or silently stored wrong.

No real network call ever leaves this test: route-level tests monkeypatch
``_fetch_top_volume_contracts`` itself, and the tests that exercise its own
ranking logic (``TestFetchTopVolumeContracts``) monkeypatch ``httpx.Client``
instead, so even those never open a socket.
"""

from __future__ import annotations

import pytest
from flask import Flask

import blueprints.delta_top_volume as dtv
from database.engine_factory import create_db_engine
from sqlalchemy.orm import scoped_session, sessionmaker

USER = "delta_watchlist_test_user"


@pytest.fixture
def wl(tmp_path, monkeypatch):
    """The watchlist store on a scratch SQLite file of this test's own.

    Mirrors ``test/test_device_watchlists.py``'s own ``wl`` fixture: a fresh
    engine per test keeps this suite's writes invisible to anything else that
    touches the real watchlist database.
    """
    from database import watchlist_db

    engine = create_db_engine(f"sqlite:///{tmp_path / 'watchlists.db'}")
    session = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=engine))
    monkeypatch.setattr(watchlist_db, "engine", engine)
    monkeypatch.setattr(watchlist_db, "db_session", session)
    watchlist_db.Base.metadata.create_all(engine)
    # The blueprint imported these names directly (``from database.watchlist_db
    # import add_item, ...``), so the engine swap above must be mirrored onto
    # the blueprint's own references too, or it would keep using the first
    # (unpatched) module-level session captured at import time.
    for name in ("add_item", "clear_watchlist", "create_watchlist", "get_watchlists"):
        monkeypatch.setattr(dtv, name, getattr(watchlist_db, name))
    yield watchlist_db
    session.remove()
    engine.dispose()


@pytest.fixture(autouse=True)
def _valid_session(monkeypatch):
    """Every route here sits behind ``check_session_validity``.

    Session expiry's own calendar math is not what this suite is about, so
    the crypto/24-7 path (``DISABLE_SESSION_EXPIRY``) is taken directly, and
    the revocation lookup - which otherwise hits the real auth database - is
    stubbed to "never revoked".
    """
    import utils.session as session_utils

    monkeypatch.setattr(session_utils, "sign_in_revoked", lambda: False)
    monkeypatch.setattr(session_utils, "is_session_expiry_disabled", lambda: True)


def _app() -> Flask:
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "delta-top-volume-tests"
    app.register_blueprint(dtv.delta_top_volume_bp)
    return app


def _signed_in_client(app: Flask, user: str = USER):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = user
        sess["logged_in"] = True
        sess["login_time"] = "2026-01-01T00:00:00"
    return client


_CONTRACTS = [
    {
        "symbol": "BTCUSD",
        "contract_type": "perpetual_futures",
        "close": "68000",
        "mark_price": "68010.5",
        "ltp_change_24h": "1.2",
        "volume": "500000",
        "turnover_usd": "34000000000",
        "oi": "12000",
        "oi_value_usd": "800000000",
    },
    {
        "symbol": "ETHUSD",
        "contract_type": "perpetual_futures",
        "close": "3800",
        "mark_price": "3801.2",
        "ltp_change_24h": "-0.8",
        "volume": "400000",
        "turnover_usd": "15000000000",
        "oi": "9000",
        "oi_value_usd": "500000000",
    },
    {
        # No master-contract match for this one - exercises the "skipped"
        # path rather than two resolvable symbols every time.
        "symbol": "SOMEWEIRDCOIN",
        "contract_type": "futures",
        "close": "1",
        "mark_price": "1",
        "ltp_change_24h": "0",
        "volume": "100",
        "turnover_usd": "100",
        "oi": "0",
        "oi_value_usd": "0",
    },
]


def _oa_symbol_stub(br_symbol: str, exchange: str):
    mapping = {"BTCUSD": "BTCUSD", "ETHUSD": "ETHUSD"}
    assert exchange == "CRYPTO"
    return mapping.get(br_symbol)


class TestTopVolumeData:
    def test_data_endpoint_returns_ranked_rows(self, monkeypatch):
        monkeypatch.setattr(
            dtv,
            "_fetch_top_volume_contracts",
            lambda limit=10: [
                {**row, "rank": i} for i, row in enumerate(_CONTRACTS[:2], start=1)
            ],
        )
        app = _app()
        res = app.test_client().get("/delta-top-volume/api/data")
        payload = res.get_json()

        assert res.status_code == 200
        assert payload["status"] == "success"
        assert [row["symbol"] for row in payload["data"]] == ["BTCUSD", "ETHUSD"]

    def test_data_endpoint_reports_upstream_failure_cleanly(self, monkeypatch):
        def _boom(limit=10):
            raise RuntimeError("Delta Exchange API returned success=false: {}")

        monkeypatch.setattr(dtv, "_fetch_top_volume_contracts", _boom)
        app = _app()
        res = app.test_client().get("/delta-top-volume/api/data")
        payload = res.get_json()

        assert res.status_code == 500
        assert payload["status"] == "error"


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeHttpxClient:
    """Stands in for ``httpx.Client`` so no socket is ever opened.

    Records the call it was asked to make (url, params) so a test can assert
    the right Delta endpoint and filters were used, without caring about
    transport details.
    """

    calls: list[tuple[str, dict]] = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None, headers=None):
        _FakeHttpxClient.calls.append((url, params or {}))
        return _FakeResponse(_FakeHttpxClient.response_payload)


class TestFetchTopVolumeContracts:
    """Direct tests of the ranking logic, below the Flask route."""

    def setup_method(self):
        _FakeHttpxClient.calls = []

    def test_ranks_by_turnover_usd_descending(self, monkeypatch):
        _FakeHttpxClient.response_payload = {
            "success": True,
            "result": [
                {"symbol": "LOWVOL", "turnover_usd": "100"},
                {"symbol": "BTCUSD", "turnover_usd": "34000000000"},
                {"symbol": "ETHUSD", "turnover_usd": "15000000000"},
            ],
        }
        monkeypatch.setattr(dtv.httpx, "Client", _FakeHttpxClient)

        rows = dtv._fetch_top_volume_contracts(limit=10)

        assert [r["symbol"] for r in rows] == ["BTCUSD", "ETHUSD", "LOWVOL"]
        assert [r["rank"] for r in rows] == [1, 2, 3]

    def test_falls_back_to_raw_volume_when_turnover_is_missing(self, monkeypatch):
        _FakeHttpxClient.response_payload = {
            "success": True,
            "result": [
                {"symbol": "NOVOLFIELD", "volume": "50"},
                {"symbol": "BIGGER", "volume": "500"},
            ],
        }
        monkeypatch.setattr(dtv.httpx, "Client", _FakeHttpxClient)

        rows = dtv._fetch_top_volume_contracts(limit=10)

        assert [r["symbol"] for r in rows] == ["BIGGER", "NOVOLFIELD"]

    def test_limit_truncates_the_ranking(self, monkeypatch):
        _FakeHttpxClient.response_payload = {
            "success": True,
            "result": [{"symbol": f"COIN{i}", "turnover_usd": str(i)} for i in range(20)],
        }
        monkeypatch.setattr(dtv.httpx, "Client", _FakeHttpxClient)

        rows = dtv._fetch_top_volume_contracts(limit=3)

        assert len(rows) == 3
        assert rows[0]["symbol"] == "COIN19"  # the highest turnover_usd

    def test_only_requests_futures_and_perpetuals_not_options(self, monkeypatch):
        _FakeHttpxClient.response_payload = {"success": True, "result": []}
        monkeypatch.setattr(dtv.httpx, "Client", _FakeHttpxClient)

        dtv._fetch_top_volume_contracts(limit=10)

        (url, params), = _FakeHttpxClient.calls
        assert url.endswith("/v2/tickers")
        assert params["contract_types"] == "perpetual_futures,futures"

    def test_success_false_raises(self, monkeypatch):
        _FakeHttpxClient.response_payload = {"success": False, "error": "nope"}
        monkeypatch.setattr(dtv.httpx, "Client", _FakeHttpxClient)

        with pytest.raises(RuntimeError, match="success=false"):
            dtv._fetch_top_volume_contracts(limit=10)


class TestSyncWatchlist:
    def test_requires_a_signed_in_session(self, monkeypatch, wl):
        monkeypatch.setattr(dtv, "_fetch_top_volume_contracts", lambda limit=10: _CONTRACTS)
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        app = _app()

        # Accept: application/json, exactly as the real page's fetch() now
        # sends it - without it check_session_validity tries to redirect to
        # the login page instead of answering JSON, which (correctly) needs
        # auth_bp registered to even build that URL, and this test app
        # deliberately registers only the blueprint under test.
        res = app.test_client().post(
            "/delta-top-volume/api/sync-watchlist",
            headers={"Accept": "application/json"},
        )

        assert res.status_code == 401
        assert res.get_json()["status"] == "error"

    def test_creates_a_default_list_and_resolves_symbols(self, monkeypatch, wl):
        """A user with no watchlist at all yet gets one made for them."""
        monkeypatch.setattr(dtv, "_fetch_top_volume_contracts", lambda limit=10: _CONTRACTS)
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        app = _app()
        client = _signed_in_client(app)

        res = client.post("/delta-top-volume/api/sync-watchlist")
        payload = res.get_json()

        assert res.status_code == 200
        assert payload["status"] == "success"
        assert payload["watchlist_name"] == dtv.DEFAULT_WATCHLIST_NAME
        assert payload["added"] == ["BTCUSD", "ETHUSD"]
        assert payload["skipped"] == ["SOMEWEIRDCOIN"]

        lists = wl.get_watchlists(USER)
        assert [lst["name"] for lst in lists] == [dtv.DEFAULT_WATCHLIST_NAME]
        items = lists[0]["items"]
        assert [(item["symbol"], item["exchange"]) for item in items] == [
            ("BTCUSD", "CRYPTO"),
            ("ETHUSD", "CRYPTO"),
        ]

    def test_syncs_into_an_existing_first_list_rather_than_a_new_one(self, monkeypatch, wl):
        """The whole point: this must land in whatever list the sidebar shows
        by default (the first one), not a separate list the user has to find.
        An existing list, however named, is reused as-is - never renamed."""
        wl.create_watchlist(USER, "My Own Picks")
        monkeypatch.setattr(dtv, "_fetch_top_volume_contracts", lambda limit=10: _CONTRACTS)
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        app = _app()
        client = _signed_in_client(app)

        payload = client.post("/delta-top-volume/api/sync-watchlist").get_json()

        assert payload["watchlist_name"] == "My Own Picks"
        lists = wl.get_watchlists(USER)
        assert len(lists) == 1, "no second list should have been created"
        assert lists[0]["name"] == "My Own Picks"
        assert [item["symbol"] for item in lists[0]["items"]] == ["BTCUSD", "ETHUSD"]

    def test_an_unresolved_symbol_is_reported_not_silently_dropped(self, monkeypatch, wl):
        monkeypatch.setattr(
            dtv, "_fetch_top_volume_contracts", lambda limit=10: [_CONTRACTS[2]]
        )
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        app = _app()
        client = _signed_in_client(app)

        payload = client.post("/delta-top-volume/api/sync-watchlist").get_json()

        assert payload["added"] == []
        assert payload["skipped"] == ["SOMEWEIRDCOIN"]
        assert "connect the Delta Exchange broker" in payload["message"]

    def test_resync_replaces_rather_than_accumulates(self, monkeypatch, wl):
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        app = _app()
        client = _signed_in_client(app)

        monkeypatch.setattr(
            dtv, "_fetch_top_volume_contracts", lambda limit=10: [_CONTRACTS[0]]
        )
        client.post("/delta-top-volume/api/sync-watchlist")

        monkeypatch.setattr(
            dtv, "_fetch_top_volume_contracts", lambda limit=10: [_CONTRACTS[1]]
        )
        client.post("/delta-top-volume/api/sync-watchlist")

        lists = wl.get_watchlists(USER)
        assert len(lists) == 1, "a resync must not create a second list"
        assert [item["symbol"] for item in lists[0]["items"]] == ["ETHUSD"]

    def test_a_second_user_gets_their_own_list(self, monkeypatch, wl):
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        monkeypatch.setattr(
            dtv, "_fetch_top_volume_contracts", lambda limit=10: [_CONTRACTS[0]]
        )
        app = _app()
        _signed_in_client(app, USER).post("/delta-top-volume/api/sync-watchlist")
        _signed_in_client(app, "someone-else").post("/delta-top-volume/api/sync-watchlist")

        assert len(wl.get_watchlists(USER)) == 1
        assert len(wl.get_watchlists("someone-else")) == 1

    def test_upstream_failure_leaves_an_existing_list_untouched(self, monkeypatch, wl):
        monkeypatch.setattr(dtv, "get_oa_symbol", _oa_symbol_stub)
        app = _app()
        client = _signed_in_client(app)

        monkeypatch.setattr(
            dtv, "_fetch_top_volume_contracts", lambda limit=10: [_CONTRACTS[0]]
        )
        client.post("/delta-top-volume/api/sync-watchlist")

        def _boom(limit=10):
            raise RuntimeError("Delta Exchange API returned success=false: {}")

        monkeypatch.setattr(dtv, "_fetch_top_volume_contracts", _boom)
        res = client.post("/delta-top-volume/api/sync-watchlist")

        assert res.status_code == 500
        assert res.get_json()["status"] == "error"
        lists = wl.get_watchlists(USER)
        assert [item["symbol"] for item in lists[0]["items"]] == ["BTCUSD"]
