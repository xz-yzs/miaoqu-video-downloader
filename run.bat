@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [x] 没找到 python，请先安装 Python 3.10+ 并勾选 Add to PATH
  echo [x] 或者去 Release 页下载免安装版本
  pause
  exit /b 1
)

REM 依赖优先用项目内的 vendor\ 目录，其次用全局已安装的包
if exist "%~dp0vendor" set "PYTHONPATH=%~dp0vendor;%PYTHONPATH%"

set "HOST=127.0.0.1"
if /I "%~1"=="lan" set "HOST=0.0.0.0"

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
