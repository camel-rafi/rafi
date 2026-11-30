"""Pi 수집기 설정 (YAML). 예시는 config/rf_pi.example.yaml."""

from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import Field, NonNegativeFloat, PositiveFloat, PositiveInt, model_validator

from rafi.common.messages import Model

MAC_PATTERN = r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$"


class SensorConfig(Model):
    port: str = Field(min_length=1)  # /dev/serial/by-id/... 를 쓴다 (꽂는 순서가 바뀌어도 같은 이름)
    # 고정 채널. None이면 ESP 기본 채널을 그대로 쓴다. plan의 rssi 역할에서는 평소 머무는 채널(home)
    channel: int | None = Field(default=None, ge=1, le=13)
    baud: PositiveInt = 115200  # C6 Super Mini는 USB CDC라 속도 값과 관계없이 빠르다
    # 이 포트에 꽂혀 있어야 할 ESP의 MAC. 적으면 '# ID' 줄과 비교해 다르면 상태 보고에 띄운다 (케이블이 바뀐 경우)
    mac: str | None = Field(default=None, pattern=MAC_PATTERN)
    # plan에서만 쓴다. scan: channels를 돌며 감시 / rssi: 평소 channel에 있다가 후보 채널로 따라간다
    # (ESP가 적을 때: rssi에 channel 대신 channels를 주면 평소에는 그 묶음을 돌며 감시하다가 후보 채널로 따라간다)
    role: Literal["scan", "rssi"] | None = None
    channels: list[int] = []  # scan이 도는 채널 묶음 (순서대로). rssi면 평소에 도는 묶음


class RegisteredDevice(Model):
    name: str = Field(min_length=1, max_length=64)
    mac: str = Field(pattern=MAC_PATTERN)  # 소문자, 콜론 구분


class Privacy(Model):
    # True: 등록 기기와 오가는 링크만 보낸다 (README의 실험 규칙: 등록 기기 외 프레임은 폐기)
    only_registered: bool = True
    secret_file: str = "data/rf_alias_secret"  # 별칭용 비밀값. 처음 실행할 때 만든다. Pi 밖으로 내보내지 않는다
    rotate: Literal["daily", "none"] = "daily"  # 날마다 별칭이 바뀐다 (자정을 넘는 사건은 둘로 나뉜다)
    send_oui: bool = False  # True면 전역 주소의 앞 3바이트(제조사 번호)를 보낸다


class Hop(Model):
    """모든 ESP가 같은 순서로 함께 채널을 돈다 (feat-v2h). 칸마다 ESP를 두고 같은 패킷을 동시에 듣게 하려는 것."""

    channels: list[int] = Field(min_length=1)  # 도는 순서. 예: [1, 6, 11]
    dwell_sec: PositiveFloat = 2.0  # 한 채널에 머무는 시간
    min_observed_sec: NonNegativeFloat = 2.0  # 창 안에서 이보다 적게 들은 채널은 링크를 보내지 않는다

    @model_validator(mode="after")
    def check(self) -> Self:
        if any(not 1 <= ch <= 13 for ch in self.channels) or len(set(self.channels)) != len(self.channels):
            raise ValueError("hop.channels는 1~13 사이의 서로 다른 채널이어야 합니다")
        if self.dwell_sec < 0.5:
            raise ValueError("hop.dwell_sec는 0.5초 이상")
        return self


class Follow(Model):
    """rssi ESP가 후보 채널로 따라가는 규칙 (plan). 점수는 서버가 매기고, 이것은 '어디를 들을지'만 정한다."""

    enabled: bool = True
    ws: str | None = None  # Pi에서 쓸 점수표 파일 (예: config/rf_ws.yaml). None이면 코드의 ws-v1 기본값
    min_points: NonNegativeFloat = 0.0  # 관문 3개를 넘고 이 점수 이상인 링크가 보이면 따라간다 (0 = 관문만)
    release_sec: PositiveFloat = 20.0  # 따라간 채널에서 이만큼 그런 링크가 없으면 평소 채널로 돌아간다
    pin_owner_sec: NonNegativeFloat = 60.0  # 그 채널을 찾은 scan ESP를 이만큼 그 채널에 붙잡아 둔다 (기준 칸 RSSI)


class Plan(Model):
    """ESP마다 역할을 나눈다 (기준 칸 scan ESP 여러 대 + 칸마다 rssi ESP 한 대)."""

    dwell_sec: PositiveFloat = 2.0  # scan ESP가 한 채널에 머무는 시간
    min_observed_sec: NonNegativeFloat = 6.0  # 창 안에서 이보다 적게 들은 채널은 링크를 보내지 않는다
    follow: Follow = Follow()
    # False면 1~13을 다 덮지 않아도 상태 보고의 문제(error)에 넣지 않는다 (집 실험처럼 일부러 몇 채널만 돌 때).
    # 감시하지 않는 채널은 rf.status의 uncovered에는 그대로 나온다
    warn_uncovered: bool = True

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.dwell_sec < 0.5:
            raise ValueError("plan.dwell_sec는 0.5초 이상")
        return self


