"""ESP 한 대의 최근 이벤트를 들고 있다가 링크별 특징(feat-v1)을 계산한다.

계산식은 실험 키트 analyze_pkt.py(d7f9bb63), scamf_like.floor_ratio, rafi_channel_survey.rssi_stats와 같다.
다른 점은 줄이 들어올 때 바로 정리한다는 것뿐이다 (2초마다 전체를 다시 훑지 않도록).
- BlockAck 새 패킷 수와 데이터 중복 제거를 도착 순서대로 계산한다. 키트를 기록 전체에 돌린 결과와 같다.
  (키트 live_ws_led는 버퍼 첫 BlockAck를 0으로 세지만, 여기서는 이전 상태가 있으면 그대로 센다.)

특징 (창 W초, [끝 - W, 끝))
  src            ba: BlockAck 순번 증가로 셈 / data: 해독된 고유 데이터 수로 셈 (BlockAck가 있으면 ba)
  rate           초당 보낸 패킷 수
  rev_rate       반대 방향(받은 쪽 → 보낸 쪽) 초당 패킷 수
  peak_hz        이벤트 도착 시각을 1 ms 칸으로 센 뒤 FFT, 5~40 Hz에서 가장 센 주파수 (이벤트 30개 이상)
  peak_strength  그 세기 ÷ 2~100 Hz 세기 중앙값
  pkts_per_ba    BlockAck 하나당 새 패킷 수 (src가 ba일 때)
  floor3         3초 칸 합의 최솟값 ÷ 중앙값
  rssi_tx        보낸 기기가 직접 보낸 프레임(D의 TA, B의 TA, 비콘)의 RSSI 중앙값
"""

import math
from collections import defaultdict, deque
from dataclasses import dataclass

import numpy as np

from rafi.rf.collector.lines import WRAP as WRAP32
from rafi.rf.collector.lines import Info, Unwrap, parse_info

BA_MAX_GAP = 15.0  # 같은 흐름의 BlockAck가 이보다 오래 끊기면 순번을 새로 센다
DUP_SEC = 2.0  # 같은 순번 데이터가 이 안에 다시 오면 재전송으로 보고 뺀다
AP_KEEP_SEC = 120.0
PERIOD_BAND = (5.0, 40.0)
PERIOD_REF = (2.0, 100.0)
PERIOD_MIN_EVENTS = 30
FLOOR_PIECE_SEC = 3.0  # 순회 지속성: 긴 체류 구간은 3초 안팎 조각으로 나눈다 (6초 미만 구간은 한 조각)
# 깨진 줄 거르기 (11/29 H1+: Pi가 늦게 읽어 ESP가 줄 일부를 버리면 두 줄이 붙거나 숫자가 잘린 줄이 생겼다)
FUTURE_SLACK_SEC = 10.0  # Pi 시계로 본 경과보다 ESP 시각이 이만큼 더 앞서면 깨진 시각으로 보고 버린다
FUTURE_RESYNC = 200  # 그런 줄이 연달아 이만큼 오면 기준이 틀린 것으로 보고 받아들인다 (영영 막히지 않게)

Key = tuple[str, str]  # (보낸 기기, 받은 기기)


def is_group(mac: str) -> bool:
    try:
        return int(mac.split(":")[0], 16) & 1 == 1
    except ValueError:
        return False


@dataclass(frozen=True)
class LinkFeatures:
    snd: str
    rcv: str
    src: str
    rate: float
    rev_rate: float
    peak_hz: float | None
    peak_strength: float | None
    pkts_per_ba: float | None
    floor3: float | None
    rssi_tx: float | None
    rssi_n: int
    tx_is_ap: bool
    first_active: float  # 창 안에서 처음 보낸 초의 시작 (ESP 시각)
    observed_sec: float | None = None  # 순회 중이면 창 안에서 이 채널을 실제로 들은 시간


def mac_ok(s: str) -> bool:
    """'aa:bb:cc:dd:ee:ff' 모양인지 (깨진 줄 거르기용, 빠르게)."""
    return len(s) == 17 and s.count(":") == 5


