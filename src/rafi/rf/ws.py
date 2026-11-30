"""RF 가중 점수표 (WS). Pi가 보낸 링크 특징(rf.links)에 점수를 매긴다.

점수표 값은 코드가 아니라 설정 파일(config/rf_ws.yaml)에 둔다. 조정할 때는 파일만 바꾸고
서버를 재시작한다. 값을 하나라도 바꾸면 version도 바꿔야 한다 (ws-v1 그대로 두면 서버가 시작하지 않는다).
version은 판단의 method로 저장되므로, 저장된 경보가 어느 점수표로 나왔는지 나중에 구분할 수 있다.

ws-v1 (2026-11-24 확정, R1·R2 결과로 정함)
  관문 (하나라도 못 넘으면 0점): 송신량 ≥20 pps, 피크 8~32 Hz, 방향 비 ≥1.5
  점수 (5.5점 만점, 4.0점 이상이면 후보, score = 점수 ÷ 만점):
    주기성(박자 세기) ≥100 → 2점, ≥300 → 3점. 피크가 비콘 배수 ±0.1 Hz면 0점
    집적도(BlockAck당 새 패킷) ≤6 → 2점. BlockAck로 센 링크만
    지속성(3초 바닥 비율) ≥0.5 → 0.5점
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import Field, NonNegativeFloat, PositiveFloat, PositiveInt, model_validator

from rafi.common.messages import Model, RfLink

BASE_VERSION = "ws-v1"


class BeatLevel(Model):
    min_strength: PositiveFloat
    points: PositiveFloat


class Gates(Model):
    min_rate: NonNegativeFloat = 20.0  # 송신량 (pps)
    band_hz: tuple[float, float] = (8.0, 32.0)  # 피크가 이 범위 안 (양 끝 포함)
    min_ratio: NonNegativeFloat = 1.5  # 방향 비 = rate ÷ max(rev_rate, rev_floor)
    rev_floor: PositiveFloat = 0.5  # 반대 방향이 거의 없을 때 나눗셈 하한
    skip_ap_tx: bool = False  # True면 공유기가 보낸 링크는 점수를 매기지 않는다

    @model_validator(mode="after")
    def check_band(self) -> Self:
        if self.band_hz[0] >= self.band_hz[1]:
            raise ValueError("band_hz는 [낮은 값, 높은 값] 순서여야 합니다")
        return self


class Beat(Model):
    levels: list[BeatLevel] = Field(
        default=[BeatLevel(min_strength=100, points=2), BeatLevel(min_strength=300, points=3)],
        min_length=1,
    )
    beacon_hz: PositiveFloat = 1 / 0.1024  # 비콘 100 TU = 102.4 ms
    beacon_harmonics: list[PositiveInt] = [1, 2, 3]
    beacon_tol_hz: NonNegativeFloat = 0.1


class PacketsPerBa(Model):
    max: PositiveFloat = 6.0
    points: NonNegativeFloat = 2.0
    sources: list[Literal["ba", "data"]] = ["ba"]  # BlockAck를 놓치면 값이 커지기만 하므로 ba만 믿는다


class Floor(Model):
    min: NonNegativeFloat = 0.5
    points: NonNegativeFloat = 0.5


class EventRule(Model):
    """후보 틱을 사건으로 묶는 규칙. 점수가 아니라 경보가 켜지고 꺼지는 방식을 정한다."""

    on_ticks: PositiveInt = 2  # 후보가 이만큼 연속이면 사건 시작
    off_ticks: PositiveInt = 3  # 후보 아님이 이만큼 연속이면 사건 끝
    update_sec: PositiveFloat = 10.0  # 사건이 이어지는 동안 갱신을 보내는 최소 간격
    stale_sec: PositiveFloat = 10.0  # rf.links가 이만큼 끊겼다가 오면 이전 사건을 잇지 않는다


class WsParams(Model):
    version: str = Field(default=BASE_VERSION, min_length=1, max_length=40)
    gates: Gates = Gates()
    beat: Beat = Beat()
    pkts_per_ba: PacketsPerBa = PacketsPerBa()
    floor: Floor = Floor()
    cut: PositiveFloat = 4.0  # 이 점수 이상이면 후보
    event: EventRule = EventRule()

    @property
    def max_points(self) -> float:
        """만점. 점수 항목에서 계산하므로 따로 적지 않는다 (ws-v1: 3 + 2 + 0.5 = 5.5)."""
        return max(level.points for level in self.beat.levels) + self.pkts_per_ba.points + self.floor.points

    @model_validator(mode="after")
    def check_cut(self) -> Self:
        if self.cut > self.max_points:
            raise ValueError(f"cut {self.cut:g}가 만점 {self.max_points:g}보다 큽니다")
        return self

    def values(self) -> dict:
        """version을 뺀 값 전체. 같은 version에 다른 값이 들어갔는지 비교할 때 쓴다."""
        return self.model_dump(mode="json", exclude={"version"})


DEFAULT_PARAMS = WsParams()


def load_ws_params(path: str | Path) -> WsParams:
    with open(path, encoding="utf-8") as f:
        params = WsParams.model_validate(yaml.safe_load(f) or {})
    if params.version == BASE_VERSION and params.values() != DEFAULT_PARAMS.values():
        raise ValueError(
            f"{path}: 값이 {BASE_VERSION}과 다릅니다. 값을 바꾸면 version도 바꾸세요 (예: ws-v2-try1)"
        )
    return params


@dataclass(frozen=True)
class WsResult:
    points: float
    score: float  # 0~1. points ÷ 만점
    candidate: bool
    reasons: list[str]
    ratio: float
    passed: bool = True  # 관문 3개를 모두 넘었는지 (Pi가 따라갈 채널을 고를 때 쓴다)


def ratio_of(link: RfLink, params: WsParams) -> float:
    return link.rate / max(link.rev_rate, params.gates.rev_floor)


def near_beacon(hz: float, params: WsParams) -> bool:
    beat = params.beat
    return any(abs(hz - k * beat.beacon_hz) <= beat.beacon_tol_hz for k in beat.beacon_harmonics)


def score_link(link: RfLink, params: WsParams = DEFAULT_PARAMS) -> WsResult:
    """링크 하나의 점수. 키트 scamf_like.ws_score(ws-v1)와 같은 순서로 계산한다."""
    g = params.gates
    ratio = ratio_of(link, params)

    def fail(reason: str) -> WsResult:
        return WsResult(0.0, 0.0, False, [f"관문 탈락: {reason}"], ratio, passed=False)

    if g.skip_ap_tx and link.tx_is_ap:
        return fail("공유기가 보낸 링크")
    if link.rate < g.min_rate:
        return fail(f"송신량 {link.rate:.1f} < {g.min_rate:g} pps")
    hz = link.peak_hz
    if hz is None or not (g.band_hz[0] <= hz <= g.band_hz[1]):
        shown = "없음" if hz is None else f"{hz:.1f} Hz"
        return fail(f"피크 {shown}가 {g.band_hz[0]:g}~{g.band_hz[1]:g} Hz 밖")
    if ratio < g.min_ratio:
        return fail(f"방향 비 {ratio:.2f} < {g.min_ratio:g}")

    points = 0.0
    reasons = [f"관문 통과 (송신량 {link.rate:.0f} pps, 피크 {hz:.1f} Hz, 방향 비 {ratio:.1f})"]

    strength = link.peak_strength or 0.0
    levels = sorted(params.beat.levels, key=lambda level: level.min_strength, reverse=True)
    beat = next((level.points for level in levels if strength >= level.min_strength), 0.0)
    if beat and near_beacon(hz, params):
        reasons.append(f"주기성 0점 (피크 {hz:.2f} Hz가 비콘 배수)")
        beat = 0.0
    elif beat:
        reasons.append(f"주기성 {beat:g}점 (세기 {strength:.0f})")
    points += beat

    ppb = params.pkts_per_ba
    if link.src not in ppb.sources:
        reasons.append("집적도 판단 불가 (BlockAck 링크 아님)")
    elif link.pkts_per_ba is not None and link.pkts_per_ba <= ppb.max:
        points += ppb.points
        reasons.append(f"집적도 {ppb.points:g}점 (BlockAck당 {link.pkts_per_ba:.1f})")

    floor = params.floor
    if link.floor3 is not None and link.floor3 >= floor.min:
        points += floor.points
        reasons.append(f"지속성 {floor.points:g}점 (바닥 비율 {link.floor3:.2f})")

    score = min(1.0, points / params.max_points)
    return WsResult(points, score, points >= params.cut, reasons, ratio)
