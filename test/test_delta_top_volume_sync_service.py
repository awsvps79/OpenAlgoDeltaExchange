"""Tests for the background "Delta Top Volume" watchlist sync service.

The dashboard page's own sync (blueprints/delta_top_volume.py) only runs when
someone visits that page - this service runs the same sync on a timer so the
watchlist keeps tracking the live top-10 ranking with no page open at all.
The timer loop itself (``_sync_loop``, an infinite ``while True`` with a real
``time.sleep``) is not exercised here - these tests cover the two pieces of
actual logic inside it (resolving which user to sync for, and running one
sync tick without ever letting a failure escape and kill the loop), plus
``start_delta_top_volume_sync()``'s start-once/respect-the-flag behaviour,
all without ever starting a real daemon thread or touching the network.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import services.delta_top_volume_sync_service as svc


class _FakeUser:
    def __init__(self, username):
        self.username = username


class TestResolveUserId:
    def test_returns_the_admin_users_username(self, monkeypatch):
        import database.user_db as user_db

        monkeypatch.setattr(user_db, "find_user_by_username", lambda: _FakeUser("admin"))
        monkeypatch.setattr(user_db.db_session, "remove", lambda: None)

        assert svc._resolve_user_id() == "admin"

    def test_returns_none_before_any_account_exists(self, monkeypatch):
        import database.user_db as user_db

        monkeypatch.setattr(user_db, "find_user_by_username", lambda: None)
        monkeypatch.setattr(user_db.db_session, "remove", lambda: None)

        assert svc._resolve_user_id() is None

    def test_a_db_error_is_swallowed_not_raised(self, monkeypatch):
        """DB may not be ready yet during startup - this must retry later, not crash the loop."""
        import database.user_db as user_db

        def _boom():
            raise RuntimeError("database is not ready")

        monkeypatch.setattr(user_db, "find_user_by_username", _boom)
        removed = []
        monkeypatch.setattr(user_db.db_session, "remove", lambda: removed.append(True))

        assert svc._resolve_user_id() is None
        assert removed == [True]  # the scoped session is still cleaned up on the error path


class TestSyncOnce:
    def test_a_successful_sync_does_not_raise(self, monkeypatch):
        # _sync_once imports sync_watchlist_for_user locally (from
        # blueprints.delta_top_volume) rather than at module scope, so the
        # patch target is that module's own name, not services... 's.
        import blueprints.delta_top_volume as dtv

        monkeypatch.setattr(
            dtv,
            "sync_watchlist_for_user",
            lambda user_id: {"status": "success", "added": ["BTCUSDFUT"], "skipped": []},
        )
        svc._sync_once("admin")  # must not raise

    def test_a_sync_failure_is_logged_not_raised(self, monkeypatch):
        """A single bad tick (Delta API hiccup, symbol table not downloaded yet, ...)
        must never propagate out of _sync_once and kill the background loop."""
        import blueprints.delta_top_volume as dtv

        def _raise(user_id):
            raise dtv.SyncError("Delta Exchange API error: 503", upstream=True)

        monkeypatch.setattr(dtv, "sync_watchlist_for_user", _raise)
        svc._sync_once("admin")  # must not raise


class TestSyncLoopOneIteration:
    """Drives the body of ``_sync_loop`` for exactly one iteration by making
    ``time.sleep`` raise, instead of asserting on the infinite loop itself."""

    class _StopLoop(Exception):
        pass

    def test_resolves_user_once_and_syncs_each_tick(self, monkeypatch):
        calls = {"resolve": 0, "sync": 0}
        monkeypatch.setattr(svc, "_resolve_user_id", lambda: (calls.__setitem__("resolve", calls["resolve"] + 1), "admin")[1])
        monkeypatch.setattr(svc, "_sync_once", lambda uid: calls.__setitem__("sync", calls["sync"] + 1))

        def _sleep(_seconds):
            raise self._StopLoop()

        monkeypatch.setattr(svc.time, "sleep", _sleep)

        with pytest.raises(self._StopLoop):
            svc._sync_loop()

        assert calls == {"resolve": 1, "sync": 1}

    def test_an_unexpected_error_inside_the_loop_body_does_not_escape(self, monkeypatch):
        """_sync_loop's own try/except must catch anything _resolve_user_id or
        _sync_once could raise, since this loop has no supervisor to restart it."""
        monkeypatch.setattr(svc, "_resolve_user_id", lambda: "admin")

        def _boom(_uid):
            raise RuntimeError("unexpected")

        monkeypatch.setattr(svc, "_sync_once", _boom)

        def _sleep(_seconds):
            raise self._StopLoop()

        monkeypatch.setattr(svc.time, "sleep", _sleep)

        with pytest.raises(self._StopLoop):
            svc._sync_loop()  # reaches time.sleep (and raises _StopLoop) despite the RuntimeError


class TestStartDeltaTopVolumeSync:
    def setup_method(self):
        svc._thread = None

    def teardown_method(self):
        svc._thread = None

    def test_disabled_never_starts_a_thread(self, monkeypatch):
        monkeypatch.setattr(svc, "_ENABLED", False)
        started = []
        monkeypatch.setattr(
            threading, "Thread", lambda **kw: started.append(kw) or SimpleNamespace(start=lambda: None)
        )

        svc.start_delta_top_volume_sync()

        assert started == []

    def test_enabled_starts_exactly_one_daemon_thread(self, monkeypatch):
        monkeypatch.setattr(svc, "_ENABLED", True)
        created = []

        class _FakeThread:
            def __init__(self, **kw):
                created.append(kw)
                self._alive = False

            def start(self):
                self._alive = True

            def is_alive(self):
                return self._alive

        monkeypatch.setattr(threading, "Thread", _FakeThread)

        svc.start_delta_top_volume_sync()

        assert len(created) == 1
        assert created[0]["daemon"] is True
        assert created[0]["target"] is svc._sync_loop

    def test_is_idempotent_while_the_thread_is_alive(self, monkeypatch):
        monkeypatch.setattr(svc, "_ENABLED", True)
        created = []

        class _FakeThread:
            def __init__(self, **kw):
                created.append(kw)

            def start(self):
                pass

            def is_alive(self):
                return True

        monkeypatch.setattr(threading, "Thread", _FakeThread)

        svc.start_delta_top_volume_sync()
        svc.start_delta_top_volume_sync()

        assert len(created) == 1  # the second call saw the first thread still alive and skipped
