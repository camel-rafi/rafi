# 녹화 ↔ 실제 레이더 전환 (중계기)

시연에서 녹화(Radar Emulator)와 실제 레이더를 버튼 하나로 바꾼다.
Radar Studio(포인트 클라우드)와 탐지기(대시보드 경보)가 같은 데이터를 받으므로 두 화면이 함께 바뀐다.
대시보드 PC에서 `scripts\run_relay_demo.bat` 하나로 서버·중계기·탐지기·Studio를 켠다.

```
kb PC: Radar Emulator (29172) ─┐
                               ├─▶ 대시보드 PC: scripts/radar_switch.py (29172) ─┬─▶ Radar Studio
실제 레이더 (192.168.30.1) ────┘                                                  └─▶ rafi.radar.run → 서버 → 대시보드
```

- 레이더는 연결을 하나만 받는다(`src/rafi/radar/pose_forward.py` 주석). 그래서 레이더에는 중계기만 붙고, Studio와 탐지기는 중계기에서 받는다.
- 중계기는 두 소스에 늘 붙어 있다. 전환은 다음 패킷부터 바로 적용되고, 패킷 단위로만 넘겨서 전환 순간 데이터가 섞이지 않는다.
- 중계기는 표준 라이브러리만 쓴다.

## 파일

| 파일 | 내용 |
|---|---|
| `scripts/radar_switch.py` | 중계기. 전환 버튼 페이지 `http://127.0.0.1:29180/` |
| `scripts/run_relay_demo.bat` | 대시보드 PC에서 더블클릭하면 서버·중계기·탐지기·Studio·브라우저를 켠다 |
| `scripts/sg-radar-tools-studio.patch` | Radar Studio 수정: 환경 변수 `SG_STUDIO_HOST`로 붙을 주소를 정함 |

에뮬레이터의 한 번 클릭 재생은 별도 문서 `docs/emulator-play-once.md`(브랜치 `radar/emulator-play-once`)에 있다. 전환에는 없어도 된다.

## 주소 (시연 전에 확인)

**[확인하고 바꿔야함!!]** 표시가 붙은 값은 망이 바뀌거나 PC가 바뀌면 달라진다. 시연 전에 매번 확인한다. `.bat`에는 한글을 넣을 수 없어서 같은 표시를 `[CHECK AND CHANGE!!]`로 적었다.

| 값 | 어디에 넣나 | 지금 값 | 바뀌나 |
|---|---|---|---|
| `KB_IP` (kb PC 주소) | `run_relay_demo.bat` | 비어 있음 (`192.168.30.x`, 안 바꾸면 실행이 멈춤) | **[확인하고 바꿔야함!!]** 망에 붙을 때마다 kb PC에서 `ipconfig` |
| `RADAR_IP` (레이더 주소) | `run_relay_demo.bat` | `192.168.30.1` | 레이더 AP 모드면 고정. **[확인하고 바꿔야함!!]** 레이더를 다른 망(핫스팟·공유기)에 붙였으면 그 망에서 받은 주소 |
| Pi 수집기의 `server` | Pi 설정 | `http://<대시보드 PC 주소>:8000` | **[확인하고 바꿔야함!!]** 대시보드 PC가 받은 주소. Pi에서 `python -m rafi.rf.collector check --find-server`로 찾을 수 있음. 대시보드 PC의 Windows 핫스팟에 붙으면 `192.168.137.1` 고정 |
| `SG_RADAR_TOOLS` | `run_relay_demo.bat` | `C:\path\to\sg-radar-tools` | **[확인하고 바꿔야함!!]** PC마다 한 번 |
| `127.0.0.1` | `.bat` 안 (Studio, 탐지기, 서버) | 고정 | 안 바꿈. 같은 PC 안의 연결 |
| 포트 29172 / 29180 / 8000 | `.bat` 안 | 고정 | 안 바꿈. 레이더·에뮬레이터 스트림 / 전환 페이지 / 서버 |

### 레이더 AP 모드에서 kb PC와 Pi를 대시보드 PC에 잇기

대시보드 PC의 내장 Wi-Fi는 레이더 AP(`RETINA-4SN-XXXX`)에 붙는다. kb PC와 Pi는 대시보드 PC에만 닿으면 된다(레이더에는 안 붙음).

