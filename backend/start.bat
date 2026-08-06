@echo off
REM start.bat — Windows 一键启动简译后端
SET SCRIPT_DIR=%~dp0
SET VENV_DIR=%SCRIPT_DIR%.venv
SET PYTHON=%VENV_DIR%\Scripts\python.exe

echo [1/3] 检查 Python 虚拟环境...
IF NOT EXIST "%VENV_DIR%" (
    echo 创建虚拟环境...
    python -m venv "%VENV_DIR%"
)

echo [2/3] 安装依赖...
"%PYTHON%" -m pip install --quiet --upgrade pip
"%PYTHON%" -m pip install --quiet -r "%SCRIPT_DIR%requirements.txt"

echo [3/3] 检查 .env 配置...
IF NOT EXIST "%SCRIPT_DIR%.env" (
    echo 首次启动：从 .env.example 创建 .env
    copy "%SCRIPT_DIR%.env.example" "%SCRIPT_DIR%.env"
)

echo.
echo ================================================
echo   简译后端启动中...
echo   地址: http://127.0.0.1:5000
echo   健康检查: http://127.0.0.1:5000/api/health
echo ================================================
echo.

cd /d "%SCRIPT_DIR%"
"%PYTHON%" app.py
pause
