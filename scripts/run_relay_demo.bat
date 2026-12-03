@echo off
rem RaFi demo: switch between recording (Radar Emulator on kb PC) and live radar.
rem Run on the dashboard PC (Hee-seon PC) by double-click.
rem First time only: pip install -e ".[radar,server]"
rem                  apply scripts\sg-radar-tools-studio.patch to sg-radar-tools and build Release x64 (docs\radar-relay.md)
rem Keep this file ASCII only: cmd misreads lines in UTF-8 batch files that contain Korean.
cd /d "%~dp0.."

rem ===== Values for this PC (an environment variable with the same name overrides each one) =====
rem [CHECK AND CHANGE!!] = check before every demo and change if needed (see "Addresses" in docs\radar-relay.md)

rem [CHECK AND CHANGE!!] kb PC address. Changes whenever the network changes. Run ipconfig on the kb PC.
if not defined KB_IP set "KB_IP=192.168.30.x"
if not defined EMU_PORT set "EMU_PORT=29172"
rem [CHECK AND CHANGE!!] Radar address. Radar AP mode: always 192.168.30.1. Radar on another network: find its address there.
if not defined RADAR_IP set "RADAR_IP=192.168.30.1"
rem [CHECK AND CHANGE!!] sg-radar-tools folder on THIS PC (once per PC).
if not defined SG_RADAR_TOOLS set "SG_RADAR_TOOLS=C:\path\to\sg-radar-tools"
rem Empty-stall recordings (record_1111). Change only if the folder is somewhere else.
if not defined BG_FOLDER set "BG_FOLDER=%SG_RADAR_TOOLS%\recordings\record_1111"
if not defined STALL set "STALL=config\radar\stall_1111.json"
if not defined SERVER_PORT set "SERVER_PORT=8000"
rem =============================================================================================

if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

set "STUDIO_DIR=%SG_RADAR_TOOLS%\bin\radar-studio"
if not exist "%STUDIO_DIR%\radar-studio.exe" (
  echo [ERROR] Radar Studio not found: %STUDIO_DIR%\radar-studio.exe
  echo         Open this file in Notepad and fix SG_RADAR_TOOLS, or build sg-radar-tools.
  pause
  exit /b 1
)
if not exist "%BG_FOLDER%\empty_start_closed_door.pcr" (
  echo [ERROR] Empty-stall recording not found: %BG_FOLDER%
  echo         Copy the record_1111 folder and fix BG_FOLDER.
  pause
  exit /b 1
)
if "%KB_IP%"=="192.168.30.x" (
  echo [ERROR] Set KB_IP to the kb PC address ^(run ipconfig on the kb PC^).
  pause
  exit /b 1
)
python -c "import numpy, uvicorn, fastapi, rafi" 2>nul
if errorlevel 1 (
  echo [ERROR] Python packages missing. In the rafi folder run:  python -m pip install -e ".[radar,server]"
  pause
  exit /b 1
)

echo [1/4] Server (port %SERVER_PORT%)
start "RaFi server" cmd /k python -m uvicorn --factory rafi.server.app:create_app --host 0.0.0.0 --port %SERVER_PORT%
timeout /t 5 >nul

echo [2/4] Relay (recording %KB_IP%:%EMU_PORT% / radar %RADAR_IP%:29172)
start "Relay" cmd /k python scripts\radar_switch.py --radar %RADAR_IP% --emu %KB_IP%:%EMU_PORT%
timeout /t 3 >nul

echo [3/4] Detector
start "Detector" cmd /k python -m rafi.radar.run --host 127.0.0.1 --stall %STALL% --bg-folder "%BG_FOLDER%" --post http://127.0.0.1:%SERVER_PORT%/api/v1/messages
timeout /t 2 >nul

echo [4/4] Radar Studio
set "SG_STUDIO_HOST=127.0.0.1"
start "" /d "%STUDIO_DIR%" "%STUDIO_DIR%\radar-studio.exe"

start "" http://127.0.0.1:%SERVER_PORT%/
start "" http://127.0.0.1:29180/

echo.
echo  - Studio: menu Sensor - Auto Connect (connects to the relay).
echo  - Switch: buttons at http://127.0.0.1:29180/  Switch while the emulator shows the empty stall.
echo  - Windows: "RaFi server", "Relay", "Detector". To stop: Ctrl+C in each, then close.
echo.
pause
