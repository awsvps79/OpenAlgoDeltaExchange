"""A login keeps a loaded symbol cache, and a contract downloaded before the
cutoff is refreshed at the cutoff, not at the next login (issue #2533).

On 1 December a Kotak contract downloaded at 07:46 IST was downloaded again
at 10:35, when a second device resumed the session, because the first
download predated the 08:00 cutoff. The download and the cache rebuild held
the single worker for about 45 seconds of market hours. On days the download
was skipped, every later login still rebuilt the cache it already had, about
8 seconds of the worker each time.
"""

from __future__ import annotations

import threading
import types
from datetime import datetime

import pytest
import pytz

from utils import auth_utils

IST = pytz.timezone("Asia/Kolkata")
UTC = pytz.utc


def ist(hour, minute=0):
    return IST.localize(datetime(2026, 12, 1, hour, minute))


def crypto_broker():
    from utils.constants import CRYPTO_BROKERS

    return sorted(CRYPTO_BROKERS)[0]


@pytest.fixture(autouse=True)
def no_master_contract_state(monkeypatch):
    monkeypatch.setattr(auth_utils, "_master_contract_running", set())
    monkeypatch.setattr(auth_utils, "_cutoff_refresh_pending", {})
    monkeypatch.setattr(auth_utils, "_crypto_daily_refresh_armed", set())
    monkeypatch.delenv("MASTER_CONTRACT_CUTOFF_TIME", raising=False)


def last_download_at(monkeypatch, when):
    """The status row's last download time, stored naive in IST as the app does."""
    stored = None if when is None else when.astimezone(IST).replace(tzinfo=None)
    monkeypatch.setattr(auth_utils, "get_last_download_time", lambda broker: stored)


# --- Fix 1: a login keeps the cache that already holds the contract --------


def cache_holding(monkeypatch, broker, ready=True):
    snap = None if broker is None else types.SimpleNamespace(active_broker=broker)
    cache = types.SimpleNamespace(valid_snapshot=lambda: snap)
    import database.token_db_enhanced as token_db_enhanced

    monkeypatch.setattr(token_db_enhanced, "get_cache", lambda: cache)
    monkeypatch.setattr(auth_utils, "check_if_ready", lambda b: ready)


def test_symbols_are_loaded_when_the_cache_holds_the_broker(monkeypatch):
    cache_holding(monkeypatch, "kotak")
    assert auth_utils.symbols_already_loaded("kotak") is True


@pytest.mark.parametrize(
    ("held", "ready", "running"),
    [
        ("zerodha", True, False),  # another broker's symbols
        (None, True, False),  # nothing loaded, or past the daily reset
        ("kotak", False, False),  # the status row is not ready
        ("kotak", True, True),  # a download is rewriting the table
    ],
)
def test_symbols_are_not_loaded_otherwise(monkeypatch, held, ready, running):
    cache_holding(monkeypatch, held, ready=ready)
    if running:
        auth_utils._master_contract_running.add("kotak")
    assert auth_utils.symbols_already_loaded("kotak") is False


@pytest.fixture
def login_paths(monkeypatch):
    calls = []
    monkeypatch.setattr(
        auth_utils,
        "try_start_master_contract_download",
        lambda broker, **kwargs: calls.append(("download", broker, kwargs)) or True,
    )
    monkeypatch.setattr(
        auth_utils,
        "try_start_cached_master_contract_load",
        lambda broker: calls.append(("cached", broker)) or True,
    )
    catch_up = threading.Event()
    monkeypatch.setattr(auth_utils, "_run_catch_up_tasks_quietly", catch_up.set)
    return types.SimpleNamespace(calls=calls, catch_up=catch_up)


def test_a_login_keeps_symbols_already_loaded(monkeypatch, login_paths):
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (False, "downloaded at 08:28")
    )
    monkeypatch.setattr(auth_utils, "symbols_already_loaded", lambda b: True)

    assert auth_utils.start_master_contract_for_login("kotak") == "loaded"
    assert login_paths.calls == []
    assert login_paths.catch_up.wait(5), "the sandbox catch-up did not run"


def test_a_login_loads_the_saved_contract_when_the_cache_lacks_it(monkeypatch, login_paths):
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (False, "downloaded at 08:28")
    )
    monkeypatch.setattr(auth_utils, "symbols_already_loaded", lambda b: False)

    assert auth_utils.start_master_contract_for_login("kotak") == "cached"
    assert login_paths.calls == [("cached", "kotak")]