class SensorBuffer:
    def __init__(self, keep_sec: float) -> None:
        self.keep = keep_sec
        self.lines = 0  # 받은 줄 수 (상태 보고용, 보고 후 0으로)
        self.drops = 0  # ESP 기록 버퍼가 넘쳐 버린 이벤트 수 (S 줄, 보고 후 0으로)
        # 진단용 누적값 (줄여 쓰지 않는다. 진단 기록이 차이를 본다)
        self.bad = 0  # 형식이 깨진 이벤트 줄 (필드 수·주소·16진수가 맞지 않음)
        self.future = 0  # 시각이 깨진 줄 (Pi 시계보다 FUTURE_SLACK_SEC 넘게 앞섬)
        self.esp_events = 0  # ESP가 링에 넣은 이벤트 (S 줄 합)
        self.esp_drops = 0  # ESP 링에서 버린 이벤트 (S 줄 합)
        self.s_lines = 0  # 받은 S 줄 (ESP가 1초마다 하나 보낸다)
        self.offset_best: float | None = None  # ESP 시각 − 받은 Pi 시각의 최댓값 (늦게 읽을수록 작아진다)
        self.offset_last: float | None = None
        self._future_run = 0
        self.restart()

    def restart(self) -> None:
        """채널이 바뀌거나 ESP가 다시 켜지면 이전 이벤트를 버린다 (시각이 이어지지 않는다)."""
        self.unwrap = Unwrap()
        self.ba: dict[Key, deque[tuple[float, int]]] = defaultdict(deque)
        self.ba_state: dict[tuple[str, str, int], list[float]] = {}
        self.data: dict[Key, deque[float]] = defaultdict(deque)
        self.seen: dict[tuple[Key, int], float] = {}
        self.rssi: dict[str, deque[tuple[float, int]]] = defaultdict(deque)
        self.aps: dict[str, float] = {}
        self.channel: int | None = None  # 이벤트 줄에 찍힌 채널
        self.latest: float | None = None  # 마지막 이벤트의 ESP 시각(초)
        self.latest_pc: float | None = None  # 그 줄을 받은 Pi 시각(monotonic 초)
        self.offset_best = self.offset_last = None
        self._future_run = 0

    def now(self, pc_now: float) -> float | None:
        """지금에 해당하는 ESP 시각. 채널이 조용해도 Pi 시계만큼 앞으로 간다."""
        if self.latest is None:
            return None
        return self.latest + max(0.0, pc_now - self.latest_pc)

    # ---------- 줄 넣기

    def feed(self, line: str, pc_now: float) -> Info | None:
        """줄 하나를 넣는다. 알림 줄('#')이면 내용을 돌려준다."""
        if not line:
            return None
        self.lines += 1
        if line[0] == "#":
            return parse_info(line)
        p = line.split(",")
        typ = p[0]
        try:
            if typ == "S":
                if len(p) >= 5:
                    ev, drop = int(p[3]), int(p[4])
                    self.drops += drop
                    self.esp_events += ev
                    self.esp_drops += drop
                    self.s_lines += 1
                return None
            if typ not in ("B", "D", "K"):
                return None  # X(그 밖의 BlockAck), A(ACK)는 특징에 쓰지 않는다
            if not self._well_formed(typ, p):
                self.bad += 1
                return None
            raw = int(p[1])
            if not 0 <= raw < WRAP32:
                self.bad += 1
                return None
            saved = (self.unwrap.base, self.unwrap.prev)
            t = self.unwrap(raw) / 1e6
            if self._from_future(t, pc_now):
                self.unwrap.base, self.unwrap.prev = saved
                self.future += 1
                return None
            channel = int(p[2])
            if typ == "B":
                self._blockack(t, p[3], p[4], int(p[5]), int(p[6]), p[7], int(p[8]))
            elif typ == "D":
                self._data(t, p[3], p[4], int(p[5], 16), int(p[6], 16), int(p[7]), int(p[9]))
            else:
                rssi = int(p[4])
                self.aps[p[3]] = t
                self.rssi[p[3]].append((t, rssi))
            if channel > 0:
                self.channel = channel
        except (ValueError, IndexError):
            self.bad += 1
            return None
        if self.latest is None or t > self.latest:
            self.latest, self.latest_pc = t, pc_now
        off = t - pc_now
        self.offset_last = off
        if self.offset_best is None or off > self.offset_best:
            self.offset_best = off
        return None

    @staticmethod
    def _well_formed(typ: str, p: list[str]) -> bool:
        """펌웨어 줄 형식과 필드 수·주소 모양이 맞는지. 두 줄이 붙거나 잘린 줄은 여기서 대부분 걸린다."""
        if typ == "B":  # B,시각,채널,RA,TA,TID,SSN,체크표(16자리),RSSI
            return len(p) == 9 and mac_ok(p[3]) and mac_ok(p[4]) and len(p[7]) == 16
        if typ == "D":  # D,시각,채널,TA,RA,fc0,fc1,순번,길이,RSSI
            return len(p) == 10 and mac_ok(p[3]) and mac_ok(p[4]) and len(p[5]) == 2 and len(p[6]) == 2
        return len(p) >= 6 and mac_ok(p[3])  # K,시각,채널,BSSID,RSSI,SSID(쉼표가 들어갈 수 있다)

    def _from_future(self, t: float, pc_now: float) -> bool:
        """Pi 시계로 본 경과보다 크게 앞선 시각이면 깨진 줄. 하나라도 받아들이면 창이 미래로 밀려 링크가 끊긴다."""
        if self.latest is None or self.latest_pc is None:
            return False
        if t <= self.latest + max(0.0, pc_now - self.latest_pc) + FUTURE_SLACK_SEC:
            self._future_run = 0
            return False
        self._future_run += 1
        if self._future_run >= FUTURE_RESYNC:  # 계속 그렇다면 기준이 틀렸다 (예: 알림 없이 ESP가 다시 켜짐)
            self._future_run = 0
            return False
        return True

    def has_events(self, mac: str, a: float, b: float) -> bool:
        """창 [a, b)에 이 기기가 보내거나 받은 BlockAck·데이터가 있나 (진단: '이벤트 없음'과 '링크 기준 미달' 가르기)."""
        for store in (self.ba, self.data):
            for key, dq in store.items():
                if mac not in key:
                    continue
                for item in dq:
                    t = item[0] if isinstance(item, tuple) else item
                    if a <= t < b:
                        return True
        return False

    def lag(self) -> float | None:
        """Pi가 ESP 줄을 얼마나 늦게 받고 있는지(초): 가장 빨리 받았을 때보다 지금 얼마나 늦은가."""
        if self.offset_best is None or self.offset_last is None:
            return None
        return self.offset_best - self.offset_last

    def _blockack(self, t: float, ra: str, ta: str, tid: int, ssn: int, bitmap: str, rssi: int) -> None:
        self.rssi[ta].append((t, rssi))  # BlockAck를 보낸 쪽의 세기
        bits = int.from_bytes(bytes.fromhex(bitmap), "little")
        n = 0
        if bits:
            end = (ssn + bits.bit_length() - 1) & 0x0FFF  # 체크표에서 가장 뒤의 확인 순번
            state_key = (ra, ta, tid)
            st = self.ba_state.get(state_key)
            if st is None or t - st[1] > BA_MAX_GAP:
                self.ba_state[state_key] = [end, t]
            else:
                d = (end - st[0]) & 0x0FFF
                if 0 < d < 2048:
                    n = d
                    st[0], st[1] = end, t
        if not is_group(ra):
            self.ba[(ra, ta)].append((t, n))  # (데이터를 보낸 쪽, 받은 쪽)

    def _data(self, t: float, ta: str, ra: str, fc0: int, fc1: int, seq: int, rssi: int) -> None:
        self.rssi[ta].append((t, rssi))
        ds = fc1 & 3
        if ds == 1:
            self.aps[ra] = t
        elif ds == 2:
            self.aps[ta] = t
        sub = (fc0 >> 4) & 0xF
        if ((fc0 >> 2) & 3) != 2 or sub in (4, 12) or is_group(ra):
            return  # Null 프레임과 그룹 주소는 송신량에 넣지 않는다
        key = (ta, ra)
        last = self.seen.get((key, seq))
        if last is not None and t - last < DUP_SEC:
            return
        self.seen[(key, seq)] = t
        self.data[key].append(t)

    def trim(self, latest: float | None = None) -> None:
        """오래된 이벤트를 버린다. 순회 중에는 이 채널이 조용해도 ESP 전체의 최근 시각(latest)으로 자른다."""
        latest = latest if latest is not None else self.latest
        if latest is None:
            return
        lo = latest - self.keep
        for store in (self.ba, self.rssi):
            for key in list(store):
                dq = store[key]
                while dq and dq[0][0] < lo:
                    dq.popleft()
                if not dq:
                    del store[key]
        for key in list(self.data):
            dq = self.data[key]
            while dq and dq[0] < lo:
                dq.popleft()
            if not dq:
                del self.data[key]
        dup_lo = latest - DUP_SEC
        self.seen = {k: v for k, v in self.seen.items() if v >= dup_lo}
        ba_lo = latest - BA_MAX_GAP
        self.ba_state = {k: v for k, v in self.ba_state.items() if v[1] >= ba_lo}
        ap_lo = latest - AP_KEEP_SEC
        self.aps = {k: v for k, v in self.aps.items() if v >= ap_lo}

    # ---------- 특징

    def links(self, t_end: float, window_sec: int, min_rate: float, want=None) -> list[LinkFeatures]:
        """[t_end - W, t_end) 창에서 송신량이 min_rate 이상인 링크의 특징.

        want(보낸 기기, 받은 기기)가 False인 링크는 계산하지 않는다 (등록 기기만 보낼 때 Pi 계산을 줄인다.
        반대 방향도 같은 두 기기라 같은 답이 나오므로 결과는 거른 뒤와 같다)."""
        a = t_end - window_sec
        counts: dict[Key, tuple[np.ndarray, np.ndarray, str, int]] = {}
        for key in set(self.ba) | set(self.data):
            if want is not None and not want(*key):
                continue
            c = self._counts(key, a, t_end, window_sec)
            if c is not None:
                counts[key] = c
        out = []
        for (snd, rcv), (c, times, src, nba) in counts.items():
            total = float(c.sum())
            if total <= 0:
                continue
            rate = total / window_sec
            if rate < min_rate:
                continue
            rev = counts.get((rcv, snd))
            rev_rate = float(rev[0].sum()) / window_sec if rev is not None else 0.0
            peak_hz, peak = periodicity(times, a, window_sec)
            r_vals = [r for t, r in self.rssi.get(snd, ()) if a <= t <= t_end]
            out.append(
                LinkFeatures(
                    snd=snd,
                    rcv=rcv,
                    src=src,
                    rate=rate,
                    rev_rate=rev_rate,
                    peak_hz=_num(peak_hz),
                    peak_strength=_num(peak),
                    pkts_per_ba=total / nba if nba else None,
                    floor3=floor_ratio(c, 3),
                    rssi_tx=float(np.median(r_vals)) if r_vals else None,
                    rssi_n=len(r_vals),
                    tx_is_ap=snd in self.aps,
                    first_active=a + float(np.argmax(c > 0)),
                )
            )
        return out

    def links_hop(
        self, t_end: float, window_sec: int, min_rate: float, intervals: list[tuple[float, float]], want=None
    ) -> list[LinkFeatures]:
        """순회 중인 채널의 배율 보정 특징 (feat-v2h).

        intervals는 창 [t_end - W, t_end) 안에서 이 채널을 실제로 들은 구간들이다. 들은 시간 obs, 듣는 비율 duty = obs ÷ W.
        - 이 채널로 돌아올 때 BlockAck 순번을 새로 센다 (Collector가 ba_state를 비운다).
          그래서 비운 동안 보낸 패킷은 세지 않고, 송신량·반대 방향은 들은 시간으로 나눈다.
        - BlockAck당 새 패킷과 지속성은 들은 구간 안에서만 센다 (구간 첫 BlockAck는 순번을 새로 센 자리라 뺀다).
          지속성 = 1초 이상 들은 조각별 송신율의 최솟값 ÷ 중앙값. 조각은 구간 하나(2초 체류)이고,
          6초 이상 긴 구간(따라가기로 옮긴 직후 등)은 3초 안팎으로 나눈다. 나누지 않으면 구간이 하나뿐일 때
          값이 늘 1이 되어 지속성 점수를 공짜로 받는다.
        - 박자 세기는 들은 이벤트만으로 계산한 값을 duty로 나눈다.
        이렇게 하면 서버 점수표(ws-v1)를 그대로 쓴다. 계산식은 hop_sim.py의 '보정'과 같다.
        """
        a = t_end - window_sec
        obs = sum(e - s for s, e in intervals)
        if obs <= 0:
            return []
        duty = obs / window_sec
        series: dict[Key, tuple[np.ndarray, np.ndarray, str]] = {}
        for key in set(self.ba) | set(self.data):
            if want is not None and not want(*key):
                continue
            got = self._series(key, a, t_end)
            if got is not None:
                series[key] = got
        out = []
        for (snd, rcv), (tt, vv, src) in series.items():
            total = float(vv.sum())
            if total <= 0:
                continue
            rate = total / obs
            if rate < min_rate:
                continue
            rev = series.get((rcv, snd))
            rev_rate = float(rev[1].sum()) / obs if rev is not None else 0.0
            per, body_total, body_count = [], 0.0, 0
            for s0, e0 in intervals:
                inside = (tt >= s0) & (tt < e0)
                seg_t, body = tt[inside], vv[inside]
                if src == "ba":
                    seg_t, body = seg_t[1:], body[1:]
                body_total += float(body.sum())
                body_count += len(body)
                if e0 - s0 < 1.0:
                    continue
                pieces = max(1, int((e0 - s0) // FLOOR_PIECE_SEC))
                size = (e0 - s0) / pieces
                for k in range(pieces):
                    p0, p1 = s0 + k * size, s0 + (k + 1) * size
                    in_piece = (seg_t >= p0) & (seg_t < p1)
                    per.append(float(body[in_piece].sum()) / size)
            med = float(np.median(per)) if per else 0.0
            peak_hz, peak = periodicity(tt, a, window_sec)
            r_vals = [r for t, r in self.rssi.get(snd, ()) if a <= t <= t_end]
            out.append(
                LinkFeatures(
                    snd=snd,
                    rcv=rcv,
                    src=src,
                    rate=rate,
                    rev_rate=rev_rate,
                    peak_hz=_num(peak_hz),
                    peak_strength=None if math.isnan(peak) else peak / duty,
                    pkts_per_ba=body_total / body_count if src == "ba" and body_count else None,
                    floor3=(min(per) / med) if med > 0 else 0.0,
                    rssi_tx=float(np.median(r_vals)) if r_vals else None,
                    rssi_n=len(r_vals),
                    tx_is_ap=snd in self.aps,
                    first_active=a + math.floor(float(tt[0]) - a),
                    observed_sec=obs,
                )
            )
        return out

    def _series(self, key: Key, a: float, b: float):
        """창 안의 (시각, 새 패킷 수, src). BlockAck가 있으면 BlockAck, 없으면 해독 데이터 (_counts와 같은 순서)."""
        dq = self.ba.get(key)
        if dq:
            arr = np.fromiter((x for pair in dq for x in pair), float, count=2 * len(dq)).reshape(-1, 2)
            tt, vv = _cut(arr[:, 0], arr[:, 1], a, b)
            if len(tt):
                return tt, vv, "ba"
        dq = self.data.get(key)
        if dq:
            tt = np.fromiter(dq, float, count=len(dq))
            tt, _ = _cut(tt, tt, a, b)
            if len(tt):
                return tt, np.ones(len(tt)), "data"
        return None

    def _counts(self, key: Key, a: float, b: float, window_sec: int):
        """키트 link_counts: BlockAck가 창 안에 있으면 BlockAck, 없으면 해독 데이터."""
        dq = self.ba.get(key)
        if dq:
            arr = np.fromiter((x for pair in dq for x in pair), float, count=2 * len(dq)).reshape(-1, 2)
            tt, vv = _cut(arr[:, 0], arr[:, 1], a, b)
            if len(tt):
                return per_second(tt, vv, a, window_sec), tt, "ba", len(tt)
        dq = self.data.get(key)
        if dq:
            tt = np.fromiter(dq, float, count=len(dq))
            tt, _ = _cut(tt, tt, a, b)
            if len(tt):
                return per_second(tt, np.ones(len(tt)), a, window_sec), tt, "data", 0
        return None


def _cut(tt: np.ndarray, vv: np.ndarray, a: float, b: float) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(tt, kind="stable")  # 도착 순서가 거의 시각 순이지만 키트처럼 정렬해 둔다
    tt, vv = tt[order], vv[order]
    i, j = np.searchsorted(tt, [a, b])
    return tt[i:j], vv[i:j]


def _num(v: float) -> float | None:
    return None if v is None or math.isnan(v) else float(v)


def per_second(tt: np.ndarray, vv: np.ndarray, a: float, window_sec: int) -> np.ndarray:
    c = np.zeros(window_sec)
    if len(tt):
        idx = np.clip((tt - a).astype(int), 0, window_sec - 1)
        np.add.at(c, idx, vv)
    return c


def periodicity(times: np.ndarray, a: float, window_sec: int) -> tuple[float, float]:
    """키트 analyze_pkt.periodicity와 같다. (피크 Hz, 세기)를 돌려주고, 계산할 수 없으면 NaN."""
    if len(times) < PERIOD_MIN_EVENTS:
        return math.nan, math.nan
    n = int(window_sec * 1000)
    x = np.zeros(n)
    idx = np.clip(((times - a) * 1000).astype(int), 0, n - 1)
    np.add.at(x, idx, 1)
    x -= x.mean()
    power = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(n, 1e-3)
    ref = (f >= PERIOD_REF[0]) & (f <= PERIOD_REF[1])
    search = (f >= PERIOD_BAND[0]) & (f <= PERIOD_BAND[1])
    k = int(np.argmax(np.where(search, power, -1)))
    med = float(np.median(power[ref]))
    return float(f[k]), float(power[k] / med) if med > 0 else math.nan


def floor_ratio(counts: np.ndarray, size: int = 3) -> float | None:
    """키트 scamf_like.floor_ratio와 같다. 창 전체가 조용하면 None."""
    sums = counts.reshape(-1, size).sum(axis=1)
    if sums.sum() <= 0:
        return None
    med = float(np.median(sums))
    return float(sums.min()) / med if med > 0 else 0.0
