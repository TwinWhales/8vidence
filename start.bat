@echo off
chcp 65001 >nul
title 8vidence Launcher

cd /d "%~dp0"

echo.
echo ============================================================
echo   8vidence - Evidence-driven DFIR Triage (Desktop)
echo ============================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Python 가상환경을 찾을 수 없습니다.
    echo 예상 경로: %CD%\.venv\Scripts\python.exe
    pause
    exit /b 1
)
echo [OK] Python virtual environment

where ollama >nul 2>&1
if errorlevel 1 (
    echo [WARN] Ollama가 PATH에 없습니다. 기존 Case 조회는 가능하지만 신규 분석에는 Ollama가 필요합니다.
) else (
    curl -s http://127.0.0.1:11434/api/tags >nul 2>&1
    if errorlevel 1 (
        echo [INFO] Ollama 서버를 시작합니다...
        start "" /min ollama serve
        timeout /t 3 /nobreak >nul
    )
    echo [OK] Ollama check done
)

if /I "%~1"=="--browser" (
    echo [INFO] 브라우저 모드로 실행합니다...
    ".venv\Scripts\python.exe" desktop_app.py --browser
    exit /b %ERRORLEVEL%
)

echo [INFO] 8vidence 데스크톱 앱을 실행합니다...
".venv\Scripts\python.exe" desktop_app.py
exit /b %ERRORLEVEL%