def test_a_login_still_downloads_a_contract_from_before_the_cutoff(monkeypatch, login_paths):
    """Loaded symbols do not stop a due download: a stale contract all day
    (the app restarted after the cutoff, or the refresh failed) costs more
    than one slow minute."""
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (True, "before the cutoff")
    )
    monkeypatch.setattr(auth_utils, "symbols_already_loaded", lambda b: True)

    assert auth_utils.start_master_contract_for_login("kotak") == "download"
    assert login_paths.calls == [("download", "kotak", {"reset_status": True})]


# --- Fix 2: the refresh at the cutoff ---------------------------------------


def test_a_download_before_the_cutoff_is_due_at_the_cutoff(monkeypatch):
    last_download_at(monkeypatch, ist(7, 46))
    assert auth_utils.cutoff_refresh_due_at("kotak", now=ist(7, 50)) == ist(8, 0)


@pytest.mark.parametrize(
    ("downloaded", "now"),
    [
        (ist(8, 28), ist(8, 30)),  # downloaded after the cutoff
        (ist(7, 46), ist(8, 0)),  # the cutoff has passed: the next login decides
        (ist(7, 46), ist(10, 35)),
        (IST.localize(datetime(2026, 11, 30, 7, 46)), ist(7, 50)),  # an earlier day
        (None, ist(7, 50)),  # never downloaded
    ],
)
def test_no_refresh_is_due_otherwise(monkeypatch, downloaded, now):
    last_download_at(monkeypatch, downloaded)
    assert auth_utils.cutoff_refresh_due_at("kotak", now=now) is None


def test_the_cutoff_follows_its_setting(monkeypatch):
    monkeypatch.setenv("MASTER_CONTRACT_CUTOFF_TIME", "08:45")
    last_download_at(monkeypatch, ist(8, 10))
    assert auth_utils.cutoff_refresh_due_at("kotak", now=ist(8, 20)) == ist(8, 45)


def test_a_crypto_broker_downloaded_before_the_cutoff_is_due_at_it(monkeypatch):
    """Its cutoff is Delta Exchange's daily options expiry, 12:00 UTC (5:30 PM
    IST). A download earlier that UTC day predates the day's expiry rotation
    and is due for a refresh once the cutoff arrives."""
    crypto = crypto_broker()
    last_download_at(monkeypatch, UTC.localize(datetime(2026, 12, 1, 0, 5)))
    assert auth_utils.cutoff_refresh_due_at(
        crypto, now=UTC.localize(datetime(2026, 12, 1, 1))
    ) == UTC.localize(datetime(2026, 12, 1, 12, 0))


def test_a_crypto_broker_downloaded_after_the_cutoff_is_not_due(monkeypatch):
    """A download at/after 12:00 UTC already reflects that day's rotation and
    is cached until the next day's cutoff."""
    crypto = crypto_broker()
    last_download_at(monkeypatch, UTC.localize(datetime(2026, 12, 1, 12, 30)))
    assert (
        auth_utils.cutoff_refresh_due_at(crypto, now=UTC.localize(datetime(2026, 12, 1, 18)))
        is None
    )


@pytest.fixture
def refresh_world(monkeypatch):
    world = types.SimpleNamespace(live="kotak", due=True, started=True, downloads=[])
    import utils.broker_keys as broker_keys

    monkeypatch.setattr(broker_keys, "live_broker", lambda: world.live)
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (world.due, "test")
    )

    def start(broker, **kwargs):
        world.downloads.append((broker, kwargs))
        return world.started

    monkeypatch.setattr(auth_utils, "try_start_master_contract_download", start)
    return world


def test_the_refresh_downloads_a_stale_contract(refresh_world):
    assert auth_utils.run_cutoff_refresh("kotak") == "started"
    assert refresh_world.downloads == [("kotak", {"reset_status": True})]


def test_the_refresh_leaves_a_contract_a_login_refreshed(refresh_world):
    refresh_world.due = False
    assert auth_utils.run_cutoff_refresh("kotak") == "fresh"
    assert refresh_world.downloads == []


@pytest.mark.parametrize("live", [None, "zerodha"])
def test_the_refresh_needs_the_broker_still_logged_in(refresh_world, live):
    refresh_world.live = live
    assert auth_utils.run_cutoff_refresh("kotak") == "not logged in"
    assert refresh_world.downloads == []


def test_the_refresh_reports_a_running_download(refresh_world):
    refresh_world.started = False
    assert auth_utils.run_cutoff_refresh("kotak") == "busy"


