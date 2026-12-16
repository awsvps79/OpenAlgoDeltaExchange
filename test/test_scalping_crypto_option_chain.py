"""CRYPTO (Delta Exchange) option-chain support in the scalping blueprint.

The scalping blueprint backs both the dedicated /tools/option-chain page and
the Option chain panel docked beside the trading terminal. It was written
against the Indian F&O segments only (NFO/BFO index+stock options, MCX
commodity, CDS currency) — CRYPTO (BTC/ETH/XAUT options on Delta Exchange)
was rejected outright by every route that validates against
VALID_LEG_EXCHANGES, even though get_option_chain() (services/option_chain_
service.py) already resolves CRYPTO's quotes, ATM strike and Greeks the same
generic way it does NFO/BFO — the master contract DB already carries CE/PE
rows for CRYPTO once Delta's master_contract_download() has run.

These tests pin down that CRYPTO is now accepted end-to-end: the exchange
whitelist, and the /strikes route's dispatch to get_option_chain() (the
generic, spot-aware path) rather than _mcx_cds_option_chain() (the
no-spot-instrument path MCX/CDS need, which does not apply to crypto).
"""

from unittest.mock import patch

import pytest
from flask import Flask

import utils.session as session_utils
from blueprints.scalping import VALID_LEG_EXCHANGES, scalping_bp


@pytest.fixture
def client(monkeypatch):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test")
    app.register_blueprint(scalping_bp)
    monkeypatch.setattr(session_utils, "is_session_valid", lambda: True)
    monkeypatch.setattr("blueprints.scalping._get_api_key", lambda: "test-api-key")
    return app.test_client()


def test_crypto_is_a_valid_leg_exchange():
    assert "CRYPTO" in VALID_LEG_EXCHANGES


def test_strikes_route_dispatches_crypto_to_the_generic_option_chain(client):
    """CRYPTO must take the get_option_chain() path, not the MCX/CDS spot-less one.

    _mcx_cds_option_chain() assumes there is no spot instrument and resolves
    the ATM reference from a future — a shortcut CRYPTO does not need, since
    get_option_chain() already prices it against the perpetual future
    natively. Routing CRYPTO there instead would silently drop the Greeks,
    the proper quote_exchange resolution and the metadata get_option_chain()
    already builds for it.
    """
    with (
        patch("blueprints.scalping.get_option_chain") as mock_chain,
        patch("blueprints.scalping._mcx_cds_option_chain") as mock_mcx,
    ):
        mock_chain.return_value = (
            True,
            {
                "status": "success",
                "underlying": "BTC",
                "underlying_symbol": "BTCUSDFUT",
                "underlying_exchange": "CRYPTO",
                "chain": [],
            },
            200,
        )

        response = client.get(
            "/scalping/api/strikes?underlying=BTC&exchange=CRYPTO&expiry=28FEB25&strike_count=5"
        )

    assert response.status_code == 200
    mock_chain.assert_called_once()
    assert mock_chain.call_args.kwargs["underlying"] == "BTC"
    assert mock_chain.call_args.kwargs["exchange"] == "CRYPTO"
    mock_mcx.assert_not_called()


def test_strikes_route_preserves_crypto_underlying_metadata_from_get_option_chain(client):
    """The NFO/BFO-only _underlying_quote() helper returns (None, None) for any
    other exchange — applying it to a CRYPTO response would stomp the real
    underlying_symbol/underlying_exchange get_option_chain() already resolved
    (e.g. BTCUSDFUT/CRYPTO) with nulls.
    """
    with patch("blueprints.scalping.get_option_chain") as mock_chain:
        mock_chain.return_value = (
            True,
            {
                "status": "success",
                "underlying": "BTC",
                "underlying_symbol": "BTCUSDFUT",
                "underlying_exchange": "CRYPTO",
                "chain": [],
            },
            200,
        )

        response = client.get(
            "/scalping/api/strikes?underlying=BTC&exchange=CRYPTO&expiry=28FEB25"
        )

    body = response.get_json()
    assert body["underlying_symbol"] == "BTCUSDFUT"
    assert body["underlying_exchange"] == "CRYPTO"


def test_strikes_route_still_fills_nfo_underlying_metadata_via_underlying_quote(client):
    """The NFO/BFO branch must keep using _underlying_quote() exactly as before."""
    with patch("blueprints.scalping.get_option_chain") as mock_chain:
        mock_chain.return_value = (
            True,
            {"status": "success", "underlying": "NIFTY", "chain": []},
            200,
        )

        response = client.get(
            "/scalping/api/strikes?underlying=NIFTY&exchange=NFO&expiry=28FEB25"
        )

    body = response.get_json()
    assert body["underlying_symbol"] == "NIFTY"
    assert body["underlying_exchange"] == "NSE_INDEX"


def test_expiry_route_accepts_crypto_exchange(client):
    with patch("blueprints.scalping.get_expiry_dates") as mock_expiry:
        mock_expiry.return_value = (True, {"status": "success", "data": ["28FEB25"]}, 200)

        response = client.get("/scalping/api/expiry?underlying=BTC&exchange=CRYPTO")

    assert response.status_code == 200
    mock_expiry.assert_called_once()
    assert mock_expiry.call_args.kwargs["exchange"] == "CRYPTO"


def test_futures_route_accepts_crypto_exchange(client):
    """Only the exchange whitelist is under test here — PERPFUT rows for CRYPTO
    are resolved by the same generic SymToken query already used for NFO/BFO/
    MCX/CDS, so no behavioural change is needed beyond the whitelist.
    """
    response = client.get("/scalping/api/futures?underlying=BTC&exchange=CRYPTO")

    assert response.status_code == 200
    assert response.get_json()["status"] == "success"