| | 방법 | `KB_IP` / Pi `server` |
|---|---|---|
| A | kb PC와 Pi 내장 Wi-Fi(`wlan0`)도 레이더 AP에 붙음. Pi: `sudo nmcli dev wifi connect "RETINA-4SN-XXXX" password "<비밀번호>" ifname wlan0` | kb PC의 192.168.30.x / `http://<대시보드 PC의 192.168.30.x>:8000` |
| B | kb PC와 대시보드 PC를 랜선으로 바로 연결, 양쪽에 고정 주소(관리자 PowerShell: `New-NetIPAddress -InterfaceAlias "이더넷" -IPAddress 192.168.50.1 -PrefixLength 24`, kb PC는 `.2`) | `192.168.50.2` |
| C | 대시보드 PC에 USB 무선랜을 꽂아 핫스팟(또는 학교 Wi-Fi)에 붙이고, kb PC와 Pi도 그 망에 붙음 | 그 망에서 받은 주소 |

- A는 레이더 AP가 붙은 기기끼리 통신을 시켜 주는지 아직 확인하지 않았다. kb PC에서 `python -m http.server 29172`를 띄우고 대시보드 PC 브라우저로 `http://<KB_IP>:29172`가 열리는지 먼저 본다. 안 되면 B나 C.
- Pi의 모니터 모드 어댑터는 듣기 전용이라 서버로 보내는 데 쓰지 않는다.
- kb PC는 29172, 대시보드 PC는 8000(Pi가 붙음)을 방화벽에서 연다. 처음 켤 때 뜨는 창에서 **개인·공용 둘 다** 허용한다.

## 대시보드 PC에서 한 번 준비

1. **rafi 패키지 설치** (rafi 폴더, `.venv`를 쓰면 그 안에):
   ```powershell
   python -m pip install -e ".[radar,server]"
   ```
2. **Radar Studio 수정본 빌드.** 레이더 AP 모드(레이더가 192.168.30.1)에서는 Studio의 Auto Connect가 망을 앞에서부터 훑어 레이더를 먼저 잡아, 중계기와 레이더 연결을 다툰다. 패치를 적용하면 `SG_STUDIO_HOST=127.0.0.1`로 Studio가 중계기에 바로 붙는다(`run_relay_demo.bat`가 넣어 줌).
   ```powershell
   cd <sg-radar-tools 폴더>
   git apply --ignore-whitespace <rafi 폴더>\scripts\sg-radar-tools-studio.patch
   $msb = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -prerelease -requires Microsoft.Component.MSBuild -find "MSBuild\**\Bin\MSBuild.exe" | Select-Object -First 1
   & $msb sg-radar-tools.slnx /p:Configuration=Release /p:Platform=x64 /m
   ```
   빌드 전에 Studio와 Emulator를 닫는다. Visual Studio 2026(v145)이 필요하다.
3. 빈 칸 녹화 폴더 `record_1111`(`empty_start_closed_door`, `empty_end_hs`, `empty_end_kb`)을 대시보드 PC에도 둔다.
4. `scripts\run_relay_demo.bat`를 메모장으로 열어 맨 위 `[CHECK AND CHANGE!!]` 줄 아래 값을 고친다(위 "주소" 표).
   - `KB_IP`: 녹화를 트는 PC(kb PC) IP **[확인하고 바꿔야함!!]**
   - `RADAR_IP`: 레이더 IP (AP 모드면 192.168.30.1) **[확인하고 바꿔야함!!]**
   - `SG_RADAR_TOOLS`: sg-radar-tools 폴더 **[확인하고 바꿔야함!!]**
   - `BG_FOLDER`: `record_1111` 폴더 (기본은 `SG_RADAR_TOOLS\recordings\record_1111`)
   - 이 파일에는 한글을 넣지 않는다. cmd가 UTF-8 한글이 든 .bat의 줄을 잘못 읽어 명령이 실행되지 않는 일이 있었다.

## 시연 순서

**kb PC (녹화)**
1. Radar Emulator를 켜고 Open Folder로 `record_1111`을 연다. Default record는 `empty_start_closed_door.pcr`.
2. 처음 켤 때 뜨는 Windows 방화벽 창에서 허용한다(대시보드 PC가 29172로 붙음).
3. `ipconfig`로 kb PC IP를 확인해 대시보드 PC 담당에게 알려 준다. **[확인하고 바꿔야함!!]** 망에 다시 붙으면 바뀔 수 있다.