@pytest.fixture
def threads_started(monkeypatch):
    started = []

    class RecordingThread:
        def __init__(self, target, args=(), daemon=None, name=None):
            self.target, self.args, self.name = target, args, name

        def start(self):
            started.append(self)

    monkeypatch.setattr(auth_utils, "Thread", RecordingThread)
    return started


def test_one_waiting_refresh_per_broker_and_cutoff(monkeypatch, threads_started):
    last_download_at(monkeypatch, ist(7, 46))
    assert auth_utils.schedule_cutoff_refresh("kotak", now=ist(7, 47)) == ist(8, 0)
    # A second login before the cutoff downloads again and schedules again.
    assert auth_utils.schedule_cutoff_refresh("kotak", now=ist(7, 55)) == ist(8, 0)

    assert len(threads_started) == 1
    assert threads_started[0].name == "master-contract-cutoff-refresh-kotak"
    assert threads_started[0].args == ("kotak", ist(8, 0))
    assert auth_utils._cutoff_refresh_pending == {"kotak": ist(8, 0)}


def test_nothing_is_scheduled_when_no_refresh_is_due(monkeypatch, threads_started):
    last_download_at(monkeypatch, ist(8, 28))
    assert auth_utils.schedule_cutoff_refresh("kotak", now=ist(8, 30)) is None
    assert auth_utils.schedule_cutoff_refresh(None) is None
    assert threads_started == []
    assert auth_utils._cutoff_refresh_pending == {}


def test_the_waiter_refreshes_at_the_cutoff_and_clears_its_entry(monkeypatch):
    outcomes = iter(["busy", "busy", "started"])
    attempts = []

    def run(broker):
        attempts.append(broker)
        return next(outcomes)

    monkeypatch.setattr(auth_utils, "run_cutoff_refresh", run)
    monkeypatch.setattr(auth_utils, "_CUTOFF_REFRESH_RETRY_SECONDS", 0)
    due_at = IST.localize(datetime(2020, 1, 1, 8, 0))  # already passed: fires at once
    auth_utils._cutoff_refresh_pending["kotak"] = due_at

    auth_utils._await_cutoff_refresh("kotak", due_at)

    assert attempts == ["kotak"] * 3, "a running download is waited out, then refreshed"
    assert auth_utils._cutoff_refresh_pending == {}


def test_the_waiter_gives_up_on_a_download_that_never_ends(monkeypatch):
    attempts = []
    monkeypatch.setattr(auth_utils, "run_cutoff_refresh", lambda b: attempts.append(b) or "busy")
    monkeypatch.setattr(auth_utils, "_CUTOFF_REFRESH_RETRY_SECONDS", 0)
    monkeypatch.setattr(auth_utils, "_CUTOFF_REFRESH_ATTEMPTS", 3)
    due_at = IST.localize(datetime(2020, 1, 1, 8, 0))
    auth_utils._cutoff_refresh_pending["kotak"] = due_at

    auth_utils._await_cutoff_refresh("kotak", due_at)

    assert attempts == ["kotak"] * 3
    assert auth_utils._cutoff_refresh_pending == {}


def test_the_waiter_keeps_a_newer_entry(monkeypatch):
    """A waiter that finishes after a newer one was scheduled leaves it alone."""
    monkeypatch.setattr(auth_utils, "run_cutoff_refresh", lambda b: "fresh")
    old = IST.localize(datetime(2020, 1, 1, 8, 0))
    newer = IST.localize(datetime(2020, 1, 1, 9, 0))
    auth_utils._cutoff_refresh_pending["kotak"] = newer

    auth_utils._await_cutoff_refresh("kotak", old)

    assert auth_utils._cutoff_refresh_pending == {"kotak": newer}


def test_a_finished_download_schedules_the_refresh(monkeypatch):
    """Wired into the one download path every broker shares."""
    import database.master_contract_cache_hook as cache_hook
    import database.symbol as symbol
    import database.token_db as token_db
    import sandbox.catch_up_processor as catch_up_processor

    real_import = auth_utils.importlib.import_module
    fake_module = types.SimpleNamespace(master_contract_download=lambda: "done")
    monkeypatch.setattr(
        auth_utils.importlib,
        "import_module",
        lambda name, *a: (
            fake_module
            if name == "broker.kotak.database.master_contract_db"
            else real_import(name, *a)
        ),
    )
    noop = lambda *a, **k: None  # noqa: E731
    monkeypatch.setattr(auth_utils, "update_status", noop)
    monkeypatch.setattr(auth_utils, "update_download_stats", noop)
    monkeypatch.setattr(auth_utils, "get_exchange_stats_from_db", lambda: {})
    monkeypatch.setattr(symbol, "normalize_derivative_underlyings", noop)
    monkeypatch.setattr(token_db, "get_symbol_count", lambda: 171011)
    monkeypatch.setattr(cache_hook, "hook_into_master_contract_download", noop)
    monkeypatch.setattr(catch_up_processor, "run_catch_up_tasks", noop)
    scheduled = []
    monkeypatch.setattr(auth_utils, "schedule_cutoff_refresh", scheduled.append)

    assert auth_utils._download_master_contract("kotak") == "done"
    assert scheduled == ["kotak"]


