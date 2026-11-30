from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from rafi.server.app import create_app
from rafi.server.occupancy import OCCUPANCY_TIMEOUT, OccupancyTracker

REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"
T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
OCCUPANCY = "/api/v1/occupancy"


@pytest.fixture
def tracker() -> OccupancyTracker:
    return OccupancyTracker(["stall-1"])


def status_of(tracker: OccupancyTracker, now: datetime):
    return tracker.statuses(now)[0]


def test_room_starts_unknown(tracker):
    status = status_of(tracker, T0)
    assert status.occupied is None
    assert status.last_seen is None


def test_person_count_marks_occupied(tracker):
    tracker.update("stall-1", 1, T0)
    assert status_of(tracker, T0).occupied is True

    tracker.update("stall-1", 0, T0 + timedelta(seconds=1))
    assert status_of(tracker, T0 + timedelta(seconds=1)).occupied is False


def test_stale_occupancy_becomes_unknown(tracker):
    tracker.update("stall-1", 1, T0)
    assert status_of(tracker, T0 + OCCUPANCY_TIMEOUT - timedelta(seconds=1)).occupied is True

    status = status_of(tracker, T0 + OCCUPANCY_TIMEOUT)
    assert status.occupied is None
    assert status.last_seen == T0


def test_no_change_reported_at_start(tracker):
    assert tracker.changes(T0) == []


def test_same_value_every_second_is_reported_once(tracker):
    tracker.update("stall-1", 1, T0)
    assert [s.occupied for s in tracker.changes(T0)] == [True]

    tracker.update("stall-1", 1, T0 + timedelta(seconds=1))
    assert tracker.changes(T0 + timedelta(seconds=1)) == []


def test_leaving_and_timeout_are_reported(tracker):
    tracker.update("stall-1", 1, T0)
    tracker.changes(T0)

    tracker.update("stall-1", 0, T0 + timedelta(seconds=1))
    assert [s.occupied for s in tracker.changes(T0 + timedelta(seconds=1))] == [False]

    later = T0 + timedelta(seconds=1) + OCCUPANCY_TIMEOUT
    assert [s.occupied for s in tracker.changes(later)] == [None]


# ---------- API ----------


def occupancy_message(person_count: int, zones: list[str] | None = None) -> dict:
    return {
        "schema": "1.0",
        "type": "radar.occupancy",
        "message_id": str(uuid4()),
        "device_id": "radar-1",
        "sent_at": "2020-01-01T00:00:00+09:00",  # 장비 시계가 틀어져도 서버 시각으로 판단
        "payload": {"person_count": person_count, "zones": zones or []},
    }


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db")) as test_client:
        yield test_client


def test_occupancy_api_starts_unknown(client):
    assert client.get(OCCUPANCY).json() == [
        {"room": "stall-1", "occupied": None, "last_seen": None}
    ]


def test_occupancy_message_updates_room(client):
    client.post("/api/v1/messages", json=occupancy_message(1, ["wall_plain"]))  # 구역은 쓰지 않는다
    room = client.get(OCCUPANCY).json()[0]
    assert room["occupied"] is True
    assert not room["last_seen"].startswith("2020")


def test_duplicate_occupancy_is_ignored(client):
    msg = occupancy_message(1)
    client.post("/api/v1/messages", json=msg)
    first_seen = client.get(OCCUPANCY).json()[0]["last_seen"]

    assert client.post("/api/v1/messages", json=msg).json() == {"status": "duplicate"}
    assert client.get(OCCUPANCY).json()[0]["last_seen"] == first_seen


def test_occupancy_changes_are_pushed_once(client):
    with client.websocket_connect("/api/v1/ws") as ws:
        client.post("/api/v1/messages", json=occupancy_message(1))
        client.post("/api/v1/messages", json=occupancy_message(1))  # 같은 값은 알리지 않는다
        client.post("/api/v1/messages", json=occupancy_message(0))

        first, second = ws.receive_json(), ws.receive_json()

    assert first["type"] == "room.occupancy"
    assert first["device_id"] == "server"
    assert (first["payload"]["room"], first["payload"]["occupied"]) == ("stall-1", True)
    assert second["payload"]["occupied"] is False
