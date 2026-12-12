@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo.
echo   秒取 MIAOQU  ·  安装依赖
echo   ------------------------------------------------
echo   方式一：pip 正常安装（推荐，已有 Python 环境时最省事）
echo   方式二：直接从 PyPI 下载 wheel 解压到 vendor\（pip 不可用时）
echo.

python -m pip install -r requirements.txt
if not errorlevel 1 (
  echo.
  echo [ok] 依赖安装完成。双击 run.bat 启动。
  pause
  exit /b 0
)

echo.
echo [!] pip 安装失败，改用 wheel 直下模式...
python scripts\bootstrap_deps.py
if errorlevel 1 (
  echo [x] 依赖安装失败，请检查网络后重试。
  pause
  exit /b 1
)
echo.
echo [ok] 依赖已放入 vendor\ 目录。双击 run.bat 启动。
pause
