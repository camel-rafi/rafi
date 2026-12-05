"""rf.links를 받아 RF 판단(Detection)을 만든다 (중앙 서버에서 실행).

점수는 rf/ws.py가 매기고, 여기서는 2초마다 오는 점수를 사건으로 묶는다.
- 링크는 보낸 기기(tx) 단위로 본다. 같은 기기를 여러 ESP가 들으면 점수가 가장 높은 링크를 쓴다.
- 후보 틱이 on_ticks번 연속이면 사건을 시작하고 판단을 보낸다.
- 사건이 이어지는 동안 update_sec마다 같은 event_id로 갱신을 보낸다.
- 후보 아님이 off_ticks번 연속이면 사건을 끝내고 마지막 판단을 보낸다.
- 칸: ESP가 여러 칸에 나뉘어 있으면(rf_sensors) RSSI로 정한다 (RoomRule). 같은 기기를 두 칸 이상의 ESP가
  들은 틱(비교 틱)을 모아 칸마다 RSSI 중앙값을 비교한다. 사건 시작을 최대 wait_sec까지 미뤄 비교 틱을 모은다.
  ESP가 한 칸에만 있으면 예전과 같다.
- 칸 이동 (rf_room.move_db > 0일 때만): 사건 중에도 비교 틱마다 칸별 RSSI를 본다. 다른 칸이 move_db 이상 앞선 틱이
  최근 비교 틱 move_window개 중 move_ticks개 이상이면 카메라가 옮겨 갔다고 본다. 이때 지금 사건을 원래 칸에서
  끝내고(마지막 판단에 이동을 적는다) 새 event_id로 새 칸에서 사건을 시작한다. 같은 사건의 칸만 바꾸면 경보가 칸
  단위로 저장되기 때문에 원래 칸 경보가 열린 채 남고 새 칸 경보의 시작 시각이 사건 처음으로 찍힌다.
  칸을 정하거나 바꾼 뒤 move_hold_sec 동안은 다시 바꾸지 않는다 (칸막이 근처에서 왔다 갔다 하지 않게).
- 판단 근거의 특징값·센서·칸별 RSSI는 최신 후보 틱의 값으로 쓴다. 사건 중 가장 높았던 점수는 '최고'로 남기고,
  판단의 score도 최고 점수를 쓴다 (갱신마다 경보 점수가 흔들리지 않게).

진행 중인 사건은 메모리에 두므로 서버를 재시작하면 사건을 처음부터 다시 센다 (rf/judge.py와 같다).
"""

import statistics
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import uuid4

from pydantic import Field, PositiveInt, model_validator

from rafi.common.messages import Detection, Model, RfLink, RfLinks
from rafi.rf.ws import WsParams, WsResult, score_link

# (Pi device_id, ESP 이름) → 칸. 설정에 없으면 None (서버가 Pi의 칸을 쓴다)
SensorRooms = dict[tuple[str, str], str]
RoomRssi = dict[str | None, float]  # 칸(None = Pi의 칸) → 그 칸 ESP 중 가장 센 RSSI


class RoomRule(Model):
    """ESP가 여러 칸에 있을 때 RF 경보의 칸을 RSSI로 정하는 규칙 (서버 rafi.yaml의 rf_room).

    임시값이다. 실험 2(거리·문)와 칸별 ESP 실측으로 정한다. 점수표(ws)와 따로 두어 ws-v1을 건드리지 않는다.
    """

    min_rssi_n: PositiveInt = 5  # 창 안의 RSSI 표본이 이보다 적은 링크는 칸 비교에 쓰지 않는다
    compare_ticks: PositiveInt = 2  # 이만큼 비교 틱이 모이면 칸을 정한다
    wait_sec: float = Field(default=12.0, ge=0)  # 비교 틱이 모자라도 첫 후보 뒤 이 시간이 지나면 사건을 시작한다
    margin_db: float = Field(default=3.0, ge=0)  # 1등과 2등 칸 차이가 이보다 작으면 근거에 '구분 약함'으로 적는다
    # 칸 이동 (0이면 끔). 12/02 R7 실물: 카메라가 있는 칸이 4~7 dB(1번 칸) · 18~26 dB(2번 칸) 앞섬
    move_db: float = Field(default=0.0, ge=0)  # 다른 칸이 이만큼 이상 앞선 틱을 이동 표로 센다
    move_ticks: PositiveInt = 3  # 최근 비교 틱 move_window개 중 이만큼 같은 칸이 앞서면 옮긴다
    move_window: PositiveInt = 4
    move_hold_sec: float = Field(default=30.0, ge=0)  # 칸을 정하거나 바꾼 뒤 이 시간 동안은 바꾸지 않는다

    @model_validator(mode="after")
    def _check_move(self) -> "RoomRule":
        if self.move_ticks > self.move_window:
            raise ValueError("rf_room.move_ticks는 move_window보다 클 수 없습니다")
        return self


