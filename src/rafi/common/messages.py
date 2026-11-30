"""모듈 간 메시지 규격 (schema 1.0, 1.1).

모든 메시지는 같은 envelope에 담기며, `type`에 따라 payload 형식이 정해진다.
칸(room)은 센서가 보내지 않는다. 서버가 `device_id`로 설정 파일에서 찾아 경보에 붙인다.

1.1에서 바뀐 점 (RF만, 1.0 메시지는 그대로 받는다)
- rf.links 추가: Pi가 2초마다 보내는 링크(보낸 기기 → 받은 기기)별 특징. 점수는 서버가 매긴다.
- rf.status에 sensors(ESP별 상태), throttled, clock_synced, queue 추가. sensors가 있으면 channel은 생략할 수 있다.
- rf.window는 전환 기간 동안만 받는다. rf.links로 옮긴 뒤 지운다.
- rf.status의 sensors에 role·channels·error, 상태에 follow 추가 (ESP 역할 나누기, 2026-11-29).
"""

from datetime import time
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    TypeAdapter,
    field_validator,
    model_validator,
)

SCHEMA_VERSION = "1.0"  # 서버가 보내는 메시지. 센서 메시지는 1.0과 1.1을 모두 받는다
SchemaVersion = Literal["1.0", "1.1"]

Source = Literal["radar", "rf"]
Grade = Literal["L1", "L2", "L3"]
AlertStatus = Literal["unacked", "acked"]


