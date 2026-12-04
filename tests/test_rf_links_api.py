"""schema 1.1 RF 메시지(rf.links, rf.status)를 서버가 받아 경보로 만드는 흐름."""

from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from rf_links_helpers import CAMERA, UPLOAD, links_message, ticks

from rafi.server.app import create_app

MESSAGES = "/api/v1/messages"
REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("RAFI_RF_WS", raising=False)
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db")) as client:
        yield client


def status_message(payload: dict, schema: str = "1.1") -> dict:
    return {
        "schema": schema,
        "type": "rf.status",
        "message_id": str(uuid4()),
        "device_id": "pi-1",
        "sent_at": "2026-11-27T14:00:00+09:00",
        "payload": payload,
    }


def test_camera_ticks_make_l3_alert(client):
    for at in ticks(2):
        assert client.post(MESSAGES, json=links_message(at, [CAMERA, UPLOAD])).status_code == 200
    [alert] = client.get("/api/v1/alerts").json()
    assert alert["grade"] == "L3"
    assert alert["room"] == "stall-1"
    [evidence] = alert["evidence"]
    assert evidence["method"] == "ws-v1"
    assert evidence["event_id"]


def test_updates_attach_to_same_alert(client):
    for at in ticks(12):
        client.post(MESSAGES, json=links_message(at, [CAMERA]))
    alerts = client.get("/api/v1/alerts").json()
    assert len(alerts) == 1
    assert len(alerts[0]["evidence"]) == 3  # 시작 + 10초마다 2번


def test_upload_alone_makes_no_alert(client):
    for at in ticks(10):
        client.post(MESSAGES, json=links_message(at, [UPLOAD]))
    assert client.get("/api/v1/alerts").json() == []


def test_rf_links_from_radar_device_is_rejected(client):
    response = client.post(MESSAGES, json=links_message(ticks(1)[0], [CAMERA], device_id="radar-1"))
    assert response.status_code == 403


def test_invalid_link_is_rejected(client):
    bad = {**CAMERA, "src": "other"}
    assert client.post(MESSAGES, json=links_message(ticks(1)[0], [bad])).status_code == 422
    extra = {**CAMERA, "mac": "a4:bb:cc:00:00:01"}  # MAC 같은 규격 밖 칸
    assert client.post(MESSAGES, json=links_message(ticks(1)[0], [extra])).status_code == 422


def test_status_1_1_with_sensors_updates_device(client):
    payload = {
        "sensor_ok": True,
        "sensors": [
            {"sensor": "s1", "connected": True, "channel": 6, "lines_per_s": 310.5, "fw": "v2"},
            {"sensor": "s2", "connected": False},
        ],
        "throttled": "0x0",
        "clock_synced": True,
        "queue": 0,
    }
    assert client.post(MESSAGES, json=status_message(payload)).status_code == 200
    pi = next(d for d in client.get("/api/v1/devices").json() if d["device_id"] == "pi-1")
    assert pi["online"] is True


def test_status_1_0_still_accepted(client):
    payload = {"sensor_ok": True, "channel": 6, "dropped_frames": 0, "error": None}
    assert client.post(MESSAGES, json=status_message(payload, "1.0")).status_code == 200


def test_status_without_channel_or_sensors_is_rejected(client):
    assert client.post(MESSAGES, json=status_message({"sensor_ok": True})).status_code == 422


def test_params_and_latest_views(client):
    params = client.get("/api/v1/rf/params").json()
    assert params["version"] == "ws-v1"
    assert params["max_points"] == 5.5
    assert params["cut"] == 4.0

    client.post(MESSAGES, json=links_message(ticks(1)[0], [UPLOAD, CAMERA]))
    latest = client.get("/api/v1/rf/latest").json()["pi-1"]
    assert [s["tx"] for s in latest["links"]] == ["d-cam01", "d-lap01"]


def test_tuned_params_from_env(tmp_path, monkeypatch):
    data = yaml.safe_load((REPO_CONFIG.parent / "rf_ws.yaml").read_text(encoding="utf-8"))
    data.update(version="ws-try-cut5", cut=5.6 - 0.1)  # 5.5점만 후보
    path = tmp_path / "try.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("RAFI_RF_WS", str(path))
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db")) as client:
        assert client.get("/api/v1/rf/params").json()["version"] == "ws-try-cut5"
        weaker = {**CAMERA, "peak_strength": 150}  # 4.5점: ws-v1이면 후보, 여기선 아님
        for at in ticks(4):
            client.post(MESSAGES, json=links_message(at, [weaker]))
        assert client.get("/api/v1/alerts").json() == []