# --- Fix 3: the daily refresh for crypto brokers ----------------------------
#
# A crypto session never expires (utils.session.get_session_expiry_time), so
# no daily re-login ever calls should_download_master_contract again on its
# own the way an Indian broker's ~3 AM IST token expiry does. Without a
# perpetually re-arming refresh, a long-running crypto session downloaded its
# option/future universe once at login and never again: a contract that
# expired mid-day was never replaced by the one already listed on the
# exchange, and stayed selected in the option chain's expiry dropdown.


def test_next_cutoff_is_today_when_still_ahead():
    assert auth_utils._next_cutoff_at("kotak", now=ist(7, 50)) == ist(8, 0)


def test_next_cutoff_rolls_to_tomorrow_once_passed():
    tomorrow_cutoff = IST.localize(datetime(2026, 12, 2, 8, 0))
    assert auth_utils._next_cutoff_at("kotak", now=ist(8, 30)) == tomorrow_cutoff


def test_next_cutoff_for_a_crypto_broker_is_today_when_still_ahead():
    """Its cutoff is Delta Exchange's daily options expiry, 12:00 UTC (5:30 PM IST)."""
    now = UTC.localize(datetime(2026, 12, 1, 7, 0))
    assert auth_utils._next_cutoff_at(crypto_broker(), now=now) == UTC.localize(
        datetime(2026, 12, 1, 12, 0)
    )


def test_next_cutoff_for_a_crypto_broker_rolls_to_tomorrow_once_passed():
    now = UTC.localize(datetime(2026, 12, 1, 13, 45))
    assert auth_utils._next_cutoff_at(crypto_broker(), now=now) == UTC.localize(
        datetime(2026, 12, 2, 12, 0)
    )


def test_daily_crypto_refresh_is_a_noop_for_non_crypto_brokers(threads_started):
    """Its own daily ~3 AM IST re-login already runs the smart download check."""
    assert auth_utils.schedule_daily_crypto_refresh("kotak") is None
    assert auth_utils.schedule_daily_crypto_refresh(None) is None
    assert threads_started == []
    assert auth_utils._crypto_daily_refresh_armed == set()


def test_daily_crypto_refresh_arms_once_per_broker(monkeypatch, threads_started):
    crypto = crypto_broker()
    due_at = UTC.localize(datetime(2026, 12, 2, 0, 0))
    monkeypatch.setattr(auth_utils, "_next_cutoff_at", lambda b: due_at)

    assert auth_utils.schedule_daily_crypto_refresh(crypto) == due_at
    # Already armed: a second call before the loop runs starts nothing new.
    assert auth_utils.schedule_daily_crypto_refresh(crypto) is None

    assert len(threads_started) == 1
    assert threads_started[0].name == f"crypto-master-contract-daily-refresh-{crypto}"
    assert threads_started[0].args == (crypto, due_at)
    assert auth_utils._crypto_daily_refresh_armed == {crypto}


def test_the_daily_waiter_refreshes_then_rearms_for_the_next_cutoff(monkeypatch):
    crypto = crypto_broker()
    attempts = []
    monkeypatch.setattr(
        auth_utils, "run_cutoff_refresh", lambda b: attempts.append(b) or "started"
    )
    rearmed = []
    monkeypatch.setattr(auth_utils, "schedule_daily_crypto_refresh", rearmed.append)
    auth_utils._crypto_daily_refresh_armed.add(crypto)
    due_at = UTC.localize(datetime(2020, 1, 1, 0, 0))  # already passed: fires at once

    auth_utils._await_daily_crypto_refresh(crypto, due_at)

    assert attempts == [crypto]
    assert crypto not in auth_utils._crypto_daily_refresh_armed
    assert rearmed == [crypto], "one slow or failed refresh must not end the daily rotation"