class Model(BaseModel):
    """규격에 없는 필드는 거부한다. 필드명 오타로 값이 조용히 사라지는 것을 막기 위함이다."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)


# ---------- payload: 판단 ----------


class Detection(Model):
    """센서 판단의 공통 형식. radar.detection과 서버 내부 rf.candidate가 함께 쓴다."""

    source: Source
    event_start: AwareDatetime
    event_end: AwareDatetime
    roi: str | None = None
    device: str | None = None
    rssi_mean: float | None = None
    score: float = Field(ge=0, le=1)
    method: str = Field(min_length=1)
    reasons: list[str]
    # 레이더는 한 사건이 이어지는 동안 2초마다 같은 event_id로 갱신을 보낸다 (규약 8번).
    # 서버는 이 값으로 갱신을 같은 경보에 붙인다. 재시작해도 겹치지 않는 값(UUID 등)이어야 한다.
    # 없으면(RF, event_id를 보내기 전의 레이더) 지금처럼 구역과 사건 시각으로 묶는다.
    event_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        if self.event_end < self.event_start:
            raise ValueError("event_end는 event_start보다 빠를 수 없습니다")
        if self.source == "radar" and self.roi is None:
            raise ValueError("레이더 판단에는 roi가 필요합니다")
        if self.source == "rf" and self.device is None:
            raise ValueError("RF 판단에는 device가 필요합니다")
        return self


class RadarDetection(Detection):
    source: Literal["radar"]


# ---------- payload: 레이더 ----------


class RadarStatus(Model):
    sensor_ok: bool  # 센서에서 데이터를 정상적으로 받고 있는지
    fps: NonNegativeFloat
    error: str | None = None


class RadarOccupancy(Model):
    person_count: NonNegativeInt
    zones: list[str]


# ---------- payload: RF ----------


class RfSensorStatus(Model):
    """Pi에 꽂힌 ESP 하나의 상태 (1.1)."""

    sensor: str = Field(min_length=1, max_length=32)  # Pi 설정에서 붙인 이름 (예: s1)
    connected: bool
    channel: PositiveInt | None = None  # 연결 전이면 모른다
    # fixed: 한 채널 / hop: 채널을 돈다 / follow: 후보 채널을 따라가 있다 (rssi) 또는 붙잡혀 있다 (scan)
    mode: Literal["fixed", "hop", "scan", "follow"] = "fixed"
    role: Literal["scan", "rssi"] | None = None  # 역할을 나눈 경우만 (Pi 설정 plan)
    channels: list[PositiveInt] = []  # scan 역할이 도는 채널 묶음
    lines_per_s: NonNegativeFloat = 0
    buffer_drops: NonNegativeInt = 0  # 최근 상태 주기 동안 ESP 기록 버퍼가 넘쳐 버린 이벤트 수
    fw: str | None = None  # ESP 펌웨어 버전
    error: str | None = Field(default=None, max_length=200)  # 예: 채널 변경 실패, 설정과 다른 ESP MAC


class RfFollow(Model):
    """rssi ESP들이 후보 채널을 따라가 있는 상태 (1.1)."""

    channel: PositiveInt
    since: AwareDatetime
    owner: str | None = None  # 그 채널을 찾은 scan ESP


class RfStatus(Model):
    sensor_ok: bool  # 센서에서 데이터를 정상적으로 받고 있는지
    channel: PositiveInt | None = None  # 1.0: 필수. 1.1: sensors가 있으면 생략
    dropped_frames: NonNegativeInt = 0
    error: str | None = None
    sensors: list[RfSensorStatus] = []
    throttled: str | None = None  # vcgencmd get_throttled 값 (예: "0x0"). 0이 아니면 전원 부족 이력
    clock_synced: bool | None = None  # Pi 시계가 NTP(chrony)와 맞춰져 있는지
    queue: NonNegativeInt | None = None  # 서버로 못 보내고 쌓인 메시지 수
    follow: RfFollow | None = None  # rssi ESP가 따라가 있는 채널 (없으면 평소 채널)
    uncovered: list[PositiveInt] = []  # 1~13 중 감시하지 않는 채널 (설정 확인용)

    @model_validator(mode="after")
    def check_channel(self) -> Self:
        if self.channel is None and not self.sensors:
            raise ValueError("sensors가 없으면 channel이 필요합니다")
        return self


class RfDeviceStats(Model):
    device: str = Field(min_length=1)
    frames_up: NonNegativeInt
    bytes_up: NonNegativeInt
    frames_down: NonNegativeInt
    bytes_down: NonNegativeInt
    size_p50: NonNegativeFloat
    size_p90: NonNegativeFloat
    gap_mean_ms: NonNegativeFloat | None = None  # 프레임이 1개면 간격을 계산할 수 없다
    gap_std_ms: NonNegativeFloat | None = None
    rssi_mean: float | None = None  # RSSI를 못 읽은 창


class RfWindow(Model):
    window_start: AwareDatetime
    window_sec: PositiveInt
    devices: list[RfDeviceStats]


class RfLink(Model):
    """링크 하나(보낸 기기 → 받은 기기)의 최근 window_sec초 특징 (1.1, feat-v1).

    기기 주소는 Pi가 별칭으로 바꿔 보낸다. 진짜 MAC은 Pi 밖으로 나가지 않는다.
    값을 계산할 수 없으면 None이다 (예: 이벤트가 30개 미만이면 peak_hz, peak_strength).
    """

    sensor: str = Field(min_length=1, max_length=32)  # 이 링크를 들은 ESP
    channel: PositiveInt
    tx: str = Field(min_length=1, max_length=64)  # 보낸 기기 별칭
    rx: str = Field(min_length=1, max_length=64)  # 받은 기기 별칭
    tx_is_ap: bool  # 보낸 쪽이 공유기인지 (비콘·DS 비트로 판단)
    src: Literal["ba", "data"]  # 송신량을 센 방법: BlockAck 순번 증가 또는 해독된 데이터
    rate: NonNegativeFloat  # 초당 보낸 패킷 수
    rev_rate: NonNegativeFloat  # 반대 방향(rx → tx) 초당 패킷 수
    peak_hz: NonNegativeFloat | None = None  # 도착 시각의 5~40 Hz 최대 주기
    peak_strength: NonNegativeFloat | None = None  # 그 주기 세기 ÷ 2~100 Hz 중앙값
    pkts_per_ba: NonNegativeFloat | None = None  # BlockAck 하나당 새 패킷 수 (src가 ba일 때만)
    floor3: NonNegativeFloat | None = None  # 3초 칸 합의 최솟값 ÷ 중앙값
    rssi_tx: float | None = None  # 보낸 기기가 직접 보낸 프레임의 RSSI 중앙값
    rssi_n: NonNegativeInt = 0  # 그 프레임 수
    addr: Literal["global", "local", "group"] | None = None  # 보낸 기기 주소 종류
    oui: str | None = Field(default=None, pattern=r"^[0-9a-f]{2}:[0-9a-f]{2}:[0-9a-f]{2}$")
    label: str | None = Field(default=None, max_length=64)  # Pi에 등록된 시험 기기 이름
    active_since: AwareDatetime | None = None  # 이 링크가 끊기지 않고 보내기 시작한 시각
    observed_sec: NonNegativeFloat | None = None  # 순회 중이면 창 안에서 이 채널을 실제로 들은 시간 (feat-v2h)


class RfLinks(Model):
    window_end: AwareDatetime
    window_sec: PositiveInt
    step_sec: PositiveFloat  # 보내는 주기
    feature_version: str = Field(min_length=1)  # 특징 계산 방식 (예: feat-v1)
    links: list[RfLink]


# ---------- payload: 서버 -> 대시보드 ----------


class Evidence(Model):
    source: Source
    event_start: AwareDatetime
    event_end: AwareDatetime
    event_id: str | None = None  # 대시보드가 같은 사건의 갱신을 묶을 때 쓴다
    score: float = Field(ge=0, le=1)
    method: str = Field(min_length=1)
    reasons: list[str]


class Alert(Model):
    alert_id: PositiveInt
    grade: Grade
    status: AlertStatus
    room: str = Field(min_length=1)
    roi: str | None = None  # RF만 반응한 L3는 위치를 알 수 없다
    started_at: AwareDatetime
    updated_at: AwareDatetime
    acked_at: AwareDatetime | None = None
    in_cleaning_window: bool
    evidence: list[Evidence] = Field(min_length=1)

    @model_validator(mode="after")
    def check_ack(self) -> Self:
        if (self.status == "acked") != (self.acked_at is not None):
            raise ValueError("acked_at은 확인된 경보에만 있어야 합니다")
        return self


class DeviceStatus(Model):
    device_id: str = Field(min_length=1)
    kind: Source
    online: bool
    last_seen: AwareDatetime | None = None  # 서버 시작 후 아직 수신하지 못했으면 None
    error: str | None = None


# ---------- 청소 시간대 ----------

MAX_CLEANING_WINDOWS = 10


class CleaningWindow(Model):
    """하루 중 청소하는 시간대. 끝 시각은 포함하지 않는다. 자정을 넘는 시간대는 둘로 나눠 넣는다."""

    start: time
    end: time

    @field_validator("start", "end", mode="before")
    @classmethod
    def require_text(cls, value: Any) -> Any:
        # YAML은 따옴표 없는 10:00을 숫자 600으로 읽어 엉뚱한 시각이 된다
        if not isinstance(value, str):
            raise ValueError('시각은 "10:00"처럼 따옴표로 감싸야 합니다')
        return value

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError(f"끝 시각이 시작 시각보다 늦어야 합니다: {self.start:%H:%M}~{self.end:%H:%M}")
        return self

    def label(self) -> str:
        return f"{self.start:%H:%M}~{self.end:%H:%M}"


def check_cleaning_windows(windows: list[CleaningWindow]) -> list[CleaningWindow]:
    """시간대끼리 겹치지 않게 하고 시작 순으로 정렬한다. 맞닿는 것(10:30 끝, 10:30 시작)은 괜찮다."""
    if len(windows) > MAX_CLEANING_WINDOWS:
        raise ValueError(f"청소 시간대는 {MAX_CLEANING_WINDOWS}개까지 넣을 수 있습니다")
    ordered = sorted(windows, key=lambda w: w.start)
    for before, after in zip(ordered, ordered[1:], strict=False):
        if after.start < before.end:
            raise ValueError(f"청소 시간대가 겹칩니다: {before.label()}, {after.label()}")
    return ordered


CleaningWindows = Annotated[list[CleaningWindow], AfterValidator(check_cleaning_windows)]


class CleaningSchedule(Model):
    windows: list[CleaningWindow]
    source: Literal["config", "admin"]  # config: 설정 파일 값, admin: 대시보드에서 바꾼 값
    updated_at: AwareDatetime | None = None  # 관리자가 마지막으로 바꾼 시각


class CleaningUpdate(Model):
    """대시보드가 보내는 새 청소 시간대 목록."""

    windows: CleaningWindows


class RoomOccupancy(Model):
    room: str = Field(min_length=1)
    occupied: bool | None = None  # 최근 레이더 재실 정보가 없으면 None (화면은 표시하지 않음)
    last_seen: AwareDatetime | None = None  # 서버가 마지막으로 받은 시각


# ---------- envelope ----------


class Envelope(Model):
    schema_version: SchemaVersion = Field(alias="schema")
    message_id: UUID
    device_id: str = Field(min_length=1)
    sent_at: AwareDatetime


class RadarStatusMessage(Envelope):
    type: Literal["radar.status"]
    payload: RadarStatus


class RadarOccupancyMessage(Envelope):
    type: Literal["radar.occupancy"]
    payload: RadarOccupancy


class RadarDetectionMessage(Envelope):
    type: Literal["radar.detection"]
    payload: RadarDetection


class RfStatusMessage(Envelope):
    type: Literal["rf.status"]
    payload: RfStatus


class RfWindowMessage(Envelope):
    type: Literal["rf.window"]
    payload: RfWindow


class RfLinksMessage(Envelope):
    type: Literal["rf.links"]
    payload: RfLinks


class AlertCreatedMessage(Envelope):
    type: Literal["alert.created"]
    payload: Alert


class AlertUpdatedMessage(Envelope):
    type: Literal["alert.updated"]
    payload: Alert


class DeviceStatusMessage(Envelope):
    type: Literal["device.status"]
    payload: DeviceStatus


class CleaningUpdatedMessage(Envelope):
    type: Literal["cleaning.updated"]
    payload: CleaningSchedule


class RoomOccupancyMessage(Envelope):
    type: Literal["room.occupancy"]
    payload: RoomOccupancy


SensorMessage = Annotated[
    RadarStatusMessage
    | RadarOccupancyMessage
    | RadarDetectionMessage
    | RfStatusMessage
    | RfWindowMessage
    | RfLinksMessage,
    Field(discriminator="type"),
]

_sensor_message = TypeAdapter(SensorMessage)


def parse_sensor_message(data: dict) -> SensorMessage:
    """센서가 보낸 메시지를 검증한다. 규격에 어긋나면 pydantic.ValidationError가 발생한다."""
    return _sensor_message.validate_python(data)
