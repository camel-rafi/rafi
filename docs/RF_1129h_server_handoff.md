# 서버 담당자 인수인계 · RF 다중 ESP 시연 1129h

2026-11-30 · 대상은 중앙 서버, 공통 메시지, 대시보드를 통합하는 담당자와 검토용 Claude다.

**검토 요청** — 다중 ESP의 RF 판정은 서버에서 동작한다. 통합 전에 ① RF 송신 재시도와 등록 기기 처리 범위, ② 경보 화면의 칸 이름, ③ 경보 진행 중 칸 이동 정책을 결정해 달라. 6대의 5+1 배치는 합성 입력으로 양방향을 검증했고 실물 6대 시험이 남았다.

## 1. 비교 기준과 범위

| 항목 | 기준 |
|---|---|
| 팀 원격 | `camel-rafi/rafi` 기본 브랜치 `main`, 2026-11-30 14:16 KST 읽기 전용 조회 |
| 비교 커밋 | `25acf2885ef554a4738ad145900996ab5382659f` |
| 검토 브랜치 | `codex/rf-demo-1129h` |
| 실행 코드와 배포 설정 커밋 | `1bbeda4470304e7f4b83c3dfb85e881713d5fc5c`. 이어지는 커밋은 이 문서다. |
| 변경 수 | **39개**. 기존 파일 수정 8, 추가 31, 삭제 0. 키트의 팀 저장소 변경분 35개 + 시연 배포 파일 3개 + 이 문서 1개. |
| 원본 대조 | 1129h 배포 패치를 해당 main에 적용하고 당시 키트 `code/rafi`에 있던 소스 트리 110개 파일 전체를 바이트 단위로 대조했다. 모두 일치했다. |
| 이번 시연 범위 | Pi 4·유전원 허브·ESP32-C6 v3, 중앙 서버 1대, 등록 카메라 W3·N02. 실험 키트 바깥의 로컬 SSH 중계·비밀번호 창, 실험 DB·CSV, 과거 회차별 분석 도구는 배포 코드에서 제외했다. |

브랜치는 현재 실행 코드를 검토하기 위한 스냅샷이다. 1129h 키트 전체를 팀 저장소 안에 중첩 복사하지 않고, 팀 저장소의 원래 패키지 경로에 반영했다. 공통 규약 변경과 아래 정책 차이는 팀 합의 전이다.

## 2. 서버 담당자가 먼저 볼 동작 차이

| 경로 | main에서의 동작 | 브랜치에서 달라지는 점 |
|---|---|---|
| Pi → 서버 | `pi-1`의 `rf.window`로 기기별 1초 바이트 통계를 보낸다는 규약. RF 상태는 별도로 전송. | 실제 수집기는 30초 창을 2초마다 갱신해 방향 있는 링크의 특징을 `rf.links`로 보낸다. 상태 주기는 10초. 기존 `rf.window` 입력 경로도 유지한다. |
| 스키마와 호환성 | 공통 모델의 envelope는 1.0. 기존 RF 상태는 채널과 드롭 수 등을 전제로 한다. | 공통 모델이 1.0·1.1을 읽는다. 새 Pi는 1.1을 사용한다. `rf.status`에 센서 목록이 있으면 단일 채널은 생략 가능하다. 서버가 내보내는 기본 스키마 상수는 1.0이다. 기존 서버에 새 Pi만 먼저 붙이면 새 메시지는 검증을 통과하지 못한다. |
| 후보 → 경보 | `rf.window → RfJudge`를 사용하고 발생한 판단을 장치의 고정 `device.room`에 전달한다. | `rf.links → WsJudge` 경로가 추가됐다. 서버가 송신자별 가장 높은 점수의 링크를 골라 사건을 만들고 `record_detection`에 추정 칸을 넘긴다. 추정 칸이 없으면 기존 `device.room`을 쓴다. 레이더 경로·저장소·융합 알고리즘 파일은 그대로다. |
| 관리자 조회 | 장비 상태·경보·공간·기존 WebSocket 제공. | `GET /api/v1/rf/params`는 실제 적용된 점수표, `GET /api/v1/rf/latest`는 Pi별 최신 창 종료 시각과 점수를 제공한다. `GET /api/v1/alerts`의 `room`이 경보 단위 칸의 근거다. RF만으로 발생한 L3에는 칸이 있어도 세부 구역 `roi`가 null일 수 있다. |
| 장비 장애 | 등록한 장치 단위 상태를 표시한다. | 수집기는 수신 중인 ESP가 하나라도 있으면 Pi 전체 `sensor_ok`를 참으로 보고할 수 있다. 6대 준비 여부는 반드시 `payload.sensors[]`의 이름·연결·오류를 각각 확인해야 한다. |

