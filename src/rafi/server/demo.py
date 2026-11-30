"""시연 모드: 대시보드 버튼으로 가짜 송신기(rafi.sim)를 서버 안에서 돌린다.

켜짐 상태는 메모리에만 둔다. 서버를 다시 켜면 꺼져서 실제 운영에 가짜 신호가 섞이지 않는다.
가짜 신호도 /api/v1/messages로 들어가므로 data/rafi.db에 실제로 쌓인다.
"""

import os
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Literal

import httpx

from rafi.common.messages import Envelope, Model
from rafi.sim.scenarios import SCENARIOS, Clock, Simulator
from rafi.sim.sender import Sender, http_sender

DemoKind = Literal["radar", "rf", "pose"]
SCENARIO_OF: dict[DemoKind, str] = {"radar": "radar-only", "rf": "rf-only", "pose": "pose-demo"}
# 서버는 자기 포트를 알 수 없어서 기본값을 둔다. 다른 포트로 띄우면 환경변수로 바꾼다
DEFAULT_SERVER = "http://127.0.0.1:8000"


class DemoState(Model):
    enabled: bool
    running: DemoKind | None = None  # 지금 돌고 있는 시나리오. 한 번에 하나만 돈다


class DemoUpdatedMessage(Envelope):
    """시연 모드를 켜고 끌 때 열린 대시보드 모두에 알린다 (장비 화면은 시연 모드에서만 보인다)."""

    type: Literal["demo.updated"]
    payload: DemoState


class DemoToggle(Model):
    enabled: bool


class DemoRun(Model):
    kind: DemoKind


def default_sender() -> Sender:
    client = httpx.Client(base_url=os.environ.get("RAFI_DEMO_SERVER", DEFAULT_SERVER), timeout=5)
    return http_sender(client)


class DemoRunner:
    def __init__(self, make_sender: Callable[[], Sender], realtime: bool = True) -> None:
        self._make_sender = make_sender  # 테스트에서는 실제 HTTP 대신 테스트 앱으로 보낸다
        self._realtime = realtime
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.enabled = False
        self.running: DemoKind | None = None

    def state(self) -> DemoState:
        return DemoState(enabled=self.enabled, running=self.running)

    def start(self, kind: DemoKind) -> bool:
        """실행을 시작하면 True. 이미 하나가 돌고 있으면 False."""
        with self._lock:
            if self.running is not None:
                return False
            self.running = kind
        self._thread = threading.Thread(target=self._run, args=(kind,), daemon=True)
        self._thread.start()
        return True

    def wait(self, timeout: float | None = None) -> None:
        """테스트용: 돌고 있는 시나리오가 끝날 때까지 기다린다."""
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, kind: DemoKind) -> None:
        try:
            clock = Clock(datetime.now().astimezone(), realtime=self._realtime)
            simulator = Simulator(self._make_sender(), clock, log=lambda line: None)
            simulator.run(SCENARIOS[SCENARIO_OF[kind]])
        finally:
            with self._lock:
                self.running = None
