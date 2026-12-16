"""
Delta Exchange — Top 10 High-Volume Crypto Futures
=====================================================

Read-only dashboard blueprint, added on top of the stock OpenAlgo codebase
without touching any existing file's logic. It pulls Delta Exchange's public
ticker feed (no API key required — this is public market data, the same feed
anyone can hit from a browser) and ranks all crypto futures / perpetual
futures contracts by 24h USD turnover, surfacing the top 10 by volume.

It reuses broker/deltaexchange/api/baseurl.py's BASE_URL, so a
DELTA_BASE_URL override to the testnet (already supported by the bundled
Delta Exchange broker plugin) is honoured here too, and it follows the same
Blueprint registration pattern used by every other file under blueprints/.

Routes:
    GET  /delta-top-volume                     -> HTML dashboard page
    GET  /delta-top-volume/api/data             -> JSON: top 10 ranked contracts
    POST /delta-top-volume/api/sync-watchlist   -> upsert the current top 10
                                                    into the terminal's left
                                                    sidebar

The sync route reuses the same watchlist store the charting terminal's
sidebar reads from (``database/watchlist_db.py``) so the symbols show up
there for one-click selection, instead of building a second, separate
"favorites" mechanism.

It writes into the user's *default* list - the first one returned by
``get_watchlists`` (ordered by ``position``, then ``id``) - rather than a
separate, dedicated list the user would have to switch to. That first list is
also exactly what the terminal's sidebar shows automatically on a browser
that has never explicitly picked a different one (frontend/src/components/
trading/WatchlistPanel.tsx falls back to ``loaded[0].id`` whenever its
remembered selection doesn't resolve), which is what "shows up by default,
no extra clicks" requires. The trade-off, made explicitly on request: this
list is now owned by the sync - anything added to it by hand is wiped on the
next cycle (every ``DELTA_TOP_VOLUME_SYNC_INTERVAL`` seconds via
services/delta_top_volume_sync_service.py, and on every visit to this page).
A user who wants a personal list of their own picks should create a second
one for it; the sync only ever touches the first.

A Delta ticker's own symbol (e.g. ``BTCUSD``) is the *broker* symbol; the
watchlist store keys items by OpenAlgo's own symbol, so each one is resolved
through the master-contract lookup (``database.token_db_enhanced.
get_oa_symbol``) before being stored - which only succeeds once the Delta
Exchange broker has been connected at least once (that's what populates the
master contract/symbol table this lookup reads from). A symbol that fails to
resolve is skipped and reported back, not silently dropped.
"""

import httpx
from flask import Blueprint, jsonify, render_template, session

from broker.deltaexchange.api.baseurl import BASE_URL
from database.token_db_enhanced import get_oa_symbol
from database.watchlist_db import add_item, clear_watchlist, create_watchlist, get_watchlists
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

#: Name given to a brand-new default list, for a user who has no watchlist at
#: all yet - matches the name the rest of the app already uses for a user's
#: very first list (blueprints/watchlist.py), so this doesn't look like a
#: feature-specific list if that's the only one that exists.
DEFAULT_WATCHLIST_NAME = "Watchlist"
#: Exchange code the watchlist store and the rest of the app use for every
#: crypto instrument, regardless of which crypto broker is connected.
CRYPTO_EXCHANGE = "CRYPTO"

delta_top_volume_bp = Blueprint("delta_top_volume_bp", __name__, url_prefix="/")

#: Crypto futures contract types on Delta Exchange (options are excluded on
#: purpose — the dashboard is scoped to crypto *futures* as requested).
_FUTURES_CONTRACT_TYPES = "perpetual_futures,futures"

_TIMEOUT_SECONDS = 15.0