### 메시지에서 실제로 읽을 값

- `rf.links.payload`에는 `window_end`, `window_sec`, `step_sec`, `feature_version`, `links[]`가 들어간다. 링크 한 줄의 식별자는 `sensor, channel, tx, rx, tx_is_ap, src`이다. `tx/rx`는 Pi가 만든 별칭이다.
- `rate, rev_rate` 단위는 **추정 패킷/초**다. 압축 BlockAck의 시작 순번과 비트맵으로 마지막 확인 순번의 전진량을 추정하거나, 수신 가능한 데이터 프레임을 중복 제거해 센다. 영상 업링크 바이트를 역산하는 필드는 없다. `rssi_tx`는 **해당 송신자가 직접 보낸 프레임**에서 얻은 RSSI 중앙값(dBm)이고 `rssi_n`은 표본 수다. AP가 보낸 응답의 RSSI를 카메라의 RSSI로 넣으면 칸 판정이 바뀐다.
- 추가 특징은 `peak_hz, peak_strength, pkts_per_ba, floor3`이다. 주소 종류·선택적 OUI·등록 이름, 전송 시작 추정 시각 `active_since`, 채널 실청취 시간 `observed_sec`도 표현한다. 계산할 수 없는 특징과 RSSI는 null을 허용한다. 채널 고정은 `feat-v1`, 채널 순회 보정은 `feat-v2h`다.
- `rf.status.payload`의 `sensors[]`에서 역할, 채널 목록과 현재 채널, 모드, 초당 시리얼 줄, ESP 버퍼 손실, 펌웨어, 오류를 확인한다. Pi 단위로 `throttled, clock_synced, queue, follow, uncovered`가 붙을 수 있다.
- 새 경로도 기존 `POST /api/v1/messages`와 공통 모델을 쓴다. 서버가 장치 등록·종류를 검사하고 새 메시지인 경우에만 저장 트랜잭션 안에서 판정을 수행한다. `rf.candidate`는 중앙 서버 내부 판단이다. Pi의 채널 추적용 점수는 현장에서 다음에 들을 채널을 정하는 데 사용한다.

### 점수와 칸은 따로 판단한다

현재 `ws-v1`의 관문은 송신량 ≥20 pps, 반복 피크 8~32 Hz, 방향비 ≥1.5다. 방향비의 분모는 `max(rev_rate, 0.5)`다. 관문을 통과하면 주기성 2·3점(피크 세기 100·300 이상, 지정 비콘 배수 제외), 집적도 2점(BlockAck당 새 패킷 ≤6), 지속성 0.5점(바닥 비율 ≥0.5)을 합산한다. 최대 5.5점 중 4점 이상을 후보로 본다. 고정 창의 바닥 비율은 가장 조용한 3초와 3초 구간들의 중앙값을 비교하며, 순회 모드는 실청취 구간으로 보정한다. 2틱 연속 후보면 사건 시작 조건을 충족하고, 3틱 연속 미달하면 사건을 닫는다. 진행 중 갱신 기본 간격은 10초다.

