"""재생할 때 Radar Studio가 붙는 점군 서버 (에뮬레이터·중계기 흉내).

Studio는 붙자마자 패킷을 받기만 하면 된다 (보낼 명령 없음, src/rafi/radar/stream.py 주석).
붙은 클라이언트 모두에게 같은 패킷을 보낸다. 늦게 붙으면 그때부터 받는다 (실제 레이더와 같다).
느린 클라이언트 때문에 재생이 밀리지 않도록 클라이언트마다 대기열을 두고, 넘치면 버린다.
"""

from __future__ import annotations

import queue
import socket
import threading

MAX_QUEUE = 200  # 클라이언트마다 쌓아 두는 패킷 수 (20 pkt/s면 10초)


class _Client:
    def __init__(self, conn: socket.socket, address) -> None:
        self.conn = conn
        self.address = address
        self.queue: queue.Queue[bytes | None] = queue.Queue(MAX_QUEUE)
        self.dropped = 0
        self.alive = True
        threading.Thread(target=self._send, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def put(self, packet: bytes) -> None:
        try:
            self.queue.put_nowait(packet)
        except queue.Full:
            self.dropped += 1

    def close(self) -> None:
        self.alive = False
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.conn.close()
        except OSError:
            pass

    def _send(self) -> None:
        while self.alive:
            packet = self.queue.get()
            if packet is None:
                return
            try:
                self.conn.sendall(packet)
            except OSError:
                self.alive = False
                return

    def _drain(self) -> None:
        # Studio가 보내는 것(설정 명령 등)은 읽어서 버린다. 안 읽으면 상대 송신 버퍼가 찬다
        try:
            while self.alive and self.conn.recv(4096):
                pass
        except OSError:
            pass
        self.alive = False


# Radar Studio의 Auto Connect는 장치를 찾을 때 스트림 포트(29172)와 함께 8000번이 "HTTP/"로 응답하는지 본다.
# 실제 레이더·에뮬레이터와 같은 응답을 준다 (radar-emulator mock_server.cpp)
HTTP_OK = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK"


class PointsServer:
    def __init__(self, host: str, port: int, http_port: int | None = None) -> None:
        """http_port: Studio가 장치로 알아보게 하는 HTTP 응답 포트 (None이면 열지 않는다).
        열지 못하면 http_error에 이유를 두고 스트림만 연다."""
        self.server = socket.create_server((host, port))  # 포트가 쓰이고 있으면 OSError
        self.address = self.server.getsockname()[:2]
        self.http_error: OSError | None = None
        self.http: socket.socket | None = None
        if http_port is not None:
            try:
                self.http = socket.create_server((host, http_port))
            except OSError as e:
                self.http_error = e
        self._clients: list[_Client] = []
        self._lock = threading.Lock()
        self._closed = False
        threading.Thread(target=self._accept, daemon=True).start()
        if self.http is not None:
            threading.Thread(target=self._serve_http, daemon=True).start()

    @property
    def client_count(self) -> int:
        with self._lock:
            return sum(1 for c in self._clients if c.alive)

    def send(self, packet: bytes) -> None:
        with self._lock:
            self._clients = [c for c in self._clients if c.alive]
            clients = list(self._clients)
        for client in clients:
            client.put(packet)

    def close(self) -> None:
        self._closed = True
        self.server.close()
        if self.http is not None:
            self.http.close()
        with self._lock:
            for client in self._clients:
                client.close()

    def _serve_http(self) -> None:
        while not self._closed:
            try:
                conn, _ = self.http.accept()
            except OSError:
                return
            try:
                with conn:
                    conn.settimeout(1)
                    conn.recv(1024)  # 요청은 내용을 보지 않고 같은 답을 준다
                    conn.sendall(HTTP_OK)
            except OSError:
                pass

    def _accept(self) -> None:
        while not self._closed:
            try:
                conn, address = self.server.accept()
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                self._clients.append(_Client(conn, address))
            print(f"[포인트클라우드] {address[0]}:{address[1]} 붙음", flush=True)
