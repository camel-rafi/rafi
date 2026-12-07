@echo off
rem RaFi: switch the relay on kb PC between recording (emulator) and live radar.
rem Run on Hee-seon PC (dashboard PC) by double-click.
rem The relay on kb PC must be started with:  --control 0.0.0.0:29180
rem Keep this file ASCII only: cmd misreads lines in UTF-8 batch files that contain Korean.

rem [CHECK AND CHANGE!!] kb PC address on the radar Wi-Fi (run ipconfig on kb PC, 192.168.30.x)
if not defined KB_IP set "KB_IP=192.168.30.12"

if "%KB_IP%"=="192.168.30.x" (
  echo [ERROR] Open this file in Notepad and set KB_IP to the kb PC address.
  pause
  exit /b 1
)

:menu
echo.
echo  RaFi relay at %KB_IP%:29180
echo    1 = Recording (emulator)
echo    2 = Live radar
echo    3 = Show status
echo    4 = Open switch page in browser
echo    0 = Quit
set "SEL="
set /p "SEL=Select: "
if "%SEL%"=="1" call :use emu
if "%SEL%"=="2" call :use radar
if "%SEL%"=="3" call :status
if "%SEL%"=="4" start "" http://%KB_IP%:29180/
if "%SEL%"=="0" exit /b 0
goto menu

:use
powershell -NoProfile -Command "try { $r = Invoke-RestMethod -TimeoutSec 3 'http://%KB_IP%:29180/use/%1'; Write-Host ('[OK] ' + $r.message) } catch { Write-Host '[ERROR] Cannot reach the relay. Check KB_IP, the radar Wi-Fi, kb PC firewall 29180, and --control 0.0.0.0:29180.' }"
exit /b 0

:status
powershell -NoProfile -Command "try { $s = Invoke-RestMethod -TimeoutSec 3 'http://%KB_IP%:29180/status'; Write-Host ('Active: ' + $s.active); foreach ($p in $s.sources.PSObject.Properties) { if ($p.Value) { Write-Host ('  ' + $p.Name + '  connected=' + $p.Value.connected + '  pkt/s=' + $p.Value.packets_per_s) } }; Write-Host ('Clients: ' + $s.clients.Count) } catch { Write-Host '[ERROR] Cannot reach the relay.' }"
exit /b 0
