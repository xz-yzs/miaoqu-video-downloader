@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [x] Python not found. Install Python 3.10+ and check "Add Python to PATH".
  echo [x] Or download the portable build from the Release page.
  pause
  exit /b 1
)

REM Dependencies: prefer project-local vendor\ first, then globally installed packages.
if exist "%~dp0vendor" set "PYTHONPATH=%~dp0vendor;%PYTHONPATH%"

set "HOST=127.0.0.1"
if /I "%~1"=="lan" set "HOST=0.0.0.0"

chcp 65001 >nul
echo.
echo   秒取 MIAOQU  ·  一个链接，取走全网视频
echo   ------------------------------------------------
echo   本机访问 : http://127.0.0.1:8000
if /I "%~1"=="lan" (
  echo   局域网   : http://你的电脑IP:8000  ^(手机扫页脚二维码^)
) else (
  echo   手机访问 : 再次运行  run.bat lan  然后用手机扫码
)
echo   ------------------------------------------------
echo   按 Ctrl+C 停止服务
echo.

python -m uvicorn app.main:app --host %HOST% --port 8000
pause
