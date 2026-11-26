@echo off
setlocal
cd /d "%~dp0"
title Book Downloader Automation

echo ========================================================
echo   Book Downloader Automation - Khoi dong tu dong
echo ========================================================
echo.

set "VENV_PY=%~dp0.venv\Scripts\python.exe"

REM ---- 1. Neu da co virtual environment hop le thi bo qua buoc tim Python ----
if exist "%VENV_PY%" "%VENV_PY%" -c "import sys" >nul 2>&1 && goto :check_deps

REM ---- 2. Tim Python 3.12+ ----
set "PYTHON_CMD="
call :try_python python
if not defined PYTHON_CMD call :try_python py -3.13
if not defined PYTHON_CMD call :try_python py -3.12
if not defined PYTHON_CMD call :try_python py -3
if not defined PYTHON_CMD call :try_python python3
if not defined PYTHON_CMD goto :no_python

echo [OK] Su dung Python: %PYTHON_CMD%
echo.
echo [1/3] Dang tao moi truong ao .venv ...
if exist ".venv" rmdir /s /q ".venv"
%PYTHON_CMD% -m venv .venv
if errorlevel 1 goto :venv_failed

:check_deps
REM ---- 3. Cai dat thu vien neu thieu ----
"%VENV_PY%" -c "import streamlit, requests, pandas" >nul 2>&1
if not errorlevel 1 goto :deps_ok
echo.
echo [2/3] Dang cai dat thu vien can thiet, vui long cho...
"%VENV_PY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :pip_failed

:deps_ok
echo [OK] Thu vien da san sang.
echo.
echo [3/3] Dang khoi chay ung dung...
echo Trinh duyet se tu dong mo tai http://localhost:8501
echo Giu cua so nay mo trong khi su dung. Nhan Ctrl+C de dung ung dung.
echo.
REM Mo trinh duyet tu dong khi server san sang (chay nen)
if not defined BOOKDL_NO_BROWSER start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for ($i=0; $i -lt 90; $i++) { try { Invoke-WebRequest 'http://localhost:8501/_stcore/health' -UseBasicParsing -TimeoutSec 2 | Out-Null; Start-Process 'http://localhost:8501'; break } catch { Start-Sleep -Seconds 1 } }"
"%VENV_PY%" -m streamlit run app.py --server.port 8501 --server.headless true
if errorlevel 1 goto :app_failed
goto :eof

REM ================= Helpers =================
:try_python
%* -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 set "PYTHON_CMD=%*"
exit /b 0

:no_python
echo [LOI] Khong tim thay Python 3.12 tro len.
echo Vui long cai Python tai https://www.python.org/downloads/
echo Nho tick "Add Python to PATH" khi cai dat.
goto :fail

:venv_failed
echo [LOI] Khong the tao moi truong ao .venv
goto :fail

:pip_failed
echo [LOI] Cai dat thu vien that bai. Vui long kiem tra ket noi mang.
goto :fail

:app_failed
echo [LOI] Ung dung da dung do loi. Xem thong bao phia tren.
goto :fail

:fail
echo.
pause
exit /b 1
