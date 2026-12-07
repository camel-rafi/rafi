"""자세 프로그램(radar_pose) 연동: 변환, 보관, 클립 자르기, 저장, 구독 (FastAPI 없이 시험)."""

import json
import math
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from rafi.common.messages import Alert, Evidence
from rafi.server.pose_feed import (
    JOINTS,
    PoseBuffer,
    PoseFeed,
    PoseFrame,
    PoseService,
    frame_from_event,
    radar_window,
    to_clip_xyz,
)


def at(second: float) -> datetime:
    return datetime(2026, 11, 30, 12, 0).astimezone() + timedelta(seconds=second)


def joints(scale: float = 1.0) -> list[list[float]]:
    """12관절 (m). 각 관절을 서로 다른 위치에 둔다."""
    return [[0.05 * i * scale, 0.02 * i * scale, -0.03 * i * scale] for i in range(12)]


def frame(second: float, pose: bool = True) -> PoseFrame:
    xyz = to_clip_xyz(joints()) if pose else None
    return PoseFrame(at=at(second), xyz=xyz, valid="1" * 12 if pose else None, state="live", ready=pose, held=False)


def alert(start: float, end: float, alert_id: int = 1, sources=("radar",), event_id="radar-1-a") -> Alert:
    evidence = [
        Evidence(
            source=source, event_start=at(start), event_end=at(end), event_id=event_id,
            score=0.8, method="m", reasons=["x"],
        )
        for source in sources
    ]
    return Alert(
        alert_id=alert_id, grade="L1", status="unacked", room="stall-1", roi="dispenser_top",
        started_at=at(start), updated_at=at(end), in_cleaning_window=False, evidence=evidence,
    )


# ---------- 좌표 변환 ----------


def test_conversion_gives_36_numbers_in_cm():
    xyz = to_clip_xyz(joints())
    assert len(xyz) == 36
    assert to_clip_xyz([[0.0, 0.0, 0.0]] * 12) == [0.0] * 36


def test_conversion_is_a_rotation_in_cm():
    # 관절 사이 거리는 그대로이고 단위만 m→cm로 100배가 된다 (회전만 일어난다)
    a, b = joints()[3], joints()[9]
    xyz = to_clip_xyz(joints())
    before = math.dist(a, b) * 100
    after = math.dist(xyz[9:12], xyz[27:30])
    assert after == pytest.approx(before, abs=0.05)


def test_conversion_rejects_bad_input():
    assert to_clip_xyz(joints()[:11]) is None
    bad = joints()
    bad[2][1] = float("nan")
    assert to_clip_xyz(bad) is None
    bad[2] = [0.0, 0.0]
    assert to_clip_xyz(bad) is None


def test_frame_from_event_drops_points_and_reads_pose():
    data = {
        "state": "live", "ready": True, "held": False,
        "pose": {"display": joints(), "valid": [True] * 11 + [False]},
        "radar": {"points": [[0, 0, 0, 0, 0]] * 3000},
    }
    result = frame_from_event(data, at(0))
    assert len(result.xyz) == 36
    assert result.valid == "1" * 11 + "0"
    assert result.ready and not result.held and result.state == "live"
    assert not hasattr(result, "radar")


def test_frame_without_pose_has_no_joints():
    result = frame_from_event({"state": "warming_up", "ready": False, "pose": None}, at(0))
    assert result.xyz is None and result.valid is None and result.state == "warming_up"


# ---------- 보관과 클립 ----------


def test_buffer_keeps_only_recent_frames():
    buffer = PoseBuffer(keep_s=10)
    for second in range(0, 31):
        buffer.add(frame(second))
    assert buffer.span_sec() == pytest.approx(10)
    assert len(buffer.window(at(0), at(100))) == 11


