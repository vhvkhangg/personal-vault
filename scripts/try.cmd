@echo off
rem Try the real app (launcher, prod settings, automatic sync, restore page) on data of its own,
rem for agents, with synthetic data only: its data in %LOCALAPPDATA%\PersonalVault-try, a folder
rem that stands in for Google Drive in %LOCALAPPDATA%\PersonalVault-try-drive, its own key store
rem entry and port. "start.cmd try" chooses all of them. To start over, delete the two folders:
rem the next run then removes the key from the key store too.
setlocal
cd /d "%~dp0.."
set "PV_TRY=1"

if not exist "%LOCALAPPDATA%\PersonalVault-try-drive\My Drive\" mkdir "%LOCALAPPDATA%\PersonalVault-try-drive\My Drive" || goto :error

rem ready.txt says that the set-up went through; without it the set-up runs, again if it failed.
rem A missing database with the file there is a case to try.
if exist "%LOCALAPPDATA%\PersonalVault-try\ready.txt" goto :run
rem A new vault must not find the key of an older one. There may be none. The second name is where
rem keyring moves an entry that is saved over, and it reads that one when the first is gone.
cmdkey /delete:PersonalVault-try >nul 2>&1
cmdkey /delete:sync-passphrase@PersonalVault-try >nul 2>&1
cmdkey /delete:PersonalVault-try-gmail >nul 2>&1
cmdkey /delete:gmail@PersonalVault-try-gmail >nul 2>&1
set "PYTHONPATH=%CD%\backend"
set "DJANGO_SETTINGS_MODULE=config.settings.prod"
if not exist "%LOCALAPPDATA%\PersonalVault-try\" mkdir "%LOCALAPPDATA%\PersonalVault-try" || goto :error
rem The account and its password are for this throwaway vault only.
set "DJANGO_SUPERUSER_PASSWORD=throwaway-try-vault"
uv run --frozen python backend\manage.py migrate || goto :error
uv run --frozen python backend\manage.py createsuperuser --noinput --username try --email try@example.com || goto :error
echo ready>"%LOCALAPPDATA%\PersonalVault-try\ready.txt" || goto :error

:run
call "%~dp0start.cmd" try
exit /b %errorlevel%

:error
echo.
echo The try vault could not be set up. See the message above. The next run tries again. To start
echo over, delete the folders PersonalVault-try and PersonalVault-try-drive in %LOCALAPPDATA%.
exit /b 1
