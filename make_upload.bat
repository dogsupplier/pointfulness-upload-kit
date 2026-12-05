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
echo.
set "N="
set /p "N=Pick 1, 2 or 3 and press Enter [2]: "
if "%N%"=="" set "N=2"
set "ARGS="
if "%N%"=="1" set "ARGS=--route sdr"
if "%N%"=="2" set "ARGS=--route hdr --shoulder 0.65 --sat 1.15"
if "%N%"=="3" set "ARGS=--route hdr10 --shoulder 0.65 --sat 1.15"
if not defined ARGS (
    echo Not 1, 2 or 3.
    pause
    exit /b 1
)

rem "%~dp1." not "%~dp1": a trailing backslash before the quote would escape it.
%PY% -X utf8 "%~dp0tiktok_make.py" "%~1" %ARGS% --out-dir "%~dp1."
echo.
pause