**대시보드 PC**
1. `scripts\run_relay_demo.bat`를 더블클릭한다. 점검(Studio, 빈 칸 녹화, KB_IP, 파이썬 패키지)을 통과하면 창 세 개(**RaFi server**, **Relay**, **Detector**)와 Radar Studio, 브라우저 두 개(대시보드, 전환 페이지)가 뜬다.
2. Studio에서 메뉴 Sensor → Auto Connect. Console에 `connecting directly to 127.0.0.1 (SG_STUDIO_HOST)`가 나오면 된다.
3. 확인
   - Relay 창: `[emu] 연결됨`, `[radar] 연결됨`
   - Detector 창: `탐지 시작` 뒤 `radar.occupancy`가 1초마다
   - 대시보드: "행동 감지 센서"가 초록

| 창 | 정상일 때 |
|---|---|
| RaFi server | `Uvicorn running on …`, 이어서 `POST /api/v1/messages … 200` |
| Relay | `[emu] 연결됨`, `[radar] 연결됨`, `[상태] *emu 20.0 pkt/s …` |
| Detector | `탐지 시작`, `radar.occupancy` 줄 |

## 전환

브라우저 `http://127.0.0.1:29180/`의 **[녹화 (에뮬레이터)] / [실제 레이더]** 버튼을 누른다. 지금 소스, 연결 상태, 초당 패킷 수가 같은 페이지에 나온다. 명령으로도 된다:
```powershell
irm http://127.0.0.1:29180/use/radar
irm http://127.0.0.1:29180/use/emu
irm http://127.0.0.1:29180/status | ConvertTo-Json -Depth 4
```

## 끄기

Detector 창에서 Ctrl+C(열린 경보를 닫고 끝남) → Relay, RaFi server 창 닫기 → Studio 닫기. 한 번에 끄려면:
```powershell
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'rafi\.radar|radar_switch|rafi\.server' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Stop-Process -Name radar-studio -Force -ErrorAction SilentlyContinue
```

## 주의

- **빈 칸 장면에서 전환한다.** 전환해도 탐지기를 다시 켜지 않으므로 판단 상태(배경, 서 있던 키)가 이어진다. 사람이 있는 녹화 장면에서 바꾸면 '사람 점 사라짐' 같은 가짜 판단이 날 수 있다.
- 전환 전에 녹화로 뜬 경보를 대시보드에서 확인 처리한다. 확인 안 된 같은 칸 경보에 새 사건이 합쳐진다.
- 녹화와 실시간이 같은 칸 설정(`stall_1111.json`)을 쓰므로 레이더는 11-11 녹화 때와 같은 자리·각도(높이 2.0 m, 아래로 약 42°)에 둔다.
- 지금 보내는 소스가 데이터를 안 보내면(에뮬레이터에 녹화를 안 열었거나 꺼짐) Detector 창에 `TimeoutError`가 5초마다 나고 대시보드 센서가 빨개진다. 녹화를 열면 저절로 이어진다.
- 시연 중 에뮬레이터를 껐다 켜야 하면 먼저 레이더로 전환해 둔다.
- 탐지기는 하나만 띄운다. 두 개면 같은 경보가 두 번 올라간다.
- 레이더 AP 모드에 대시보드 PC와 kb PC, Pi가 함께 붙어 서로 통신되는지는 시연 장소에서 먼저 확인한다("주소" 절의 A).

## PC 한 대로 미리 시험하기

에뮬레이터도 같은 PC에서 켜야 하므로 에뮬레이터 패치(`docs/emulator-play-once.md`)가 필요하다. 에뮬레이터는 `SG_EMULATOR_PORT=29173`, 서버는 에뮬레이터가 8000을 쓰므로 8001로 연다. `run_relay_demo.bat`는 고치지 않고 값만 넘긴다:

```powershell
$env:SG_EMULATOR_PORT = "29173"
Start-Process "<sg-radar-tools 폴더>\bin\radar-emulator\radar-emulator.exe"
$env:KB_IP = "127.0.0.1"; $env:EMU_PORT = "29173"; $env:SERVER_PORT = "8001"
$env:SG_RADAR_TOOLS = "<sg-radar-tools 폴더>"
.\scripts\run_relay_demo.bat
```

## 확인한 것 (2026-12-03, kb PC 한 대)

에뮬레이터(29173) + 중계기 + 탐지기 + Studio(SG_STUDIO_HOST) + 서버(8001)로, 녹화 경보가 Studio와 대시보드에 함께 뜨고 `use/radar`로 실제 레이더(AP 모드, 약 20 pkt/s)로 전환되는 것을 확인했다. 가짜 소스 두 개로 전환 중 패킷 깨짐 0, 받는 쪽 연결 유지도 확인했다.
