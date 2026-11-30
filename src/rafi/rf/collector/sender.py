"""서버 전송. 보내지 못한 메시지는 디스크(SQLite)에 쌓아 두고 순서대로 다시 보낸다.

- 2xx: 보냄 (duplicate도 서버가 이미 받은 것이므로 지운다)
- 403·422 등 4xx: 규격이나 등록 문제라 다시 보내도 같다. rejected 파일에 남기고 지운다
- 5xx·연결 실패: 남겨 두고 1, 2, 4, 5, 5 ... 초 간격으로 다시 시도한다 (핫스팟이 잠깐 끊겨도 5초 안에 다시 보낸다)
- 서버 응답의 Date 헤더로 Pi 시계와 서버 시계의 차이를 잰다 (Pi에 RTC가 없고 인터넷이 없을 때 시각을 맞추려고).
"""

import json
import sqlite3
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from email.utils import parsedate_to_datetime
from pathlib import Path

MESSAGES_PATH = "/api/v1/messages"
MAX_RETRY_SEC = 5.0  # 다시 보내기 간격의 상한. 같은 공유기·핫스팟 안이라 짧게 둔다


class ClockOffset:
    """서버 시계 − Pi 시계(초). 서버 응답의 Date 헤더(1초 단위)로 재고, 최근 9개의 중앙값을 쓴다."""

    def __init__(self) -> None:
        self._samples: deque[float] = deque(maxlen=9)
        self._lock = threading.Lock()

    def add(self, date_header: str | None, local_epoch: float) -> None:
        if not date_header:
            return
        try:
            server = parsedate_to_datetime(date_header).timestamp() + 0.5  # 1초 단위로 잘린 값의 가운데
        except (TypeError, ValueError):
            return
        with self._lock:
            self._samples.append(server - local_epoch)

    def value(self) -> float | None:
        with self._lock:
            return statistics.median(self._samples) if self._samples else None


class DiskQueue:
    def __init__(self, path: str | Path, max_rows: int) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS q (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)")
        self._db.commit()
        self._lock = threading.Lock()
        self._max = max_rows
        self.dropped = 0

    def put(self, body: dict) -> None:
        text = json.dumps(body, ensure_ascii=False)
        with self._lock:
            self._db.execute("INSERT INTO q (body) VALUES (?)", (text,))
            over = len(self) - self._max
            if over > 0:  # 서버가 오래 꺼져 있으면 오래된 것부터 버린다
                self._db.execute("DELETE FROM q WHERE id IN (SELECT id FROM q ORDER BY id LIMIT ?)", (over,))
                self.dropped += over
            self._db.commit()

    def peek(self) -> tuple[int, str] | None:
        with self._lock:
            return self._db.execute("SELECT id, body FROM q ORDER BY id LIMIT 1").fetchone()

    def delete(self, row_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM q WHERE id = ?", (row_id,))
            self._db.commit()

    def __len__(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM q").fetchone()[0]


def post(url: str, text: str, timeout: float, clock: ClockOffset | None = None) -> int:
    """HTTP 상태 코드를 돌려준다. 연결 자체가 안 되면 0. clock이 있으면 응답의 Date 헤더로 시계 차이를 잰다."""
    req = urllib.request.Request(
        url, data=text.encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if clock is not None:
                clock.add(resp.headers.get("Date"), time.time())
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0


class QueueSender(threading.Thread):
    def __init__(
        self, server: str, queue: DiskQueue, rejected_path: str | Path | None = None, timeout: float = 3.0
    ) -> None:
        super().__init__(daemon=True, name="rf-sender")
        self.url = server.rstrip("/") + MESSAGES_PATH
        self.queue = queue
        self.timeout = timeout
        self.rejected_path = Path(rejected_path) if rejected_path else None
        self.sent = self.rejected = self.failures = 0
        self.last_error = ""
        self.clock = ClockOffset()
        self.connected: bool | None = None  # 마지막 시도의 결과 (None = 아직 안 보냄)
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            item = self.queue.peek()
            if item is None:
                self._stop.wait(0.2)
                continue
            row_id, text = item
            code = post(self.url, text, self.timeout, self.clock)
            if code:
                if self.connected is False:
                    print(f"[서버] 다시 연결됨 (실패 {self.failures}회 뒤). 쌓인 {len(self.queue)}개를 순서대로 보냅니다",
                          file=sys.stderr, flush=True)
                self.connected = True
            if 200 <= code < 300:
                self.queue.delete(row_id)
                self.sent += 1
                delay = 1.0
            elif 400 <= code < 500:
                self.queue.delete(row_id)
                self.rejected += 1
                self.last_error = f"HTTP {code}"
                print(f"[주의] 서버가 메시지를 거부했습니다 (HTTP {code})", file=sys.stderr, flush=True)
                if self.rejected_path:
                    self.rejected_path.parent.mkdir(parents=True, exist_ok=True)
                    with open(self.rejected_path, "a", encoding="utf-8") as f:
                        f.write(text + "\n")
            else:
                self.failures += 1
                self.last_error = f"HTTP {code}" if code else "연결 실패"
                if code == 0:
                    self.connected = False
                if self.failures in (1, 10, 100) or self.failures % 1000 == 0:
                    hint = (" 노트북 주소가 바뀌었을 수 있으면 Pi에서 `python -m rafi.rf.collector check --config <설정> "
                            "--find-server`" if self.failures >= 10 else "")
                    print(f"[주의] 서버 전송 실패 {self.failures}회: {self.last_error} ({self.url}). "
                          f"쌓아 두고 {MAX_RETRY_SEC:g}초 안에 다시 보냅니다.{hint}", file=sys.stderr, flush=True)
                self._stop.wait(delay)
                delay = min(delay * 2, MAX_RETRY_SEC)

    def flush(self, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while len(self.queue) and time.monotonic() < end:
            time.sleep(0.05)
