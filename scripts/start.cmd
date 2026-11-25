@echo off
rem Start Personal Vault for real use: apply migrations, serve on 127.0.0.1, open browser.
setlocal
cd /d "%~dp0.."
set "DJANGO_SETTINGS_MODULE=config.settings.prod"
set "PYTHONPATH=%CD%\backend"
set "PV_PORT=8765"

uv run --frozen python backend\manage.py migrate --no-input || goto :error
start "" "http://127.0.0.1:%PV_PORT%/admin/"
uv run --frozen waitress-serve --listen=127.0.0.1:%PV_PORT% config.wsgi:application
goto :eof

:error
echo.
echo Personal Vault could not start. See the message above.
pause
exit /b 1
