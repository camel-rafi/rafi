"""어느 ESP가 언제 어느 채널을 들을지 정한다 (설정의 hop 또는 plan).

hop: 모든 ESP가 같은 순서로 함께 돈다 (실험 1a·2용 예전 방식).
plan: ESP마다 역할을 나눈다 (최종 배치).
  scan  기준 칸에 여러 대. 각자 채널 묶음(channels)을 dwell_sec마다 돈다. 1~13을 나눠 맡는다.
  rssi  다른 칸마다 한 대. 평소에는 channel(보통 건물 공유기 채널)에 머문다.
        ESP가 적을 때(예: 5대로 칸 4개)는 rssi에 channels를 주어 평소에는 그 묶음을 돌며 감시하게 한다.
        그러면 어느 채널(건물 공유기 채널 포함)에서든 관문을 넘으면 rssi 모두가 그 채널로 모인다.
  따라가기: 어느 ESP의 링크가 관문 3개를 넘으면(Pi에서 같은 ws 점수표로 계산) rssi ESP를 모두 그 채널로
            옮기고, 그 채널을 찾은 scan ESP를 pin_owner_sec 동안 그 채널에 붙잡아 둔다. 모든 칸의 ESP가 같은
            시간에 같은 채널을 들어야 칸마다 RSSI를 공정하게 비교할 수 있기 때문이다.
            따라간 채널에서 release_sec 동안 그런 링크가 없으면 평소 채널로 돌아간다.
            따라가 있는 동안 다른 채널에서 후보(cut 이상)가 나오고 지금 채널은 후보가 아니면 그쪽으로 옮긴다.

판단(점수·경보·칸)은 서버가 한다. 여기서 매기는 점수는 들을 채널을 고르는 데만 쓴다.
시각은 모두 Pi 단조 시계(초)다.
"""

from dataclasses import dataclass
from datetime import datetime

from rafi.common.messages import RfFollow, RfLinksMessage
from rafi.rf.collector.config import CollectorConfig
from rafi.rf.ws import DEFAULT_PARAMS, WsParams, load_ws_params, score_link

RESEND_SEC = 1.0  # ESP가 알려 온 채널이 목표와 다르면 이 간격으로 다시 보낸다 (재부팅·재연결 뒤)
STUCK_SEC = 3.0  # 목표 채널을 보낸 뒤 이 시간 안에 ESP가 그 채널을 알려 오지 않으면 '채널 변경 안 됨'


@dataclass
class FollowState:
    channel: int
    since: float
    since_wall: datetime
    last_hit: float
    owner: str | None
    pin_until: float


