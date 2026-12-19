@echo off
setlocal enabledelayedexpansion

REM ==========================================================
REM GAssetVault Windows Packaging Script (PyInstaller + Inno)
REM ==========================================================

cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment .venv...
    python -m venv .venv || goto :error
)

set "PY=.venv\Scripts\python.exe"

set "APP_VERSION="
for /f "delims=" %%v in ('"%PY%" scripts\get_version.py') do set "APP_VERSION=%%v"
if not defined APP_VERSION goto :error
if not "%~1"=="" if not "%~1"=="%APP_VERSION%" goto :error
echo [INFO] Building GAssetVault version %APP_VERSION%

echo [2/4] Installing project and PyInstaller dependencies...
"%PY%" -m pip install --upgrade pip || goto :error
"%PY%" -m pip install -e ".[build]" || goto :error

echo [3/4] Building onedir bundle with GAssetVault.spec...
"%PY%" -m PyInstaller --noconfirm --clean GAssetVault.spec || goto :error

echo [4/4] Checking Inno Setup (ISCC.exe)...
set "ISCC="
where iscc >nul 2>nul && for /f "delims=" %%i in ('where iscc') do set "ISCC=%%i"
if "%ISCC%"=="" if exist "D:\Program Files\Inno Setup 7\ISCC.exe" set "ISCC=D:\Program Files\Inno Setup 7\ISCC.exe"
if "%ISCC%"=="" if exist "C:\Program Files\Inno Setup 7\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 7\ISCC.exe"
if "%ISCC%"=="" if exist "C:\Program Files (x86)\Inno Setup 7\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 7\ISCC.exe"
if "%ISCC%"=="" if exist "D:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=D:\Program Files\Inno Setup 6\ISCC.exe"
if "%ISCC%"=="" if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if "%ISCC%"=="" if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
    echo.
    echo [WARN] Inno Setup not found. Portable bundle is ready at:
    echo        %cd%\dist\GAssetVault\
    echo        To build GAssetVault-Setup-%APP_VERSION%.exe, install Inno Setup 6:
    echo        https://jrsoftware.org/isinfo.php
    exit /b 0
)

echo Compiling Windows installer with: "%ISCC%"
"%ISCC%" /DMyAppVersion=%APP_VERSION% "scripts\installer.iss" || goto :error

echo.
echo [DONE] Windows installer created:
echo        %cd%\dist\GAssetVault-Setup-%APP_VERSION%.exe
exit /b 0

:error
echo.
echo [ERROR] Build failed with exit code %errorlevel%.
exit /b 1
