"""기록을 원래 간격대로 다시 보낸다.

메시지·자세·시각 메모는 한 줄로 합쳐 시각 순서대로 보내고, 점군은 따로 스레드에서 보낸다
(점군은 크고 많아서 다른 신호를 밀지 않게 한다). 둘 다 같은 시작 시각(t0)을 기준으로 기다린다.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from rafi.replay.points import PointsServer
from rafi.replay.recording import Line, Recording, TimeShift, iter_points


@dataclass
class Result:
    messages: int = 0
    rejected: list[str] = field(default_factory=list)  # 서버가 받지 않은 메시지 (종류: 이유)
    pose: int = 0
    pose_failed: int = 0
    notes: int = 0
    points: int = 0
    stopped: bool = False  # 끝까지 가지 않고 멈췄나


class Player:
    def __init__(
        self,
        recording: Recording,
        post_message: Callable[[dict], tuple[int, str]],
        post_pose: Callable[[dict], int],
        points: PointsServer | None = None,
        on_note: Callable[[Line], None] | None = None,
        on_progress: Callable[[float], None] | None = None,
        on_start: Callable[[datetime], None] | None = None,
        realtime: bool = True,
    ) -> None:
        """post_message(본문) -> (상태 코드, 응답 내용). post_pose(자세) -> 상태 코드.
        realtime=False면 기다리지 않고 바로 보낸다 (시험용. 서버 판단이 시각에 따라 달라질 수 있다)."""
        self.recording = recording
        self.post_message = post_message
        self.post_pose = post_pose
        self.points = points
        self.on_note = on_note
        self.on_progress = on_progress
        self.on_start = on_start
        self.realtime = realtime
        self.result = Result()
        self._stop = threading.Event()
        self._t0 = 0.0

    def stop(self) -> None:
        self._stop.set()

    def run(self, replay_start: datetime | None = None) -> Result:
        replay_start = replay_start or datetime.now().astimezone()
        shift = TimeShift(self.recording.started_at, replay_start)
        self._t0 = time.monotonic()
        if self.on_start:
            self.on_start(replay_start)
        points_thread = None
        if self.points is not None and self.recording.points_path is not None:
            points_thread = threading.Thread(target=self._send_points, name="replay-points", daemon=True)
            points_thread.start()

        timeline = sorted(
            [("message", line) for line in self.recording.messages]
            + [("pose", line) for line in self.recording.pose]
            + [("note", line) for line in self.recording.notes],
            key=lambda item: item[1].offset_s,
        )
        last_progress = -1
        for kind, line in timeline:
            if not self._wait(line.offset_s):
                break
            if kind == "message":
                self._send_message(shift.message(line.data["message"]))
            elif kind == "pose":
                if self.post_pose(line.data["frame"]) < 300:
                    self.result.pose += 1
                else:
                    self.result.pose_failed += 1
            else:
                self.result.notes += 1
                if self.on_note:
                    self.on_note(line)
            if self.on_progress and int(line.offset_s) != last_progress:
                last_progress = int(line.offset_s)
                self.on_progress(line.offset_s)

        if points_thread is not None:
            points_thread.join()
        self.result.stopped = self._stop.is_set()
        return self.result

    def _send_message(self, body: dict) -> None:
        status, detail = self.post_message(body)
        if status < 300:
            self.result.messages += 1
        else:
            self.result.rejected.append(f"{body.get('type')}: {status} {detail}")

    def _send_points(self) -> None:
        start_s = self.recording.started_at.timestamp()
        for at_ns, packet in iter_points(self.recording.points_path):
            if not self._wait(at_ns / 1e9 - start_s):
                return
            self.points.send(packet)
            self.result.points += 1

    def _wait(self, offset_s: float) -> bool:
        """기록 시작 offset_s초 뒤가 될 때까지 기다린다. 멈추라고 했으면 False."""
        if self.realtime:
            remaining = self._t0 + offset_s - time.monotonic()
            if remaining > 0:
                self._stop.wait(remaining)
        return not self._stop.is_set()
