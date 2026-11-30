"""중앙 서버 FastAPI 앱.

실행: uvicorn --factory rafi.server.app:create_app --host 0.0.0.0 --port 8000
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from rafi.common.messages import (
    Alert,
    AlertStatus,
    AlertUpdatedMessage,
    Detection,
    DeviceStatus,
    DeviceStatusMessage,
    RadarDetectionMessage,
    RadarStatusMessage,
    RfLinksMessage,
    RfStatusMessage,
    RfWindowMessage,
    SensorMessage,
)
from rafi.rf.judge import RfJudge
from rafi.rf.judge_ws import WsJudge
from rafi.rf.ws import DEFAULT_PARAMS, WsParams, load_ws_params
from rafi.server.alerts import record_detection
from rafi.server.config import RoomView, load_config
from rafi.server.devices import DeviceTracker
from rafi.server.live import LiveHub, server_envelope
from rafi.server.storage import Storage

DEFAULT_CONFIG_PATH = Path("config/rafi.yaml")
DEFAULT_DB_PATH = Path("data/rafi.db")
DASHBOARD_DIR = Path(__file__).parents[1] / "dashboard" / "static"
DEVICE_CHECK_SEC = 1
RF_WS_ENV = "RAFI_RF_WS"  # 점수표 파일을 바꿔 실험할 때: RAFI_RF_WS=config/rf_ws_try.yaml uvicorn ...


def load_rf_params(config_path: str | Path, configured: str | None) -> WsParams:
    """점수표를 읽는다. 환경 변수 > rafi.yaml의 rf_ws > 코드 기본값(ws-v1) 순서."""
    override = os.environ.get(RF_WS_ENV)
    if override:
        return load_ws_params(override)
    if configured:
        return load_ws_params(Path(config_path).parent / configured)
    return DEFAULT_PARAMS


def create_app(
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    db_path: str | Path = DEFAULT_DB_PATH,
    rf_params: WsParams | None = None,
) -> FastAPI:
    config = load_config(config_path)
    devices = DeviceTracker(config.devices, timedelta(seconds=config.device_timeout_sec))
    rf_judge = RfJudge()  # rf.window (schema 1.0). 전환 기간이 끝나면 지운다
    params = rf_params or load_rf_params(config_path, config.rf_ws)
    ws_judge = WsJudge(params, config.sensor_rooms(), config.rf_room)
    hub = LiveHub()

    async def watch_devices() -> None:
        # 장비가 끊기면 메시지가 오지 않으므로 수신 시점이 아니라 주기적으로 확인한다
        while True:
            await asyncio.sleep(DEVICE_CHECK_SEC)
            now = datetime.now().astimezone()
            for status in devices.changes(now):
                hub.broadcast(
                    DeviceStatusMessage(
                        type="device.status", payload=status, **server_envelope(now)
                    )
                )

    def detections_from(message: SensorMessage) -> list[tuple[Detection, str | None]]:
        """이번 메시지로 생긴 판단과 그 칸. 칸이 None이면 보낸 장비의 칸을 쓴다."""
        if isinstance(message, RadarDetectionMessage):
            return [(message.payload, None)]
        if isinstance(message, RfLinksMessage):
            return ws_judge.update(message.device_id, message.payload)
        if isinstance(message, RfWindowMessage):
            return [(d, None) for d in rf_judge.update(message.device_id, message.payload)]
        return []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.storage = Storage(db_path)
        watcher = asyncio.create_task(watch_devices())
        yield
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        app.state.storage.close()

    app = FastAPI(title="RaFi 중앙 서버", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # 기본 처리기는 입력값을 응답에 담는데, UTF-8이 아닌 본문이면 이 과정에서 500이 난다
        detail = [{"type": e["type"], "loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.post("/api/v1/messages")
    async def receive_message(message: SensorMessage, request: Request) -> dict[str, str]:
        raw = await request.body()  # 검증된 객체와 별개로 받은 본문 그대로 저장한다

        device = config.devices.get(message.device_id)
        if device is None:
            raise HTTPException(status_code=403, detail="등록되지 않은 장비입니다")
        if message.type.split(".")[0] != device.kind:
            raise HTTPException(status_code=403, detail="장비 종류와 맞지 않는 메시지입니다")
        if isinstance(message, RadarDetectionMessage):
            roi = message.payload.roi
            if roi not in config.rooms[device.room].zones:
                # 구역 ID가 어긋나면 평면도·융합·평가가 모두 틀어지므로 받지 않는다
                raise HTTPException(
                    status_code=422, detail=f"{device.room}에 없는 구역입니다: {roi}"
                )

        storage = request.app.state.storage
        now = datetime.now().astimezone()
        alert_messages = []
        with storage.transaction():  # 메시지는 저장됐는데 경보만 빠지는 일이 없도록 함께 처리한다
            accepted = storage.save_message(message, raw.decode("utf-8"))
            if accepted:
                for detection, room in detections_from(message):
                    alert_messages += record_detection(
                        storage, detection, room or device.room, config, now
                    )

        # 취소된 경보를 화면에 띄우지 않도록 저장이 끝난 뒤에 알린다
        for alert_message in alert_messages:
            hub.broadcast(alert_message)

        if accepted and isinstance(message, RadarStatusMessage | RfStatusMessage):
            devices.update(
                message.device_id,
                message.payload.sensor_ok,
                message.payload.error,
                now=now,
            )
        return {"status": "accepted" if accepted else "duplicate"}

    @app.get("/api/v1/devices")
    async def list_devices() -> list[DeviceStatus]:
        return devices.statuses(now=datetime.now().astimezone())

    @app.get("/api/v1/rf/params")
    async def rf_params_view() -> dict:
        """지금 쓰는 RF 점수표. 조정한 값이 서버에 들어갔는지 확인할 때 쓴다."""
        return {"version": params.version, "max_points": params.max_points, **params.values()}

    @app.get("/api/v1/rf/latest")
    async def rf_latest() -> dict:
        """Pi별 가장 최근 틱의 기기 점수 (점수가 높은 순). 조정할 때 실시간으로 보는 용도."""
        return {
            device_id: {
                "window_end": at,
                "links": [score.__dict__ for score in scores],
            }
            for device_id, (at, scores) in ws_judge.latest.items()
        }

    @app.get("/api/v1/rooms")
    async def list_rooms() -> dict[str, RoomView]:
        return config.room_views()

    @app.get("/api/v1/alerts")
    async def list_alerts(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        status: AlertStatus | None = None,
    ) -> list[Alert]:
        return request.app.state.storage.list_alerts(limit, status)

    @app.post("/api/v1/alerts/{alert_id}/ack")
    async def ack_alert(alert_id: int, request: Request) -> Alert:
        storage = request.app.state.storage
        now = datetime.now().astimezone()
        with storage.transaction():
            changed = storage.ack_alert(alert_id, now)
        alert = storage.get_alert(alert_id)
        if alert is None:
            raise HTTPException(status_code=404, detail="없는 경보입니다")
        if changed:  # 이미 확인된 경보면 첫 확인 시각을 유지하고 알리지 않는다
            hub.broadcast(
                AlertUpdatedMessage(type="alert.updated", payload=alert, **server_envelope(now))
            )
        return alert

    @app.websocket("/api/v1/ws")
    async def live_updates(websocket: WebSocket) -> None:
        await hub.serve(websocket)

    @app.get("/api/v1/messages")
    async def list_messages(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[dict]:
        return request.app.state.storage.list_messages(limit)

    # API 경로를 모두 등록한 뒤에 둔다. 나머지 경로는 대시보드 파일로 응답한다
    app.mount("/", StaticFiles(directory=DASHBOARD_DIR, html=True), name="dashboard")

    return app