@dataclass
class _Run:
    """연속된 후보 틱. 사건이 시작되기 전부터 모은다."""

    start: datetime
    end: datetime
    ticks: int
    best_result: WsResult
    best_link: RfLink
    first: datetime  # 첫 후보 틱 (칸 비교를 기다린 시간을 잰다)
    rssi: list[float] = field(default_factory=list)
    compare: list[RoomRssi] = field(default_factory=list)  # 비교 틱마다 칸별 RSSI
    last_result: WsResult | None = None  # 최신 후보 틱 (판단 근거는 이 값으로 쓴다)
    last_link: RfLink | None = None
    last_rooms: RoomRssi = field(default_factory=dict)  # 최신 후보 틱의 칸별 RSSI


@dataclass
class _Track:
    run: _Run | None = None
    misses: int = 0
    last_tick: datetime | None = None
    event_id: str | None = None  # None이면 사건 시작 전
    room: str | None = None
    room_note: str | None = None  # 칸을 어떻게 정했는지 (판단 근거에 붙인다)
    sent_end: datetime | None = None  # 마지막으로 보낸 판단의 event_end
    sent_at: datetime | None = None  # 마지막으로 보낸 틱의 window_end
    room_since: datetime | None = None  # 칸을 정하거나 바꾼 틱 (move_hold_sec를 잰다)
    recent: deque = field(default_factory=deque)  # 최근 비교 틱마다 move_db 이상 앞선 다른 칸 (없으면 None)
    end_note: str | None = None  # 사건을 끝내는 이유 (칸 이동). 마지막 판단 근거에 붙인다


@dataclass(frozen=True)
class TickScore:
    """대시보드·조정용으로 남기는 최근 틱의 기기별 점수."""

    tx: str
    label: str | None
    sensor: str
    channel: int
    points: float
    score: float
    candidate: bool
    in_event: bool
    reasons: list[str]
    rooms: dict[str, float] = field(default_factory=dict)  # 이 틱의 칸별 RSSI (칸 비교에 쓴 값)