같은 송신자에 대해 서버는 한 틱에서 각 칸의 유효 표본(`rssi_n ≥ 5`) 중 가장 강한 `rssi_tx`를 고른다. 두 칸이 함께 들은 틱을 모아 칸별 중앙값이 큰 곳을 택한다. 시연 설정은 비교 2틱 또는 최대 대기 12초, 차이 6 dB 미만이면 ‘구분 약함’이다. 공동 비교 틱이 전혀 없으면 기다린 뒤 최고 점수 링크를 들은 센서의 칸을 쓴다. 이 근거는 직접 RSSI를 비교한 결과와 구별해서 표시해야 한다.

## 3. 파일별 전체 변경 목록

‘추가’는 기준 main에 그 경로가 없었음을 뜻한다. 아래 39개 경로를 `git diff --name-status 25acf288...HEAD`와 대조할 수 있다.

### 공통 모델, 서버와 대시보드 (8개)

| 상태 | 경로 | 이전 동작과 변경 목적 |
|---|---|---|
| 수정 | `src/rafi/common/messages.py` | 기존 1.0 RF 모델에 `RfLink(s)`, `RfLinksMessage`, 센서별 상태·채널 추적 모델을 추가하고 입력 유니언과 버전 검증을 확장한다. |
| 수정 | `src/rafi/server/app.py` | 기존 window 판정에 links 분기를 추가한다. 시작 시 WS 설정을 읽고 새 조회 API 두 개를 제공하며, 검출 결과의 칸을 융합 함수로 전달한다. |
| 수정 | `src/rafi/server/config.py` | 장치의 고정 칸 설정에 `rf_ws, rf_sensors, rf_room`을 추가한다. 등록 RF 장치·실제 방 이름을 검증하고 (Pi, 센서 이름)별 칸 지도를 만든다. |
| 수정 | `config/rafi.yaml` | 팀 기본 방·장비 설정에 점수표 경로와 다중 칸 설정 예시를 추가한다. 기본 실행과 실제 두 칸 시연 설정은 별도 파일이다. |
| 추가 | `src/rafi/rf/ws.py` | 중앙 서버 판정과 Pi 채널 추적이 함께 쓰는 가중치 모델·계산기다. 점수표 버전, 관문 실패, 가산 근거와 정규화 점수를 일관되게 처리한다. |
| 추가 | `config/rf_ws.yaml` | 확정한 ws-v1의 관문·가중치·사건 시간을 코드 외부에 둔다. 키트 기본값과 다른 가중치로 ws-v1 이름을 재사용하는 것을 검증한다. |
| 추가 | `src/rafi/rf/judge_ws.py` | 방향별 링크 점수 중 송신자 대표를 선택한다. 연속 틱을 사건으로 묶고 RSSI 비교로 최초 칸을 정해 `Detection`과 칸을 함께 반환한다. |
| 수정 | `src/rafi/dashboard/static/js/views/devices.js` | 장비 화면의 메시지 필터·요약을 새 `rf.links`, 다중 센서 상태와 추적 채널에 맞춘다. 경보 제목이나 다중 칸 평면도의 수정은 포함하지 않는다. |

### 펌웨어와 Pi 수집 경로 (15개)

