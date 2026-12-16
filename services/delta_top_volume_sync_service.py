"""Background sync: keep the "Delta Top Volume" watchlist continuously current.

blueprints/delta_top_volume.py's sync-watchlist route only runs when someone
is on the Top Volume page (on page load, or the "Sync to Watchlist" button) -
so the sidebar's view of the top 10 was only ever as fresh as the last visit,
and a symbol that fell out of the top 10 between visits stayed in the list
until the next one. This service runs the exact same sync on a timer instead,
so the list keeps tracking the live ranking on its own: a symbol that drops
out of the top 10 is removed and whichever one took its place is added, with
no page needing to be open at all.

Lifecycle, following services/broker_keepalive_service.py's shape:
- One module-level daemon thread, started once via
  start_delta_top_volume_sync() (idempotent). Under eventlet this becomes a
  cooperative green thread.
- OpenAlgo is single-user per deployment (see database/watchlist_db.py's own
  docstring), so there is no per-request session to read a user id from here;
  the admin user (database.user_db.find_user_by_username(), despite the
  name) is resolved once the first tick needs it and re-resolved only if that
  lookup ever comes back empty (e.g. during first-run setup before any
  account exists yet).
"""

import os
import threading
import time

from utils.logging import get_logger

logger = get_logger(__name__)

_ENABLED = os.getenv("DELTA_TOP_VOLUME_SYNC_ENABLED", "TRUE").strip().upper() in (
    "TRUE",
    "1",
    "YES",
)
#: Deliberately independent of the dashboard page's own 15s UI refresh -
#: this runs whether or not anyone has the page open, so it defaults a touch
#: gentler on Delta's public ticker endpoint.
_SYNC_INTERVAL = max(10, int(os.getenv("DELTA_TOP_VOLUME_SYNC_INTERVAL", "30")))

_thread = None
_thread_lock = threading.Lock()


def _resolve_user_id():
    """The single admin user's username, or None if no account exists yet."""
    from database.user_db import db_session, find_user_by_username

    try:
        user = find_user_by_username()
        return user.username if user else None
    except Exception:
        # DB may not be initialized yet during startup; retry on a later tick
        return None
    finally:
        db_session.remove()


def _sync_once(user_id: str) -> None:
    from blueprints.delta_top_volume import SyncError, sync_watchlist_for_user

    try:
        result = sync_watchlist_for_user(user_id)
    except SyncError as e:
        # Transient (Delta API hiccup, symbol table not downloaded yet, etc.)
        # - logged at debug so a flaky upstream can't flood log/errors.jsonl
        # every interval the way a louder level would.
        logger.debug(f"Background Delta top-volume sync skipped this tick: {e}")
        return
    added = len(result.get("added", []))
    skipped = len(result.get("skipped", []))
    logger.debug(
        f"Background Delta top-volume sync: {added} symbol(s) in watchlist"
        + (f", {skipped} skipped" if skipped else "")
    )


def _sync_loop():
    user_id = None
    while True:
        try:
            if user_id is None:
                user_id = _resolve_user_id()
            if user_id is not None:
                _sync_once(user_id)
        except Exception as e:
            # Must never let an unexpected error kill the loop - this is a
            # best-effort background convenience, not a critical path.
            logger.debug(f"Background Delta top-volume sync tick failed: {e}")

        time.sleep(_SYNC_INTERVAL)


def start_delta_top_volume_sync():
    """Start the background sync daemon thread (idempotent)."""
    global _thread

    if not _ENABLED:
        logger.debug("Delta top-volume background sync disabled via DELTA_TOP_VOLUME_SYNC_ENABLED")
        return

    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return
        _thread = threading.Thread(
            target=_sync_loop, daemon=True, name="delta-top-volume-sync"
        )
        _thread.start()
        logger.debug(f"Delta top-volume background sync started: every {_SYNC_INTERVAL}s")