def _fetch_top_volume_contracts(limit: int = 10) -> list[dict]:
    """Fetch all crypto futures tickers from Delta Exchange and rank by volume.

    Ranks by 24h USD turnover (``turnover_usd``) rather than raw contract
    ``volume`` — turnover_usd normalizes contracts of different sizes and
    denominations onto one comparable USD scale, which is what "highest
    volume" means for a ranking across different symbols. Falls back to
    ``volume`` only if a ticker is missing turnover_usd.
    """
    url = f"{BASE_URL}/v2/tickers"
    params = {"contract_types": _FUTURES_CONTRACT_TYPES}

    with httpx.Client(timeout=_TIMEOUT_SECONDS) as client:
        resp = client.get(url, params=params, headers={"Accept": "application/json"})
        resp.raise_for_status()
        payload = resp.json()

    if not payload.get("success"):
        raise RuntimeError(f"Delta Exchange API returned success=false: {payload}")

    tickers = payload.get("result", []) or []

    def _rank_metric(t: dict) -> float:
        try:
            return float(t.get("turnover_usd") or t.get("volume") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    ranked = sorted(tickers, key=_rank_metric, reverse=True)[:limit]

    rows = []
    for rank, t in enumerate(ranked, start=1):
        rows.append(
            {
                "rank": rank,
                "symbol": t.get("symbol"),
                "contract_type": t.get("contract_type"),
                "close": t.get("close"),
                "mark_price": t.get("mark_price"),
                "ltp_change_24h": t.get("ltp_change_24h"),
                "volume": t.get("volume"),
                "turnover_usd": t.get("turnover_usd"),
                "oi": t.get("oi"),
                "oi_value_usd": t.get("oi_value_usd"),
            }
        )
    return rows


@delta_top_volume_bp.route("/delta-top-volume")
def delta_top_volume_page():
    """Render the Top 10 Delta Exchange crypto futures (by volume) dashboard."""
    return render_template("delta_top_volume.html")


@delta_top_volume_bp.route("/delta-top-volume/api/data")
def delta_top_volume_data():
    """JSON endpoint: top 10 Delta Exchange crypto futures contracts by 24h USD volume."""
    try:
        rows = _fetch_top_volume_contracts(limit=10)
        return jsonify({"status": "success", "data": rows})
    except httpx.HTTPStatusError as e:
        logger.error(f"Delta Exchange API HTTP error: {e}")
        return jsonify({"status": "error", "message": f"Delta Exchange API error: {e}"}), 502
    except Exception as e:
        logger.error(f"Failed to fetch Delta Exchange top-volume data: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


def _get_default_watchlist(user_id: str) -> dict | None:
    """The user's default (first) watchlist, making one on first use.

    ``get_watchlists`` already orders by ``position`` then ``id``, so
    ``[0]`` here is the very list ``WatchlistPanel.tsx`` falls back to
    whenever its remembered selection is unset or stale - the list a user
    sees without switching anything.
    """
    existing = get_watchlists(user_id)
    if existing:
        return existing[0]
    return create_watchlist(user_id, DEFAULT_WATCHLIST_NAME)


class SyncError(Exception):
    """Raised by sync_watchlist_for_user() with an HTTP-status-free, caller-shaped failure.

    Kept exception-based (rather than a status/body tuple) so the background
    sync service (services/delta_top_volume_sync_service.py) can catch and log
    it without importing anything Flask-shaped - it never has a request to
    answer.
    """

    def __init__(self, message: str, *, upstream: bool = False):
        super().__init__(message)
        self.upstream = upstream  # True: Delta's API itself failed (502-shaped)


def sync_watchlist_for_user(user_id: str) -> dict:
    """Replace the user's default watchlist's contents with the current top 10.

    Shared by the POST route below (one-shot, user-triggered) and the
    background sync service (services/delta_top_volume_sync_service.py,
    periodic, no request in play) so the "clear + re-add in rank order, report
    skips rather than dropping them" logic exists in exactly one place.
    Raises SyncError on failure; the route translates that to a JSON response
    with the right status code, the service just logs it.
    """
    try:
        rows = _fetch_top_volume_contracts(limit=10)
    except httpx.HTTPStatusError as e:
        logger.error(f"Delta Exchange API HTTP error: {e}")
        raise SyncError(f"Delta Exchange API error: {e}", upstream=True) from e
    except Exception as e:
        logger.error(f"Failed to fetch Delta Exchange top-volume data: {e}")
        raise SyncError(str(e)) from e

    watchlist = _get_default_watchlist(user_id)
    if not watchlist:
        raise SyncError("Could not create or find a watchlist to sync into.")

    # Start from empty and re-add in rank order, rather than diffing: the
    # list is meant to always mirror the current top 10 exactly. This list
    # is now this sync's own, by design (see the module docstring) - a
    # symbol added to it by hand is wiped on the next cycle.
    clear_watchlist(user_id, watchlist["id"])

    added: list[str] = []
    skipped: list[str] = []
    for row in rows:
        br_symbol = row.get("symbol")
        if not br_symbol:
            continue
        oa_symbol = get_oa_symbol(br_symbol, CRYPTO_EXCHANGE)
        if not oa_symbol:
            skipped.append(br_symbol)
            continue
        if add_item(user_id, watchlist["id"], oa_symbol, CRYPTO_EXCHANGE):
            added.append(oa_symbol)
        else:
            skipped.append(br_symbol)

    watchlist_name = watchlist["name"]
    message = f'Synced {len(added)} symbol(s) into "{watchlist_name}".'
    if skipped:
        message += (
            f" {len(skipped)} could not be matched yet - connect the Delta Exchange broker"
            " at least once first so its symbol list has been downloaded."
        )

    return {
        "status": "success",
        "watchlist_id": watchlist["id"],
        "watchlist_name": watchlist_name,
        "added": added,
        "skipped": skipped,
        "message": message,
    }


@delta_top_volume_bp.route("/delta-top-volume/api/sync-watchlist", methods=["POST"])
@check_session_validity
def sync_watchlist():
    """Replace the user's default watchlist's contents with the current top 10.

    Session-authenticated like every other watchlist route (``blueprints/
    watchlist.py``) - this writes to the signed-in user's own list, so an
    external platform has no business calling it. The same list is also kept
    continuously in sync in the background (services/
    delta_top_volume_sync_service.py) - this route exists for an immediate,
    on-demand refresh and as the mechanism that one does.
    """
    user_id = session.get("user")
    if not user_id:
        return jsonify({"status": "error", "message": "Not signed in"}), 401

    try:
        result = sync_watchlist_for_user(user_id)
    except SyncError as e:
        return jsonify({"status": "error", "message": str(e)}), 502 if e.upstream else 500

    return jsonify(result)
