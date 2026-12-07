"""자세 프로그램 전송기: 서버가 거절해도 경보 탐지가 멈추지 않아야 한다."""
import email.message
import io
import json
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from rafi.radar.pose_forward import PoseForwarder


def serve(handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class Reject(BaseHTTPRequestHandler):
    """radar_pose가 replay 모드일 때처럼 409로 거절하고 바로 끊는다."""

    def do_POST(self):
        body = json.dumps({"error": "ingest_requires_push_mode"}).encode()
        self.send_response(409)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, *args):
        pass


class Accept(Reject):
    def do_POST(self):
        self.send_response(204)
        self.end_headers()


class BrokenBody(io.BytesIO):
    """윈도우에서 서버가 답한 뒤 바로 끊으면 본문을 읽다가 이렇게 터진다."""

    def read(self, *args):
        raise ConnectionAbortedError(10053, "현재 연결은 중단되었습니다")


def send_some(url, count=5):
    forwarder = PoseForwarder(url)
    for i in range(count):
        forwarder.send(i * 0.1, [[1.0, 2.0, 3.0, 0.0, 10.0]])
    forwarder.flush()
    return forwarder


def test_keeps_sending_when_response_body_cannot_be_read(monkeypatch):
    from rafi.radar import pose_forward

    def raise_409(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url, 409, "Conflict", email.message.Message(), BrokenBody()
        )

    monkeypatch.setattr(pose_forward.urllib.request, "urlopen", raise_409)
    forwarder = send_some("http://127.0.0.1:1/ingest")
    # 본문을 못 읽어 보내는 스레드가 죽으면 5회가 되지 않는다
    assert forwarder.errors == 5, forwarder.last_error
    assert forwarder.last_error == "HTTP 409"


def test_keeps_sending_when_server_rejects():
    httpd = serve(Reject)
    try:
        forwarder = send_some(f"http://127.0.0.1:{httpd.server_port}/ingest")
    finally:
        httpd.shutdown()
    assert forwarder.ok == 0
    assert forwarder.errors == 5, forwarder.last_error
    assert "409" in forwarder.last_error


def test_counts_every_frame_when_server_accepts():
    httpd = serve(Accept)
    try:
        forwarder = send_some(f"http://127.0.0.1:{httpd.server_port}/ingest")
    finally:
        httpd.shutdown()
    assert (forwarder.ok, forwarder.errors) == (5, 0)


def test_keeps_going_when_nothing_is_listening():
    forwarder = send_some("http://127.0.0.1:1/ingest", count=3)
    assert (forwarder.ok, forwarder.errors) == (0, 3)


def test_live_forwarding_keeps_device_counter_and_expires_old_frames(monkeypatch):
    posted = []
    monkeypatch.setattr(PoseForwarder, "_post", lambda self, frame: posted.append(frame))
    forwarder = PoseForwarder("http://localhost", max_age_s=1.0)
    pts = [[1.0, 2.0, 3.0, 4.0, 5.0, -1]]
    now = time.monotonic()
    forwarder.send(now - 2, pts, 99)
    forwarder.send(now, pts, 104)
    forwarder.flush()
    assert forwarder.dropped == 1
    assert len(posted) == 1
    assert posted[0]["frame_id"] == 104
    assert posted[0]["t_ns"] == int(now * 1e9)
    assert posted[0]["points"] == [pts[0][:5]]
    assert "observed_at" in posted[0]