| 상태 | 경로 | 새로 맡는 역할 |
|---|---|---|
| 추가 | `firmware/rafi_rf_sensor/rafi_rf_sensor.ino` | ESP32-C6 v3. 2.4 GHz 수신 이벤트를 링 버퍼에서 USB로 출력한다. 보드 ID·채널 명령·통계와 압축 BlockAck, DATA, 비콘 등 메타데이터를 제공한다. |
| 추가 | `config/rf_pi.example.yaml` | Pi의 일반 설정 예시. 센서, 서버 URL, 등록 장비, 별칭과 송신 큐 등을 설정한다. |
| 추가 | `src/rafi/rf/collector/__init__.py` | 수집기 패키지와 고정·순회 특징 버전 상수를 정의한다. |
| 추가 | `src/rafi/rf/collector/__main__.py` | `ports / check / run / replay` 진입점. 시리얼 리더, 집계, 전송과 독립 상태 주기를 구동한다. |
| 추가 | `src/rafi/rf/collector/config.py` | 센서별 포트·MAC·역할·채널, 창과 순회 시간, 설정 조합 및 미감시 채널을 검증한다. |
| 추가 | `src/rafi/rf/collector/preflight.py` | 운영 전 포트·서버 등록·시간·전원·Wi-Fi 상태 검사와 선택적 보드 응답 검사를 제공한다. |
| 추가 | `src/rafi/rf/collector/system.py` | Pi의 저전압·스로틀 상태, 시간 동기화 상태를 조회한다. |
| 추가 | `src/rafi/rf/collector/serial_io.py` | ESP별 스레드에서 USB 바이트를 일괄 읽고 반쪽 줄을 이어 붙인다. 과도하게 긴 줄을 버리고 포트 단절 후 다시 연결한다. |
| 추가 | `src/rafi/rf/collector/lines.py` | 32비트 마이크로초 카운터의 순환을 처리하고 ID·채널·부팅 등 시리얼 알림을 파싱한다. |
| 추가 | `src/rafi/rf/collector/features.py` | 잘못된 줄·미래 시각을 걸러낸다. BlockAck 순번 전진, 데이터 중복 제거, FFT, 바닥 비율, RSSI와 순회 실청취 시간으로 링크 특징을 계산한다. |
| 추가 | `src/rafi/rf/collector/privacy.py` | Pi 비밀키와 날짜를 이용해 MAC을 별칭화한다. 등록 단말과 통신하는 링크 선택, 라벨, 선택적 OUI 처리를 맡는다. |
| 추가 | `src/rafi/rf/collector/planner.py` | 센서 역할별 채널 순회, 후보 채널 추적, 탐색 센서 고정, 신호가 사라진 뒤의 채널 복귀를 결정한다. |
| 추가 | `src/rafi/rf/collector/collector.py` | 센서별 버퍼와 채널 전환을 관리하고 30초 창의 링크를 2초마다 집계한다. 센서 연결·드롭·추적 상태를 별도 상태 메시지로 만든다. |
| 추가 | `src/rafi/rf/collector/sender.py` | SQLite 송신 큐, HTTP POST, 재시도·거부 처리, HTTP Date 기반 시각 차이 추정을 구현한다. 기존 M2와의 합의 사항은 4절에 있다. |
| 추가 | `src/rafi/rf/collector/diag.py` | 선택한 경우 Pi에 `sensors.csv`와 `windows.csv`를 쓴다. ESP 드롭, 파싱 손실, 지연, 창 준비와 점수 탈락을 분리해서 볼 수 있다. |

### 실행, 패키징, 검증 자료 (16개)

