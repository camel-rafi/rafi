@echo off
rem RaFi 실물 레이더 실험. 자세 프로그램 + 서버 + 경보 판단을 한 번에 켠다
rem 처음 한 번: pip install -e ".[dev,radar,server]"
chcp 65001 >nul
cd /d "%~dp0.."

rem ===== 환경에 맞게 바꾸는 값 =====
set "POSE_DIR=C:\Users\lissa\Desktop\4-1\캡디1\Radar_dashboard\RadarStudio_dashboard_ready_20261129"
set "RADAR_HOST=192.168.30.1"
set "SG_RADAR_TOOLS=C:\Users\lissa\Desktop\4-1\캡디1\tool\sg-radar-tools"
set "STALL=config/radar/stall_1111.json"
set "LEARN_BG=20"
set "SERVER=http://127.0.0.1:8000"
rem =================================

set "RAFI_POSE_URL=http://127.0.0.1:8765"
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

if not exist "%POSE_DIR%\radar_pose" (
  echo [오류] 자세 프로그램 폴더가 없습니다: %POSE_DIR%
  echo        이 파일을 메모장으로 열어 POSE_DIR 값을 고쳐 주세요.
  pause
  exit /b 1
)
if not exist "%SG_RADAR_TOOLS%\tools\pcr\pcr_loader.py" (
  echo [오류] sg-radar-tools 폴더가 없습니다: %SG_RADAR_TOOLS%
  echo        경보 판단이 켜지지 않습니다. SG_RADAR_TOOLS 값을 고쳐 주세요.
  pause
  exit /b 1
)
python -c "import numpy" >nul 2>&1 || echo [주의] numpy가 없어 자세 프로그램이 안 켜질 수 있습니다. pip install numpy

set "POSE_UP="
where curl >nul 2>&1 || goto :pose_start
curl -s -m 2 http://127.0.0.1:8765/health >"%TEMP%\rafi_pose_health.json" 2>nul && set "POSE_UP=1"
if defined POSE_UP (
  findstr /c:"push" "%TEMP%\rafi_pose_health.json" >nul 2>&1
  if errorlevel 1 (
    echo [오류] 8765 포트에 이미 다른 모드의 자세 프로그램이 켜져 있습니다.
    type "%TEMP%\rafi_pose_health.json"
    echo.
    echo        이 파일은 push 모드가 필요합니다. 먼저 그 창을 닫고 다시 실행하세요.
    pause
    exit /b 1
  )
  echo [1/3] 자세 프로그램 - 이미 켜져 있어 그대로 씁니다
  goto :pose_done
)
:pose_start
echo [1/3] 자세 프로그램 (점군 받기)
start "자세 프로그램" /d "%POSE_DIR%" cmd /k python -m radar_pose --source push
timeout /t 4 >nul
:pose_done

echo [2/3] 서버
start "RaFi 서버" cmd /k uvicorn --factory rafi.server.app:create_app --host 0.0.0.0 --port 8000
timeout /t 6 >nul

echo.
echo --- 자세 프로그램 상태 ---
where curl >nul 2>&1 && curl -s http://127.0.0.1:8765/health
echo.
echo --- 서버가 본 자세 연동 ---
where curl >nul 2>&1 && curl -s %SERVER%/api/v1/pose/status
echo.

echo [3/3] 경보 판단 (레이더 %RADAR_HOST% 연결)
echo        배경을 %LEARN_BG%초 동안 배웁니다. 그동안 칸을 비워 두세요.
start "경보 판단" cmd /k python -m rafi.radar.run --host %RADAR_HOST% --stall %STALL% --learn-bg %LEARN_BG% --post %SERVER%/api/v1/messages --pose-url %RAFI_POSE_URL%
timeout /t 3 >nul
start "" %SERVER%/

echo.
echo 창이 떴습니다. 끝낼 때는 각 창에서 Ctrl+C를 누르세요.
echo 레이더에 직접 연결하는 것은 '경보 판단' 하나뿐입니다.
pause
