"""기록 폴더 읽기와 재생 시각으로 옮기기.

기록 폴더 형식은 rafi.server.recorder 주석을 본다. 줄마다 "at"(서버가 받은 시각)이 있어서,
기록 시작(meta.started_at)부터 몇 초 뒤에 받았는지로 재생 순서와 간격을 정한다.

메시지 안의 시각(sent_at, event_start 등)은 그때 시각 그대로 보내면 서버의 판단이 어긋난다
(융합 시간창, 청소 시간대, 진행 중 표시는 서버의 지금 시각과 비교한다). 그래서 모든 시각을
"재생 시작 시각 + (원래 시각 - 기록 시작)"으로 옮긴다. message_id도 새로 만든다.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from rafi.server.recorder import POINT_RECORD

# 센서 메시지에서 시각이 들어 있는 필드 (rafi.common.messages의 AwareDatetime 필드)
TIME_KEYS = {"sent_at", "event_start", "event_end", "window_start", "window_end", "since", "active_since"}


@dataclass
class Line:
    offset_s: float  # 기록 시작부터 몇 초 뒤에 받았나
    data: dict


@dataclass
class Recording:
    folder: Path
    meta: dict
    started_at: datetime
    messages: list[Line] = field(default_factory=list)
    pose: list[Line] = field(default_factory=list)
    notes: list[Line] = field(default_factory=list)
    alerts: list[dict] = field(default_factory=list)  # 그때 난 경보 (alerts.jsonl 그대로)

    @property
    def points_path(self) -> Path | None:
        path = self.folder / "points.bin"
        return path if path.is_file() and path.stat().st_size > 0 else None

    @property
    def duration_s(self) -> float:
        """마지막 신호까지의 길이 (끝 시각이 없는 기록도 있어서 신호로 잰다)."""
        last = [lines[-1].offset_s for lines in (self.messages, self.pose, self.notes) if lines]
        points_end = self._points_end()
        if points_end is not None:
            last.append(points_end)
        return max(last, default=0.0)

    def _points_end(self) -> float | None:
        last_ns = None
        for at_ns, _ in iter_points(self.points_path) if self.points_path else ():
            last_ns = at_ns
        if last_ns is None:
            return None
        return last_ns / 1e9 - self.started_at.timestamp()


def load(folder: str | Path) -> Recording:
    folder = Path(folder)
    meta_path = folder / "meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"기록 폴더가 아닙니다 (meta.json 없음): {folder}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    started_at = datetime.fromisoformat(meta["started_at"])
    recording = Recording(folder, meta, started_at)

    def offset(at: str) -> float:
        return (datetime.fromisoformat(at) - started_at).total_seconds()

    for name in ("messages", "pose", "notes"):
        target = getattr(recording, name)
        for row in _read_jsonl(folder / f"{name}.jsonl"):
            target.append(Line(offset(row["at"]), row))
        target.sort(key=lambda line: line.offset_s)  # 스레드가 섞여 들어와 순서가 약간 뒤바뀔 수 있다
    recording.alerts = _read_jsonl(folder / "alerts.jsonl")
    return recording


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # 서버가 쓰는 도중 꺼지면 마지막 줄이 잘려 있을 수 있다
    return rows


def iter_points(path: Path) -> Iterator[tuple[int, bytes]]:
    """points.bin에서 (받은 시각 ns, 패킷)을 차례로. 끝이 잘린 기록은 온전한 패킷까지만."""
    with path.open("rb") as file:
        while True:
            head = file.read(POINT_RECORD.size)
            if len(head) < POINT_RECORD.size:
                return
            at_ns, size = POINT_RECORD.unpack(head)
            packet = file.read(size)
            if len(packet) < size:
                return
            yield at_ns, packet


class TimeShift:
    """기록 시각 → 재생 시각."""

    def __init__(self, recorded_start: datetime, replay_start: datetime) -> None:
        self.delta: timedelta = replay_start - recorded_start

    def at(self, value: str) -> str:
        return (datetime.fromisoformat(value) + self.delta).isoformat()

    def message(self, message: dict) -> dict:
        """시각을 옮기고 message_id를 새로 만든 사본."""
        shifted = self._walk(message)
        shifted["message_id"] = str(uuid4())
        return shifted

    def _walk(self, value):
        if isinstance(value, dict):
            return {
                key: self.at(item) if key in TIME_KEYS and isinstance(item, str) else self._walk(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._walk(item) for item in value]
        return value

