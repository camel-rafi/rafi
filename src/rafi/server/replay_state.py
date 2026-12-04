"""재생 서버가 대시보드에 알리는 재생 상태 (python -m rafi.replay가 PUT /api/v1/replay/state로 넣는다).

대시보드는 이 값으로 머리글 아래에 '재생 중' 줄을 띄운다. 재생 화면을 실제 화면으로 착각하지 않게 하고,
지금 기록의 몇 초째인지와 그때 남긴 메모를 보여 준다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, Field

from rafi.common.messages import Envelope, Model

ReplayStatus = Literal["waiting", "playing", "done", "stopped"]


class ReplayNote(Model):
    offset_s: float = Field(ge=0)  # 기록 시작부터 몇 초 뒤
    at: AwareDatetime  # 그때 시각 (기록 시각 그대로)
    text: str


class ReplayState(Model):
    recording_id: str
    memo: str = ""
    recorded_at: AwareDatetime  # 기록을 시작한 그때 시각
    duration_s: float = Field(ge=0)
    status: ReplayStatus
    started_at: AwareDatetime | None = None  # 재생을 시작한 지금 시각 (화면이 경과 시간을 센다)
    notes: list[ReplayNote] = Field(default_factory=list)  # 지금까지 재생된 시각 메모


class ReplayUpdatedMessage(Envelope):
    type: Literal["replay.updated"]
    payload: ReplayState
