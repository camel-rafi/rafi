"""실험 기록: 기록을 켠 동안 서버에 들어온 신호를 폴더 하나에 모은다.

폴더 data/experiments/<시작 시각>/
  meta.json      시작·끝 시각, 세션 메모, 신호별 개수, 그때의 설정(rafi.yaml 원문, RF 점수표)
  messages.jsonl 서버가 받은 센서 메시지 원문 (레이더·RF). 중복으로 거른 메시지는 넣지 않는다
  pose.jsonl     화면으로 보낸 실시간 자세 (pose.frame, 초당 최대 10개로 줄인 것)
  alerts.jsonl   그때 실제로 난 경보 (alert.created / alert.updated). 재생 결과와 비교할 때 쓴다
  notes.jsonl    기록 중에 남긴 시각 메모
  points.bin     점군 원본 패킷 (RAFI_RADAR_TAP을 줬을 때만). 패킷마다 [받은 시각 ns int64][길이 uint32][패킷]
                 모두 리틀 엔디언. 패킷은 중계기가 보낸 그대로라 재생할 때 Studio에 그대로 보낼 수 있다

줄마다 {"at": 서버가 받은 시각, ...}이고 바로 파일에 쓴다. 서버가 도중에 꺼져도 그때까지는 남고,
meta.json에 끝 시각이 없으면 "끝나지 않은 기록"으로 본다.
기록 상태는 메모리에만 둔다. 서버를 다시 켜면 기록은 꺼져 있다.
"""

from __future__ import annotations

import json
import struct
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import IO, Literal

from pydantic import AwareDatetime, Field

from rafi.common.messages import Alert, Envelope, Model
from rafi.server.radar_tap import RadarTap

FILES = ("messages", "pose", "alerts", "notes")
MEMO_MAX = 5000
NOTE_MAX = 1000
POINT_RECORD = struct.Struct("<qI")  # points.bin 패킷 머리: 받은 시각(ns), 패킷 길이
PointsStatus = Literal["off", "connected", "disconnected"]


class ExperimentNote(Model):
    at: AwareDatetime
    text: str


class ExperimentSummary(Model):
    id: str
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None  # 기록 중이거나, 서버가 꺼져 끝나지 못한 기록이면 None
    memo: str = ""
    counts: dict[str, int] = Field(default_factory=dict)  # messages / pose / alerts / notes 줄 수, points 패킷 수
    # 점군: off(주소를 주지 않음) / connected(중계기에 붙어 받는 중) / disconnected(붙지 못함, 다시 붙는 중)
    points: PointsStatus = "off"
    notes: list[ExperimentNote] = Field(default_factory=list)


class ExperimentState(Model):
    recording: bool
    session: ExperimentSummary | None = None  # 기록 중인 세션


class ExperimentUpdatedMessage(Envelope):
    """기록을 켜고 끄거나 메모가 달릴 때 열린 대시보드 모두에 알린다."""

    type: Literal["experiment.updated"]
    payload: ExperimentState


class ExperimentStart(Model):
    memo: str = Field(default="", max_length=MEMO_MAX)


class ExperimentMemo(Model):
    memo: str = Field(max_length=MEMO_MAX)


class ExperimentNoteIn(Model):
    text: str = Field(min_length=1, max_length=NOTE_MAX)


class RecorderBusy(Exception):
    """이미 기록 중인데 시작하려 할 때."""


class NotRecording(Exception):
    """기록 중이 아닌데 기록용 동작을 하려 할 때."""


class _Session:
    def __init__(self, folder: Path, summary: ExperimentSummary, meta: dict) -> None:
        self.folder = folder
        self.summary = summary
        self.meta = meta
        self.files: dict[str, IO[str]] = {
            name: (folder / f"{name}.jsonl").open("a", encoding="utf-8") for name in FILES
        }
        self.points: IO[bytes] | None = None
        self.tap: RadarTap | None = None

    def write(self, name: str, line: dict) -> None:
        file = self.files[name]
        file.write(json.dumps(line, ensure_ascii=False) + "\n")
        file.flush()
        self.summary.counts[name] = self.summary.counts.get(name, 0) + 1

    def write_packet(self, at_ns: int, packet: bytes) -> None:
        if self.points is None:
            return
        self.points.write(POINT_RECORD.pack(at_ns, len(packet)))
        self.points.write(packet)
        self.points.flush()
        self.summary.counts["points"] = self.summary.counts.get("points", 0) + 1

    def close(self) -> None:
        for file in self.files.values():
            file.close()
        if self.points is not None:
            self.points.close()


