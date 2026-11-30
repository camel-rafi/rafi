"""rf.links 테스트용 링크·메시지 만들기."""

from datetime import datetime, timedelta
from uuid import uuid4

T0 = datetime(2026, 11, 27, 14, 0, 0).astimezone()

# W3와 비슷한 카메라 링크: 관문 통과, 주기성 3 + 집적도 2 + 지속성 0.5 = 5.5점
CAMERA = {
    "sensor": "s1",
    "channel": 6,
    "tx": "d-cam01",
    "rx": "d-ap01",
    "tx_is_ap": False,
    "src": "ba",
    "rate": 95.0,
    "rev_rate": 30.0,
    "peak_hz": 15.0,
    "peak_strength": 420.0,
    "pkts_per_ba": 3.2,
    "floor3": 0.8,
    "rssi_tx": -48.0,
    "rssi_n": 40,
    "addr": "global",
    "label": "W3",
}

# 큰 파일 업로드: 송신량은 크지만 박자가 약하고 BlockAck당 패킷이 많다 (2점 미만)
UPLOAD = {
    **CAMERA,
    "tx": "d-lap01",
    "label": None,
    "rate": 900.0,
    "rev_rate": 60.0,
    "peak_hz": 21.0,
    "peak_strength": 40.0,
    "pkts_per_ba": 30.0,
    "floor3": 0.9,
}


def link(**changes) -> dict:
    return {**CAMERA, **changes}


def links_payload(at: datetime, links: list[dict]) -> dict:
    return {
        "window_end": at.isoformat(),
        "window_sec": 30,
        "step_sec": 2,
        "feature_version": "feat-v1",
        "links": links,
    }


def links_message(at: datetime, links: list[dict], device_id: str = "pi-1") -> dict:
    return {
        "schema": "1.1",
        "type": "rf.links",
        "message_id": str(uuid4()),
        "device_id": device_id,
        "sent_at": at.isoformat(),
        "payload": links_payload(at, links),
    }


def ticks(n: int, start: datetime = T0, step_sec: float = 2.0) -> list[datetime]:
    return [start + timedelta(seconds=step_sec * i) for i in range(n)]