class CollectorConfig(Model):
    device_id: str = Field(min_length=1)  # 서버 config/rafi.yaml의 rf 장비 이름 (예: pi-1)
    server: str | None = None  # 예: http://192.168.50.10:8000. 없으면 보내지 않는다
    window_sec: PositiveInt = 30
    step_sec: PositiveFloat = 2.0
    status_sec: PositiveFloat = 10.0
    min_rate: NonNegativeFloat = 5.0  # 이보다 적게 보내는 링크는 보내지 않는다 (서버 관문 20보다 낮게)
    max_links: PositiveInt = 80  # 틱당 최대 링크 수. ESP마다 송신량 큰 순으로 번갈아 고른다
    latency_sec: NonNegativeFloat = 0.3  # 창 끝을 이만큼 앞당겨 USB로 늦게 온 줄을 기다린다
    sensors: dict[str, SensorConfig] = Field(min_length=1)
    hop: Hop | None = None  # 없으면 ESP마다 sensors.channel에 고정 (feat-v1)
    plan: Plan | None = None  # ESP마다 역할을 나눈다 (hop과 함께 쓰지 않는다)
    registered: list[RegisteredDevice] = []
    privacy: Privacy = Privacy()
    queue_file: str = "data/rf_queue.db"  # 서버로 못 보낸 메시지를 쌓아 두는 곳
    queue_max: PositiveInt = 5000  # 넘으면 오래된 것부터 버린다 (2초 틱 기준 약 2.7시간)
    save_jsonl: str | None = None  # 보낸 rf.links 사본 (scripts/rf_rescore.py로 다시 채점할 때)
    # Pi 시계가 NTP로 맞춰지지 않았으면(인터넷 없는 핫스팟 등) 서버 응답의 Date 헤더로 잰 차이만큼 시각을 고쳐 보낸다
    clock_follow_server: bool = True
    # 수집 진단 기록 폴더 (실험 때만). sensors.csv·windows.csv를 쓴다. 서버로는 보내지 않는다 (diag.py)
    diag_dir: str | None = None
    # ESP 시리얼 읽기: bulk(쌓인 바이트를 한꺼번에, 기본) / line(1129e까지의 readline. 현장 A/B 비교 때만)
    serial_read: Literal["bulk", "line"] = "bulk"
    diag_ws: str | None = None  # 진단 windows.csv의 점수표. 없으면 plan.follow.ws, 그것도 없으면 ws-v1 기본값

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.window_sec % 3:
            raise ValueError("window_sec는 3의 배수여야 합니다 (지속성은 3초 칸으로 센다)")
        if any(len(name) > 32 for name in self.sensors):
            raise ValueError("센서 이름은 32자 이하")
        if self.hop is not None:
            cycle = len(self.hop.channels) * self.hop.dwell_sec
            if cycle > self.window_sec:
                raise ValueError(f"한 바퀴({cycle:g}초)가 창({self.window_sec}초)보다 길면 창마다 못 듣는 채널이 생깁니다")
        if self.hop is not None and self.plan is not None:
            raise ValueError("hop과 plan은 함께 쓰지 않습니다 (hop: 모두 같이 순회 / plan: 역할을 나눔)")
        if self.plan is None:
            if any(s.role is not None or s.channels for s in self.sensors.values()):
                raise ValueError("sensors의 role·channels는 plan과 함께 씁니다")
        else:
            self._check_plan()
        macs = [d.mac for d in self.registered]
        if len(set(macs)) != len(macs):
            raise ValueError("registered에 같은 MAC이 두 번 있습니다")
        return self


    def _check_plan(self) -> None:
        assert self.plan is not None
        if not any(s.role == "scan" for s in self.sensors.values()):
            raise ValueError("plan에는 scan 역할 ESP가 한 대 이상 있어야 합니다")
        for name, s in self.sensors.items():
            if s.role is None:
                raise ValueError(f"plan을 쓰면 모든 ESP에 role이 필요합니다: {name}")
            if s.role == "scan":
                if not s.channels:
                    raise ValueError(f"{name}: scan의 channels는 1~13 사이의 서로 다른 채널이어야 합니다")
                if s.channel is not None:
                    raise ValueError(f"{name}: scan은 channel 대신 channels를 씁니다")
            else:
                if (s.channel is None) == (not s.channels):
                    raise ValueError(f"{name}: rssi는 평소 채널(channel) 또는 평소에 도는 묶음(channels) 중 하나만 씁니다")
            if s.channels:
                chs = s.channels
                if any(not 1 <= ch <= 13 for ch in chs) or len(set(chs)) != len(chs):
                    raise ValueError(f"{name}: channels는 1~13 사이의 서로 다른 채널이어야 합니다")
                cycle = len(chs) * self.plan.dwell_sec
                if cycle > self.window_sec:
                    raise ValueError(f"{name}: 한 바퀴({cycle:g}초)가 창({self.window_sec}초)보다 깁니다")

    def uncovered_channels(self) -> list[int]:
        """감시하지 않는 채널 (1~13). 고정 방식이면 ESP 채널, hop이면 순회 채널, plan이면 scan 묶음과
        평소에 도는 rssi 묶음 기준."""
        if self.plan is not None:
            covered = {ch for s in self.sensors.values() for ch in s.channels}
        elif self.hop is not None:
            covered = set(self.hop.channels)
        else:
            covered = {s.channel for s in self.sensors.values() if s.channel is not None}
        return [ch for ch in range(1, 14) if ch not in covered]


def load_collector_config(path: str | Path) -> CollectorConfig:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    for device in [*(data.get("registered") or []), *(data.get("sensors") or {}).values()]:
        if isinstance(device, dict) and isinstance(device.get("mac"), str):
            device["mac"] = device["mac"].strip().lower().replace("-", ":")
    return CollectorConfig.model_validate(data)
