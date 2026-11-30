@echo off
rem For Task Scheduler: runs the local public-data update with no window/pause, logging to data\kr_fin_cache\local_daily_update.log
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
if not exist data\kr_fin_cache mkdir data\kr_fin_cache
echo ===== %date% %time% ===== >> data\kr_fin_cache\local_daily_update.log
"C:\Users\forgo\AppData\Local\Programs\Python\Python310\python.exe" scripts\local_daily_update.py >> data\kr_fin_cache\local_daily_update.log 2>&1