class ExperimentRecorder:
    """한 번에 세션 하나만 기록한다. 자세는 다른 스레드에서 들어오므로 잠금으로 묶는다."""

    def __init__(
        self,
        root: str | Path,
        config_path: str | Path,
        rf_params: dict,
        tap_address: tuple[str, int] | None = None,
        on_change: Callable[[], None] | None = None,
        tap_factory: Callable[..., RadarTap] = RadarTap,
    ) -> None:
        """tap_address: 점군 중계기 주소 (None이면 점군을 기록하지 않는다).
        on_change: 점군 연결 상태가 바뀔 때 (다른 스레드에서 불린다)."""
        self.root = Path(root)
        self.config_path = Path(config_path)
        self.rf_params = rf_params
        self.tap_address = tap_address
        self.on_change = on_change
        self.tap_factory = tap_factory
        self._lock = threading.Lock()
        self._session: _Session | None = None

    # ---------- 상태 ----------

    def state(self) -> ExperimentState:
        with self._lock:
            if self._session is None:
                return ExperimentState(recording=False)
            return ExperimentState(recording=True, session=self._session.summary.model_copy(deep=True))

    def start(self, memo: str, now: datetime) -> ExperimentState:
        with self._lock:
            if self._session is not None:
                raise RecorderBusy
            folder = self._new_folder(now)
            summary = ExperimentSummary(
                id=folder.name,
                started_at=now,
                memo=memo,
                counts={name: 0 for name in (*FILES, "points")},
                points="off" if self.tap_address is None else "disconnected",
            )
            meta = {
                **summary.model_dump(mode="json", exclude={"notes"}),
                "config_path": str(self.config_path),
                "config_yaml": self._read_config(),
                "rf_params": self.rf_params,
                "radar_tap": f"{self.tap_address[0]}:{self.tap_address[1]}" if self.tap_address else None,
            }
            session = _Session(folder, summary, meta)
            if self.tap_address is not None:
                session.points = (folder / "points.bin").open("ab")
                session.tap = self.tap_factory(
                    self.tap_address, self._on_packet, lambda: self._on_tap_change(session)
                )
            self._session = session
            self._write_meta(session)
        if session.tap is not None:
            session.tap.start()
        return self.state()

    def stop(self, now: datetime) -> ExperimentSummary:
        with self._lock:
            session = self._require()
            self._session = None  # 이 뒤로 들어오는 신호는 버린다
        self._finish(session, now)
        return session.summary

    def close(self) -> None:
        """서버가 꺼질 때. 파일만 닫고 끝 시각은 비워 둔다 (끝나지 않은 기록으로 남는다)."""
        with self._lock:
            session, self._session = self._session, None
        if session is not None:
            self._finish(session, None)

    def _finish(self, session: _Session, now: datetime | None) -> None:
        # 점군 스레드는 잠금을 잡고 쓰므로, 잠금을 놓은 뒤에 멈춘다 (잡은 채 기다리면 서로 기다린다)
        if session.tap is not None:
            session.tap.stop()
        with self._lock:
            if now is not None:
                session.summary.ended_at = now
            session.close()
            self._write_meta(session)

    def _on_packet(self, at_ns: int, packet: bytes) -> None:
        with self._lock:
            if self._session is not None:
                self._session.write_packet(at_ns, packet)

    def _on_tap_change(self, session: _Session) -> None:
        with self._lock:
            if self._session is not session or session.tap is None:
                return
            session.summary.points = "connected" if session.tap.connected else "disconnected"
        if self.on_change:
            self.on_change()

    # ---------- 신호 ----------

    def record_message(self, raw_json: str, received_at: datetime) -> None:
        """서버가 받은 원문 그대로. 기록 중이 아니면 아무것도 하지 않는다."""
        try:
            message = json.loads(raw_json)
        except json.JSONDecodeError:
            return  # 검증을 통과한 본문이라 오지 않지만, 기록 때문에 수신이 실패하면 안 된다
        self._write_if_recording("messages", {"at": received_at.isoformat(), "message": message})

    def record_pose(self, at: datetime, frame: dict) -> None:
        self._write_if_recording("pose", {"at": at.isoformat(), "frame": frame})

    def record_alert(self, kind: str, alert: Alert, at: datetime) -> None:
        self._write_if_recording(
            "alerts", {"at": at.isoformat(), "type": kind, "alert": alert.model_dump(mode="json")}
        )

    # ---------- 메모 ----------

    def add_note(self, text: str, now: datetime) -> ExperimentNote:
        note = ExperimentNote(at=now, text=text)
        with self._lock:
            session = self._require()
            session.write("notes", note.model_dump(mode="json"))
            session.summary.notes.append(note)
            self._write_meta(session)
        return note

    def set_memo(self, experiment_id: str, memo: str) -> ExperimentSummary:
        """세션 메모를 고친다. 끝난 기록도 고칠 수 있다."""
        with self._lock:
            if self._session is not None and self._session.summary.id == experiment_id:
                self._session.summary.memo = memo
                self._write_meta(self._session)
                return self._session.summary.model_copy(deep=True)
        folder = self._folder_of(experiment_id)
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        meta["memo"] = memo
        _write_json(folder / "meta.json", meta)
        return self._summary_from(folder)

    # ---------- 지난 기록 ----------

    def list(self) -> list[ExperimentSummary]:
        """최근 기록부터. 폴더가 깨져 있으면 건너뛴다."""
        if not self.root.exists():
            return []
        with self._lock:
            live = self._session.summary.model_copy(deep=True) if self._session else None
        summaries = []
        for folder in sorted(self.root.iterdir(), reverse=True):
            if not (folder / "meta.json").is_file():
                continue
            if live and folder.name == live.id:
                summaries.append(live)  # 기록 중인 세션은 meta.json보다 메모리의 개수가 최신이다
                continue
            try:
                summaries.append(self._summary_from(folder))
            except (OSError, ValueError):
                continue
        return summaries

    # ---------- 내부 ----------

    def _write_if_recording(self, name: str, line: dict) -> None:
        with self._lock:
            if self._session is not None:
                self._session.write(name, line)

    def _require(self) -> _Session:
        if self._session is None:
            raise NotRecording
        return self._session

    def _new_folder(self, now: datetime) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        base = now.strftime("%Y%m%d-%H%M%S")
        for i in range(100):
            folder = self.root / (base if i == 0 else f"{base}-{i}")
            try:
                folder.mkdir()
                return folder
            except FileExistsError:
                continue
        raise RecorderBusy  # 같은 초에 100번 시작할 일은 없다

    def _folder_of(self, experiment_id: str) -> Path:
        folder = (self.root / experiment_id).resolve()
        # 경로 밖으로 나가는 id(../ 등)는 받지 않는다
        if folder.parent != self.root.resolve() or not (folder / "meta.json").is_file():
            raise FileNotFoundError(experiment_id)
        return folder

    def _read_config(self) -> str | None:
        try:
            return self.config_path.read_text(encoding="utf-8")
        except OSError:
            return None

    def _write_meta(self, session: _Session) -> None:
        summary = session.summary
        session.meta.update(
            summary.model_dump(
                mode="json", include={"id", "started_at", "ended_at", "memo", "counts", "points"}
            )
        )
        _write_json(session.folder / "meta.json", session.meta)

    def _summary_from(self, folder: Path) -> ExperimentSummary:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        notes = []
        notes_path = folder / "notes.jsonl"
        if notes_path.is_file():
            for line in notes_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    notes.append(ExperimentNote.model_validate_json(line))
        return ExperimentSummary(
            id=meta["id"],
            started_at=meta["started_at"],
            ended_at=meta.get("ended_at"),
            memo=meta.get("memo", ""),
            counts=meta.get("counts", {}),
            points=meta.get("points", "off"),
            notes=notes,
        )


def _write_json(path: Path, data: dict) -> None:
    # 쓰는 도중 꺼져도 meta.json이 반쯤 남지 않도록 임시 파일에 쓰고 바꾼다
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
