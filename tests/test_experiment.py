"""실험 기록: 켜고 끄기, 신호·경보·메모가 폴더에 쌓이는지."""

import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_alert_flow import radar_message

from rafi.server.app import create_app
from rafi.server.recorder import ExperimentRecorder, NotRecording, RecorderBusy

REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db")) as client:
        yield client


def test_off_by_default(client):
    assert client.get("/api/v1/experiment").json() == {"recording": False, "session": None}
    assert client.get("/api/v1/experiments").json() == []


def test_records_messages_alerts_and_notes(client, tmp_path):
    started = client.post("/api/v1/experiment/start", json={"memo": "휴지통 뒤 설치"}).json()
    assert started["recording"] is True
    session_id = started["session"]["id"]

    message = radar_message(datetime.now().astimezone())
    client.post("/api/v1/messages", json=message)
    client.post("/api/v1/messages", json=message)  # 같은 message_id는 거르므로 한 번만 남는다
    client.post("/api/v1/experiment/notes", json={"text": "손 넣음"})
    summary = client.post("/api/v1/experiment/stop").json()

    folder = tmp_path / "experiments" / session_id
    recorded = lines(folder / "messages.jsonl")
    assert [r["message"]["message_id"] for r in recorded] == [message["message_id"]]
    assert recorded[0]["message"] == message  # 받은 원문 그대로
    alerts = lines(folder / "alerts.jsonl")
    assert [a["type"] for a in alerts] == ["alert.created"]
    assert [n["text"] for n in lines(folder / "notes.jsonl")] == ["손 넣음"]

    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["memo"] == "휴지통 뒤 설치"
    assert meta["ended_at"] is not None
    assert meta["counts"] == {"messages": 1, "pose": 0, "alerts": 1, "notes": 1, "points": 0}
    assert meta["points"] == "off"  # 중계기 주소를 주지 않으면 점군을 받지 않는다
    assert not (folder / "points.bin").exists()
    assert "rooms:" in meta["config_yaml"]
    assert meta["rf_params"]["version"]
    assert summary["counts"] == meta["counts"]
    assert client.get("/api/v1/experiment").json()["recording"] is False


def test_experiments_dir_from_env(tmp_path, monkeypatch):
    target = tmp_path / "모음"
    monkeypatch.setenv("RAFI_EXPERIMENTS_DIR", str(target))
    with TestClient(create_app(REPO_CONFIG, tmp_path / "run" / "rafi.db")) as client:
        session_id = client.post("/api/v1/experiment/start", json={}).json()["session"]["id"]
        client.post("/api/v1/experiment/stop")
    assert (target / session_id / "meta.json").is_file()
    assert not (tmp_path / "run" / "experiments").exists()


def test_not_recorded_when_off(client, tmp_path):
    client.post("/api/v1/messages", json=radar_message(datetime.now().astimezone()))
    assert not (tmp_path / "experiments").exists()


def test_start_twice_and_note_when_off(client):
    assert client.post("/api/v1/experiment/notes", json={"text": "x"}).status_code == 409
    assert client.post("/api/v1/experiment/stop").status_code == 409
    assert client.post("/api/v1/experiment/start", json={}).status_code == 200
    assert client.post("/api/v1/experiment/start", json={}).status_code == 409
    assert client.post("/api/v1/experiment/notes", json={"text": ""}).status_code == 422


def test_list_and_edit_memo_after_stop(client):
    session_id = client.post("/api/v1/experiment/start", json={}).json()["session"]["id"]
    client.post("/api/v1/experiment/notes", json={"text": "문 닫음"})
    client.post("/api/v1/experiment/stop")

    response = client.put(f"/api/v1/experiments/{session_id}/memo", json={"memo": "나중에 적은 설명"})
    assert response.json()["memo"] == "나중에 적은 설명"
    [listed] = client.get("/api/v1/experiments").json()
    assert listed["id"] == session_id
    assert listed["memo"] == "나중에 적은 설명"
    assert [n["text"] for n in listed["notes"]] == ["문 닫음"]


def test_memo_rejects_unknown_id(client):
    assert client.put("/api/v1/experiments/nope/memo", json={"memo": "x"}).status_code == 404


def test_memo_rejects_escaping_id(tmp_path):
    # experiments 폴더 밖의 meta.json을 고치지 못한다
    (tmp_path / "meta.json").write_text("{}", encoding="utf-8")
    recorder = ExperimentRecorder(tmp_path / "experiments", REPO_CONFIG, {})
    (tmp_path / "experiments").mkdir()
    with pytest.raises(FileNotFoundError):
        recorder.set_memo("..", "x")


def test_pose_and_unfinished_session(tmp_path):
    recorder = ExperimentRecorder(tmp_path / "experiments", REPO_CONFIG, {"version": "t"})
    now = datetime.now().astimezone()
    with pytest.raises(NotRecording):
        recorder.stop(now)
    session_id = recorder.start("", now).session.id
    with pytest.raises(RecorderBusy):
        recorder.start("", now)
    recorder.record_pose(now, {"state": "tracking", "joints_cm": None})
    recorder.close()  # 서버가 꺼진 경우

    folder = tmp_path / "experiments" / session_id
    assert lines(folder / "pose.jsonl")[0]["frame"]["state"] == "tracking"
    [listed] = recorder.list()
    assert listed.ended_at is None  # 끝나지 않은 기록
    assert recorder.state().recording is False


def test_same_second_gets_new_folder(tmp_path):
    recorder = ExperimentRecorder(tmp_path / "experiments", REPO_CONFIG, {})
    now = datetime.now().astimezone()
    first = recorder.start("", now).session.id
    recorder.stop(now)
    second = recorder.start("", now).session.id
    assert first != second
