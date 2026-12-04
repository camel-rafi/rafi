"""실험 기록용 점군 받기: 레이더 중계기(scripts/radar_switch.py)에 클라이언트로 붙어 원본 패킷을 받는다.

중계기는 붙은 클라이언트 모두에게 같은 패킷을 나눠 주므로 Studio·탐지기와 함께 붙어도 된다.
실제 레이더에는 붙이지 않는다. 레이더는 연결을 하나만 받아서 탐지기와 다투게 된다
(src/rafi/radar/pose_forward.py 주석). 그래서 주소를 따로 주지 않으면 쓰지 않는다.

  RAFI_RADAR_TAP=127.0.0.1:29172       중계기가 같은 PC에 있을 때
  RAFI_RADAR_TAP=192.168.30.11:29172   중계기가 kb PC에 있을 때

패킷 구조는 src/rafi/radar/stream.py와 같다: 머리 36바이트 [예약, 0xABCD4321, 예약, 예약, 본문 크기, 예약 × 4] + 본문.
패킷은 자르기만 하고 해석하지 않는다 (재생할 때 그대로 다시 보낸다).
"""

from __future__ import annotations

import os
import socket
import struct
import threading
import time
from collections.abc import Callable

PACKET_MAGIC = struct.pack("<I", 0xABCD4321)
HEADER = 36
SIZE_OFFSET = 16
MAX_PACKET = 16 * 1024 * 1024  # 이보다 큰 본문 크기는 깨진 머리로 본다 (중계기와 같은 값)
ENV = "RAFI_RADAR_TAP"
RETRY_SEC = 2.0
TIMEOUT_SEC = 5.0


def tap_address_from_env() -> tuple[str, int] | None:
    """RAFI_RADAR_TAP=host:port. 없거나 off면 None (점군을 기록하지 않는다)."""
    value = os.environ.get(ENV, "").strip()
    if not value or value.lower() == "off":
        return None
    host, _, port = value.rpartition(":")
    if not host:
        return value, 29172
    return host, int(port)


def split_packets(buf: bytearray) -> list[bytes]:
    """buf에서 완성된 패킷을 떼어 낸다. 남은 앞부분(덜 받은 패킷)은 buf에 그대로 둔다."""
    packets = []
    while True:
        i = buf.find(PACKET_MAGIC)
        if i < 0:
            # 머리 앞 4바이트(예약)와 잘려 들어온 마법 값 3바이트까지 끝 7바이트는 남긴다 (중계기와 같다)
            if len(buf) > 7:
                del buf[:-7]
            return packets
        if i < 4:  # 머리 첫 4바이트(예약)가 없는 조각
            del buf[: i + 1]
            continue
        start = i - 4
        if len(buf) < start + HEADER:
            del buf[:start]
            return packets
        size = struct.unpack_from("<I", buf, start + SIZE_OFFSET)[0]
        if size > MAX_PACKET:
            del buf[: start + 8]  # 깨진 머리: 건너뛰고 다시 찾는다
            continue
        end = start + HEADER + size
        if len(buf) < end:
            del buf[:start]
            return packets
        packets.append(bytes(buf[start:end]))
        del buf[:end]


class RadarTap:
    """별도 스레드에서 중계기에 붙어 패킷마다 on_packet(받은 시각 ns, 패킷)을 부른다. 끊기면 다시 붙는다.

    connected: 지금 붙어 있는지. last_error: 마지막으로 붙지 못한 이유.
    """

    def __init__(
        self,
        address: tuple[str, int],
        on_packet: Callable[[int, bytes], None],
        on_change: Callable[[], None] | None = None,
        retry_s: float = RETRY_SEC,
    ) -> None:
        self.address = address
        self.on_packet = on_packet
        self.on_change = on_change
        self.retry_s = retry_s
        self.connected = False
        self.last_error = ""
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread = threading.Thread(target=self._run, name="radar-tap", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # recv에서 기다리는 스레드를 깨운다
            except OSError:
                pass
        self._thread.join(timeout=TIMEOUT_SEC + 1)

    def _set_connected(self, value: bool, error: str = "") -> None:
        changed = value != self.connected
        self.connected, self.last_error = value, error
        if changed and self.on_change:
            self.on_change()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                with socket.create_connection(self.address, timeout=TIMEOUT_SEC) as sock:
                    self._sock = sock
                    sock.settimeout(1.0)  # 멈출 때 오래 기다리지 않도록 짧게 깨어난다
                    self._set_connected(True)
                    buf = bytearray()
                    while not self._stop.is_set():
                        try:
                            chunk = sock.recv(65536)
                        except TimeoutError:
                            continue  # 패킷이 잠시 없을 뿐 (에뮬레이터 일시 정지 등)
                        if not chunk:
                            raise ConnectionError("중계기가 연결을 끊음")
                        buf += chunk
                        for packet in split_packets(buf):
                            self.on_packet(time.time_ns(), packet)
            except OSError as e:
                if not self._stop.is_set():
                    self._set_connected(False, f"{type(e).__name__}: {e}")
            finally:
                self._sock = None
            self._stop.wait(self.retry_s)
        self._set_connected(False, self.last_error)