def test_clip_cuts_before_and_after_the_event():
    buffer = PoseBuffer()
    for tenth in range(0, 800):  # 0~80초, 0.1초 간격
        buffer.add(frame(tenth / 10))
    clip = buffer.clip(at(40), at(50), "radar-1-a", now=at(200), before_s=5, after_s=3)

    assert clip["format"] == "rafi-pose-clip/1"
    assert clip["source"] == "radar_estimate"
    assert clip["frame"] == "pelvis" and clip["units"] == "cm"
    assert datetime.fromisoformat(clip["start"]) == at(35)
    assert clip["frames"][0][0] == 0
    assert clip["duration_ms"] == pytest.approx(18000, abs=100)  # 35초 ~ 53초
    assert clip["joints"] == JOINTS
    assert clip["event_id"] == "radar-1-a"
    assert clip["complete"] is True
    assert all(len(f[1]) == 36 and f[2] == "1" * 12 for f in clip["frames"])
    assert [f[0] for f in clip["frames"]] == sorted(f[0] for f in clip["frames"])


def test_clip_is_incomplete_while_waiting_for_the_tail():
    buffer = PoseBuffer()
    for second in range(0, 60):
        buffer.add(frame(second))
    assert buffer.clip(at(40), at(50), None, now=at(51), before_s=5, after_s=3)["complete"] is False
    assert buffer.clip(at(40), at(50), None, now=at(54), before_s=5, after_s=3)["complete"] is True


def test_clip_is_incomplete_when_the_start_is_missing():
    buffer = PoseBuffer()
    for second in range(40, 60):  # 앞쪽 자세 프로그램이 아직 안 돌았다
        buffer.add(frame(second))
    assert buffer.clip(at(45), at(50), None, now=at(100), before_s=30, after_s=3)["complete"] is False


def test_frames_without_pose_stay_as_gaps():
    buffer = PoseBuffer()
    buffer.add(frame(0))
    buffer.add(frame(1, pose=False))
    buffer.add(frame(2))
    clip = buffer.clip(at(0), at(2), None, now=at(100), before_s=0, after_s=0)
    assert [f[1] is None for f in clip["frames"]] == [False, True, False]
    assert clip["frames"][1][2] is None


def test_clip_is_none_without_any_pose():
    buffer = PoseBuffer()
    assert buffer.clip(at(0), at(1), None, now=at(100)) is None
    buffer.add(frame(0, pose=False))
    assert buffer.clip(at(0), at(1), None, now=at(100)) is None
    assert buffer.clip(at(500), at(501), None, now=at(600)) is None


# ---------- 경보와 저장 ----------


def test_radar_window_uses_radar_evidence_only():
    assert radar_window(alert(0, 10, sources=("rf",))) is None
    assert radar_window(alert(5, 12, sources=("radar", "rf"))) == (at(5), at(12), "radar-1-a")


def make_service(tmp_path, seconds=60):
    buffer = PoseBuffer()
    for second in range(seconds):
        buffer.add(frame(second))
    return PoseService(buffer, tmp_path / "pose", before_s=5, after_s=3)


def test_clip_is_saved_after_the_tail_is_collected(tmp_path):
    service = make_service(tmp_path)
    service.track(alert(40, 50))

    assert service.finalize_due(at(52)) == []  # 뒤쪽 3초를 기다리는 중
    assert service.finalize_due(at(53)) == [1]
    assert service.finalize_due(at(100)) == []  # 한 번만 저장한다
    assert (tmp_path / "pose" / "alert-1.json").is_file()


def test_saved_clip_survives_after_the_buffer_expires(tmp_path):
    service = make_service(tmp_path)
    service.track(alert(40, 50))
    service.finalize_due(at(60))

    restarted = PoseService(PoseBuffer(), tmp_path / "pose")  # 서버를 다시 켜서 보관이 비었다
    clip = restarted.clip_for(alert(40, 50), at(600))

    assert clip["frames"] and clip["format"] == "rafi-pose-clip/1"


