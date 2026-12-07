"""경보 판단이 받은 레이더 점군을 자세 프로그램(radar_pose)에도 나눠 준다.

레이더에는 한 곳만 연결할 수 있어서, 경보 쪽이 받은 점군을 radar_pose의 /ingest로 그대로 넘긴다
(radar_pose는 --source push 로 실행). 경보 판단이 느려지지 않도록 별도 스레드에서 보내고,
받는 쪽이 꺼져 있거나 느려도 탐지는 계속된다. --pose-url을 주지 않으면 이 파일은 쓰이지 않는다.

보내는 내용: {"t_ns": 정수, "frame_id": 정수, "points": [[x, y, z, doppler, power], ...]}
  - 경보용 점은 6열(맨 끝 target_id)이라 앞 5열만 보낸다. 단위·좌표는 레이더 좌표 그대로.
  - 토큰이 필요하면 환경변수 RADAR_POSE_TOKEN (radar_pose와 같은 값)
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime


class PoseForwarder:
    """ok / errors / dropped: 보낸 수, 실패 수, 버린 수. last_error: 마지막 실패 이유."""

    def __init__(self, base_url: str, timeout_s: float = 1.0, max_queue: int = 30,
                 *, max_age_s: float | None = None):
        self.url = base_url.rstrip("/") + "/ingest"
        self.timeout_s = timeout_s
        self.max_age_s = max_age_s
        self.ok = 0
        self.errors = 0
        self.dropped = 0
        self.last_error = ""
        self._pending = 0  # 대기열에 있거나 전송 중인 프레임 수
        self._lock = threading.Lock()
        self._token = os.environ.get("RADAR_POSE_TOKEN", "")
        self.q: queue.Queue = queue.Queue(max_queue)
        threading.Thread(target=self._loop, daemon=True).start()

    def send(self, t: float, pts, frame_id: int | None = None) -> None:
        """프레임 하나를 대기열에 넣는다 (기다리지 않음). 가득 차면 가장 오래된 프레임을 버린다."""
        # 프레임 번호가 없는 소스는 매퍼의 호스트 시각 판정을 사용한다.
        points = pts[:, :5].tolist() if hasattr(pts, "ndim") else [[float(v) for v in row[:5]] for row in pts]
        frame = {"t_ns": int(t * 1e9), "frame_id": frame_id, "points": points}
        if self.max_age_s is not None:
            wall = time.time() - (time.monotonic() - t)
            frame["observed_at"] = datetime.fromtimestamp(wall, UTC).isoformat(timespec="microseconds")
        with self._lock:
            self._pending += 1
        try:
            self.q.put_nowait(frame)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.dropped += 1
                self._done()  # 버린 프레임은 끝난 것으로 셈
            except queue.Empty:
                pass
            self.q.put_nowait(frame)

    def _done(self) -> None:
        with self._lock:
            self._pending -= 1

    def flush(self, timeout_s: float = 4.0) -> None:
        """대기 중이거나 전송 중인 프레임이 모두 끝날 때까지 기다림 (끝낼 때)."""
        end = time.monotonic() + timeout_s
        while self._pending > 0 and time.monotonic() < end:
            time.sleep(0.02)

    def _loop(self) -> None:
        while True:
            frame = self.q.get()
            try:
                if self.max_age_s is not None and time.monotonic() - frame["t_ns"] / 1e9 > self.max_age_s:
                    self.dropped += 1
                else:
                    self._post(frame)
            except Exception as e:  # noqa: BLE001 - 보내기 실패로 이 스레드가 죽으면 안 된다
                self.errors += 1
                self.last_error = f"{type(e).__name__}: {e}"
            finally:
                self._done()

    def _post(self, frame: dict) -> None:
        headers = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        req = urllib.request.Request(self.url, data=json.dumps(frame).encode("utf-8"), headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                r.read()  # 응답을 끝까지 읽고 닫음 (안 읽고 끊으면 Windows에서 서버에 10054 잡음이 남)
        except urllib.error.HTTPError as e:
            self.errors += 1
            try:
                body = e.read().decode("utf-8", "replace")[:200]
            except Exception:  # noqa: BLE001 - 서버가 답한 뒤 바로 끊으면 본문을 못 읽는다
                body = ""
            self.last_error = f"HTTP {e.code}: {body}" if body else f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001 - radar_pose가 꺼져 있어도 경보 탐지는 계속
            self.errors += 1
            self.last_error = f"{type(e).__name__}: {e}"
        else:
            self.ok += 1
            return
        if self.errors in (1, 10, 100) or self.errors % 1000 == 0:
            print(f"[주의] 자세 프로그램 전송 실패 {self.errors}회: {self.last_error}", file=sys.stderr, flush=True)