| 상태 | 경로 | 이전 동작과 변경 목적 |
|---|---|---|
| 수정 | `README.md` | 기존 프로젝트 안내에 ESP → Pi → 중앙 서버의 특징 전송 경로, 실행·판정 안내를 추가한다. |
| 수정 | `pyproject.toml` | RF extra의 기존 Scapy·httpx 의존성을 NumPy·pyserial·PyYAML로 교체한다. 서버·레이더 담당은 각자의 extra를 계속 사용한다. |
| 수정 | `.github/workflows/ci.yml` | 기존 dev·server 설치에 rf extra를 포함해 수집기 테스트에 필요한 의존성을 설치한다. |
| 추가 | `scripts/rf_rescore.py` | 저장한 서버 DB와 JSONL에서 `rf.links`를 읽어 점수표를 다시 적용하고 틱·사건 CSV를 출력한다. |
| 추가 | `tests/rf_links_helpers.py` | 카메라·업로드의 합성 링크, 메시지, 틱을 만드는 공통 테스트 입력이다. |
| 추가 | `tests/test_rf_ws.py` | 관문, 주기·비콘 배수, 집적도·지속성, 결측값과 점수표 검증을 고정한다. |
| 추가 | `tests/test_rf_judge_ws.py` | 연속 틱의 시작·유지·종료, 송신자별 선택, RSSI 칸 선택과 대기 조건을 검증한다. |
| 추가 | `tests/test_rf_links_api.py` | 새 API 입력·거부, 1.0 상태 호환, 장비·점수 조회, 다중 칸 경보 라우팅을 검증한다. |
| 추가 | `tests/test_rf_collector.py` | 시리얼 입력과 특징, 별칭, 큐, 재생, 고정·순회 집계가 공통 모델과 맞는지 검증한다. |
| 추가 | `tests/test_rf_collector_robust.py` | 줄 분할·과대 길이·손상 시각·지원하지 않는 채널에 대한 복구와 진단 카운터를 검증한다. |
| 추가 | `tests/test_rf_planner.py` | 센서 역할·채널 배정·후보 추적·복귀·채널 커버리지와 설정 유효성을 검증한다. |
| 추가 | `tests/test_rf_rescore.py` | 저장된 링크를 불러와 오프라인 점수표 비교와 틱·사건 출력 경로를 검증한다. |
| 추가 | `config/demo/server_2stalls.yaml` | 오늘 실제 서버 설정에서 PC 절대 경로만 배포용 상대 경로로 바꿨다. 2칸, 5대, 칸 비교 6 dB다. |
| 추가 | `config/demo/pi_2stalls.example.yaml` | 실제 수집 주기·채널·역할을 옮겼다. 현장 USB 경로, MAC, 개인 서버 주소와 로컬 데이터 경로는 교체 가능한 예시로 만들었다. |
| 추가 | `scripts/rf_demo_server.py` | 키트의 `verify/serve.py`를 저장소 루트에서 사용할 수 있도록 옮겼다. 사용 예·import 정렬을 바꾸고 실행 로직을 유지했다. |
| 추가 | `docs/RF_1129h_server_handoff.md` | 서버 담당자 검토용인 이 문서. 차이, 협의 사항, 재현 명령과 검증 범위를 함께 기록했다. |

## 4. 통합 전에 서버 담당자가 결정할 사항

1. **전송 및 구버전 호환.** 기존 합의는 httpx, RF 재전송 금지, 1초 `rf.window`와 독립적인 10초 `rf.status`였다. 이번 코드는 urllib를 쓰고 `rf.links`와 상태 메시지를 로컬 큐에 넣는다. 2xx는 제거, 4xx는 제거 후 설정에 따라 거부 기록 저장, 연결 실패·5xx는 1→2→4→최대 5초 간격으로 재전송한다. 기본 상한은 5,000건이며 넘치면 오래된 건부터 버린다. 원래 `message_id`를 보존하므로 같은 메시지의 중복 처리는 막지만, **오래된 최초 송신 메시지**가 뒤늦게 도착했을 때 운영 화면·경보·온라인 상태를 어떻게 다룰지는 별도 문제다. 승인할 송신 정책과 1.0 지원 종료 시점을 명시해 달라.
2. **주소와 필터 시점.** 시연의 `only_registered: true`는 송·수신 중 한쪽이 등록 대상인 링크를 허용한다. 펌웨어에서 Pi로 보내는 시리얼에는 원주소가 있으며, Pi는 수신 이벤트를 임시 처리한 뒤 링크 선택과 별칭화를 수행한다. 서버로는 기본 시연 설정에서 원문 MAC·OUI를 보내지 않는다. 기존의 ‘미등록 내용은 캡처 단계에서 즉시 폐기’와 처리 위치가 다르다. Pi 메모리에서의 임시 처리와 진단 자료 보존 범위를 검토해 달라.
3. **화면에 표시되는 칸.** 서버가 `room=stall-2`로 저장해도 대시보드는 `store.js`에서 첫 방을 선택하고 홈·경보 목록·상세가 `where(alert, state.room)`에 그 방을 넘긴다. 실제 서식 함수를 호출했을 때 두 번째 칸 RF 경보의 제목이 ‘칸 1 · 위치 미상’이 됐다. 12/02에 경보 제목만 `alert.room`의 칸 이름을 쓰도록 고쳤다(`store.js`가 모든 칸을 보관, `dom.js`의 `where()`). 평면도·3D는 여전히 첫 칸만 그린다. 레이더 오프라인 배너에서도 RF가 추정한 칸과 그 안의 세부 위치(ROI)를 구분해 달라.
4. **경보 중 카메라 이동.** 현 판정은 새 사건이 시작될 때 칸을 정하고 같은 사건의 갱신에는 최초 칸과 근거를 유지한다. W3를 켜 둔 채 옮겼을 때 새 RSSI가 계속 들어와도 기존 경보의 칸이 바뀌지 않는 이유다. 이동을 표시하려면 ‘최초 칸’과 ‘현재 추정 칸’의 의미, 근거 누적, 융합·저장·WebSocket 갱신 방식을 먼저 정해 달라.
5. **상태와 배치.** Pi 전체 온라인만으로 두 칸의 수신을 보증할 수 없다. 단독 칸의 ESP가 끊기면 채널 추적과 칸 비교 근거가 약해진다. 대시보드에 센서별 상태와 마지막 공동 비교 시각을 어느 수준까지 보여 줄지 정해 달라. `wait_sec` 이후 단일 센서로 정한 칸과 6 dB 미만의 약한 판정을 사용자가 구분할 수 있어야 한다.
6. **시간 동기화.** `clock_follow_server`는 HTTP Date 오프셋을 이용할 수 있다. NTP 미동기·대기열 재전송 조합에서 시간대 포함 `sent_at`, 창 종료 시각, 서버 수신 시각의 의미와 레이더 융합 허용 범위를 합의해 달라.

