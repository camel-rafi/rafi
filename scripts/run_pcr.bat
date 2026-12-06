@echo off
rem RaFi 녹화 점군(.pcr) 다시 돌리기. 한 점군에서 경보와 자세를 같이 만든다
rem 레이더 없이 "경보 위치와 자세가 맞는지" 확인하는 용도
chcp 65001 >nul
cd /d "%~dp0.."

rem ===== 환경에 맞게 바꾸는 값 =====
set "POSE_DIR=C:\Users\lissa\Desktop\4-1\캡디1\RadarStudio_Mapper_20261205\RadarStudio_Mapper_20261205"
set "SG_RADAR_TOOLS=C:\Users\lissa\Desktop\4-1\캡디1\tool\sg-radar-tools"
set "REC_DIR=%SG_RADAR_TOOLS%\recordings\record_1111"
set "CLIP=danger_sandbox_low_stand_hs_1.pcr"
set "STALL=config/radar/stall_1111.json"
set "SPEED=1.0"
set "SERVER=http://127.0.0.1:8000"
rem =================================

set "RAFI_POSE_URL=http://127.0.0.1:8765"
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

if not exist "%SG_RADAR_TOOLS%\tools\pcr\pcr_loader.py" (
  echo [오류] sg-radar-tools 폴더가 없습니다: %SG_RADAR_TOOLS%
  echo        이 파일을 메모장으로 열어 SG_RADAR_TOOLS 값을 고쳐 주세요.
  pause
  exit /b 1
)
if not exist "%REC_DIR%\%CLIP%" (
  echo [오류] 녹화 파일이 없습니다: %REC_DIR%\%CLIP%
  echo        아래 목록에서 하나 골라 이 파일의 CLIP 값을 바꾸세요.
  echo.
  dir /b "%REC_DIR%\danger_*.pcr"
  pause
  exit /b 1
)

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
echo [1/3] 자세 프로그램 (같은 점군을 받음)
start "자세 프로그램" /d "%POSE_DIR%" cmd /k python -m radar_pose --source push
timeout /t 4 >nul
:pose_done

echo [2/3] 서버
start "RaFi 서버" cmd /k uvicorn --factory rafi.server.app:create_app --port 8000
timeout /t 6 >nul

echo [3/3] 녹화 다시 돌리기: %CLIP%
start "경보 판단 (녹화)" cmd /k python -m rafi.radar.run --replay "%REC_DIR%\%CLIP%" --bg-folder "%REC_DIR%" --stall %STALL% --speed %SPEED% --post %SERVER%/api/v1/messages --pose-url %RAFI_POSE_URL%
timeout /t 3 >nul
start "" %SERVER%/

echo.
echo 경보와 자세가 같은 점군에서 나옵니다. 둘이 맞는지 여기서 확인할 수 있습니다.
echo 다른 상황을 보려면 이 파일의 CLIP 값을 바꾸세요. (%REC_DIR%)
pause
