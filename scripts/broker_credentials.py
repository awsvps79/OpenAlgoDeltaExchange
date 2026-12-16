"""Check or set the broker API credentials (BROKER_API_KEY, BROKER_API_SECRET)
in this project's .env file.

Used by Start_OpenAlgo.bat so the launcher can tell, before starting the
server, whether a broker (e.g. Delta Exchange) API Key/Secret is already
configured in .env, or needs to be collected from the terminal and saved.

Usage:
    uv run python scripts/broker_credentials.py check
        Exits 0 if BROKER_API_KEY and BROKER_API_SECRET both already hold
        real values in .env (not blank, not the .sample.env placeholder
        text). Exits 1 otherwise - including when .env does not exist yet.
        Prints nothing; only the exit code matters to the caller.

    uv run python scripts/broker_credentials.py set API_KEY API_SECRET
        Writes the given values into .env as BROKER_API_KEY and
        BROKER_API_SECRET. Creates .env from .sample.env first if .env does
        not exist yet, so .env always ends up next to this project's other
        config files rather than anywhere else. Every other line already in
        .env is left untouched.
"""

import shutil
import sys
from pathlib import Path

from dotenv import dotenv_values, set_key

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = REPO_ROOT / ".env"
SAMPLE_ENV_PATH = REPO_ROOT / ".sample.env"

# Matches the placeholder text shipped in .sample.env - a .env that still has
# these isn't actually configured yet, even though the lines are present.
PLACEHOLDER_KEY = "YOUR_BROKER_API_KEY"
PLACEHOLDER_SECRET = "YOUR_BROKER_API_SECRET"


def _is_real(value):
    if value is None:
        return False
    value = value.strip()
    return value not in ("", PLACEHOLDER_KEY, PLACEHOLDER_SECRET)


def check():
    if not ENV_PATH.exists():
        return False
    values = dotenv_values(ENV_PATH)
    return _is_real(values.get("BROKER_API_KEY")) and _is_real(
        values.get("BROKER_API_SECRET")
    )


def set_credentials(api_key, api_secret):
    if not ENV_PATH.exists():
        if not SAMPLE_ENV_PATH.exists():
            print(
                "[ERROR] Neither .env nor .sample.env exists - cannot create .env.",
                file=sys.stderr,
            )
            return False
        shutil.copy(SAMPLE_ENV_PATH, ENV_PATH)
    set_key(str(ENV_PATH), "BROKER_API_KEY", api_key, quote_mode="always")
    set_key(str(ENV_PATH), "BROKER_API_SECRET", api_secret, quote_mode="always")
    return True


def main(argv):
    if len(argv) >= 1 and argv[0] == "check":
        return 0 if check() else 1
    if len(argv) >= 3 and argv[0] == "set":
        return 0 if set_credentials(argv[1], argv[2]) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
