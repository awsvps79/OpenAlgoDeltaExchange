@echo off
REM ============================================================================
REM OpenAlgo Launcher - Delta Exchange India (Live Trading)
REM ============================================================================
REM Double-click this file to install dependencies (first run only) and start
REM OpenAlgo. This is a batch launcher, not a compiled .exe - Windows runs it
REM the same way (double-click), without needing a separate installer.
REM
REM Prerequisites: none, strictly - this script installs uv itself if it is
REM missing, and uv downloads a matching Python automatically if none on the
REM system satisfies this project's "requires-python = >=3.12" (pyproject.toml).
REM A system Python is used instead when one already on PATH is new enough.
REM   - Git   https://git-scm.com/download/win   (optional, for updates)
REM ============================================================================

setlocal

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
cd /d "%SCRIPT_DIR%"

echo.
echo   ========================================
echo        OpenAlgo - Delta Exchange India
echo   ========================================
echo.

REM uv is the only tool this launcher truly needs on the system: it manages
REM both the Python interpreter and every Python dependency itself. If a
REM compatible Python is already on PATH, uv uses it; if not (or there is no
REM Python at all), "uv sync" below downloads a matching one automatically -
REM uv's own standalone build, needing no admin rights and touching nothing
REM system-wide. So this installs uv the same way if it isn't found yet,
REM rather than asking for Python as a separate manual prerequisite.
where uv >nul 2>&1
if not errorlevel 1 goto :uv_ready

echo [INFO] uv not found - installing it now via its official installer...
powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"

REM The installer places uv.exe in %USERPROFILE%\.local\bin - a documented,
REM stable location - and updates PATH for new shells only, not this
REM already-running one, so add it here too rather than asking for a restart.
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Could not install uv automatically.
    echo Install it manually from https://docs.astral.sh/uv/getting-started/installation/
    echo then re-run this script.
    pause
    exit /b 1
)

:uv_ready
echo [OK] uv ready
echo.

echo [INFO] Installing/syncing dependencies with uv - first run can take a few minutes...
echo        If no Python 3.12+ is found on this system, uv downloads its own
echo        here too - still no separate install step needed.
uv sync
if errorlevel 1 (
    echo [ERROR] Dependency install failed. See the messages above.
    pause
    exit /b 1
)
for /f "delims=" %%v in ('uv run python -c "import sys; print(sys.version.split()[0])" 2^>nul') do echo [OK] Using Python %%v
echo.

REM .env lives in this same folder - SCRIPT_DIR, alongside pyproject.toml and
REM this script - and stays there - that is the one location app.py and every
REM broker module actually read it from via python-dotenv's default
REM load_dotenv, which looks in the current working directory, where this
REM script already cd's at the top. scripts\broker_credentials.py creates
REM .env from .sample.env here if it is missing, so it is never created or
REM expected anywhere else.
echo [INFO] Checking for broker API credentials in .env...
uv run python scripts\broker_credentials.py check >nul 2>&1
if not errorlevel 1 goto :broker_creds_ready

echo.
echo   No broker API Key/Secret found in .env yet - for Delta Exchange,
echo   get these from Delta's API Management page. Enter them now and
echo   they will be saved into .env so you are not asked again.
echo.
set "OA_API_KEY="
set "OA_API_SECRET="
set /p "OA_API_KEY=API Key: "
for /f "usebackq delims=" %%s in (`powershell -NoProfile -Command "$s = Read-Host 'API Secret' -AsSecureString; [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))"`) do set "OA_API_SECRET=%%s"
if "%OA_API_KEY%"=="" goto :broker_creds_blank
if "%OA_API_SECRET%"=="" goto :broker_creds_blank

uv run python scripts\broker_credentials.py set "%OA_API_KEY%" "%OA_API_SECRET%"
if errorlevel 1 (
    echo [ERROR] Could not save the credentials into .env. See the messages above.
    pause
    exit /b 1
)
set "OA_API_KEY="
set "OA_API_SECRET="
echo [OK] Credentials saved to .env
goto :broker_creds_done

:broker_creds_blank
set "OA_API_KEY="
set "OA_API_SECRET="
echo [ERROR] API Key and API Secret cannot be blank.
pause
exit /b 1

:broker_creds_ready
echo [OK] Broker API credentials found in .env

:broker_creds_done
echo.

