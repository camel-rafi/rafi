# Radar Emulator 수정: 한 번 클릭 재생

시연에서 녹화(.pcr)를 버튼 한 번으로 처음부터 끝까지 보여 주기 위한 Radar Emulator 수정이다.
sg-radar-tools 저장소에 적용하는 패치 `scripts/sg-radar-tools-emulator.patch`로 올린다.

## 바뀌는 점

| 기능 | 원래 | 수정 후 |
|---|---|---|
| 버튼 재생 | 누르고 있는 동안만 재생. 녹화의 **무작위 위치**부터 시작 | Control Panel의 **Click plays whole record once**(기본 켬): 한 번 클릭하면 **첫 프레임부터 끝까지** 재생하고 Default record로 돌아감. 재생 중 같은 버튼을 다시 누르면 멈춤. 체크를 끄면 원래 방식 |
| 재생 상태 | - | Control Panel Status에 `Once  <녹화 이름>` (재생이 끝나면 `-`) |
| 송출 포트 | 29172 고정 | 환경 변수 `SG_EMULATOR_PORT`로 변경 (예: 29173). 같은 PC에서 중계기(`radar_switch.py`, 29172)와 함께 쓸 때 필요 |
| HTTP 8000 | 다른 프로그램이 8000을 쓰면 에뮬레이터가 아예 안 켜짐 | 8000을 건너뛰고 송출 포트만 연다. 8000 소켓의 `reuse_address`를 빼서 다른 서버와 8000을 나눠 쓰다 요청을 가로채는 일이 없게 함 |

고친 파일: `radar-emulator/src/core/playback_controller.{h,cpp}`, `radar-emulator/src/ui/window/launchpad_window.cpp`, `radar-emulator/src/ui/window/control_window.cpp`, `radar-emulator/src/device/mock_server.cpp`.

## 적용과 빌드 (한 번)

Radar Emulator를 닫은 뒤 PowerShell에서:

```powershell
cd <sg-radar-tools 폴더>
git apply --ignore-whitespace <rafi 폴더>\scripts\sg-radar-tools-emulator.patch
$msb = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -prerelease -requires Microsoft.Component.MSBuild -find "MSBuild\**\Bin\MSBuild.exe" | Select-Object -First 1
& $msb sg-radar-tools.slnx /p:Configuration=Release /p:Platform=x64 /m
```

- `오류 0개`가 나오면 `bin\radar-emulator\radar-emulator.exe`가 새로 만들어진 것이다.
- 폴더 소유자가 관리자라서 git이 `dubious ownership`을 내면 그 메시지에 나온 `git config --global --add safe.directory …`를 한 번 실행한다.
- Visual Studio 2026(v145 도구 집합)이 필요하다.

## 사용법

1. 에뮬레이터를 켜고 Open Folder로 녹화 폴더(예: `record_1111`)를 연다.
2. **Default record**를 빈 칸 녹화(`empty_start_closed_door.pcr`)로 고른다. 버튼을 누르지 않을 때와 재생이 끝난 뒤 이 녹화가 나간다.
3. `danger_…` 같은 버튼을 **한 번 클릭**한다. 손을 떼도 끝까지 재생되고(버튼이 갈색, `LIVE`) 끝나면 DEFAULT로 돌아온다.
   - 녹화 길이는 프레임 수 ÷ 20 FPS다. 2314프레임이면 약 2분.
4. 같은 PC에서 중계기와 함께 쓸 때만 포트를 바꿔 켠다.
   ```powershell
   $env:SG_EMULATOR_PORT = "29173"
   & "<sg-radar-tools 폴더>\bin\radar-emulator\radar-emulator.exe"
   ```
   에뮬레이터를 다른 PC에서 켜면(시연 구성) 그냥 켜면 된다(29172).

## 확인한 것

- 가짜 녹화로 재생 순서를 시험: 빈 칸 → 클릭 → 0, 1, … 9 → 빈 칸. 재생 중 다시 클릭하면 바로 빈 칸. 누르고 있는 원래 방식도 그대로.
- kb PC(Windows, VS 2026)에서 빌드 오류 0개, 한 번 클릭 재생과 `SG_EMULATOR_PORT=29173`을 실제로 확인(2026-12-03).
