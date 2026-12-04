"""실험 기록 재생: 시각 옮기기, 기록 읽기, 경보 비교, 재생 서버로 다시 흘려보내기."""

import json
import socket
import struct
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_alert_flow import radar_message

from rafi.replay import __main__ as cli
from rafi.replay import compare
from rafi.replay.player import Player
from rafi.replay.points import PointsServer
from rafi.replay.recording import TimeShift, iter_points, load
from rafi.server.app import create_app
from rafi.server.recorder import POINT_RECORD

REPO_CONFIG = Path(__file__).parents[1] / "config" / "rafi.yaml"


# ---------- 시각 옮기기 ----------


def test_shift_moves_every_time_field_and_renews_id():
    shift = TimeShift(datetime.fromisoformat("2026-12-04T10:00:00+09:00"), datetime.fromisoformat("2026-12-05T15:30:00+09:00"))
    message = {
        "message_id": "keep-me-not",
        "sent_at": "2026-12-04T10:00:05+09:00",
        "type": "rf.links",
        "payload": {
            "window_end": "2026-12-04T10:00:04+09:00",
            "links": [{"label": "W3", "active_since": "2026-12-04T09:59:00+09:00", "note": "2026-12-04"}],
        },
    }
    shifted = shift.message(message)
    assert shifted["message_id"] != "keep-me-not"
    assert shifted["sent_at"] == "2026-12-05T15:30:05+09:00"
    assert shifted["payload"]["window_end"] == "2026-12-05T15:30:04+09:00"
    assert shifted["payload"]["links"][0]["active_since"] == "2026-12-05T15:29:00+09:00"
    assert shifted["payload"]["links"][0]["note"] == "2026-12-04"  # 시각 필드가 아니면 그대로
    assert message["sent_at"] == "2026-12-04T10:00:05+09:00"  # 원본은 건드리지 않는다


# ---------- 기록 읽기 ----------


