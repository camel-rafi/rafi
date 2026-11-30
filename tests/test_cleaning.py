"""대시보드에서 청소 시간대를 바꾸는 API."""

from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from rafi.server.app import create_app

REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"
CLEANING = "/api/v1/cleaning-windows"
CONFIG_WINDOWS = [
    {"start": "10:00:00", "end": "10:30:00"},
    {"start": "16:00:00", "end": "16:30:00"},
]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "rafi.db"


@pytest.fixture
def client(db_path: Path):
    with TestClient(create_app(REPO_CONFIG, db_path)) as test_client:
        yield test_client


def put(client, *windows: tuple[str, str]):
    body = {"windows": [{"start": start, "end": end} for start, end in windows]}
    return client.put(CLEANING, json=body)


def local(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, 23, hour, minute).astimezone()


def radar_message(start: datetime) -> dict:
    return {
        "schema": "1.0",
        "type": "radar.detection",
        "message_id": str(uuid4()),
        "device_id": "radar-1",
        "sent_at": start.isoformat(),
        "payload": {
            "source": "radar",
            "event_start": start.isoformat(),
            "event_end": (start + timedelta(seconds=10)).isoformat(),
            "roi": "dispenser_top",
            "score": 0.8,
            "method": "radar-v1",
            "reasons": ["손 머묾"],
        },
    }


def test_config_windows_are_used_at_start(client):
    schedule = client.get(CLEANING).json()
    assert schedule == {"windows": CONFIG_WINDOWS, "source": "config", "updated_at": None}


def test_update_changes_schedule_and_rooms(client):
    response = put(client, ("16:00", "16:30"), ("12:00", "12:30"))

    assert response.status_code == 200
    expected = [{"start": "12:00:00", "end": "12:30:00"}, {"start": "16:00:00", "end": "16:30:00"}]
    assert response.json()["windows"] == expected  # 시작 순으로 정렬한다
    assert response.json()["source"] == "admin"
    assert client.get(CLEANING).json()["windows"] == expected
    assert client.get("/api/v1/rooms").json()["stall-1"]["cleaning_windows"] == expected


def test_update_survives_restart(client, db_path):
    put(client, ("12:00", "12:30"))
    with TestClient(create_app(REPO_CONFIG, db_path)) as restarted:
        schedule = restarted.get(CLEANING).json()
    assert schedule["windows"] == [{"start": "12:00:00", "end": "12:30:00"}]
    assert schedule["source"] == "admin"


def test_new_alerts_use_updated_windows(client):
    client.post("/api/v1/messages", json=radar_message(local(10, 10)))  # 설정 파일 기준 청소 시간대
    put(client, ("12:00", "12:30"))
    client.post("/api/v1/messages", json=radar_message(local(12, 10)))

    marks = {a["alert_id"]: a["in_cleaning_window"] for a in client.get("/api/v1/alerts").json()}
    assert marks == {1: True, 2: True}  # 이미 있던 경보의 표시는 그대로 둔다


def test_empty_list_turns_cleaning_off(client):
    assert put(client).json()["windows"] == []
    client.post("/api/v1/messages", json=radar_message(local(10, 10)))
    assert client.get("/api/v1/alerts").json()[0]["in_cleaning_window"] is False


@pytest.mark.parametrize(
    ("windows", "message"),
    [
        ([("10:30", "10:00")], "늦어야"),
        ([("10:00", "10:30"), ("10:15", "10:45")], "겹칩니다"),
        ([(f"{h:02d}:00", f"{h:02d}:30") for h in range(11)], "10개"),
        ([("10시", "11:00")], ""),
    ],
)
def test_invalid_update_is_rejected_and_keeps_value(client, windows, message):
    response = put(client, *windows)
    assert response.status_code == 422
    assert message in str(response.json()["detail"])
    assert client.get(CLEANING).json()["source"] == "config"


def test_touching_windows_are_allowed(client):
    assert put(client, ("10:00", "10:30"), ("10:30", "11:00")).status_code == 200


def test_reset_returns_to_config(client, db_path):
    put(client, ("12:00", "12:30"))
    schedule = client.delete(CLEANING).json()
    assert schedule == {"windows": CONFIG_WINDOWS, "source": "config", "updated_at": None}
    with TestClient(create_app(REPO_CONFIG, db_path)) as restarted:
        assert restarted.get(CLEANING).json()["source"] == "config"


def test_changes_are_pushed_to_dashboards(client):
    with client.websocket_connect("/api/v1/ws") as ws:
        put(client, ("12:00", "12:30"))
        client.delete(CLEANING)
        first, second = ws.receive_json(), ws.receive_json()

    assert first["type"] == "cleaning.updated"
    assert first["payload"]["windows"] == [{"start": "12:00:00", "end": "12:30:00"}]
    assert second["payload"]["source"] == "config"
