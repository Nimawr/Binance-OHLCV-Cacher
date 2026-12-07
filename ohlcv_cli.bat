@echo off
setlocal
chcp 65001 >nul
title Binance OHLCV Cacher — Nima Ramezani (@NimawR)
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "main.py" %*
    goto :done
)

where python >nul 2>nul
if %errorlevel%==0 (
    python "main.py" %*
    goto :done
)

echo [ERROR] Python 3 was not found in PATH. Please install Python 3 and try again.
pause
exit /b 1

:done
if errorlevel 1 pause
endlocal