def write_recording(folder: Path, started: datetime, messages=(), pose=(), notes=(), alerts=()) -> Path:
    folder.mkdir(parents=True)
    meta = {"id": folder.name, "started_at": started.isoformat(), "ended_at": None, "memo": "", "counts": {}}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    for name, rows in (("messages", messages), ("pose", pose), ("notes", notes), ("alerts", alerts)):
        (folder / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return folder


def test_load_sorts_and_tolerates_cut_line(tmp_path):
    t0 = datetime.fromisoformat("2026-12-04T10:00:00+09:00")
    at = lambda s: (t0 + timedelta(seconds=s)).isoformat()  # noqa: E731
    folder = write_recording(
        tmp_path / "rec",
        t0,
        messages=[{"at": at(5), "message": {"n": 2}}, {"at": at(1), "message": {"n": 1}}],
        notes=[{"at": at(3), "text": "손 넣음"}],
    )
    with (folder / "messages.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"at": "2026-12-04T10:00:09+09:00", "mess')  # 서버가 쓰다가 꺼짐
    recording = load(folder)
    assert [line.data["message"]["n"] for line in recording.messages] == [1, 2]
    assert [line.offset_s for line in recording.notes] == [3.0]
    assert recording.duration_s == 5.0


def test_iter_points_stops_at_cut_packet(tmp_path):
    path = tmp_path / "points.bin"
    path.write_bytes(POINT_RECORD.pack(1, 3) + b"abc" + POINT_RECORD.pack(2, 10) + b"short")
    assert list(iter_points(path)) == [(1, b"abc")]


def test_not_a_recording(tmp_path):
    with pytest.raises(FileNotFoundError):
        load(tmp_path)


# ---------- 비교 ----------


def alert(alert_id, grade, roi, sources, started="2026-12-04T10:00:00+09:00"):
    return {
        "alert_id": alert_id, "grade": grade, "room": "stall-1", "roi": roi, "started_at": started,
        "evidence": [{"source": s} for s in sources],
    }  # fmt: skip


def test_compare_uses_final_state_and_order():
    recorded = [
        {"type": "alert.created", "alert": alert(7, "L1", "dispenser_top", ["radar"])},
        {"type": "alert.updated", "alert": alert(7, "L2", "dispenser_top", ["radar", "rf"])},
    ]
    rows = compare.compare(recorded, [alert(1, "L2", "dispenser_top", ["rf", "radar"])])
    assert [r.same for r in rows] == [True]
    rows = compare.compare(recorded, [])
    assert [r.same for r in rows] == [False]
    assert "0/1 일치" in compare.report(rows)


def test_compare_ignores_alerts_that_predate_the_recording():
    recorded = [
        {"type": "alert.updated", "alert": alert(3, "L3", None, ["rf"], started="2026-12-04T09:00:00+09:00")},
        {"type": "alert.created", "alert": alert(7, "L1", "dispenser_top", ["radar"])},
    ]
    rows = compare.compare(recorded, [alert(1, "L1", "dispenser_top", ["radar"])])
    assert [r.same for r in rows] == [True]
    assert compare.carried_over(recorded) == 1
    assert "1건은 비교에서 뺐습니다" in compare.note_carried_over(recorded)
    assert compare.note_carried_over(recorded[1:]) == ""


# ---------- 기록 → 재생 ----------


def record_session(tmp_path: Path) -> Path:
    """실제 서버로 기록을 하나 만든다: 레이더 판단 1개 + 시각 메모."""
    with TestClient(create_app(REPO_CONFIG, tmp_path / "live" / "rafi.db")) as client:
        session_id = client.post("/api/v1/experiment/start", json={"memo": "재생 시험"}).json()["session"]["id"]
        client.post("/api/v1/messages", json=radar_message(datetime.now().astimezone(), event_id="radar-1-e1"))
        client.post("/api/v1/experiment/notes", json={"text": "손 넣음"})
        client.post("/api/v1/experiment/stop")
    folder = tmp_path / "live" / "experiments" / session_id
    frame = {"at": datetime.now().astimezone().isoformat(), "state": "tracking", "ready": True, "held": False,
             "joints_cm": [0.0] * 36, "valid": "1" * 12}  # fmt: skip
    (folder / "pose.jsonl").write_text(json.dumps({"at": frame["at"], "frame": frame}) + "\n", encoding="utf-8")
    return folder


def test_replay_reproduces_alert(tmp_path):
    recording = load(record_session(tmp_path))
    app = cli.build_app(recording, tmp_path / "replay")
    notes = []
    with TestClient(app) as client:

        def post(path, body):
            response = client.post(path, json=body)
            return response.status_code, response.text

        player = Player(
            recording,
            post_message=lambda body: post("/api/v1/messages", body),
            post_pose=lambda frame: post("/api/v1/replay/pose", frame)[0],
            on_note=notes.append,
            realtime=False,
        )
        result = player.run()
        assert result.rejected == []
        assert (result.messages, result.pose, result.notes) == (1, 1, 1)
        assert [line.data["text"] for line in notes] == ["손 넣음"]

        replayed = client.get("/api/v1/alerts").json()
        rows = compare.compare(recording.alerts, replayed)
        assert [r.same for r in rows] == [True]
        # 재생 시각으로 옮겨서 서버는 지금 일어난 일로 본다
        started = datetime.fromisoformat(replayed[0]["started_at"])
        assert abs((datetime.now().astimezone() - started).total_seconds()) < 60
        assert client.get("/api/v1/pose/status").json()["connected"] is True
    assert (tmp_path / "replay" / "rafi.db").exists()
    assert not (tmp_path / "replay" / "experiments").exists()


def test_pose_inlet_only_in_replay(tmp_path):
    with TestClient(create_app(REPO_CONFIG, tmp_path / "rafi.db")) as client:
        frame = {"at": datetime.now().astimezone().isoformat(), "state": "x", "ready": False, "held": False}
        assert client.post("/api/v1/replay/pose", json=frame).status_code in (404, 405)
        assert client.get("/api/v1/replay").status_code in (404, 405)  # 대시보드는 이것으로 실제 서버인지 안다


def test_replay_state_is_broadcast(tmp_path):
    recording = load(record_session(tmp_path))
    with TestClient(cli.build_app(recording, tmp_path / "replay")) as client:
        assert client.get("/api/v1/replay").status_code == 404  # 재생기가 아직 알리지 않음
        state = {
            "recording_id": recording.meta["id"], "memo": "재생 시험", "recorded_at": recording.meta["started_at"],
            "duration_s": 1.0, "status": "playing", "started_at": datetime.now().astimezone().isoformat(),
            "notes": [{"offset_s": 0.5, "at": recording.meta["started_at"], "text": "손 넣음"}],
        }  # fmt: skip
        with client.websocket_connect("/api/v1/ws") as ws:
            assert client.put("/api/v1/replay/state", json=state).status_code == 200
            message = ws.receive_json()
        assert message["type"] == "replay.updated"
        assert message["payload"]["notes"][0]["text"] == "손 넣음"
        assert client.get("/api/v1/replay").json()["status"] == "playing"


# ---------- 포인트클라우드 서버 ----------


def test_points_server_sends_to_client():
    server = PointsServer("127.0.0.1", 0)
    try:
        with socket.create_connection(server.address, timeout=3) as conn:
            end = time.monotonic() + 3
            while server.client_count == 0 and time.monotonic() < end:
                time.sleep(0.02)
            server.send(b"packet-1")
            server.send(b"packet-2")
            data = b""
            while len(data) < 16:
                data += conn.recv(64)
        assert data == b"packet-1packet-2"
    finally:
        server.close()


def test_points_server_answers_studio_http_probe():
    http_port = free_port()
    server = PointsServer("127.0.0.1", 0, http_port)
    try:
        assert server.http_error is None
        with socket.create_connection(("127.0.0.1", http_port), timeout=3) as conn:
            conn.sendall(b"GET / HTTP/1.1\r\nHost: radar\r\nConnection: close\r\n\r\n")
            data = conn.recv(256)
        assert data.startswith(b"HTTP/1.1 200 OK") and data.endswith(b"OK")
    finally:
        server.close()


def test_points_server_reports_busy_http_port():
    with socket.create_server(("127.0.0.1", 0)) as busy:
        server = PointsServer("127.0.0.1", 0, busy.getsockname()[1])
        try:
            assert server.http_error is not None  # 스트림은 열려 있다
            assert server.address[1] != 0
        finally:
            server.close()


# ---------- 명령 ----------


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def test_cli_end_to_end(tmp_path, monkeypatch, capsys):
    folder = record_session(tmp_path)
    with (folder / "points.bin").open("wb") as f:
        f.write(POINT_RECORD.pack(time.time_ns(), 4) + struct.pack("<I", 1))
    monkeypatch.setattr(cli, "SETTLE_SEC", 0.5)
    code = cli.main([str(folder), "--port", str(free_port()), "--points-port", str(free_port()), "--http-port", "0",
                     "--out", str(tmp_path / "replays"), "--now", "--exit"])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert "1/1 일치" in out
    assert "[메모" in out and "손 넣음" in out
    [replay_dir] = (tmp_path / "replays").iterdir()
    assert "1/1 일치" in (replay_dir / "replay_report.txt").read_text(encoding="utf-8")
