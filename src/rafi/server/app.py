"""중앙 서버 FastAPI 앱.

실행: uvicorn --factory rafi.server.app:create_app --host 0.0.0.0 --port 8000
"""

import asyncio
import mimetypes
import os
import time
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
    CleaningSchedule,
    CleaningUpdate,
    CleaningUpdatedMessage,
    Detection,
    DeviceStatus,
    DeviceStatusMessage,
    RadarDetectionMessage,
    RadarOccupancyMessage,
    RadarStatusMessage,
    RfLinksMessage,
    RfStatusMessage,
    RfWindowMessage,
    RoomOccupancy,
    RoomOccupancyMessage,
    SensorMessage,
)
from rafi.rf.judge import RfJudge
from rafi.rf.judge_ws import WsJudge
from rafi.rf.ws import DEFAULT_PARAMS, WsParams, load_ws_params
from rafi.server.alerts import record_detection
from rafi.server.cleaning import CleaningSettings
from rafi.server.config import RoomView, load_config
from rafi.server.demo import (
    DemoRun,
    DemoRunner,
    DemoState,
    DemoToggle,
    DemoUpdatedMessage,
    default_sender,
)
from rafi.server.devices import DeviceTracker
from rafi.server.live import LiveHub, server_envelope
from rafi.server.occupancy import OccupancyTracker
from rafi.server.pose_feed import (
    STALE_SEC,
    PoseBuffer,
    PoseFrame,
    PoseFrameData,
    PoseFrameMessage,
    PoseService,
)
from rafi.server.radar_tap import tap_address_from_env
from rafi.server.recorder import (
    ExperimentMemo,
    ExperimentNote,
    ExperimentNoteIn,
    ExperimentRecorder,
    ExperimentStart,
    ExperimentState,
    ExperimentSummary,
    ExperimentUpdatedMessage,
    NotRecording,
    RecorderBusy,
)
from rafi.server.replay_state import ReplayState, ReplayUpdatedMessage
from rafi.server.storage import Storage