def test_sensor_rooms_route_alert(tmp_path, monkeypatch):
    monkeypatch.delenv("RAFI_RF_WS", raising=False)
    config = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    config["rooms"]["stall-2"] = {**config["rooms"]["stall-1"], "name": "칸 2"}
    config["rf_sensors"] = {"pi-1": {"s2": {"room": "stall-2"}}}
    config["rf_ws"] = str((REPO_CONFIG.parent / "rf_ws.yaml").resolve())
    path = tmp_path / "rafi.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    with TestClient(create_app(path, tmp_path / "rafi.db")) as client:
        for at in ticks(2):
            client.post(MESSAGES, json=links_message(at, [{**CAMERA, "sensor": "s2"}]))
        [alert] = client.get("/api/v1/alerts").json()
        assert alert["room"] == "stall-2"


def test_multi_room_rssi_decides_alert_room(tmp_path, monkeypatch):
    """기준 칸 scan ESP + 칸마다 rssi ESP: 가장 센 칸으로 경보가 간다 (rf_room 규칙)."""
    monkeypatch.delenv("RAFI_RF_WS", raising=False)
    config = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    for n in (2, 3):
        config["rooms"][f"stall-{n}"] = {**config["rooms"]["stall-1"], "name": f"칸 {n}"}
    config["rf_sensors"] = {"pi-1": {
        "scan-c": {"room": "stall-1"}, "rssi-2": {"room": "stall-2"}, "rssi-3": {"room": "stall-3"},
    }}
    config["rf_room"] = {"compare_ticks": 2, "wait_sec": 12, "margin_db": 3, "min_rssi_n": 5}
    config["rf_ws"] = str((REPO_CONFIG.parent / "rf_ws.yaml").resolve())
    path = tmp_path / "rafi.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    links = [
        {**CAMERA, "sensor": "scan-c", "channel": 9, "rssi_tx": -70},
        {**CAMERA, "sensor": "rssi-2", "channel": 9, "rssi_tx": -64},
        {**CAMERA, "sensor": "rssi-3", "channel": 9, "rssi_tx": -46},
    ]
    with TestClient(create_app(path, tmp_path / "rafi.db")) as client:
        for at in ticks(2):
            client.post(MESSAGES, json=links_message(at, links))
        [alert] = client.get("/api/v1/alerts").json()
        assert alert["room"] == "stall-3"
        assert any(r.startswith("칸 stall-3") for r in alert["evidence"][0]["reasons"])



def test_camera_move_makes_new_alert_in_new_room(tmp_path, monkeypatch):
    """rf_room.move_db를 켜면 카메라가 옆 칸으로 옮겨 갈 때 새 칸에 새 경보가 생기고, 원래 칸 경보에는 이동이 남는다."""
    monkeypatch.delenv("RAFI_RF_WS", raising=False)
    config = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    config["rooms"]["stall-2"] = {**config["rooms"]["stall-1"], "name": "칸 2"}
    config["rf_sensors"] = {"pi-1": {"scan-c": {"room": "stall-1"}, "rssi-2": {"room": "stall-2"}}}
    config["rf_room"] = {"move_db": 3, "move_ticks": 3, "move_window": 4, "move_hold_sec": 30}
    config["rf_ws"] = str((REPO_CONFIG.parent / "rf_ws.yaml").resolve())
    path = tmp_path / "rafi.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

    def stalls(stall1, stall2):
        return [{**CAMERA, "sensor": "scan-c", "rssi_tx": stall1}, {**CAMERA, "sensor": "rssi-2", "rssi_tx": stall2}]

    t = ticks(60)
    with TestClient(create_app(path, tmp_path / "rafi.db")) as client:
        for at in t[:30]:
            client.post(MESSAGES, json=links_message(at, stalls(-40, -60)))
        for at in t[30:]:
            client.post(MESSAGES, json=links_message(at, stalls(-62, -38)))
        alerts = {a["room"]: a for a in client.get("/api/v1/alerts").json()}
    assert set(alerts) == {"stall-1", "stall-2"}
    last_reasons = alerts["stall-1"]["evidence"][-1]["reasons"]
    assert any(r.startswith("칸 이동: ") for r in last_reasons)
    new_ids = {e["event_id"] for e in alerts["stall-2"]["evidence"]}
    old_ids = {e["event_id"] for e in alerts["stall-1"]["evidence"]}
    assert len(new_ids) == 1 and not new_ids & old_ids
    assert alerts["stall-2"]["started_at"] > alerts["stall-1"]["started_at"]  # 새 칸 경보는 옮긴 뒤에 시작

def test_status_with_roles_and_follow(client):
    payload = {
        "sensor_ok": True,
        "sensors": [
            {"sensor": "scan-c", "connected": True, "channel": 9, "mode": "follow", "role": "scan",
             "channels": [8, 9, 10], "fw": "v3"},
            {"sensor": "rssi-2", "connected": True, "channel": 9, "mode": "follow", "role": "rssi",
             "error": "ESP 오류 ERR c13 ESP_ERR_INVALID_ARG"},
        ],
        "follow": {"channel": 9, "since": "2026-11-29T14:00:00+09:00", "owner": "scan-c"},
        "uncovered": [],
    }
    assert client.post(MESSAGES, json=status_message(payload)).status_code == 200