class Planner:
    def __init__(self, config: CollectorConfig, params: WsParams | None = None, start: float = 0.0) -> None:
        if config.hop is None and config.plan is None:
            raise ValueError("Planner는 hop이나 plan 설정이 있을 때만 쓴다")
        self.config = config
        self.hop = config.hop
        self.plan = config.plan
        self.dwell = config.hop.dwell_sec if config.hop else config.plan.dwell_sec
        self.start = start
        if params is None and self.plan is not None and self.plan.follow.ws:
            params = load_ws_params(self.plan.follow.ws)
        self.params = params or DEFAULT_PARAMS
        self.follow: FollowState | None = None
        self.sent: dict[str, tuple[int, float]] = {}  # ESP → (마지막으로 보낸 채널, 보낸 시각)
        # ESP → 목표 채널을 보냈는데 아직 그 채널이라고 알려 오지 않은 첫 시각. 목표가 2초마다 바뀌어도
        # 처음 시각을 유지해야 멈춘 ESP를 알아챈다. ESP가 목표 채널을 알려 오면 지운다
        self.pending: dict[str, float] = {}
        self.rssi = [n for n, s in config.sensors.items() if self.plan is not None and s.role == "rssi"]
        # rssi가 모두 평소 채널에 머물면 그 채널은 이미 모두 듣고 있어 따라갈 필요가 없다.
        # 하나라도 평소에 묶음을 돌면 어느 채널이든 따라간다
        rssi_cfg = [config.sensors[n] for n in self.rssi]
        self.homes = set() if any(s.channels for s in rssi_cfg) else {s.channel for s in rssi_cfg}

    # ---------- 채널 정하기

    def cycle(self, now: float) -> int:
        return max(0, int((now - self.start) // self.dwell))

    def next_boundary(self, now: float) -> float:
        return self.start + (self.cycle(now) + 1) * self.dwell

    def desired(self, name: str, now: float) -> int | None:
        if self.hop is not None:
            return self.hop.channels[self.cycle(now) % len(self.hop.channels)]
        cfg = self.config.sensors[name]
        f = self.follow
        if cfg.role == "scan":
            if f is not None and f.owner == name and now < f.pin_until:
                return f.channel
            return cfg.channels[self.cycle(now) % len(cfg.channels)]
        if f is not None:
            return f.channel
        if cfg.channels:  # 평소에 묶음을 도는 rssi
            return cfg.channels[self.cycle(now) % len(cfg.channels)]
        return cfg.channel

    def mode(self, name: str, now: float) -> str:
        if self.hop is not None:
            return "hop" if len(self.hop.channels) > 1 else "fixed"
        cfg = self.config.sensors[name]
        f = self.follow
        if cfg.role == "scan":
            if f is not None and f.owner == name and now < f.pin_until:
                return "follow"
            return "hop" if len(cfg.channels) > 1 else "fixed"
        if f is not None:
            return "follow"
        return "hop" if len(cfg.channels) > 1 else "fixed"

    def commands(self, now: float, reported: dict[str, int | None] | None = None) -> list[tuple[str, int]]:
        """지금 보낼 채널 명령 [(ESP, 채널)]. 목표가 바뀐 ESP, 그리고 알려 온 채널이 목표와 다른 ESP."""
        reported = reported or {}
        out = []
        for name in self.config.sensors:
            want = self.desired(name, now)
            if want is None:
                continue
            if reported.get(name) == want:
                self.pending.pop(name, None)
            last = self.sent.get(name)
            if last is None or last[0] != want:
                out.append((name, want))
                if reported.get(name) != want:
                    self.pending.setdefault(name, now)
            elif reported.get(name) not in (None, want) and now - last[1] >= RESEND_SEC:
                out.append((name, want))
            else:
                continue
            self.sent[name] = (want, now)
        return out

    def forget(self, name: str) -> None:
        """ESP가 다시 연결됐다(또는 아직 연결 전). 다음 commands()에서 목표 채널을 다시 보낸다."""
        self.sent.pop(name, None)
        self.pending.pop(name, None)  # 끊긴 동안은 'ESP 끊김'으로 알린다

    def stuck(self, name: str, now: float) -> int | None:
        """목표 채널을 STUCK_SEC 넘게 따르지 않는 ESP의 목표 채널 (멀쩡하면 None)."""
        since = self.pending.get(name)
        if since is None or now - since < STUCK_SEC:
            return None
        return self.desired(name, now)

    # ---------- 따라가기

    def observe(self, message: RfLinksMessage, now: float) -> list[str]:
        """이번 틱의 링크를 보고 따라갈 채널을 고친다. 바뀐 내용을 사람이 읽을 줄로 돌려준다."""
        plan = self.plan
        if plan is None or not plan.follow.enabled or not self.rssi:
            return []
        rule = plan.follow
        hits: dict[int, tuple[float, str]] = {}  # 채널 → (최고 점수, 들은 ESP)
        for link in message.payload.links:
            result = score_link(link, self.params)
            if not result.passed or result.points < rule.min_points:
                continue
            best = hits.get(link.channel)
            if best is None or result.points > best[0]:
                hits[link.channel] = (result.points, link.sensor)

        log = []
        f = self.follow
        if f is not None:
            if f.channel in hits:
                f.last_hit = now
            elif now - f.last_hit >= rule.release_sec:
                what = "관문을 넘는 링크" if rule.min_points <= 0 else f"관문을 넘고 {rule.min_points:g}점 이상인 링크"
                log.append(f"[따라가기 끝] ch{f.channel}: {rule.release_sec:g}초 동안 {what} 없음 → 평소 채널")
                self.follow = f = None
        here = hits[f.channel][0] if f is not None and f.channel in hits else 0.0
        others = [
            (points, ch, sensor)
            for ch, (points, sensor) in hits.items()
            if (f is None or ch != f.channel) and self.homes != {ch}  # rssi ESP가 이미 모두 듣는 채널은 옮길 필요 없다
        ]
        if not others:
            return log
        points, ch, sensor = max(others)
        if f is not None and not (points >= self.params.cut and here < self.params.cut):
            return log  # 지금 채널을 계속 본다 (다른 채널이 후보이고 지금 채널이 후보가 아닐 때만 옮긴다)
        owner = self._owner(ch, sensor)
        if f is not None:
            log.append(f"[따라가기 옮김] ch{f.channel} → ch{ch}: ch{ch}가 후보 ({points:g}점)")
        else:
            log.append(f"[따라가기 시작] ch{ch} ({sensor}, {points:g}점) · rssi ESP {len(self.rssi)}대 이동"
                       + (f" · {owner}를 {rule.pin_owner_sec:g}초 고정" if owner else ""))
        self.follow = FollowState(ch, now, message.sent_at, now, owner, now + rule.pin_owner_sec)
        return log

    def _owner(self, channel: int, sensor: str) -> str | None:
        """그 채널을 맡은 scan ESP. 링크를 들은 ESP가 scan이면 그것, 아니면 묶음에 그 채널이 있는 첫 ESP."""
        sensors = self.config.sensors
        if sensors[sensor].role == "scan" and channel in sensors[sensor].channels:
            return sensor
        return next((n for n, s in sensors.items() if s.role == "scan" and channel in s.channels), None)

    def follow_view(self) -> RfFollow | None:
        f = self.follow
        if f is None:
            return None
        return RfFollow(channel=f.channel, since=f.since_wall, owner=f.owner)