def test_clip_before_saving_is_provisional(tmp_path):
    service = make_service(tmp_path)
    clip = service.clip_for(alert(40, 50), at(51))
    assert clip is not None and clip["complete"] is False


def test_extended_event_waits_for_the_new_end(tmp_path):
    service = make_service(tmp_path)
    service.track(alert(40, 50))
    service.track(alert(40, 56))  # 사건이 이어져서 끝이 늘어남
    assert service.finalize_due(at(54)) == []
    assert service.finalize_due(at(59)) == [1]


def test_no_clip_for_rf_only_alert_or_empty_buffer(tmp_path):
    service = make_service(tmp_path)
    rf_only = alert(40, 50, sources=("rf",))
    service.track(rf_only)
    assert service.finalize_due(at(100)) == []
    assert service.clip_for(rf_only, at(100)) is None
    assert not service.has_radar_evidence(rf_only)
    assert PoseService(PoseBuffer(), tmp_path / "x").clip_for(alert(40, 50), at(100)) is None


def test_stop_saves_pending_clips(tmp_path):
    service = make_service(tmp_path)
    service.track(alert(40, 50))
    service.stop(at(51))
    assert (tmp_path / "pose" / "alert-1.json").is_file()


# ---------- 구독 ----------


class FakePose(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        body = {"state": "live", "ready": True, "held": False,
                "pose": {"display": joints(), "valid": [True] * 12}, "radar": {"points": []}}
        out = b""
        for _ in range(3):
            out += b"event: pose\ndata: " + json.dumps(body).encode() + b"\n\n"
        out += b"event: pose\ndata: {broken\n\n"  # 깨진 줄은 건너뛴다
        out += b'event: health\ndata: {"fresh":true,"ready":true,"last_frame_age_ms":5}\n\n'
        self.wfile.write(out)
        self.wfile.flush()
        time.sleep(1)


@pytest.fixture
def fake_pose_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakePose)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_feed_reads_frames_and_health(fake_pose_url):
    buffer = PoseBuffer()
    started_at = datetime.now().astimezone()
    seen = []
    feed = PoseFeed(fake_pose_url, buffer, seen.append, min_interval_s=0)
    feed.start()
    try:
        assert wait_for(lambda: len(buffer.window(started_at, datetime.now().astimezone())) >= 3
                        and feed.health.get("fresh"))
        status = feed.status()
        assert status["connected"] and status["fresh"] and status["ready"] and status["state"] == "live"
        assert len(seen) >= 1
    finally:
        feed.stop()


def test_feed_live_frames_are_throttled(fake_pose_url):
    seen = []
    feed = PoseFeed(fake_pose_url, PoseBuffer(), seen.append, min_interval_s=60)
    feed.start()
    try:
        assert wait_for(lambda: feed.health.get("fresh"))
        assert len(seen) == 1  # 3개가 와도 간격 안에서는 하나만 화면으로 보낸다
    finally:
        feed.stop()


def test_feed_reports_error_when_pose_program_is_down():
    feed = PoseFeed("http://127.0.0.1:1", PoseBuffer(), retry_s=0.05)
    feed.start()
    try:
        assert wait_for(lambda: feed.last_error)
        status = feed.status()
        assert status["enabled"] is True and status["connected"] is False
        assert status["fresh"] is False and status["error"]
    finally:
        feed.stop()


def test_capture_time_survives_delivery_delay_and_reconnect():
    seen = []
    feed = PoseFeed("http://localhost", PoseBuffer(), seen.append, min_interval_s=0)
    ts = datetime.now().astimezone() - timedelta(seconds=4)
    for offset in (0, 0, -1, 1):
        capture = ts + timedelta(milliseconds=offset)
        feed._handle("pose", json.dumps({"observed_at": capture.isoformat(), "pose": {"display": joints()}}))
    assert [f.at for f in seen] == [ts, ts + timedelta(milliseconds=1)]
