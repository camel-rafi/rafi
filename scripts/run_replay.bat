@echo off
rem RaFi 레이더 없이 눈으로 확인. 자세 재생 + 서버 + 가짜 경보를 한 번에 켠다
rem 여기서 경보와 자세는 서로 다른 자료다. 화면이 도는지만 보는 용도
chcp 65001 >nul
cd /d "%~dp0.."

rem ===== 환경에 맞게 바꾸는 값 =====
set "POSE_DIR=C:\Users\lissa\Desktop\4-1\캡디1\RadarStudio_Mapper_20261205\RadarStudio_Mapper_20261205"
set "SCENARIO=radar-only"
set "SERVER=http://127.0.0.1:8000"
rem =================================

set "RAFI_POSE_URL=http://127.0.0.1:8765"
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"

if not exist "%POSE_DIR%\radar_pose" (
  echo [알림] 자세 프로그램 폴더가 없어 자세 없이 켭니다: %POSE_DIR%
  set "RAFI_POSE_URL="
  goto :pose_done
)

set "POSE_UP="
where curl >nul 2>&1 || goto :pose_start
curl -s -m 2 http://127.0.0.1:8765/health >"%TEMP%\rafi_pose_health.json" 2>nul && set "POSE_UP=1"
if defined POSE_UP (
  findstr /c:"replay" "%TEMP%\rafi_pose_health.json" >nul 2>&1
  if errorlevel 1 (
    echo [오류] 8765 포트에 이미 다른 모드의 자세 프로그램이 켜져 있습니다.
    type "%TEMP%\rafi_pose_health.json"
    echo.
    echo        이 파일은 replay 모드가 필요합니다. 먼저 그 창을 닫고 다시 실행하세요.
    pause
    exit /b 1
  )
  echo [1/3] 자세 프로그램 - 이미 켜져 있어 그대로 씁니다
  goto :pose_done
)
:pose_start
echo [1/3] 자세 프로그램 (녹화 점군 반복 재생)
start "자세 프로그램" /d "%POSE_DIR%" cmd /k python -m radar_pose --source replay --loop
timeout /t 4 >nul
:pose_done

echo [2/3] 서버
start "RaFi 서버" cmd /k uvicorn --factory rafi.server.app:create_app --port 8000
timeout /t 6 >nul

echo.
echo --- 서버가 본 자세 연동 ---
where curl >nul 2>&1 && curl -s %SERVER%/api/v1/pose/status
echo.

echo [3/3] 가짜 경보 (%SCENARIO%)
start "가짜 경보" cmd /k python -m rafi.sim %SCENARIO%
timeout /t 2 >nul
start "" %SERVER%/

echo.
echo 다른 시나리오를 보려면 '가짜 경보' 창에서 python -m rafi.sim --list 를 쳐 보세요.
echo 여기의 경보와 자세는 서로 다른 자료입니다. 둘이 맞는지 보려면 run_pcr.bat을 쓰세요.
pause
