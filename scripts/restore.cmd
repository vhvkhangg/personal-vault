@echo off
rem List or restore backups for the owner. Stop Personal Vault before restoring.
setlocal
cd /d "%~dp0.."
rem The owner's data only: a PV_TRY left in the window must not point this at the try vault.
set "PV_TRY="
set "DJANGO_SETTINGS_MODULE=config.settings.prod"
set "PYTHONPATH=%CD%\backend"
uv run --frozen python backend\manage.py restore_backup %*
exit /b %errorlevel%
