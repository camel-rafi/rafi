"""실험 기록의 점군 받기: 패킷 자르기, 가짜 중계기에서 받아 points.bin에 쓰기."""

import socket
import struct
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from rafi.server.radar_tap import (
    MAX_PACKET,
    PACKET_MAGIC,
    RadarTap,
    split_packets,
    tap_address_from_env,
)
from rafi.server.recorder import POINT_RECORD, ExperimentRecorder

REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"


def packet(body: bytes) -> bytes:
    """머리 36바이트 [예약, 마법 값, 예약, 예약, 본문 크기, 예약 × 4] + 본문."""
    return struct.pack("<I", 0) + PACKET_MAGIC + struct.pack("<II", 0, 0) + struct.pack("<I", len(body)) + bytes(16) + body


def read_points(path: Path) -> list[bytes]:
    data = path.read_bytes()
    out, off = [], 0
    while off < len(data):
        _, size = POINT_RECORD.unpack_from(data, off)
        off += POINT_RECORD.size
        out.append(data[off : off + size])
        off += size
    return out


# ---------- 자르기 ----------


def test_split_keeps_partial_packet():
    a, b = packet(b"first"), packet(b"second-body")
    buf = bytearray(a + b[:20])
    assert split_packets(buf) == [a]
    assert bytes(buf) == b[:20]  # 덜 받은 뒤쪽은 남긴다
    buf += b[20:]
    assert split_packets(buf) == [b]
    assert buf == bytearray()


def test_split_byte_by_byte():
    # 1바이트씩 들어와도 머리 앞 예약 4바이트를 잃지 않는다
    packets = [packet(b"first"), packet(b"second")]
    buf, got = bytearray(), []
    for byte in b"".join(packets):
        buf.append(byte)
        got += split_packets(buf)
    assert got == packets


def test_split_skips_garbage_and_broken_header():
    good = packet(b"ok")
    broken = struct.pack("<I", 0) + PACKET_MAGIC + bytes(8) + struct.pack("<I", MAX_PACKET + 1) + bytes(16)
    buf = bytearray(b"junk" + broken + good)
    assert split_packets(buf) == [good]


def test_env_address(monkeypatch):
    monkeypatch.delenv("RAFI_RADAR_TAP", raising=False)
    assert tap_address_from_env() is None
    monkeypatch.setenv("RAFI_RADAR_TAP", "off")
    assert tap_address_from_env() is None
    monkeypatch.setenv("RAFI_RADAR_TAP", "192.168.30.11:29172")
    assert tap_address_from_env() == ("192.168.30.11", 29172)


# ---------- 가짜 중계기 ----------


class FakeRelay:
    """붙는 클라이언트에게 패킷을 보낸다. 패킷을 일부러 쪼개 보내 경계 처리를 본다."""

    def __init__(self, packets: list[bytes]) -> None:
        self.packets = packets
        self.server = socket.create_server(("127.0.0.1", 0))
        self.address = self.server.getsockname()[:2]
        self.connected = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        conn, _ = self.server.accept()
        self.connected.set()
        data = b"".join(self.packets)
        for i in range(0, len(data), 7):  # 7바이트씩 잘라 보낸다
            conn.sendall(data[i : i + 7])
        time.sleep(5)  # 연결은 열어 둔다 (중계기는 계속 보낸다)
        conn.close()

    def close(self) -> None:
        self.server.close()


def wait_until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def relay():
    packets = [packet(b"frame-1" * 10), packet(b"frame-2" * 3)]
    fake = FakeRelay(packets)
    yield fake
    fake.close()


def test_records_packets_from_relay(tmp_path, relay):
    changes = []
    recorder = ExperimentRecorder(
        tmp_path / "experiments", REPO_CONFIG, {}, tap_address=relay.address, on_change=lambda: changes.append(1)
    )
    now = datetime.now().astimezone()
    session_id = recorder.start("", now).session.id
    assert wait_until(lambda: recorder.state().session.counts["points"] == 2)
    assert recorder.state().session.points == "connected"
    summary = recorder.stop(now)

    assert read_points(tmp_path / "experiments" / session_id / "points.bin") == relay.packets
    assert summary.counts["points"] == 2
    assert changes  # 연결되면 알린다 (대시보드에 '점군 연결 안 됨'을 지운다)


def test_keeps_recording_without_relay(tmp_path):
    # 아무도 듣지 않는 포트. 점군만 빠지고 나머지 기록은 그대로 된다
    with socket.create_server(("127.0.0.1", 0)) as probe:
        address = probe.getsockname()[:2]
    recorder = ExperimentRecorder(tmp_path / "experiments", REPO_CONFIG, {}, tap_address=address)
    now = datetime.now().astimezone()
    recorder.start("", now)
    recorder.add_note("레이더 없이", now)
    assert recorder.state().session.points == "disconnected"
    started = time.monotonic()
    summary = recorder.stop(now)
    assert time.monotonic() - started < 3  # 다시 붙으려고 기다리는 중이어도 바로 멈춘다
    assert summary.counts["notes"] == 1
    assert summary.counts["points"] == 0


def test_tap_stops_promptly_while_connected(relay):
    got = []
    tap = RadarTap(relay.address, lambda at, p: got.append(p))
    tap.start()
    assert relay.connected.wait(3)
    assert wait_until(lambda: len(got) == 2)
    started = time.monotonic()
    tap.stop()
    assert time.monotonic() - started < 3
    assert tap.connected is False
