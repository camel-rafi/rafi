"""시연 모드: 켜고 끄기와 버튼으로 가짜 신호 보내기."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rafi.server.app import create_app
from rafi.server.demo import DemoRunner
from rafi.sim.sender import MESSAGES_PATH, Sender

REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"


@pytest.fixture
def setup(tmp_path: Path):
    holder: dict[str, TestClient] = {}
    # 실제 HTTP 대신 테스트 앱으로 보내고, 기다리지 않고 바로 진행한다
    runner = DemoRunner(lambda: Sender(lambda body: holder["client"].post(MESSAGES_PATH, json=body)), realtime=False)
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db", demo=runner)) as client:
        holder["client"] = client
        yield client, runner


def test_off_by_default_and_rejects_run(setup):
    client, _ = setup
    assert client.get("/api/v1/demo").json() == {"enabled": False, "running": None}
    response = client.post("/api/v1/demo/run", json={"kind": "radar"})
    assert response.status_code == 403
    assert client.get("/api/v1/alerts").json() == []


def test_toggle(setup):
    client, _ = setup
    assert client.put("/api/v1/demo", json={"enabled": True}).json()["enabled"] is True
    assert client.get("/api/v1/demo").json()["enabled"] is True
    assert client.put("/api/v1/demo", json={"enabled": False}).json()["enabled"] is False


@pytest.mark.parametrize(
    ("kind", "grade"),
    [("radar", "L1"), ("rf", "L3"), ("pose", "L1")],
)
def test_run_creates_alert(setup, kind, grade):
    client, runner = setup
    client.put("/api/v1/demo", json={"enabled": True})
    response = client.post("/api/v1/demo/run", json={"kind": kind})
    assert response.status_code == 200
    runner.wait(timeout=10)
    alerts = client.get("/api/v1/alerts").json()
    assert len(alerts) == 1
    assert alerts[0]["grade"] == grade
    assert client.get("/api/v1/demo").json()["running"] is None


def test_pose_event_id_matches_demo_clip(setup):
    client, runner = setup
    client.put("/api/v1/demo", json={"enabled": True})
    client.post("/api/v1/demo/run", json={"kind": "pose"})
    runner.wait(timeout=10)
    messages = client.get("/api/v1/messages", params={"limit": 500}).json()
    event_ids = {
        m["message"]["payload"]["event_id"]
        for m in messages
        if m["message"]["type"] == "radar.detection"
    }
    # 대시보드는 이 접두어로 자세 시연 자료(static/demo/pose/index.json)를 붙인다
    assert len(event_ids) == 1
    assert event_ids.pop().startswith("radar-1-pose-demo-")


def test_rejects_second_run_while_running(setup):
    client, runner = setup
    client.put("/api/v1/demo", json={"enabled": True})
    with runner._lock:
        runner.running = "rf"  # 실행 중인 상태를 흉내 낸다
    assert client.post("/api/v1/demo/run", json={"kind": "radar"}).status_code == 409


def test_unknown_kind(setup):
    client, _ = setup
    client.put("/api/v1/demo", json={"enabled": True})
    assert client.post("/api/v1/demo/run", json={"kind": "camera"}).status_code == 422
