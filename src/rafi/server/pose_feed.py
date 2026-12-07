"""자세 프로그램(radar_pose) 연동: 구독, 보관, 클립 만들기.

흐름
  radar_pose /events (SSE) ──→ PoseFeed(구독) ──→ PoseBuffer(최근 120초 보관)
  경보가 생기면 PoseService.track()이 사건 구간을 기억해 두었다가,
  사건이 끝나고 after_s초 뒤에 구간(앞 before_s초 ~ 뒤 after_s초)을 잘라 파일로 저장한다.
  저장하는 이유: 보관은 120초뿐이라 나중에 경보를 열었을 때는 이미 사라져 있기 때문이다.
  저장 전(사건이 진행 중이거나 뒤쪽 구간을 기다리는 중)에 요청하면 지금까지 쌓인 것으로 임시 클립을 준다.

클립 형식은 docs/pose-clip.md의 rafi-pose-clip/1이다. 화면(js/views/pose.js)은 바뀌지 않는다.
  - start에 실제 시각을 넣는다 (시연 자료는 null이고 사건 시각에 맞춰 붙이는 방식이었다).
  - 좌표는 radar_pose의 12관절(골반 기준, 추정 미터)을 시연 자료와 같은 변환으로 cm로 바꾼다.
  - 칸 안의 실제 위치는 없다. placement를 넣지 않으므로 화면은 문 쪽 참조 위치에 둔다.

시각: 실시간 송신기가 보낸 관측 시각을 경보·클립과 맞춘다. 송신기와 서버는 시계를 맞춰야 한다.
관측 시각이 없는 이전 버전은 서버 수신 시각을 사용한다.

이 파일은 FastAPI 없이 시험할 수 있게 FastAPI를 가져오지 않는다 (표준 라이브러리 + pydantic).
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime

from rafi.common.messages import Alert, Envelope, Model

KEEP_SEC = 120.0  # 자세를 쌓아 두는 시간
BEFORE_SEC = 30.0  # 사건 시작 앞쪽 (팀 협의: 앞뒤 30초)
AFTER_SEC = 30.0  # 사건이 끝난 뒤쪽
LIVE_MIN_INTERVAL_SEC = 0.04  # 화면으로 보내는 자세 프레임 간격. 자세는 약 0.052초마다 오므로 거의 다 보낸다 (0.1이면 두 장 중 하나가 버려져 초당 7~8장)
STALE_SEC = 3.0  # 이 시간 동안 아무것도 안 오면 연결이 죽은 것으로 본다

JOINTS = [
    "left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_wrist", "right_wrist",
    "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle", "right_ankle",
]  # fmt: skip
BONES = [[0, 1], [0, 2], [2, 4], [1, 3], [3, 5], [0, 6], [1, 7], [6, 7], [6, 8], [8, 10], [7, 9], [9, 11]]
HANDS = [4, 5]
FEET = [10, 11]

# radar_pose 관절(estimated metres)을 시연 자료와 같은 pelvis cm 좌표로 바꾸는 값.
# RadarStudio 샘플의 display 설정과 같다 (scripts/import_radar_demo.py). 기울기 약 24.55°는
# radar_pose config/inference.json의 camera_pitch(-24.55°)와 같은 값이다.
AXIS_ORDER = (0, 2, 1)
AXIS_SIGN = (1, 1, -1)
ROTATION = (
    (0.9999164935, 0.0053692959, -0.0117548606),
    (0.0, 0.9096018483, 0.4154810195),
    (0.0129230834, -0.4154463241, 0.9095258906),
)


def to_clip_xyz(display_m: list[list[float]]) -> list[float] | None:
    """radar_pose의 pose.display(12×3, m) → 클립 frames의 좌표 배열(36개, cm). 이상한 값이 있으면 None."""
    if len(display_m) != len(JOINTS):
        return None
    out: list[float] = []
    for point in display_m:
        if len(point) != 3 or not all(isinstance(v, int | float) and math.isfinite(v) for v in point):
            return None
        local = [point[axis] * sign for axis, sign in zip(AXIS_ORDER, AXIS_SIGN, strict=True)]
        rot = [sum(a * b for a, b in zip(row, local, strict=True)) * 100 for row in ROTATION]
        out.extend([round(rot[0], 2), round(-rot[2], 2), round(rot[1], 2)])  # x 오른쪽, y 아래, z 깊이
    return out


@dataclass(frozen=True)
class PoseFrame:
    at: datetime  # 점군 관측 시각 (이전 송신기는 서버 수신 시각)
    xyz: list[float] | None  # 36개(cm). 자세가 없으면 None
    valid: str | None  # 관절별 "1"/"0"
    state: str
    ready: bool
    held: bool


def frame_from_event(data: dict, at: datetime) -> PoseFrame:
    """radar_pose의 frame 객체(SSE pose 이벤트) 하나를 보관용으로 줄인다 (점군은 버린다)."""
    pose = data.get("pose") or None
    xyz = valid = None
    if pose and pose.get("display"):
        xyz = to_clip_xyz(pose["display"])
        if xyz is not None:
            valid = "".join("1" if v else "0" for v in pose.get("valid") or [True] * len(JOINTS))
    return PoseFrame(
        at=at,
        xyz=xyz,
        valid=valid,
        state=str(data.get("state") or ""),
        ready=bool(data.get("ready")),
        held=bool(data.get("held")),
    )


class PoseBuffer:
    """최근 keep_s초의 자세 프레임."""

    def __init__(self, keep_s: float = KEEP_SEC) -> None:
        self.keep = timedelta(seconds=keep_s)
        self._frames: deque[PoseFrame] = deque()
        self._lock = threading.Lock()

    def add(self, frame: PoseFrame) -> None:
        with self._lock:
            self._frames.append(frame)
            limit = frame.at - self.keep
            while self._frames and self._frames[0].at < limit:
                self._frames.popleft()

    def span_sec(self) -> float:
        with self._lock:
            if len(self._frames) < 2:
                return 0.0
            return (self._frames[-1].at - self._frames[0].at).total_seconds()

    def last_at(self) -> datetime | None:
        with self._lock:
            return self._frames[-1].at if self._frames else None

    def window(self, start: datetime, end: datetime) -> list[PoseFrame]:
        with self._lock:
            return [f for f in self._frames if start <= f.at <= end]

    def clip(
        self,
        event_start: datetime,
        event_end: datetime,
        event_id: str | None,
        now: datetime,
        before_s: float = BEFORE_SEC,
        after_s: float = AFTER_SEC,
    ) -> dict | None:
        """사건 앞 before_s초 ~ 뒤 after_s초를 rafi-pose-clip/1로 만든다. 자세가 하나도 없으면 None."""
        window_start = event_start - timedelta(seconds=before_s)
        window_end = event_end + timedelta(seconds=after_s)
        frames = self.window(window_start, window_end)
        if not any(f.xyz for f in frames):
            return None
        first = frames[0].at
        rows = [
            [round((f.at - first).total_seconds() * 1000, 1), f.xyz, f.valid if f.xyz else None]
            for f in frames
        ]
        return {
            "format": "rafi-pose-clip/1",
            "source": "radar_estimate",
            "note": "레이더 추정 자세(radar_pose). 팔 위치 오차가 크고(손목 약 21cm) 칸 안의 실제 위치는 담지 않는다.",
            "event_id": event_id,
            "start": first.isoformat(timespec="milliseconds"),
            "event_offset_ms": 0,
            "duration_ms": rows[-1][0],
            "frame": "pelvis",
            "units": "cm",
            "presmoothed": True,
            "display_calibrated": False,
            "display_head": "torso-derived",
            "joints": JOINTS,
            "bones": BONES,
            "hands": HANDS,
            "feet": FEET,
            "frames": rows,
            # 앞쪽부터 자세 프로그램이 돌고 있었고, 뒤쪽 구간까지 시간이 지났을 때만 완전하다
            "complete": now >= window_end and frames[0].at <= window_start + timedelta(seconds=1.5),
        }


class PoseFrameData(Model):
    at: AwareDatetime
    state: str
    ready: bool
    held: bool
    joints_cm: list[float] | None = None  # 36개. 자세가 없으면 None
    valid: str | None = None


class PoseFrameMessage(Envelope):
    """대시보드로 보내는 실시간 자세 (초당 최대 10개)."""

    type: Literal["pose.frame"]
    payload: PoseFrameData


class PoseFeed:
    """radar_pose의 /events를 구독한다. 별도 스레드에서 돌며, 끊기면 다시 붙는다."""

    def __init__(
        self,
        base_url: str,
        buffer: PoseBuffer,
        on_frame: Callable[[PoseFrame], None] | None = None,
        *,
        connect_timeout_s: float = 5.0,
        retry_s: float = 2.0,
        min_interval_s: float = LIVE_MIN_INTERVAL_SEC,
    ) -> None:
        self.url = base_url.rstrip("/") + "/events"
        self.buffer = buffer
        self.on_frame = on_frame
        self.connect_timeout_s = connect_timeout_s
        self.retry_s = retry_s
        self.min_interval_s = min_interval_s
        self.connected = False
        self.last_error = ""
        self.health: dict = {}
        self.last_state = ""
        self._last_event = 0.0  # monotonic
        self._last_live = float("-inf")  # 부팅 직후에도 첫 프레임은 즉시 전송한다
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._response = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="pose-feed", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        response = self._response
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001 - 닫는 중 오류는 무시
                pass
        if self._thread:
            self._thread.join(timeout=3)

    def status(self) -> dict:
        silent = time.monotonic() - self._last_event
        alive = self.connected and silent < STALE_SEC
        health = self.health if alive else {}
        return {
            "enabled": True,
            "connected": alive,
            "fresh": bool(health.get("fresh")),
            "ready": bool(health.get("ready")),
            "state": self.last_state if alive else "",
            "last_frame_age_ms": health.get("last_frame_age_ms"),
            "buffered_sec": round(self.buffer.span_sec(), 1),
            "error": "" if alive else self.last_error,
        }

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._read_stream()
            except Exception as e:  # noqa: BLE001 - 연결 실패·끊김·시간 초과 모두 같은 처리
                self.last_error = f"{type(e).__name__}: {e}"
            self.connected = False
            self._stop.wait(self.retry_s)

    def _read_stream(self) -> None:
        request = urllib.request.Request(self.url, headers={"Accept": "text/event-stream"})
        token = os.environ.get("RADAR_POSE_TOKEN", "")
        if token:
            request.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(request, timeout=self.connect_timeout_s) as response:
            self._response = response
            self.connected = True
            self.last_error = ""
            self._last_event = time.monotonic()
            event, data = "", []
            for raw in response:
                if self._stop.is_set():
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif line == "":
                    if data:
                        self._handle(event, "\n".join(data))
                    event, data = "", []

    def _handle(self, event: str, text: str) -> None:
        self._last_event = time.monotonic()
        try:
            payload = json.loads(text)
        except ValueError:
            return
        if event == "health":
            self.health = payload
        elif event == "pose":
            received = datetime.now().astimezone()
            at = received
            stamp = payload.get("observed_at")
            if isinstance(stamp, str):
                try:
                    observed = datetime.fromisoformat(stamp)
                    if observed.tzinfo is not None and observed <= received:
                        at = observed
                except ValueError:
                    pass
            if (received - at).total_seconds() > KEEP_SEC:
                return
            last = self.buffer.last_at()
            if last is not None and at <= last and at != received:
                return  # 재구독 때 다시 받은 관측이나 늦게 도착한 과거 프레임
            frame = frame_from_event(payload, at)
            self.last_state = frame.state
            self.buffer.add(frame)
            now = time.monotonic()
            if self.on_frame and now - self._last_live >= self.min_interval_s:
                self._last_live = now
                self.on_frame(frame)


def radar_window(alert: Alert) -> tuple[datetime, datetime, str | None] | None:
    """경보의 레이더 근거에서 (사건 시작, 사건 끝, event_id). 레이더 근거가 없으면(RF만) None."""
    radar = [e for e in alert.evidence if e.source == "radar"]
    if not radar:
        return None
    event_id = next((e.event_id for e in reversed(radar) if e.event_id), None)
    return min(e.event_start for e in radar), max(e.event_end for e in radar), event_id


class PoseService:
    """서버가 쓰는 한 덩어리: 보관 + 구독 + 경보별 클립 저장."""

    def __init__(
        self,
        buffer: PoseBuffer,
        store_dir: str | Path,
        feed: PoseFeed | None = None,
        before_s: float = BEFORE_SEC,
        after_s: float = AFTER_SEC,
    ) -> None:
        self.buffer = buffer
        self.store_dir = Path(store_dir)
        self.feed = feed
        self.before_s = before_s
        self.after_s = after_s
        self._jobs: dict[int, tuple[datetime, datetime, str | None]] = {}

    @classmethod
    def from_env(
        cls, db_path: str | Path, on_frame: Callable[[PoseFrame], None] | None = None
    ) -> PoseService | None:
        """환경변수 RAFI_POSE_URL이 있을 때만 만든다. 없으면 None (지금과 똑같이 동작)."""
        url = os.environ.get("RAFI_POSE_URL", "").strip()
        if not url:
            return None
        buffer = PoseBuffer()
        feed = PoseFeed(url, buffer, on_frame)
        return cls(buffer, Path(db_path).parent / "pose", feed)

    def start(self) -> None:
        if self.feed:
            self.feed.start()

    def stop(self, now: datetime | None = None) -> None:
        self.finalize_due(now or datetime.now().astimezone(), force=True)
        if self.feed:
            self.feed.stop()

    def status(self) -> dict:
        if self.feed:
            return self.feed.status()
        return {"enabled": True, "connected": False, "fresh": False, "ready": False, "state": "",
                "last_frame_age_ms": None, "buffered_sec": round(self.buffer.span_sec(), 1), "error": ""}  # fmt: skip

    # --- 경보별 클립 ---

    def track(self, alert: Alert) -> None:
        """경보가 생기거나 갱신될 때 부른다. 사건이 이어지면 구간 끝이 늘어난다."""
        window = radar_window(alert)
        if window:
            self._jobs[alert.alert_id] = window

    def finalize_due(self, now: datetime, force: bool = False) -> list[int]:
        """사건이 끝나고 after_s초가 지난 경보의 클립을 저장한다. 저장한 경보 번호 목록을 돌려준다."""
        saved = []
        for alert_id, (start, end, event_id) in list(self._jobs.items()):
            if not force and now < end + timedelta(seconds=self.after_s):
                continue
            del self._jobs[alert_id]
            clip = self.buffer.clip(start, end, event_id, now, self.before_s, self.after_s)
            if clip:
                self._save(alert_id, clip)
                saved.append(alert_id)
        return saved

    def clip_for(self, alert: Alert, now: datetime) -> dict | None:
        """저장된 클립이 있으면 그것을, 없으면 지금까지 쌓인 것으로 임시 클립을 돌려준다. 없으면 None."""
        stored = self._load(alert.alert_id)
        if stored is not None:
            return stored
        window = radar_window(alert)
        if window is None:
            return None
        return self.buffer.clip(*window, now, self.before_s, self.after_s)

    def has_radar_evidence(self, alert: Alert) -> bool:
        return radar_window(alert) is not None

    def _path(self, alert_id: int) -> Path:
        return self.store_dir / f"alert-{alert_id}.json"

    def _save(self, alert_id: int, clip: dict) -> None:
        self.store_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(alert_id).with_suffix(".tmp")
        tmp.write_text(json.dumps(clip, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self._path(alert_id))

    def _load(self, alert_id: int) -> dict | None:
        path = self._path(alert_id)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
