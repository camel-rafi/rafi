"""칸별 사용 여부 관리.

레이더가 1초마다 보내는 radar.occupancy에서 사람 있음(person_count > 0)만 쓴다.
구역(zones)은 쓰지 않는다. 구역은 레이더 경보에만 쓴다.

상태는 메모리에만 둔다. 지금 사용 중인지만 필요하고, 원본 메시지는 messages 표에 남기 때문이다.
판단에는 서버 시각만 쓴다 (장비 상태와 같은 이유).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from rafi.common.messages import RoomOccupancy

# 레이더는 1초마다 보낸다. 이 시간 동안 오지 않으면 사용 여부를 모르는 것으로 본다
OCCUPANCY_TIMEOUT = timedelta(seconds=5)


@dataclass
class _RoomState:
    occupied: bool = False
    last_seen: datetime | None = None


class OccupancyTracker:
    def __init__(self, rooms: list[str], timeout: timedelta = OCCUPANCY_TIMEOUT) -> None:
        self._timeout = timeout
        self._states = {room: _RoomState() for room in rooms}
        self._published: dict[str, bool | None] = {room: None for room in rooms}

    def update(self, room: str, person_count: int, now: datetime) -> None:
        """radar.occupancy를 받았을 때 호출한다."""
        state = self._states[room]
        state.occupied = person_count > 0
        state.last_seen = now

    def statuses(self, now: datetime) -> list[RoomOccupancy]:
        return [self._status(room, state, now) for room, state in self._states.items()]

    def changes(self, now: datetime) -> list[RoomOccupancy]:
        """지난 호출 이후 사용 여부가 바뀐 칸만 돌려준다. 1초마다 오는 같은 값은 알리지 않는다."""
        changed = []
        for status in self.statuses(now):
            if self._published[status.room] != status.occupied:
                self._published[status.room] = status.occupied
                changed.append(status)
        return changed

    def _status(self, room: str, state: _RoomState, now: datetime) -> RoomOccupancy:
        fresh = state.last_seen is not None and now - state.last_seen < self._timeout
        return RoomOccupancy(
            room=room,
            occupied=state.occupied if fresh else None,
            last_seen=state.last_seen,
        )
