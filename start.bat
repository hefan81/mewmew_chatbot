@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"

set "PYTHON_EXE="
where python >nul 2>nul
if not errorlevel 1 set "PYTHON_EXE=python"
if not defined PYTHON_EXE (
    where py >nul 2>nul
    if not errorlevel 1 set "PYTHON_EXE=py -3"
)
if not defined PYTHON_EXE (
    echo [错误] 未找到 Python。请先安装 Python 3.12 或更高版本，并勾选加入 PATH。
    echo 然后重新打开本脚本。
    pause
    exit /b 1
)

%PYTHON_EXE% main.py %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo 启动失败，退出码 %EXIT_CODE%。
    echo 请查看上面的报错信息；首次使用请先运行: pip install -e ".[dev]"
    pause
)
endlocal & exit /b %EXIT_CODE%
