"""서버 설정 파일 로드."""

from datetime import datetime, time
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import Field, PositiveFloat, PositiveInt, field_validator, model_validator

from rafi.common.messages import Model, Source
from rafi.rf.judge_ws import RoomRule

# 칸 좌표의 원점은 뒷벽·좌측 칸막이·바닥이 만나는 모서리다.
# x: 좌측 칸막이 → 우측 칸막이, y: 뒷벽 → 문, z: 바닥 → 천장 (단위 cm)
Range = tuple[float, float]


class Size(Model):
    x: PositiveFloat
    y: PositiveFloat
    z: PositiveFloat


class Point(Model):
    x: float
    y: float
    z: float


class Area(Model):
    """칸 안의 직육면체 영역. 두께를 모르는 면은 최솟값과 최댓값을 같게 둔다."""

    name: str = Field(min_length=1)
    x_cm: Range
    y_cm: Range
    z_cm: Range

    @model_validator(mode="after")
    def check_order(self) -> Self:
        for axis, (low, high) in self._ranges().items():
            if low > high:
                raise ValueError(f"{axis}_cm의 앞 값이 뒤 값보다 큽니다")
        return self

    def _ranges(self) -> dict[str, Range]:
        return {"x": self.x_cm, "y": self.y_cm, "z": self.z_cm}

    def fits_in(self, size: Size) -> bool:
        limits = {"x": size.x, "y": size.y, "z": size.z}
        return all(
            0 <= low and high <= limits[axis] for axis, (low, high) in self._ranges().items()
        )


class RoomConfig(Model):
    name: str
    size_cm: Size
    zones: dict[str, Area]  # 경보 구역. 키가 레이더 roi 값이다
    fixtures: dict[str, Area] = {}  # 평면도 배경

    @model_validator(mode="after")
    def check_areas(self) -> Self:
        if shared := self.zones.keys() & self.fixtures.keys():
            raise ValueError(f"zones와 fixtures에 같은 ID가 있습니다: {sorted(shared)}")
        for area_id, area in {**self.zones, **self.fixtures}.items():
            if not area.fits_in(self.size_cm):
                raise ValueError(f"{area_id}의 범위가 칸 크기를 벗어납니다")
        return self


class DeviceConfig(Model):
    kind: Source
    room: str
    position_cm: Point | None = None  # 평면도 표시용. 모르면 생략한다


class RfSensorConfig(Model):
    """Pi에 꽂힌 ESP 하나. ESP마다 칸이 다를 때만 적는다 (적지 않으면 Pi의 칸을 쓴다)."""

    room: str
    position_cm: Point | None = None


class CleaningWindow(Model):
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
            raise ValueError("end는 start보다 늦어야 합니다")
        return self


class RoomView(RoomConfig):
    """대시보드용. 칸 설정에 그 칸의 장비와 청소 시간대를 더한다."""

    devices: dict[str, DeviceConfig]
    cleaning_windows: list[CleaningWindow]


class Config(Model):
    rooms: dict[str, RoomConfig]
    devices: dict[str, DeviceConfig]
    device_timeout_sec: PositiveInt  # 상태 메시지가 이 시간 동안 없으면 끊김으로 본다
    fusion_window_sec: PositiveInt  # 사건 구간 간격이 이 이하면 같은 사건으로 묶는다
    cleaning_windows: list[CleaningWindow]
    # RF 점수표 파일. 이 설정 파일 기준 상대 경로. 없으면 코드에 있는 ws-v1 기본값을 쓴다
    rf_ws: str | None = None
    # Pi device_id → ESP 이름 → 설정. 한 Pi의 ESP들이 여러 칸에 나뉘어 있을 때만 적는다
    rf_sensors: dict[str, dict[str, RfSensorConfig]] = {}
    rf_room: RoomRule = RoomRule()  # ESP가 여러 칸에 있을 때 RSSI로 칸을 정하는 규칙 (rf/judge_ws.py)

    @model_validator(mode="after")
    def check_rf_sensors(self) -> Self:
        for device_id, sensors in self.rf_sensors.items():
            device = self.devices.get(device_id)
            if device is None or device.kind != "rf":
                raise ValueError(f"rf_sensors의 {device_id}가 rf 장비로 등록되어 있지 않습니다")
            for name, sensor in sensors.items():
                if sensor.room not in self.rooms:
                    raise ValueError(f"rf_sensors {device_id}/{name}의 room '{sensor.room}'이 rooms에 없습니다")
        return self

    def sensor_rooms(self) -> dict[tuple[str, str], str]:
        return {
            (device_id, name): sensor.room
            for device_id, sensors in self.rf_sensors.items()
            for name, sensor in sensors.items()
        }

    @model_validator(mode="after")
    def check_device_rooms(self) -> Self:
        for device_id, device in self.devices.items():
            if device.room not in self.rooms:
                raise ValueError(f"{device_id}의 room '{device.room}'이 rooms에 없습니다")
            position = device.position_cm
            if position is not None:
                as_area = Area(
                    name=device_id,
                    x_cm=(position.x, position.x),
                    y_cm=(position.y, position.y),
                    z_cm=(position.z, position.z),
                )
                if not as_area.fits_in(self.rooms[device.room].size_cm):
                    raise ValueError(f"{device_id}의 position_cm이 칸 크기를 벗어납니다")
        return self

    def room_views(self) -> dict[str, RoomView]:
        return {
            room_id: RoomView(
                **room.model_dump(),
                devices={
                    device_id: device
                    for device_id, device in self.devices.items()
                    if device.room == room_id
                },
                cleaning_windows=self.cleaning_windows,
            )
            for room_id, room in self.rooms.items()
        }

    def in_cleaning_window(self, at: datetime) -> bool:
        """서버 시간대 기준으로 청소 시간대인지 확인한다. 끝 시각은 포함하지 않는다."""
        local = at.astimezone().time()
        return any(window.start <= local < window.end for window in self.cleaning_windows)


def load_config(path: str | Path) -> Config:
    with open(path, encoding="utf-8") as f:
        return Config.model_validate(yaml.safe_load(f))