## 5. 시연 배치와 실행

**최종 5+1 배치 (12/02).** 1번 칸에 scan 5대가 1~13을 나눠 돈다: `scan-1`=[1,2,3] e1, `scan-2`=[4,5,6] e2, `scan-3`=[7,8,9] e3, `scan-4`=[10,11] e4, `scan-5`=[12,13] e6(새 보드). 13채널을 겹치지 않게 3+3+3+2+2로 나눴다. 2번 칸의 `rssi-1`(e5)은 평소 건물 공유기 채널(예시 5)에 머물다가, scan이 3점 이상 링크를 찾으면 그 채널로 옮겨 두 칸의 RSSI를 비교하게 한다. 찾은 scan은 60초 그 채널에 고정된다. **보드 이름은 USB 포트 순서와 무관하다.** Pi의 센서 이름과 서버 `rf_sensors.pi-1` 키를 일치시킨다. e6의 v3 ID·USB by-id·MAC은 실물 확인 뒤 넣는다. Pi 4의 USB 포트는 4개라 6대는 허브가 필요하며, 6대 동시 수신은 `collector check --probe`와 실물 시험으로 확인한다. 가짜 ESP 6대 끝까지 시험(카메라 칸 1·2 × 공유기 채널·다른 채널, 카메라 끄기)에서 다섯 경우 모두 카메라 칸의 L3가 났고, 2번 칸 ESP는 후보 다음 틱에 따라와 비교 2틱(`wait_sec` 12초 안)으로 칸을 정했다. 1번 칸은 다섯 대 중 유효한 최강 신호가 대표가 되므로 실제 설치 후 양쪽에 카메라를 한 번씩 두고 확인해야 한다.

서버 노트북의 독립 가상환경에서 저장소 루트를 기준으로 실행한다.

```powershell
python -m pip install -e ".[dev,server,rf]"
python scripts/rf_demo_server.py --config config/demo/server_2stalls.yaml --db data/demo/rafi.db --host 127.0.0.1 --port 18765
```

