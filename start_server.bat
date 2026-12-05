@echo off
chcp 65001 >nul
title 晶圓廠物流時刻與運能結算系統 (Port 5000)

echo ========================================================
echo   晶圓廠跨廠區物流時刻表與運能結算系統
echo ========================================================
echo.

cd /d "%~dp0"

:: 優先使用專案 .venv、uv (Python 3.12) 或本機 Python，避免誤用缺套件或缺 DLL 之環境
set "RUN_PY="
if exist ".venv\Scripts\python.exe" (
    set "RUN_PY=".venv\Scripts\python.exe""
) else (
    where uv >nul 2>&1
    if not errorlevel 1 (
        set "RUN_PY=uv run --python 3.12 --with-requirements backend\requirements.txt python"
    ) else if exist "%USERPROFILE%\.local\bin\uv.exe" (
        set "RUN_PY="%USERPROFILE%\.local\bin\uv.exe" run --python 3.12 --with-requirements backend\requirements.txt python"
    ) else if exist "%LOCALAPPDATA%\Python\bin\python.exe" (
        set "RUN_PY="%LOCALAPPDATA%\Python\bin\python.exe""
    ) else (
        where py >nul 2>&1 && (
            set "RUN_PY=py"
        ) || (
            set "RUN_PY=python"
        )
    )
)

if not exist backend\data\logistics.db (
    echo [資訊] 首次執行，正在建立 SQLite 資料庫 (backend\data\logistics.db)...
    %RUN_PY% backend\init_db.py
)

set "SERVE_FRONTEND_DIR=..\frontend"
echo [啟動] 正在啟動 Web 服務 (http://localhost:5000)...
echo [提示] 廠區內部同仁請訪問: http://[本機IP]:5000
echo.
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://localhost:5000"
%RUN_PY% backend\server.py

pause
