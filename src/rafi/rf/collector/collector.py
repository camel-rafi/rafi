"""ESP 줄 → 2초마다 rf.links, 10초마다 rf.status.

두 가지 방식이 있다.
- 고정 (설정에 hop·plan이 없을 때, feat-v1): ESP마다 채널 하나. 채널이 바뀌면 그 ESP의 기록을 비우고 30초를 다시 채운다.
- 여러 채널 (hop 또는 plan, feat-v2h): ESP가 채널을 옮겨 다닌다. 채널별 기록을 따로 두고 떠나도 지우지 않으며,
  창 안에서 그 채널을 실제로 들은 구간(체류 구간)으로 특징을 보정한다 (features.SensorBuffer.links_hop).
  창 내내 한 채널만 들었으면 고정과 같은 계산(feat-v1)을 쓰고 observed_sec는 비운다.
  어느 ESP가 언제 어느 채널로 갈지는 planner.Planner가 정한다 (hop: 모두 같이 / plan: 역할을 나눔).

시계는 두 가지를 쓴다.
- mono: Pi의 단조 시계(초). ESP 시각과 맞출 때 쓴다 (시계가 NTP로 바뀌어도 흔들리지 않게).
- wall: 서버로 보내는 시각 (시간대 포함). 재생할 때는 기록의 PC 시각을 쓴다.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import uuid4

from rafi.common.messages import (
    RfLink,
    RfLinks,
    RfLinksMessage,
    RfSensorStatus,
    RfStatus,
    RfStatusMessage,
)
from rafi.rf.collector import FEATURE_VERSION, FEATURE_VERSION_HOP
from rafi.rf.collector.config import CollectorConfig
from rafi.rf.collector.features import LinkFeatures, SensorBuffer
from rafi.rf.collector.lines import parse_info
from rafi.rf.collector.privacy import Pseudonymizer, mac_type

SCHEMA = "1.1"
KEEP_EXTRA_SEC = 5.0  # 창보다 이만큼 더 들고 있는다
SINCE_GAP_SEC = 10.0  # 링크가 이보다 오래 안 보이면 송신 시작 시각을 새로 센다
ALIVE_SEC = 5.0  # 이 안에 줄이 왔으면 연결된 것으로 본다
LATE_EVENT_SEC = 0.5  # 채널을 옮긴 뒤 이 안에 오는 이전 채널 이벤트는 늦게 출력된 것으로 본다
ESP_ERROR_SEC = 60.0  # ESP가 보낸 오류('# ERR')를 상태 보고에 띄워 두는 시간
RESTART_NOTE = "기록 다시 시작 (연결·재부팅·채널 변경)"  # 분석 도구가 이 문구로 측정 빠짐을 센다
STARTUP_SEC = 5.0  # ESP의 첫 줄 뒤 이 시간 안의 다시 시작(처음 연결, 시작 채널 맞추기)은 알리지 않는다


@dataclass
class _Sensor:
    name: str
    buffer: SensorBuffer
    channel: int | None = None
    fw: str | None = None
    esp_mac: str | None = None
    last_line: float | None = None  # mono
    started: float | None = None  # 버퍼를 비운 뒤 첫 이벤트의 ESP 시각
    since: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)
    # ---- 순회 방식에서만 쓴다
    buffers: dict[int, SensorBuffer] = field(default_factory=dict)  # 채널 → 기록
    dwells: list[list] = field(default_factory=list)  # [채널, 시작, 끝 또는 None] (ESP 시각)
    # 첫 이벤트 전에 받은 채널 변경 [(채널, mono)]. 조용한 채널만 도는 ESP도 '듣고 있던 시간'을 잃지 않게
    # 첫 이벤트가 오면 ESP 시각으로 바꿔 체류 구간을 만든다
    pre: list[tuple[int, float]] = field(default_factory=list)
    first_mono: float | None = None  # 연결(또는 재부팅) 뒤 첫 줄을 받은 Pi 시각
    latest: float | None = None  # ESP 전체에서 마지막 이벤트의 ESP 시각
    latest_pc: float | None = None
    lines: int = 0
    drops: int = 0
    # ---- 상태 보고
    cc: str | None = None  # ESP 국가 코드 ('# ID ... cc=KR', 펌웨어 v3부터)
    error: str | None = None  # ESP가 보낸 마지막 오류
    error_at: float | None = None  # mono
    restarted: bool = False  # 지난 상태 보고 뒤 기록을 처음부터 다시 시작함 (재연결·재부팅·고정 채널 변경)
    # ---- 진단 (순회·역할 나눔에서 ESP 단위로 센다. 고정 방식은 SensorBuffer가 센다)
    bad: int = 0  # 채널 칸이 깨진 이벤트 줄
    esp_events: int = 0  # S 줄 합: ESP 링에 넣은 이벤트
    esp_drops: int = 0  # S 줄 합: ESP 링에서 버린 이벤트
    s_lines: int = 0
    offset_best: float | None = None  # ESP 시각 − 받은 Pi 시각의 최댓값
    offset_last: float | None = None
    first_line: float | None = None  # 이 ESP에서 처음 줄을 받은 시각 (시작 직후의 다시 시작은 알리지 않으려고)

    def now(self, pc_now: float) -> float | None:
        if self.latest is None:
            return None
        return self.latest + max(0.0, pc_now - self.latest_pc)


class Collector:
    def __init__(
        self,
        config: CollectorConfig,
        pseudonymizer: Pseudonymizer,
        connected: Callable[[str], bool] | None = None,
        system: Callable[[], dict] | None = None,
    ) -> None:
        self.config = config
        self.pseudo = pseudonymizer
        keep = config.window_sec + KEEP_EXTRA_SEC
        self.keep = keep
        self.hop = config.hop
        self.multi = config.hop is not None or config.plan is not None  # 채널별 기록을 쓰는 방식
        self.min_observed = (config.hop or config.plan).min_observed_sec if self.multi else 0.0
        self.planner = None  # run에서 붙인다 (상태 보고에 역할·따라가기를 넣는다)
        first = config.hop.channels[0] if config.hop else None
        self.sensors = {
            name: _Sensor(name, SensorBuffer(keep), first or cfg.channel) for name, cfg in config.sensors.items()
        }
        self._connected = connected  # 시리얼 포트가 열려 있는지 (재생이면 None)
        self._system = system or (lambda: {})
        self.ticks = 0

    # ---------- 줄

    def handle_line(self, sensor: str, line: str, mono: float) -> None:
        s = self.sensors[sensor]
        s.last_line = mono
        if s.first_line is None:
            s.first_line = mono
        if line.startswith("# ERR"):
            s.error, s.error_at = line[2:].strip(), mono
            return
        if self.multi:
            self._handle_hop(s, line, mono)
            return
        if line == "# RECONNECT":
            self._restart(s, mono)
            return
        info = s.buffer.feed(line, mono)
        if info is None:
            if s.started is None and s.buffer.latest is not None:
                s.started = s.buffer.latest
            return
        if info.kind == "BOOT":  # ESP가 다시 켜졌다: 시각이 0부터 다시 시작한다
            s.fw = info.values.get("fw") or s.fw
            self._restart(s, mono)
        elif info.kind == "CH":
            channel = int(info.values["channel"])
            if channel != s.channel:
                s.channel = channel
                self._restart(s, mono)
        elif info.kind == "ID":
            self._id(s, info.values)
            if info.values.get("ch", "").isdigit():
                s.channel = int(info.values["ch"])

    def _id(self, s: _Sensor, values: dict[str, str]) -> None:
        s.esp_mac = values.get("mac") or s.esp_mac
        s.fw = values.get("fw") or s.fw
        s.cc = values.get("cc") or s.cc

    def _restart(self, s: _Sensor, mono: float) -> None:
        # 다음 30초 동안은 이 ESP의 링크가 없다 (창을 다시 채우는 중). 분석에서 측정 빠짐으로 센다.
        # 처음 연결된 직후(시작 채널로 맞추는 것 포함)는 잃은 기록이 없으므로 알리지 않는다
        if s.first_line is not None and mono - s.first_line > STARTUP_SEC:
            s.restarted = True
        s.buffer.restart()
        s.started = None
        s.since.clear()
        s.buffers.clear()
        s.dwells.clear()
        s.pre.clear()
        s.first_mono = None
        s.latest = s.latest_pc = None
        # ESP가 재부팅하면 ESP 시각이 0부터 다시 간다. 이전 시각 차를 남겨 두면 진단의 '지연'이
        # 재부팅 전 가동 시간만큼(11/29 S1: 636초) 계속 나온다. 창 계산에는 쓰지 않는 값이다
        s.offset_best = s.offset_last = None

    # ---------- 순회 방식

    def _handle_hop(self, s: _Sensor, line: str, mono: float) -> None:
        if line == "# RECONNECT":
            self._restart(s, mono)
            return
        if not line:
            return
        s.lines += 1
        if s.first_mono is None:
            s.first_mono = mono
        if line[0] == "#":
            info = parse_info(line)
            if info.kind == "BOOT":
                s.fw = info.values.get("fw") or s.fw
                self._restart(s, mono)
                s.first_mono = mono
            elif info.kind == "CH":
                channel = int(info.values["channel"])
                if s.latest is None:
                    s.channel = channel
                    s.pre.append((channel, mono))
                else:
                    self._switch(s, channel, s.now(mono))
            elif info.kind == "ID":
                self._id(s, info.values)
                ch = info.values.get("ch", "")
                if s.latest is None and not s.pre and ch.isdigit():
                    s.channel = int(ch)
                    s.pre.append((int(ch), mono))
            return
        parts = line.split(",", 5)
        if parts[0] == "S":
            if len(parts) >= 5 and parts[3].isdigit() and parts[4].isdigit():
                s.drops += int(parts[4])
                s.esp_events += int(parts[3])
                s.esp_drops += int(parts[4])
                s.s_lines += 1
            return
        if parts[0] not in ("B", "D", "K"):
            return  # X, A 등은 특징에 쓰지 않는다
        try:
            channel = int(parts[2])
        except (IndexError, ValueError):
            s.bad += 1
            return
        if not 1 <= channel <= 13:  # 깨진 줄: 없는 채널로 체류 구간이 바뀌지 않게
            s.bad += 1
            return
        buf = s.buffers.get(channel)
        if buf is None:
            buf = s.buffers[channel] = SensorBuffer(self.keep)
        before = buf.latest
        buf.feed(line, mono)
        if buf.latest is None or buf.latest == before:
            return
        t = buf.latest
        if s.latest is None or t > s.latest:
            s.latest, s.latest_pc = t, mono
        off = t - mono
        s.offset_last = off
        if s.offset_best is None or off > s.offset_best:
            s.offset_best = off
        if s.started is None:
            # 첫 이벤트: ESP 시각과 Pi 시각의 차이를 알게 됐다. 이벤트가 없던 동안도 들은 시간으로 넣는다
            # (안 그러면 조용한 채널에 카메라가 켜졌을 때 창 30초를 처음부터 다시 기다린다)
            offset = t - mono
            s.started = min(t, s.first_mono + offset) if s.first_mono is not None else t
            for ch, m in s.pre:
                self._switch(s, ch, min(m + offset, t))
            s.pre.clear()
        if not s.dwells or s.dwells[-1][2] is not None:
            self._switch(s, channel, t)  # 기록 시작 등: 이 이벤트부터 이 채널을 듣는 것으로 본다
        elif s.dwells[-1][0] != channel and t > s.dwells[-1][1] + LATE_EVENT_SEC:
            # 채널 변경 줄을 놓쳤다. 옮긴 직후에 오는 이전 채널 이벤트(ESP 버퍼에 남아 있던 것)는 여기 오지 않는다
            self._switch(s, channel, t)

    def _switch(self, s: _Sensor, channel: int, t: float | None) -> None:
        """ESP가 channel로 옮겼다. t는 옮긴 시각(ESP 시각). 모르면 채널만 적어 둔다."""
        s.channel = channel
        if t is None:
            return
        if s.dwells and s.dwells[-1][2] is None:
            if s.dwells[-1][0] == channel:
                return
            s.dwells[-1][2] = t
        s.dwells.append([channel, t, None])
        buf = s.buffers.get(channel)
        if buf is not None:
            buf.ba_state.clear()  # 돌아왔다: 비운 동안 보낸 패킷이 몰려 세지지 않게 순번을 새로 센다

    def _intervals(self, s: _Sensor, channel: int, a: float, b: float) -> list[tuple[float, float]]:
        out = []
        for ch, start, end in s.dwells:
            if ch != channel:
                continue
            lo, hi = max(start, a), min(end if end is not None else b, b)
            if hi > lo:
                out.append((lo, hi))
        return out

    def _hop_features(self, s: _Sensor, t_end: float) -> list[tuple[int, LinkFeatures]]:
        cfg = self.config
        a = t_end - cfg.window_sec
        out = []
        for channel, buf in s.buffers.items():
            buf.trim(s.latest)
            intervals = self._intervals(s, channel, a, t_end)
            if sum(e - b for b, e in intervals) < self.min_observed:
                continue
            if len(intervals) == 1 and intervals[0][0] <= a and intervals[0][1] >= t_end:
                # 창 내내 이 채널만 들었다 (고정·따라가기 중): 보정할 것이 없으므로 고정과 같은 계산
                out += [(channel, f) for f in buf.links(t_end, cfg.window_sec, cfg.min_rate, self.pseudo.keep)]
            else:
                out += [(channel, f) for f in buf.links_hop(t_end, cfg.window_sec, cfg.min_rate, intervals, self.pseudo.keep)]
        keep_from = a - KEEP_EXTRA_SEC
        s.dwells = [d for d in s.dwells if d[2] is None or d[2] >= keep_from]
        return out

    # ---------- 진단 (diag.py가 쓴다)

    def sensor_mode(self, s: _Sensor) -> str:
        if self.planner is not None:
            return self.planner.mode(s.name, time.monotonic())
        return "hop" if self.hop is not None and len(self.hop.channels) > 1 else "fixed"

    def sensor_lag(self, s: _Sensor) -> float | None:
        """Pi가 ESP 줄을 가장 빨리 받았을 때보다 지금 몇 초 늦게 받고 있나."""
        if self.multi:
            if s.offset_best is None or s.offset_last is None:
                return None
            return s.offset_best - s.offset_last
        return s.buffer.lag()

    def window_ready(self, s: _Sensor, mono: float) -> tuple[bool, float | None]:
        """links_message와 같은 기준: ESP 시각으로 창 길이만큼 기록이 찼나."""
        cfg = self.config
        t_end = s.now(mono - cfg.latency_sec) if self.multi else s.buffer.now(mono - cfg.latency_sec)
        ready = t_end is not None and s.started is not None and t_end - s.started >= cfg.window_sec
        return ready, t_end

    def has_events(self, s: _Sensor, mac: str, a: float, b: float) -> bool:
        """창 [a, b)에 이 기기가 보내거나 받은 BlockAck·데이터가 있나."""
        bufs = s.buffers.values() if self.multi else [s.buffer]
        return any(buf.has_events(mac, a, b) for buf in bufs)

    # ---------- rf.links

    def links_message(self, mono: float, wall: datetime) -> RfLinksMessage:
        cfg = self.config
        end_wall = wall - timedelta(seconds=cfg.latency_sec)
        day = end_wall.astimezone().date()
        per_sensor: dict[str, list[RfLink]] = {}
        for s in self.sensors.values():
            links = per_sensor.setdefault(s.name, [])
            if self.multi:
                t_end = s.now(mono - cfg.latency_sec)
            else:
                t_end = s.buffer.now(mono - cfg.latency_sec)
            if t_end is None or s.started is None or t_end - s.started < cfg.window_sec:
                continue  # 창이 다 차기 전에는 보내지 않는다 (덜 찬 창은 송신량·지속성이 낮게 나온다)
            if self.multi:
                found = self._hop_features(s, t_end)
            else:
                s.buffer.trim()
                channel = s.buffer.channel or s.channel
                if channel is None:
                    continue
                found = [(channel, f) for f in s.buffer.links(t_end, cfg.window_sec, cfg.min_rate, self.pseudo.keep)]
            for channel, f in found:
                if not self.pseudo.keep(f.snd, f.rcv):
                    continue
                key = (f.snd, f.rcv)
                since, last = s.since.get(key, (f.first_active, t_end))
                if t_end - last > SINCE_GAP_SEC:
                    since = f.first_active
                s.since[key] = (since, t_end)
                links.append(
                    RfLink(
                        sensor=s.name,
                        channel=channel,
                        tx=self.pseudo.alias(f.snd, day),
                        rx=self.pseudo.alias(f.rcv, day),
                        tx_is_ap=f.tx_is_ap,
                        src=f.src,
                        rate=round(f.rate, 4),
                        rev_rate=round(f.rev_rate, 4),
                        peak_hz=_round(f.peak_hz),
                        peak_strength=_round(f.peak_strength),
                        pkts_per_ba=_round(f.pkts_per_ba),
                        floor3=_round(f.floor3),
                        rssi_tx=f.rssi_tx,
                        rssi_n=f.rssi_n,
                        addr=mac_type(f.snd),
                        oui=self.pseudo.oui(f.snd),
                        label=self.pseudo.label(f.snd),
                        active_since=end_wall - timedelta(seconds=t_end - since),
                        observed_sec=None if f.observed_sec is None else round(f.observed_sec, 3),
                    )
                )
            for key in [k for k, (_, last) in s.since.items() if t_end - last > SINCE_GAP_SEC]:
                del s.since[key]
        links = _pick(per_sensor, cfg.max_links)
        self.ticks += 1
        return RfLinksMessage(
            schema_version=SCHEMA,
            type="rf.links",
            message_id=uuid4(),
            device_id=cfg.device_id,
            sent_at=wall,
            payload=RfLinks(
                window_end=end_wall,
                window_sec=cfg.window_sec,
                step_sec=cfg.step_sec,
                feature_version=FEATURE_VERSION_HOP if self.multi else FEATURE_VERSION,
                links=links,
            ),
        )

    # ---------- rf.status

    def status_message(self, mono: float, wall: datetime, elapsed: float, queue: int | None) -> RfStatusMessage:
        sensors, down, problems = [], [], []
        planner = self.planner
        for s in self.sensors.values():
            cfg = self.config.sensors[s.name]
            alive = s.last_line is not None and mono - s.last_line < ALIVE_SEC
            if self._connected is not None:
                alive = alive and self._connected(s.name)
            if not alive:
                down.append(s.name)
            multi = self.multi
            lines = s.lines if multi else s.buffer.lines
            error = self._sensor_error(s, mono)
            if error:
                problems.append(f"{s.name}: {error}")
            if planner is not None:
                mode = planner.mode(s.name, mono)
            else:
                mode = "hop" if self.hop is not None and len(self.hop.channels) > 1 else "fixed"
            sensors.append(
                RfSensorStatus(
                    sensor=s.name,
                    connected=alive,
                    channel=s.channel if multi else (s.buffer.channel or s.channel),
                    mode=mode,
                    role=cfg.role,
                    channels=cfg.channels,
                    lines_per_s=round(lines / elapsed, 1) if elapsed > 0 else 0,
                    buffer_drops=s.drops if multi else s.buffer.drops,
                    fw=s.fw,
                    error=error[:200] if error else None,
                )
            )
            s.buffer.lines = s.buffer.drops = s.lines = s.drops = 0
        errors = []
        if down:
            errors.append(f"ESP 끊김: {', '.join(down)}")
        errors += problems
        uncovered = self.config.uncovered_channels()
        plan = self.config.plan
        if uncovered and plan is not None and plan.warn_uncovered:  # 최종 배치는 1~13을 모두 덮어야 한다
            errors.append("감시하지 않는 채널: " + ", ".join(map(str, uncovered)))
        if self.pseudo.only_registered and not self.config.registered:
            errors.append("only_registered인데 registered가 비어 있어 링크를 보내지 않음")
        system = self._system()
        errors += system_problems(system)
        return RfStatusMessage(
            schema_version=SCHEMA,
            type="rf.status",
            message_id=uuid4(),
            device_id=self.config.device_id,
            sent_at=wall,
            payload=RfStatus(
                sensor_ok=len(down) < len(self.sensors),  # 한 대라도 받고 있으면 동작 중
                dropped_frames=sum(x.buffer_drops for x in sensors),
                error="; ".join(errors) or None,
                sensors=sensors,
                throttled=system.get("throttled"),
                clock_synced=system.get("clock_synced"),
                queue=queue,
                follow=planner.follow_view() if planner is not None else None,
                uncovered=uncovered,
            ),
        )

    def _sensor_error(self, s: _Sensor, mono: float) -> str | None:
        """ESP 하나의 문제. 설정과 다른 ESP가 꽂혔거나, 채널 변경이 실패했거나, 12·13번을 못 듣는 펌웨어."""
        cfg = self.config.sensors[s.name]
        out = []
        if cfg.mac and s.esp_mac and s.esp_mac != cfg.mac:
            out.append(f"설정과 다른 ESP (…{s.esp_mac[-5:]}, 설정 …{cfg.mac[-5:]})")
        if s.error and s.error_at is not None and mono - s.error_at < ESP_ERROR_SEC:
            out.append(f"ESP 오류 {s.error}")
        if s.restarted:
            out.append(RESTART_NOTE)
            s.restarted = False
        if self.planner is not None:  # 순회·역할 나눔: ESP가 목표 채널로 옮겼다고 알려 오지 않음 (펌웨어가 # ERR를 못 보낸 경우까지)
            target = self.planner.stuck(s.name, mono)
            if target is not None and s.channel != target:
                out.append(f"채널 변경 안 됨 (목표 ch{target}, 지금 ch{s.channel or '?'})")
        elif cfg.channel and s.channel and s.channel != cfg.channel and s.last_line is not None:
            out.append(f"채널이 설정과 다름 (설정 ch{cfg.channel}, 지금 ch{s.channel})")
        wants = set(cfg.channels) | ({cfg.channel} if cfg.channel else set())
        if self.hop is not None:
            wants |= set(self.hop.channels)
        if self.config.plan is not None and cfg.role == "rssi":
            wants |= set(range(1, 14))  # 어느 채널로든 따라갈 수 있다
        if s.fw is not None and max(wants, default=0) >= 12 and (s.cc or "") != "KR":
            out.append(f"12·13번을 못 들을 수 있음 (fw={s.fw}, 국가 코드 {s.cc or '모름'}) → 펌웨어 v3")
        return "; ".join(out) or None


def throttled_problems(value: str | None) -> list[str]:
    """vcgencmd get_throttled 값의 뜻. 0번 비트 = 지금 전압 부족, 16번 = 부팅 뒤 전압 부족이 있었음,
    2번 = 지금 성능 제한, 18번 = 성능 제한이 있었음."""
    if not value:
        return []
    try:
        bits = int(value, 16)
    except ValueError:
        return []
    out = []
    if bits & 0x1:
        out.append(f"전원 부족 지금 (throttled={value})")
    elif bits & 0x10000:
        out.append(f"전원 부족 이력 (부팅 뒤, throttled={value})")
    if bits & 0x4:
        out.append("성능 제한 중 (전원·온도)")
    return out


def system_problems(system: dict) -> list[str]:
    """Pi 상태 중 대시보드 장비 카드에 띄울 것: 전원 부족, 시계 동기."""
    out = throttled_problems(system.get("throttled"))
    if system.get("clock_synced") is False:
        offset = system.get("clock_offset")
        if system.get("clock_applied") and offset is not None:
            out.append(f"Pi 시계가 NTP로 안 맞춰져 서버 시계로 고쳐 보냄 (차이 {offset:+.0f}초)")
        else:
            out.append("Pi 시계가 NTP로 안 맞춰짐 (시각이 틀릴 수 있음)")
    return out


def _pick(per_sensor: dict[str, list[RfLink]], limit: int) -> list[RfLink]:
    """ESP마다 송신량 큰 순으로 하나씩 번갈아 고른다. 한 ESP에 링크가 많아도 다른 ESP의 링크가 빠지지 않게."""
    queues = [sorted(links, key=lambda link: -link.rate) for links in per_sensor.values()]
    out: list[RfLink] = []
    depth = 0
    while len(out) < limit and any(depth < len(q) for q in queues):
        for q in queues:
            if depth < len(q) and len(out) < limit:
                out.append(q[depth])
        depth += 1
    out.sort(key=lambda link: -link.rate)
    return out


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 4)
