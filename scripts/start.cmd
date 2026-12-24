@echo off
rem Start Personal Vault for real use on 127.0.0.1: look at the data, then serve the app or the
rem restore page. Each ends with a code that says what runs next (ExitCode in
rem backend\apps\sync\services\leave.py).
setlocal
cd /d "%~dp0.."
set "PYTHONPATH=%CD%\backend"
rem The mode comes from the caller (try.cmd passes "try"), never from what the window inherited.
set "PV_TRY="
set "PV_PORT=8765"
if "%~1"=="try" set "PV_TRY=1"
if "%~1"=="try" set "PV_PORT=8766"
set "PV_OPENED="

set "DJANGO_SETTINGS_MODULE=config.settings.prod"
uv run --frozen python backend\manage.py start_check
set "PV_CODE=%errorlevel%"
if "%PV_CODE%"=="0" goto :app
if "%PV_CODE%"=="10" goto :restore
if "%PV_CODE%"=="12" goto :running
goto :error

:app
set "DJANGO_SETTINGS_MODULE=config.settings.prod"
call :browser
rem Keep image request and response buffers in RAM. Allow 1 MiB above the app's
rem 200 MiB upload limit for its error response. Input overflow also covers one recv.
uv run --frozen waitress-serve --listen=127.0.0.1:%PV_PORT% --max-request-body-size=210763776 --inbuf-overflow=210771968 --outbuf-overflow=33554432 config.wsgi:application
set "PV_CODE=%errorlevel%"
if "%PV_CODE%"=="0" goto :eof
if "%PV_CODE%"=="10" goto :restore
if "%PV_CODE%"=="12" goto :running
goto :error

:restore
set "DJANGO_SETTINGS_MODULE=config.settings.prod_restore"
call :browser
rem Its forms are tiny. A tab of the app that is still open may send pictures here: refuse them
rem before they reach a temporary file on the disk, where they would lie unencrypted.
uv run --frozen waitress-serve --listen=127.0.0.1:%PV_PORT% --max-request-body-size=65536 config.wsgi_restore:application
set "PV_CODE=%errorlevel%"
if "%PV_CODE%"=="0" goto :eof
if "%PV_CODE%"=="11" goto :app
if "%PV_CODE%"=="12" goto :running
goto :error

:running
rem Another window serves it already, or will soon: it may still be migrating.
call :browser
goto :eof

:browser
rem Open the browser once per window, as soon as the server answers: migrating comes first.
if defined PV_OPENED goto :eof
set "PV_OPENED=1"
start "" /b cmd /c "curl --silent --output nul --noproxy 127.0.0.1 --retry 120 --retry-delay 1 --retry-all-errors http://127.0.0.1:%PV_PORT%/admin/ && start "" http://127.0.0.1:%PV_PORT%/admin/"
goto :eof

:error
echo.
echo Personal Vault stopped with an error. See the message above.
pause
exit /b 1
