@echo off
rem Start Personal Vault for real use: apply migrations, serve on 127.0.0.1, open browser.
setlocal
cd /d "%~dp0.."
set "DJANGO_SETTINGS_MODULE=config.settings.prod"
set "PYTHONPATH=%CD%\backend"
rem Keep the port in sync with APP_PORT in backend\config\settings\base.py.
set "PV_PORT=8765"

uv run --frozen python backend\manage.py migrate --no-input || goto :error
rem Open the browser a few seconds later, once waitress is listening.
start "" /b cmd /c "timeout /t 3 /nobreak >nul & start "" http://127.0.0.1:%PV_PORT%/admin/"
rem Keep image request and response buffers in RAM. Allow 1 MiB above the app's
rem 200 MiB upload limit for its error response. Input overflow also covers one recv.
uv run --frozen waitress-serve --listen=127.0.0.1:%PV_PORT% --max-request-body-size=210763776 --inbuf-overflow=210771968 --outbuf-overflow=33554432 config.wsgi:application || goto :error
goto :eof

:error
echo.
echo Personal Vault stopped with an error. See the message above.
pause
exit /b 1