class WsJudge:
    def __init__(
        self,
        params: WsParams,
        sensor_rooms: SensorRooms | None = None,
        room_rule: RoomRule | None = None,
    ) -> None:
        self.params = params
        self._sensor_rooms = sensor_rooms or {}
        self.room_rule = room_rule or RoomRule()
        rooms_of: dict[str, set[str]] = {}
        for (device_id, _), room in self._sensor_rooms.items():
            rooms_of.setdefault(device_id, set()).add(room)
        self._multi_room = {device_id for device_id, rooms in rooms_of.items() if len(rooms) >= 2}
        self._tracks: dict[tuple[str, str], _Track] = {}
        self.latest: dict[str, tuple[datetime, list[TickScore]]] = {}

    def update(self, device_id: str, message: RfLinks) -> list[tuple[Detection, str | None]]:
        """틱 하나를 반영하고, 이번에 보낼 판단과 그 칸(None이면 Pi의 칸)을 돌려준다."""
        rule = self.params.event
        now = message.window_end
        window_start = now - timedelta(seconds=message.window_sec)
        best = self._best_per_tx(message.links)
        rooms = self._room_rssi(device_id, message.links)

        out: list[tuple[Detection, str | None]] = []
        tracked = {tx for (dev, tx) in self._tracks if dev == device_id}
        scores: list[TickScore] = []
        for tx in sorted(tracked | best.keys()):
            key = (device_id, tx)
            track = self._tracks.get(key)
            if track is None:
                track = self._tracks[key] = _Track()
            elif track.last_tick is not None and now - track.last_tick > timedelta(
                seconds=rule.stale_sec
            ):
                # Pi가 한동안 안 보냈다. 끊긴 사이에 무슨 일이 있었는지 모르므로 이전 사건을 잇지 않는다
                out += self._close(device_id, track)
                track = self._tracks[key] = _Track()
            if track.last_tick is not None and now <= track.last_tick:
                continue  # 늦게 도착한 이전 틱
            track.last_tick = now

            hit = best.get(tx)
            if hit is not None and hit[0].candidate:
                out += self._on_hit(device_id, track, hit, window_start, now, rooms.get(tx, {}))
            else:
                out += self._on_miss(device_id, track)
            if hit is not None:
                result, link = hit
                scores.append(
                    TickScore(
                        tx, link.label, link.sensor, link.channel, result.points, result.score,
                        result.candidate, track.event_id is not None, result.reasons,
                        {(room or "pi"): rssi for room, rssi in rooms.get(tx, {}).items()},
                    )
                )
            if track.run is None and track.event_id is None:
                del self._tracks[key]  # 아무 일도 없는 기기는 들고 있지 않는다

        scores.sort(key=lambda s: (-s.points, s.tx))
        self.latest[device_id] = (now, scores)
        return out

    # ---------- 내부

    def _best_per_tx(self, links: list[RfLink]) -> dict[str, tuple[WsResult, RfLink]]:
        best: dict[str, tuple[WsResult, RfLink]] = {}
        for link in links:
            result = score_link(link, self.params)
            current = best.get(link.tx)
            rank = (result.points, link.rate, link.rssi_tx if link.rssi_tx is not None else -999)
            if current is None or rank > (
                current[0].points,
                current[1].rate,
                current[1].rssi_tx if current[1].rssi_tx is not None else -999,
            ):
                best[link.tx] = (result, link)
        return best

    def _room_rssi(self, device_id: str, links: list[RfLink]) -> dict[str, RoomRssi]:
        """보낸 기기마다 칸별 가장 센 RSSI. 표본이 min_rssi_n보다 적은 링크는 뺀다."""
        out: dict[str, RoomRssi] = {}
        if device_id not in self._multi_room:
            return out
        for link in links:
            if link.rssi_tx is None or link.rssi_n < self.room_rule.min_rssi_n:
                continue
            room = self._sensor_rooms.get((device_id, link.sensor))
            per_room = out.setdefault(link.tx, {})
            if room not in per_room or link.rssi_tx > per_room[room]:
                per_room[room] = link.rssi_tx
        return out

    def _on_hit(
        self,
        device_id: str,
        track: _Track,
        hit: tuple[WsResult, RfLink],
        window_start: datetime,
        now: datetime,
        rooms: RoomRssi,
    ) -> list[tuple[Detection, str | None]]:
        rule = self.params.event
        result, link = hit
        track.misses = 0
        run = track.run
        if run is None:
            run = track.run = _Run(window_start, now, 0, result, link, now)
        run.end = now
        run.ticks += 1
        if result.points > run.best_result.points:
            run.best_result, run.best_link = result, link
        run.last_result, run.last_link, run.last_rooms = result, link, rooms
        if link.rssi_tx is not None:
            run.rssi.append(link.rssi_tx)
        if len(rooms) >= 2:
            run.compare.append(rooms)

        if track.event_id is None:
            if run.ticks < rule.on_ticks:
                return []
            if device_id in self._multi_room:
                waited = (now - run.first).total_seconds()
                if len(run.compare) < self.room_rule.compare_ticks and waited < self.room_rule.wait_sec:
                    return []  # 다른 칸 ESP가 따라와 비교할 수 있을 때까지 조금 기다린다
            track.event_id = uuid4().hex
            track.room, track.room_note = self._decide_room(device_id, run)
            track.room_since = now
            track.recent = deque(maxlen=self.room_rule.move_window)
            return [self._emit(track, now)]
        moved = self._follow_room(device_id, track, rooms, window_start, now)
        if moved:
            return moved  # 칸이 바뀌면 update_sec을 기다리지 않고 바로 알린다
        if now - track.sent_at >= timedelta(seconds=rule.update_sec):
            return [self._emit(track, now)]
        return []

    def _follow_room(
        self, device_id: str, track: _Track, rooms: RoomRssi, window_start: datetime, now: datetime
    ) -> list[tuple[Detection, str | None]]:
        """사건 중 카메라가 다른 칸으로 옮겨 갔는지 본다. 옮겼으면 원래 칸 사건을 끝내고 새 칸에서 새 사건을 시작한다."""
        rule = self.room_rule
        if rule.move_db <= 0 or device_id not in self._multi_room:
            return []
        cur = track.room
        if len(rooms) < 2 or cur not in rooms:
            return []  # 이번 틱은 지금 칸과 비교할 수 없다 (표에 넣지 않는다)
        top = max(rooms, key=lambda room: rooms[room])
        gap = rooms[top] - rooms[cur]
        track.recent.append(top if top != cur and gap >= rule.move_db else None)
        votes = sum(1 for room in track.recent if room == top) if top != cur else 0
        if votes < rule.move_ticks:
            return []
        if track.room_since is not None and (now - track.room_since).total_seconds() < rule.move_hold_sec:
            return []

        name = {cur: cur or "Pi 칸", top: top or "Pi 칸"}
        evidence = (
            f"최근 비교 {len(track.recent)}틱 중 {votes}틱에서 {name[top]}이(가) {rule.move_db:g} dB 이상 앞섬 "
            f"(이번 틱 {name[top]} {rooms[top]:.0f} dBm · {name[cur]} {rooms[cur]:.0f} dBm)"
        )
        track.end_note = f"칸 이동: {evidence} → 이 칸의 사건은 여기서 끝내고 {name[top]}에서 새 사건으로 잇는다"
        out = [self._emit(track, now)]  # 원래 칸 사건의 마지막 판단

        old = track.run
        assert old is not None and old.last_result is not None and old.last_link is not None
        result, link = old.last_result, old.last_link
        track.run = _Run(
            window_start, now, 1, result, link, now,
            rssi=[link.rssi_tx] if link.rssi_tx is not None else [],
            compare=[rooms], last_result=result, last_link=link, last_rooms=rooms,
        )
        track.event_id = uuid4().hex
        track.room = top
        track.room_note = f"칸 {name[top]}: {name[cur]}에서 옮겨 옴 · {evidence}"
        track.room_since = now
        track.recent.clear()
        track.end_note = None
        out.append(self._emit(track, now))
        return out

    def _decide_room(self, device_id: str, run: _Run) -> tuple[str | None, str | None]:
        """사건의 칸과 그 근거. ESP가 한 칸에만 있으면 예전처럼 가장 점수가 높은 링크를 들은 ESP의 칸."""
        fallback = self._sensor_rooms.get((device_id, run.best_link.sensor))
        if device_id not in self._multi_room:
            return fallback, None
        if not run.compare:
            return fallback, (
                f"칸 비교 없음: 한 칸의 ESP만 들음 ({self.room_rule.wait_sec:g}초 기다림) → {fallback or 'Pi 칸'}"
            )
        values: dict[str | None, list[float]] = {}
        for tick in run.compare:
            for room, rssi in tick.items():
                values.setdefault(room, []).append(rssi)
        ranked = sorted(((statistics.median(v), room) for room, v in values.items()), key=lambda x: -x[0])
        (top, room), (second, room2) = ranked[0], ranked[1]
        gap = top - second
        note = (
            f"칸 {room or 'Pi 칸'}: RSSI 중앙값 {top:.0f} dBm · 다음 {room2 or 'Pi 칸'} {second:.0f} dBm "
            f"(차 {gap:.1f} dB, 비교 {len(run.compare)}틱)"
        )
        if gap < self.room_rule.margin_db:
            note += f" · 구분 약함 (기준 {self.room_rule.margin_db:g} dB)"
        return room, note

    def _on_miss(self, device_id: str, track: _Track) -> list[tuple[Detection, str | None]]:
        track.misses += 1
        if track.event_id is None:
            track.run = None  # 시작 전 연속이 끊겼다
            return []
        if track.misses < self.params.event.off_ticks:
            return []
        return self._close(device_id, track)

    def _close(self, device_id: str, track: _Track) -> list[tuple[Detection, str | None]]:
        """사건을 끝낸다. 마지막으로 보낸 뒤 늘어난 구간이 있으면 마지막 판단을 보낸다."""
        out = []
        if track.event_id is not None and track.run is not None and track.run.end != track.sent_end:
            out.append(self._emit(track, track.run.end))
        track.run = None
        track.event_id = None
        return out

    def _emit(self, track: _Track, now: datetime) -> tuple[Detection, str | None]:
        run = track.run
        assert run is not None and track.event_id is not None
        track.sent_end = run.end
        track.sent_at = now
        best = run.best_result
        link = run.last_link or run.best_link  # 근거는 최신 후보 틱으로 쓴다 (최고점 틱에 멈추지 않게)
        result = run.last_result or run.best_result
        who = f"{link.label} ({link.tx})" if link.label else link.tx
        rssi_mean = sum(run.rssi) / len(run.rssi) if run.rssi else None
        reasons = [
            f"{who} → {link.rx} · 센서 {link.sensor} ch{link.channel}",
            f"후보 {run.ticks}틱 · 최근 {result.points:g}점 · 최고 {best.points:g}/{self.params.max_points:g}점",
            *result.reasons,
        ]
        if link.observed_sec is not None:
            reasons.append(f"채널 순회 중 (최근 창에서 이 채널을 {link.observed_sec:.0f}초 들음)")
        if track.room_note:
            reasons.append(track.room_note)
        if len(run.last_rooms) >= 2:
            now_rooms = sorted(run.last_rooms.items(), key=lambda kv: -kv[1])
            reasons.append("최근 틱 칸별 RSSI: " + " · ".join(f"{room or 'Pi 칸'} {v:.0f} dBm" for room, v in now_rooms))
        if link.active_since is not None:
            reasons.append(f"송신 시작 {link.active_since.astimezone():%H:%M:%S}")
        if track.end_note:
            reasons.append(track.end_note)
        detection = Detection(
            source="rf",
            event_start=run.start,
            event_end=run.end,
            device=link.tx,
            rssi_mean=rssi_mean,
            score=best.score,
            method=self.params.version,
            reasons=reasons,
            event_id=track.event_id,
        )
        return detection, track.room
