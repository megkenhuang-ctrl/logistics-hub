@echo off
chcp 65001 >nul
title 晶圓廠物流時刻與運能結算系統 (Port 5000)

echo ========================================================
echo   晶圓廠跨廠區物流時刻表與運能結算系統 (Fab Logistics Hub)
echo ========================================================
echo.

cd /d "%~dp0"

set "RUN_PY="
if exist ".venv\Scripts\python.exe" set "RUN_PY=.venv\Scripts\python.exe" & goto :py_found
where uv >nul 2>&1
if not errorlevel 1 set "RUN_PY=uv run --python 3.12 --with-requirements backend\requirements.txt python" & goto :py_found
if exist "%USERPROFILE%\.local\bin\uv.exe" set "RUN_PY=%USERPROFILE%\.local\bin\uv.exe run --python 3.12 --with-requirements backend\requirements.txt python" & goto :py_found
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "RUN_PY=%LOCALAPPDATA%\Python\bin\python.exe" & goto :py_found
where py >nul 2>&1
if not errorlevel 1 set "RUN_PY=py" & goto :py_found
set "RUN_PY=python"

:py_found
if exist "backend\data\logistics.db" goto :start_srv
echo [1/2] 正在建立並初始化資料庫 backend\data\logistics.db ...
%RUN_PY% backend\init_db.py

:start_srv
set "SERVE_FRONTEND_DIR=..\frontend"
echo [2/2] 正在啟動服務並開啟瀏覽器 (http://localhost:5000)...
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://localhost:5000"
%RUN_PY% backend\server.py

pause