REM The frontend's compiled output (frontend\dist) is prebuilt and checked
REM into the repo, but this install has a custom frontend source change
REM (the Renko live-brick overlay) that the prebuilt dist does NOT contain
REM yet. Rebuild it here whenever Node.js is available so the fix actually
REM shows up in the browser; otherwise warn and keep using the old prebuilt
REM dist (app still runs, just without the fix visible).
where npm >nul 2>&1
if not errorlevel 1 (
    echo [INFO] Building frontend - picks up the Renko chart fix...
    pushd "%SCRIPT_DIR%\frontend"
    set "OPENUI_TELEMETRY_DISABLED=1"
    call npm ci
    if errorlevel 1 (
        echo [WARNING] npm ci failed; using the existing prebuilt frontend\dist instead.
        popd
    ) else (
        call npm run build
        if errorlevel 1 (
            echo [WARNING] Frontend build failed; using the existing prebuilt frontend\dist instead.
        ) else (
            echo [OK] Frontend rebuilt with the Renko chart fix.
        )
        popd
    )
) else (
    echo [WARNING] Node.js/npm not found - skipping frontend rebuild.
    if exist "%SCRIPT_DIR%\frontend_dist_prebuilt.zip" (
        echo [INFO] Extracting the prebuilt frontend bundle instead - frontend_dist_prebuilt.zip...
        powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%SCRIPT_DIR%\frontend_dist_prebuilt.zip' -DestinationPath '%SCRIPT_DIR%\frontend' -Force"
        if errorlevel 1 (
            echo [WARNING] Could not extract the prebuilt bundle; using whatever is already in frontend\dist.
        ) else (
            echo [OK] Prebuilt frontend extracted into frontend\dist.
        )
    ) else (
        echo   The Renko chart ghost-brick fix is in the source but NOT yet compiled
        echo   into frontend\dist, so you won't see it in the browser until you
        echo   install Node.js 24.x and run this again, or manually run:
        echo     cd frontend ^&^& npm ci ^&^& npm run build
    )
)
echo.

REM ---------------------------------------------------------------
REM SSL certificate fix for the Delta Exchange live streaming feed
REM
REM Symptom (seen in your logs): "[SSL: CERTIFICATE_VERIFY_FAILED]
REM unable to get local issuer certificate" when connecting to Delta
REM Exchange's websocket. When that happens the streaming connection
REM never comes up, and the chart falls back to a much slower polling/
REM snapshot-style update path - which is what shows up as prices and
REM candles lagging by a couple of seconds instead of updating live.
REM
REM Fix: point Python's ssl module at the CA bundle that ships inside
REM the "certifi" package (already a dependency here) via the
REM SSL_CERT_FILE environment variable, so the websocket's TLS
REM handshake can actually verify Delta's certificate chain.
REM ---------------------------------------------------------------
echo [INFO] Locating CA bundle for the SSL certificate fix...
set "SSL_CERT_FILE="
for /f "delims=" %%i in ('uv run python print_certifi_path.py 2^>nul') do set "SSL_CERT_FILE=%%i"
if defined SSL_CERT_FILE (
    if exist "%SSL_CERT_FILE%" (
        echo [OK] Using CA bundle: %SSL_CERT_FILE%
    ) else (
        set "SSL_CERT_FILE="
    )
)
if not defined SSL_CERT_FILE (
    echo [WARNING] Could not locate certifi's CA bundle; SSL_CERT_FILE not set.
    echo   If you see CERTIFICATE_VERIFY_FAILED errors from the Delta Exchange
    echo   websocket, run: uv run python print_certifi_path.py
    echo   and check the path it prints exists.
)
echo.

echo [INFO] Starting OpenAlgo...
echo        Once it says "Running on http://127.0.0.1:5000", the main
echo        dashboard will open automatically - create your admin account
echo        there, then go to Select Broker and click Connect on Delta
echo        Exchange. The Delta top-10-by-volume page is also available any
echo        time at http://127.0.0.1:5000/delta-top-volume
echo.

REM Give the server a few seconds to come up before opening the browser, and
REM do it in a separate background shell so this window keeps running the
REM actual server instead of waiting on the browser-open command. Only the
REM main dashboard opens automatically; the top-volume page stays one click
REM away instead of competing for the default tab.
start "" /b cmd /c "timeout /t 6 >nul & start http://127.0.0.1:5000/"

uv run app.py

echo.
echo OpenAlgo has stopped.
pause
