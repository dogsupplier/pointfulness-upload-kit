@echo off
rem pointfulness-upload-kit, by @pointfulness (https://www.tiktok.com/@pointfulness)
rem Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.
rem
rem Drag an exported video (ProRes or another high-quality master) onto this file.
rem The upload file is saved next to the video.
setlocal
if "%~1"=="" (
    echo Drag your exported video onto make_upload.bat.
    pause
    exit /b 1
)
set "PY=python"
where py >nul 2>nul && set "PY=py -3"

echo.
echo   %~nx1
echo.
echo   1 = SDR (H.264)
echo   2 = HDR - HLG + Dolby Vision, grade J+  (recommended)
echo   3 = HDR10, grade J+
echo   4 = HDR - HLG + Dolby Vision, natural (your edit's own colors, brighter)
echo   5 = HDR10, natural
echo.
set "N="
set /p "N=Pick 1 to 5 and press Enter [2]: "
if "%N%"=="" set "N=2"
set "ARGS="
if "%N%"=="1" set "ARGS=--route sdr"
if "%N%"=="2" set "ARGS=--route hdr --shoulder 0.65 --sat 1.15"
if "%N%"=="3" set "ARGS=--route hdr10 --shoulder 0.65 --sat 1.15"
if "%N%"=="4" set "ARGS=--route hdr"
if "%N%"=="5" set "ARGS=--route hdr10"
if not defined ARGS (
    echo Not 1 to 5.
    pause
    exit /b 1
)

set "I=50"
if "%N%"=="4" set /p "I=Intensity 0-100 (0 = as bright as SDR) [50]: "
if "%N%"=="5" set /p "I=Intensity 0-100 (0 = as bright as SDR) [50]: "
if "%N%"=="4" set "ARGS=%ARGS% --natural %I%"
if "%N%"=="5" set "ARGS=%ARGS% --natural %I%"

rem "%~dp1." not "%~dp1": a trailing backslash before the quote would escape it.
%PY% -X utf8 "%~dp0tiktok_make.py" "%~1" %ARGS% --out-dir "%~dp1."
echo.
pause
