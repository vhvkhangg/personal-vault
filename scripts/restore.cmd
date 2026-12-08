@echo off
rem List or restore backups for the owner. Stop Personal Vault before restoring.
setlocal
cd /d "%~dp0.."
set "DJANGO_SETTINGS_MODULE=config.settings.prod"
set "PYTHONPATH=%CD%\backend"
uv run --frozen python backend\manage.py restore_backup %*
exit /b %errorlevel%