DEFAULT_CONFIG_PATH = Path("config/rafi.yaml")
DEFAULT_DB_PATH = Path("data/rafi.db")
DASHBOARD_DIR = Path(__file__).parents[1] / "dashboard" / "static"
DEVICE_CHECK_SEC = 1
POSE_CHECK_SEC = 1
EXPERIMENTS_ENV = "RAFI_EXPERIMENTS_DIR"  # 실험 기록을 모을 폴더 (없으면 DB 옆 experiments)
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
    demo: DemoRunner | None = None,
    pose: PoseService | None = None,
    rf_params: WsParams | None = None,
    tap_address: tuple[str, int] | None = None,
    replay: bool = False,
) -> FastAPI:
    """replay=True: 실험 기록 재생 전용 서버 (python -m rafi.replay가 띄운다).
    자세는 radar_pose를 구독하지 않고 POST /api/v1/replay/pose로 받는다.
    실험 기록은 이 서버의 DB 옆에만 쌓이고 점군 중계기에는 붙지 않는다 (실제 기록과 섞이지 않게)."""
    config = load_config(config_path)
    demo = demo or DemoRunner(default_sender)
    devices = DeviceTracker(config.devices, timedelta(seconds=config.device_timeout_sec))
    occupancy = OccupancyTracker(list(config.rooms))
    cleaning = CleaningSettings(config)
    rf_judge = RfJudge()  # rf.window (schema 1.0). 전환 기간이 끝나면 지운다
    params = rf_params or load_rf_params(config_path, config.rf_ws)
    ws_judge = WsJudge(params, config.sensor_rooms(), config.rf_room)
    hub = LiveHub()
    loop_holder: dict[str, asyncio.AbstractEventLoop] = {}

    def experiment_changed() -> None:
        # 점군 연결 상태가 바뀜. 점군 스레드에서 불리므로 이벤트 루프로 넘겨서 알린다
        loop = loop_holder.get("loop")
        if loop is not None:
            loop.call_soon_threadsafe(lambda: broadcast_experiment(datetime.now().astimezone()))

    # 실험 기록. 기본은 DB 옆 experiments 폴더 (data/는 Git에 올라가지 않는다).
    # RAFI_EXPERIMENTS_DIR을 주면 그 폴더에 모은다 (RaFi-Demo는 실행마다 DB 폴더가 새로 생겨서 한 곳에 모은다).
    # 점군은 RAFI_RADAR_TAP(중계기 주소)을 줄 때만 받는다 (rafi.server.radar_tap)
    if replay:
        experiments_dir: str | Path = Path(db_path).parent / "experiments"
        tap = tap_address
    else:
        experiments_dir = os.environ.get(EXPERIMENTS_ENV) or Path(db_path).parent / "experiments"
        tap = tap_address if tap_address is not None else tap_address_from_env()
    recorder = ExperimentRecorder(
        experiments_dir,
        config_path,
        {"version": params.version, **params.values()},
        tap_address=tap,
        on_change=experiment_changed,
    )
    # 자세 프로그램(radar_pose) 연동. 환경변수 RAFI_POSE_URL을 줄 때만 켜지고, 없으면 지금과 같다.
    # 시험에서는 pose를 직접 넘길 수 있다.
    def push_pose_frame(frame: PoseFrame) -> None:
        # 구독 스레드에서 불리므로 이벤트 루프로 넘겨서 보낸다
        loop = loop_holder.get("loop")
        if loop is None:
            return
        payload = PoseFrameData(
            at=frame.at, state=frame.state, ready=frame.ready, held=frame.held,
            joints_cm=frame.xyz, valid=frame.valid,
        )
        message = PoseFrameMessage(type="pose.frame", payload=payload, **server_envelope(frame.at))
        recorder.record_pose(frame.at, payload.model_dump(mode="json"))
        # 클립은 모든 관측을 보관한다. 실시간 화면으로 밀린 자세를 뒤늦게 재생하지 않는다.
        if (datetime.now().astimezone() - frame.at).total_seconds() <= 0.3:
            loop.call_soon_threadsafe(hub.broadcast, message)

    if pose is None and replay:
        pose = PoseService(PoseBuffer(), Path(db_path).parent / "pose", feed=None)
    pose = pose or PoseService.from_env(db_path, push_pose_frame)
    replay_pose: dict[str, tuple[float, PoseFrame]] = {}  # 재생: 마지막으로 받은 자세 (받은 monotonic 시각, 자세)

    def broadcast_occupancy(now: datetime) -> None:
        for room in occupancy.changes(now):
            hub.broadcast(
                RoomOccupancyMessage(type="room.occupancy", payload=room, **server_envelope(now))
            )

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
            broadcast_occupancy(now)  # 레이더 메시지가 끊긴 것도 여기서 알아챈다

    async def watch_pose() -> None:
        # 사건이 끝나고 뒤쪽 구간까지 쌓이면 그 경보의 자세 클립을 저장한다
        while True:
            await asyncio.sleep(POSE_CHECK_SEC)
            pose.finalize_due(datetime.now().astimezone())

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
        cleaning.load(app.state.storage)
        loop_holder["loop"] = asyncio.get_running_loop()  # 다른 스레드(자세 구독, 점군)에서 알릴 때 쓴다
        watcher = asyncio.create_task(watch_devices())
        pose_watcher = None
        if pose:
            pose.start()
            pose_watcher = asyncio.create_task(watch_pose())
        yield
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        if pose_watcher:
            pose_watcher.cancel()
            await asyncio.gather(pose_watcher, return_exceptions=True)
            pose.stop()
        recorder.close()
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

        if accepted:
            recorder.record_message(raw.decode("utf-8"), now)

        # 취소된 경보를 화면에 띄우지 않도록 저장이 끝난 뒤에 알린다
        for alert_message in alert_messages:
            hub.broadcast(alert_message)
            recorder.record_alert(alert_message.type, alert_message.payload, now)
            if pose:
                pose.track(alert_message.payload)

        if accepted and isinstance(message, RadarStatusMessage | RfStatusMessage):
            devices.update(
                message.device_id,
                message.payload.sensor_ok,
                message.payload.error,
                now=now,
            )
        if accepted and isinstance(message, RadarOccupancyMessage):
            occupancy.update(device.room, message.payload.person_count, now)
            broadcast_occupancy(now)  # 바뀌었으면 다음 확인 주기를 기다리지 않고 바로 알린다
        return {"status": "accepted" if accepted else "duplicate"}

    @app.get("/api/v1/devices")
    async def list_devices() -> list[DeviceStatus]:
        return devices.statuses(now=datetime.now().astimezone())

    @app.get("/api/v1/occupancy")
    async def list_occupancy() -> list[RoomOccupancy]:
        return occupancy.statuses(now=datetime.now().astimezone())

    @app.get("/api/v1/cleaning-windows")
    async def get_cleaning_windows() -> CleaningSchedule:
        return cleaning.schedule()

    @app.put("/api/v1/cleaning-windows")
    async def put_cleaning_windows(update: CleaningUpdate, request: Request) -> CleaningSchedule:
        storage = request.app.state.storage
        now = datetime.now().astimezone()
        with storage.transaction():
            schedule = cleaning.update(storage, update.windows, now)
        hub.broadcast(
            CleaningUpdatedMessage(type="cleaning.updated", payload=schedule, **server_envelope(now))
        )
        return schedule

    @app.delete("/api/v1/cleaning-windows")
    async def reset_cleaning_windows(request: Request) -> CleaningSchedule:
        storage = request.app.state.storage
        now = datetime.now().astimezone()
        with storage.transaction():
            schedule = cleaning.reset(storage)
        hub.broadcast(
            CleaningUpdatedMessage(type="cleaning.updated", payload=schedule, **server_envelope(now))
        )
        return schedule

    @app.get("/api/v1/demo")
    async def get_demo() -> DemoState:
        return demo.state()

    @app.put("/api/v1/demo")
    async def put_demo(toggle: DemoToggle) -> DemoState:
        demo.enabled = toggle.enabled
        now = datetime.now().astimezone()
        hub.broadcast(DemoUpdatedMessage(type="demo.updated", payload=demo.state(), **server_envelope(now)))
        return demo.state()

    @app.post("/api/v1/demo/run")
    async def run_demo(run: DemoRun) -> DemoState:
        if not demo.enabled:
            raise HTTPException(status_code=403, detail="시연 모드가 꺼져 있습니다")
        if not demo.start(run.kind):
            raise HTTPException(status_code=409, detail="다른 시연 신호를 보내는 중입니다")
        return demo.state()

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
            recorder.record_alert("alert.updated", alert, now)
        return alert

    # ---------- 실험 기록 ----------

    def broadcast_experiment(now: datetime) -> ExperimentState:
        state = recorder.state()
        hub.broadcast(
            ExperimentUpdatedMessage(type="experiment.updated", payload=state, **server_envelope(now))
        )
        return state

    @app.get("/api/v1/experiment")
    async def get_experiment() -> ExperimentState:
        return recorder.state()

    @app.post("/api/v1/experiment/start")
    async def start_experiment(start: ExperimentStart) -> ExperimentState:
        now = datetime.now().astimezone()
        try:
            recorder.start(start.memo, now)
        except RecorderBusy:
            raise HTTPException(status_code=409, detail="이미 기록 중입니다") from None
        return broadcast_experiment(now)

    @app.post("/api/v1/experiment/stop")
    async def stop_experiment() -> ExperimentSummary:
        now = datetime.now().astimezone()
        try:
            summary = recorder.stop(now)
        except NotRecording:
            raise HTTPException(status_code=409, detail="기록 중이 아닙니다") from None
        broadcast_experiment(now)
        return summary

    @app.post("/api/v1/experiment/notes")
    async def add_experiment_note(note: ExperimentNoteIn) -> ExperimentNote:
        now = datetime.now().astimezone()
        try:
            saved = recorder.add_note(note.text, now)
        except NotRecording:
            raise HTTPException(status_code=409, detail="기록 중이 아닙니다") from None
        broadcast_experiment(now)
        return saved

    @app.get("/api/v1/experiments")
    async def list_experiments() -> list[ExperimentSummary]:
        return recorder.list()

    @app.put("/api/v1/experiments/{experiment_id}/memo")
    async def set_experiment_memo(experiment_id: str, memo: ExperimentMemo) -> ExperimentSummary:
        try:
            summary = recorder.set_memo(experiment_id, memo.memo)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="없는 기록입니다") from None
        if recorder.state().recording:
            broadcast_experiment(datetime.now().astimezone())
        return summary

    @app.get("/api/v1/pose/status")
    async def get_pose_status() -> dict:
        # 대시보드가 "자세 준비 중 / 신호 없음"을 구분해 보여 주는 데 쓴다
        if not pose:
            return {"enabled": False}
        status = pose.status()
        if replay:
            last = replay_pose.get("last")
            alive = last is not None and time.monotonic() - last[0] < STALE_SEC
            status.update(
                connected=alive,
                fresh=alive,
                ready=bool(alive and last[1].ready),
                state=last[1].state if alive else "",
                error="" if alive else "재생 중인 자세가 없습니다",
            )
        return status

    if replay:

        @app.post("/api/v1/replay/pose")
        async def replay_pose_frame(data: PoseFrameData) -> dict[str, str]:
            """재생기가 기록된 자세를 넣는다. 받은 시각은 지금으로 바꾼다 (경보 클립도 재생 시각 기준이다)."""
            frame = PoseFrame(
                at=datetime.now().astimezone(), xyz=data.joints_cm, valid=data.valid,
                state=data.state, ready=data.ready, held=data.held,
            )  # fmt: skip
            pose.buffer.add(frame)
            replay_pose["last"] = (time.monotonic(), frame)
            push_pose_frame(frame)
            return {"status": "accepted"}

        replay_state: dict[str, ReplayState] = {}

        @app.get("/api/v1/replay")
        async def get_replay() -> ReplayState:
            """재생 상태. 재생기가 아직 알리지 않았으면 404."""
            if "state" not in replay_state:
                raise HTTPException(status_code=404, detail="재생 상태가 없습니다")
            return replay_state["state"]

        @app.put("/api/v1/replay/state")
        async def put_replay(state: ReplayState) -> ReplayState:
            replay_state["state"] = state
            now = datetime.now().astimezone()
            hub.broadcast(ReplayUpdatedMessage(type="replay.updated", payload=state, **server_envelope(now)))
            return state

    @app.get("/api/v1/alerts/{alert_id}/pose")
    async def get_alert_pose(alert_id: int, request: Request) -> dict:
        alert = request.app.state.storage.get_alert(alert_id)
        if alert is None:
            raise HTTPException(status_code=404, detail="없는 경보입니다")
        if pose is None:
            raise HTTPException(status_code=404, detail="자세 연동이 꺼져 있습니다")
        if not pose.has_radar_evidence(alert):
            raise HTTPException(status_code=404, detail="레이더 근거가 없는 경보입니다")
        clip = pose.clip_for(alert, datetime.now().astimezone())
        if clip is None:
            raise HTTPException(status_code=404, detail="이 경보 구간의 자세 기록이 없습니다")
        return clip

    @app.websocket("/api/v1/ws")
    async def live_updates(websocket: WebSocket) -> None:
        await hub.serve(websocket)

    @app.get("/api/v1/messages")
    async def list_messages(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[dict]:
        return request.app.state.storage.list_messages(limit)

    # Windows는 MIME 타입을 레지스트리에서 읽어 .woff2가 빠져 있을 수 있다.
    # 그러면 글꼴이 application/octet-stream으로 나간다 (브라우저가 받아주기는 한다).
    # 올바른 타입으로 나가도록 직접 등록한다. (.js도 text/plain으로 나갈 수 있는데,
    # 그쪽은 index.html이 모듈 script를 쓰지 않는 방식으로 이미 피하고 있다)
    mimetypes.add_type("font/woff2", ".woff2")

    # API 경로를 모두 등록한 뒤에 둔다. 나머지 경로는 대시보드 파일로 응답한다
    app.mount("/", StaticFiles(directory=DASHBOARD_DIR, html=True), name="dashboard")

    return app