def test_the_daily_waiter_does_not_rearm_once_signed_out(monkeypatch):
    """A signed-out broker is never due again on its own; the next login re-arms it."""
    crypto = crypto_broker()
    monkeypatch.setattr(auth_utils, "run_cutoff_refresh", lambda b: "not logged in")
    rearmed = []
    monkeypatch.setattr(auth_utils, "schedule_daily_crypto_refresh", rearmed.append)
    auth_utils._crypto_daily_refresh_armed.add(crypto)
    due_at = UTC.localize(datetime(2020, 1, 1, 0, 0))

    auth_utils._await_daily_crypto_refresh(crypto, due_at)

    assert crypto not in auth_utils._crypto_daily_refresh_armed
    assert rearmed == []


def test_a_login_arms_the_daily_crypto_refresh_on_every_path(monkeypatch, login_paths):
    """Armed unconditionally: should_download_master_contract only says whether a
    download is due today, not whether the daily rotation has been armed yet."""
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (False, "downloaded already")
    )
    monkeypatch.setattr(auth_utils, "symbols_already_loaded", lambda b: True)
    armed = []
    monkeypatch.setattr(auth_utils, "schedule_daily_crypto_refresh", armed.append)

    assert auth_utils.start_master_contract_for_login(crypto_broker()) == "loaded"
    assert armed == [crypto_broker()]


def test_a_finished_crypto_download_also_arms_the_daily_refresh(monkeypatch):
    """Wired into the one download path every broker shares."""
    import database.master_contract_cache_hook as cache_hook
    import database.symbol as symbol
    import database.token_db as token_db
    import sandbox.catch_up_processor as catch_up_processor

    crypto = crypto_broker()
    real_import = auth_utils.importlib.import_module
    fake_module = types.SimpleNamespace(master_contract_download=lambda: "done")
    monkeypatch.setattr(
        auth_utils.importlib,
        "import_module",
        lambda name, *a: (
            fake_module
            if name == f"broker.{crypto}.database.master_contract_db"
            else real_import(name, *a)
        ),
    )
    noop = lambda *a, **k: None  # noqa: E731
    monkeypatch.setattr(auth_utils, "update_status", noop)
    monkeypatch.setattr(auth_utils, "update_download_stats", noop)
    monkeypatch.setattr(auth_utils, "get_exchange_stats_from_db", lambda: {})
    monkeypatch.setattr(symbol, "normalize_derivative_underlyings", noop)
    monkeypatch.setattr(token_db, "get_symbol_count", lambda: 171011)
    monkeypatch.setattr(cache_hook, "hook_into_master_contract_download", noop)
    monkeypatch.setattr(catch_up_processor, "run_catch_up_tasks", noop)
    monkeypatch.setattr(auth_utils, "schedule_cutoff_refresh", lambda b: None)
    daily_armed = []
    monkeypatch.setattr(auth_utils, "schedule_daily_crypto_refresh", daily_armed.append)

    assert auth_utils._download_master_contract(crypto) == "done"
    assert daily_armed == [crypto]


# --- Fix 4: catching up a crypto broker restored stale at startup -----------
#
# database.cache_restoration restores the symbol cache from whatever the last
# download produced, with no call to should_download_master_contract. A
# restart right after the cutoff left a stale contract in place until the
# *next* cutoff, armed by schedule_daily_crypto_refresh for a day later.
# catch_up_crypto_master_contract() closes that gap.


def test_catch_up_downloads_a_stale_restored_contract(monkeypatch):
    crypto = crypto_broker()
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (True, "stale at startup")
    )
    started = []
    monkeypatch.setattr(
        auth_utils,
        "try_start_master_contract_download",
        lambda broker, **kwargs: started.append((broker, kwargs)) or True,
    )

    assert auth_utils.catch_up_crypto_master_contract(crypto) is True
    assert started == [(crypto, {"reset_status": True})]


def test_catch_up_does_nothing_for_a_fresh_restored_contract(monkeypatch):
    crypto = crypto_broker()
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: (False, "downloaded after cutoff")
    )
    started = []
    monkeypatch.setattr(
        auth_utils,
        "try_start_master_contract_download",
        lambda broker, **kwargs: started.append((broker, kwargs)) or True,
    )

    assert auth_utils.catch_up_crypto_master_contract(crypto) is False
    assert started == []


def test_catch_up_is_a_noop_for_non_crypto_and_no_broker(monkeypatch):
    checked = []
    monkeypatch.setattr(
        auth_utils, "should_download_master_contract", lambda b: checked.append(b) or (True, "x")
    )
    assert auth_utils.catch_up_crypto_master_contract("kotak") is False
    assert auth_utils.catch_up_crypto_master_contract(None) is False
    assert auth_utils.catch_up_crypto_master_contract("") is False
    assert checked == []