대시보드는 `http://127.0.0.1:18765/#/`이다. 별도 Pi가 루프백 주소에 POST하려면 SSH 터널을 먼저 연결해야 한다. 오늘 실측은 핫스팟 위의 SSH 역방향 포워딩을 썼다. 직접 시연망을 사용하면 서버의 `--host`를 노트북 시연망 IP로, Pi의 `server`를 그 접근 가능한 URL로 설정한다. 기본 `config/rafi.yaml`로 실행하면 이 두 칸 배치가 적용되지 않는다.

Pi에서는 예시를 현장용 경로로 복사한 뒤 실제 보드·카메라 값과 서버 URL을 넣는다. `data/`의 현장 설정·별칭 키·DB는 Git 추적 대상 밖에 둔다.

```bash
python -m pip install -e ".[rf]"
mkdir -p data/demo
cp config/demo/pi_2stalls.example.yaml data/demo/pi_2stalls.yaml
# 현장 값 입력 후, 다른 수집기가 해당 포트를 점유하지 않은 상태에서 실행
python -m rafi.rf.collector ports
python -m rafi.rf.collector check --config data/demo/pi_2stalls.yaml --probe
python -m rafi.rf.collector run --config data/demo/pi_2stalls.yaml
```

## 6. 검증 결과와 검토 순서

| 검증 범위 | 결과 |
|---|---|
| Windows / Python 3.11 독립 가상환경 | 설치 및 Ruff 통과. pytest 363 통과, 1 실패. `tests/test_rf_collector.py::test_replay_command_writes_valid_jsonl`의 재생 결과는 생성됐으나 NTFS에서 POSIX 파일 모드가 정확히 0600이라는 마지막 단언이 실패했다. Windows ACL 보안 상태를 이 단언으로 판단할 수 없다. |
| WSL Ubuntu / Python 3.12, Linux 파일시스템 | Ruff 통과. pytest 362 통과, 레이더 GUI 테스트 2개는 tkinter 미설치로 건너뜀, 실패 0. 두 환경 모두 FastAPI TestClient의 의존성 사용 중단 예고 경고가 있었다. |
| 배포 설정 | 시연용 서버 YAML과 실제 실행 설정의 의미를 비교했고, 점수표 파일은 바이트까지 일치했다. Pi 템플릿의 5개 역할이 서버 키와 일치하고 1~13채널이 설정에 포함되는지 검증했다. |
| 4+1 및 5+1 서버 실험 | 현재 패키지의 FastAPI 앱과 별도 임시 DB를 사용했다. 강한 칸 –45 dBm, 약한 칸 –65 dBm인 합성 입력을 번갈아 줬고 4가지 경우 모두 해당 칸의 L3를 반환했다. |
| 실물 범위 | Pi 4와 ESP 5대의 USB 수신·상태 전송 및 W3 L3 발생은 실측했다. 실물 ESP 6대 동시 부하, 5+1 위치 정확도 및 서버 장애 복구 후 경보 시각은 이번 브랜치 검증에서 미측정이다. |
| 소스 보존 | 키트 원본 `src/rafi/rf/collector/diag.py` 마지막의 여분 빈 줄 한 개 때문에 기본 `git diff --check`가 경고한다. 원본 바이트를 보존했다. |

**서버 담당 Claude에게 요청할 회신** — 위 4절 항목 각각에 ‘현재 방식 수용 / 수정 후 수용 / 담당자 결정 필요’와 근거 파일을 달아 달라. 우선 `rf.links` 구버전 호환 및 큐 정책, 두 번째 칸 L3의 API·화면 일치, 동일 사건의 칸 이동을 점검해 달라. 실제 데이터 없이 확인한 항목은 합성 검증으로 표시해 달라.

로컬 브랜치에서 전체 차이를 재확인하고, 공유할 때 해당 브랜치 하나만 push한다.

```bash
git status --short --branch
git diff --stat 25acf288...HEAD
git diff 25acf288...HEAD -- src/rafi/common src/rafi/server src/rafi/rf src/rafi/dashboard
git push -u origin codex/rf-demo-1129h
```
