"""자세 클립 API: 경보에서 클립 받기, 상태 확인, 꺼져 있을 때."""

from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from rafi.server.app import create_app  # noqa: E402
from rafi.server.pose_feed import PoseBuffer, PoseFrame, PoseService, to_clip_xyz  # noqa: E402

MESSAGES = "/api/v1/messages"
REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"
START = datetime(2026, 11, 7, 12, 0).astimezone()


def radar_message(start: datetime) -> dict:
    return {
        "schema": "1.0",
        "type": "radar.detection",
        "message_id": str(uuid4()),
        "device_id": "radar-1",
        "sent_at": "2026-11-07T12:00:30+09:00",
        "payload": {
            "source": "radar",
            "event_start": start.isoformat(),
            "event_end": (start + timedelta(seconds=10)).isoformat(),
            "roi": "dispenser_top",
            "score": 0.8,
            "method": "radar-v1",
            "reasons": ["천장 부근 정지"],
        },
    }


def pose_service(tmp_path: Path) -> PoseService:
    buffer = PoseBuffer()
    xyz = to_clip_xyz([[0.05 * i, 0.02 * i, -0.03 * i] for i in range(12)])
    for half_second in range(-80, 100):  # 사건 시작 40초 전 ~ 사건 끝 30초 뒤까지
        at = START + timedelta(seconds=half_second / 2)
        buffer.add(PoseFrame(at=at, xyz=xyz, valid="1" * 12, state="live", ready=True, held=False))
    return PoseService(buffer, tmp_path / "pose")


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db", pose=pose_service(tmp_path))) as c:
        yield c


@pytest.fixture
def client_without_pose(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("RAFI_POSE_URL", raising=False)
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db")) as c:
        yield c


def test_pose_is_off_without_setting(client_without_pose):
    client = client_without_pose
    assert client.get("/api/v1/pose/status").json() == {"enabled": False}
    client.post(MESSAGES, json=radar_message(START))
    response = client.get("/api/v1/alerts/1/pose")
    assert response.status_code == 404
    assert "꺼져" in response.json()["detail"]


def test_status_when_service_has_no_feed(client):
    status = client.get("/api/v1/pose/status").json()
    assert status["enabled"] is True and status["connected"] is False and status["buffered_sec"] > 0


def test_alert_returns_its_pose_clip(client):
    client.post(MESSAGES, json=radar_message(START))

    response = client.get("/api/v1/alerts/1/pose")

    assert response.status_code == 200
    clip = response.json()
    assert clip["format"] == "rafi-pose-clip/1"
    assert clip["source"] == "radar_estimate"
    assert datetime.fromisoformat(clip["start"]) == START - timedelta(seconds=30)
    assert clip["frames"][0][0] == 0
    assert clip["complete"] is True


def test_unknown_alert_has_no_clip(client):
    assert client.get("/api/v1/alerts/99/pose").status_code == 404


def test_alert_outside_the_stored_range_has_no_clip(client):
    client.post(MESSAGES, json=radar_message(START + timedelta(hours=1)))
    response = client.get("/api/v1/alerts/1/pose")
    assert response.status_code == 404
    assert "기록이 없습니다" in response.json()["detail"]
