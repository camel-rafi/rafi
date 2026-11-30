"""ESP 시리얼 읽기. ESP마다 스레드 하나. 끊기면 2초마다 다시 연결한다.

도착한 바이트를 한꺼번에 읽어(read(in_waiting)) 줄로 나눈다. pyserial의 readline()은 1바이트마다
select·read 시스템 호출을 해서, ESP 네 대가 바쁜 채널을 들으면(대당 초당 수백 줄) Pi가 따라가지 못했다
(11/29 H1+: 네 대 동시 읽기 CPU 약 159%, ESP 링 드롭 24%, 출력 대비 유효 줄 56%). 끝에 남은 반쪽 줄은
다음 읽기와 이어 붙인다.
"""

import queue
import threading
import time

from rafi.rf.collector.config import SensorConfig

RECONNECT_SEC = 2.0
READ_TIMEOUT_SEC = 0.2  # 들어온 바이트가 없을 때 기다리는 시간 (멈춤 확인 주기)
MAX_LINE = 512  # ESP 줄은 200바이트를 넘지 않는다. 더 길면 줄바꿈을 잃고 붙은 것이라 버린다


class SerialSensor(threading.Thread):
    def __init__(
        self, name: str, cfg: SensorConfig, lines: "queue.SimpleQueue[tuple[str, str, float]]", read_mode: str = "bulk"
    ) -> None:
        super().__init__(daemon=True, name=f"esp-{name}")
        self.sensor, self.cfg, self.lines = name, cfg, lines
        self.read_mode = read_mode  # bulk: 한꺼번에 (기본) / line: 1129e까지의 readline (A/B 시험용)
        self.connected = False
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._port = None
        self._write_lock = threading.Lock()
        # 진단용 누적값 (Collector가 상태 주기마다 차이를 본다)
        self.bytes_in = 0  # 읽은 바이트
        self.lines_in = 0  # 큐에 넣은 줄
        self.overlong = 0  # 줄바꿈 없이 너무 길어 버린 조각
        self.reads = 0  # 읽기 호출 수 (호출당 바이트가 작으면 Pi가 바쁘지 않은 것)

    def send(self, command: str) -> bool:
        """ESP에 명령을 보낸다 (예: "c6"). 연결이 없으면 False. 순회할 때 주 스레드가 부른다."""
        with self._write_lock:
            if self._port is None:
                return False
            try:
                self._port.write((command.strip() + "\n").encode())
                return True
            except (OSError, ValueError):
                return False

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        import serial  # pyserial. Pi에만 필요하므로 여기서 읽는다

        while not self._stop.is_set():
            try:
                with serial.Serial(self.cfg.port, self.cfg.baud, timeout=READ_TIMEOUT_SEC) as port:
                    with self._write_lock:
                        self._port = port
                    self.connected, self.last_error = True, None
                    # 다시 연결되면 ESP가 새로 켜졌을 수 있으므로 버퍼를 비우게 알린다
                    self.lines.put((self.sensor, "# RECONNECT", time.monotonic()))
                    port.write(b"i\n")  # 이름·펌웨어·채널을 묻는다 (# ID 줄)
                    if self.cfg.channel is not None:
                        port.write(f"c{self.cfg.channel}\n".encode())
                    if self.read_mode == "line":
                        self._read_loop_line(port)
                    else:
                        self._read_loop(port)
            except (OSError, ValueError) as e:  # serial.SerialException은 OSError의 하위 클래스
                self.last_error = f"{type(e).__name__}: {e}"
            with self._write_lock:
                self._port = None
            self.connected = False
            self._stop.wait(RECONNECT_SEC)

    def _read_loop(self, port) -> None:
        pending = b""
        while not self._stop.is_set():
            data = port.read(port.in_waiting or 1)  # 쌓인 만큼 한 번에. 없으면 1바이트를 기다린다
            if not data:
                continue
            self.reads += 1
            self.bytes_in += len(data)
            pending = self.feed_bytes(pending + data, time.monotonic())

    def _read_loop_line(self, port) -> None:
        """1129e까지의 읽기 (pyserial readline). 현장 A/B 비교 때만 쓴다 (Pi 설정 serial_read: line)."""
        while not self._stop.is_set():
            raw = port.readline()
            if raw:
                self.reads += 1
                self.bytes_in += len(raw)
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                if text:
                    self.lines_in += 1
                    self.lines.put((self.sensor, text, time.monotonic()))

    def feed_bytes(self, buf: bytes, now: float) -> bytes:
        """줄로 나눠 큐에 넣고 끝에 남은 반쪽 줄을 돌려준다 (시험에서도 쓴다)."""
        *complete, rest = buf.split(b"\n")
        for raw in complete:
            if len(raw) > MAX_LINE:
                self.overlong += 1
                continue
            text = raw.decode("utf-8", "replace").rstrip("\r")
            if text:
                self.lines_in += 1
                self.lines.put((self.sensor, text, now))
        if len(rest) > MAX_LINE:
            self.overlong += 1
            rest = b""
        return rest
