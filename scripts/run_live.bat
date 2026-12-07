@echo off
rem RaFi 실물 레이더 실험. 자세 프로그램 + 경보 판단을 켠다
rem 서버는 이 배치가 안 띄운다 - RaFi-Demo(RF 쪽) 런처가 띄우는 서버(포트 18765) 하나를 같이 쓴다
rem 그래서 이 배치를 켜기 전에 RaFi-Demo(START_RaFi.bat)를 먼저 켜 둬야 한다
rem 처음 한 번: pip install -e ".[dev,radar,server]"
chcp 65001 >nul
cd /d "%~dp0.."

rem ===== 환경에 맞게 바꾸는 값 =====
set "POSE_DIR=C:\Users\lissa\Desktop\4-1\캡디1\RadarStudio_Mapper_20261205\RadarStudio_Mapper_20261205"
rem 레이더가 아니라 중계기(radar_switch.py)에 붙는다. 이 PC의 중계기면 127.0.0.1, kb PC의 중계기면 192.168.30.11
set "RADAR_HOST=127.0.0.1"
set "SG_RADAR_TOOLS=C:\Users\lissa\Desktop\4-1\캡디1\tool\sg-radar-tools"
set "STALL=config/radar/stall_1205.json"
rem 배경으로 칠 기준: 빈 칸 녹화 프레임의 이 비율 이상 찍힌 칸 (기본 0.10). 빈 칸에서 위치가 흔들리는 고정 반사가 오탐을 내서 0.02로 낮춤
set "BG_MIN_RATE=0.02"
rem 빈 칸 녹화 폴더 (stall json의 empty_files 이름의 .pcr가 있어야 함)
set "BG_FOLDER=C:\Users\lissa\Desktop\4-1\캡디1\tool\sg-radar-tools\recordings\record_1205"
rem RaFi-Demo가 기본으로 띄우는 포트. RaFi-Demo를 먼저 켜 두면 보통 이 포트를 그대로 씀
set "SERVER=http://127.0.0.1:18765"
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
if not exist "%BG_FOLDER%\" (
  echo [오류] 빈 칸 녹화 폴더가 없습니다: %BG_FOLDER%
  echo        이 파일을 메모장으로 열어 BG_FOLDER 값을 고쳐 주세요.
  pause
  exit /b 1
)
python -c "import numpy" >nul 2>&1 || echo [주의] numpy가 없어 자세 프로그램이 안 켜질 수 있습니다. pip install numpy

set "SERVER_UP=0"
where curl >nul 2>&1
if %errorlevel%==0 (
  curl -s -m 2 %SERVER%/api/v1/rooms >nul 2>&1
  if not errorlevel 1 set "SERVER_UP=1"
)
if "%SERVER_UP%"=="0" (
  echo [주의] %SERVER% 서버가 아직 안 보입니다.
  echo        RaFi-Demo^(START_RaFi.bat^)를 먼저 켜고 대시보드가 뜬 뒤에 이 배치를 실행하세요.
  echo        그래도 자세 프로그램만 먼저 켜고 대기하려면 아무 키나 누르세요. ^(RaFi-Demo를 아직 안 켰으면 Ctrl+C로 중단^)
  pause >nul
)

set "POSE_RUNNING=0"
where curl >nul 2>&1
if %errorlevel%==0 (
  curl -s -m 2 http://127.0.0.1:8765/health >"%TEMP%\rafi_pose_health.json" 2>nul
  if not errorlevel 1 set "POSE_RUNNING=1"
)

if "%POSE_RUNNING%"=="1" (
  findstr /c:"push" "%TEMP%\rafi_pose_health.json" >nul 2>&1
  if errorlevel 1 (
    echo [오류] 8765 포트에 이미 다른 모드의 자세 프로그램이 켜져 있습니다.
    type "%TEMP%\rafi_pose_health.json"
    echo.
    echo        이 파일은 push 모드가 필요합니다. 먼저 그 창을 닫고 다시 실행하세요.
    pause
    exit /b 1
  )
  echo [1/2] 자세 프로그램 - 이미 켜져 있어 그대로 씁니다
) else (
  echo [1/2] 자세 프로그램 ^(점군 받기^)
  rem Small per-frame matrix operations share this PC with the dashboard.
  setlocal
  set "OPENBLAS_NUM_THREADS=1"
  set "MKL_NUM_THREADS=1"
  start "자세 프로그램" /d "%POSE_DIR%" cmd /k python -m radar_pose --source push
  endlocal
  timeout /t 4 >nul
)

echo.
echo --- 자세 프로그램 상태 ---
where curl >nul 2>&1 && curl -s http://127.0.0.1:8765/health
echo.
echo --- 서버(RaFi-Demo)가 본 자세 연동 ---
echo     RAFI_POSE_URL을 주고 RaFi-Demo를 (다시) 켰어야 여기서 enabled: true가 나온다
where curl >nul 2>&1 && curl -s %SERVER%/api/v1/pose/status
echo.

echo [2/2] 경보 판단 (중계기 %RADAR_HOST% 연결)
echo        배경은 빈 칸 녹화에서 만듭니다: %BG_FOLDER% ^(기준 %BG_MIN_RATE%^)
start "경보 판단" cmd /k python -m rafi.radar.run --host %RADAR_HOST% --stall %STALL% --bg-folder "%BG_FOLDER%" --bg-min-rate %BG_MIN_RATE% --post %SERVER%/api/v1/messages --pose-url %RAFI_POSE_URL%
timeout /t 3 >nul
start "" %SERVER%/

echo.
echo 창이 떴습니다. 끝낼 때는 각 창에서 Ctrl+C를 누르세요.
echo 레이더에 직접 연결하는 것은 '경보 판단' 하나뿐입니다.
echo 서버와 RF 수집기(Pi)는 이 배치가 켜지 않습니다 - RaFi-Demo 쪽에서 그대로 띄우세요.
pause
