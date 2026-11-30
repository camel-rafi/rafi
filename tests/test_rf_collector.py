"""Pi RF 수집기 (rafi.rf.collector): ESP 줄 → 특징 → rf.links/rf.status."""

import json
import random
from datetime import date, datetime

import pytest

pytest.importorskip("numpy")  # Pi 쪽 의존성 (pip install -e ".[rf]"). 없으면 이 파일만 건너뛴다

from rafi.common.messages import parse_sensor_message  # noqa: E402
from rafi.rf.collector.collector import Collector  # noqa: E402
from rafi.rf.collector.config import CollectorConfig  # noqa: E402
from rafi.rf.collector.features import SensorBuffer, floor_ratio, periodicity  # noqa: E402
from rafi.rf.collector.lines import Unwrap, parse_info, split_pc  # noqa: E402
from rafi.rf.collector.privacy import Pseudonymizer, mac_type  # noqa: E402
from rafi.rf.collector.sender import DiskQueue  # noqa: E402
from rafi.rf.ws import score_link  # noqa: E402

AP = "a4:bb:cc:00:00:10"  # 전역 주소 (첫 바이트의 아래 두 비트가 0)
CAM = "a4:bb:cc:00:00:01"
LAP = "a4:bb:cc:00:00:03"
OTHER = "12:34:56:78:9a:bc"
SECRET = bytes(range(32))
PC0 = 1_764_220_000.0  # 2025-11-27 (재생 시각)


def config(**changes) -> CollectorConfig:
    data = {
        "device_id": "pi-1",
        "sensors": {"s1": {"port": "/dev/null", "channel": 6}},
        "registered": [{"name": "W3", "mac": CAM}, {"name": "AP", "mac": AP}],
    }
    data.update(changes)
    return CollectorConfig.model_validate(data)


class Esp:
    """ESP 줄 흉내. 시각은 µs (32비트로 잘라 낸다)."""

    def __init__(self, seed: int = 1) -> None:
        self.rng = random.Random(seed)
        self.ssn: dict[tuple[str, str], int] = {}
        self.seq = 0

    @staticmethod
    def us(t: float) -> int:
        return int(t * 1e6) & 0xFFFFFFFF

    def blockack(self, t: float, sender: str, receiver: str, new: int) -> str:
        """sender가 보낸 데이터 new개를 receiver가 BlockAck로 확인한다 (RA = sender, TA = receiver)."""
        start = self.ssn.get((sender, receiver), 100)
        self.ssn[(sender, receiver)] = (start + new) & 0x0FFF
        bitmap = ((1 << new) - 1).to_bytes(8, "little").hex()
        return f"B,{self.us(t)},6,{sender},{receiver},0,{start},{bitmap},-40"

    def data(self, t: float, ta: str, ra: str, fc1: int = 0x02, length: int = 107, rssi: int = -45) -> str:
        self.seq = (self.seq + 1) & 0x0FFF
        return f"D,{self.us(t)},6,{ta},{ra},88,{fc1:02x},{self.seq},{length},{rssi}"

    def beacon(self, t: float) -> str:
        return f"K,{self.us(t)},6,{AP},-33,LAB"

    def scene(self, start: float, seconds: float, camera: bool = True, upload: bool = False) -> list[tuple[float, str]]:
        lines = []
        t = start
        while t < start + seconds:
            lines.append((t, self.beacon(t)))
            t += 0.1024
        if camera:
            for k in range(int(seconds * 15)):  # 15 fps, 프레임마다 BlockAck 하나로 6개 확인
                t = start + k / 15 + self.rng.gauss(0, 0.002)
                lines.append((t, self.blockack(t, CAM, AP, 6)))
            for _ in range(int(seconds * 30)):  # 공유기 → 카메라 확인 응답
                t = start + self.rng.uniform(0, seconds)
                lines.append((t, self.data(t, AP, CAM)))
            for _ in range(int(seconds * 2)):
                t = start + self.rng.uniform(0, seconds)
                lines.append((t, self.data(t, CAM, AP, fc1=0x01, length=28, rssi=-50)))
        if upload:
            for t in sorted(start + self.rng.uniform(0, seconds) for _ in range(int(seconds * 50))):
                lines.append((t, self.blockack(t, LAP, AP, 30)))  # 순번은 시각 순서대로 늘어난다
            for _ in range(int(seconds * 40)):
                t = start + self.rng.uniform(0, seconds)
                lines.append((t, self.data(t, AP, LAP)))
        lines.sort()
        return lines


def run(collector: Collector, lines, until: float, step: float = 2.0, sensor: str = "s1"):
    """줄을 흘리면서 2초마다 rf.links를 만든다. (mono, 메시지)를 돌려준다."""
    out = []
    next_tick = lines[0][0] + step
    for t, line in lines:
        while next_tick <= t:
            out.append(collector.links_message(next_tick, datetime.fromtimestamp(PC0 + next_tick).astimezone()))
            next_tick += step
        collector.handle_line(sensor, line, t)
    while next_tick <= until:
        out.append(collector.links_message(next_tick, datetime.fromtimestamp(PC0 + next_tick).astimezone()))
        next_tick += step
    return out


def make(cfg: CollectorConfig | None = None) -> Collector:
    cfg = cfg or config()
    return Collector(cfg, Pseudonymizer(SECRET, cfg.privacy, cfg.registered))


# ---------- 줄 읽기


def test_unwrap_continues_after_32bit_wrap():
    u = Unwrap()
    assert u(0xFFFFFF00) == 0xFFFFFF00
    assert u(0x100) == (1 << 32) + 0x100
    assert u(0xFFFFFFF0) == 0xFFFFFFF0  # 돌아가기 직전 값이 늦게 옴


def test_info_lines():
    info = parse_info("# ID 40:4C:CA:00:00:01 fw=v2 ch=6")
    assert info.kind == "ID" and info.values == {"mac": "40:4c:ca:00:00:01", "fw": "v2", "ch": "6"}
    assert parse_info("# CH 11").values == {"channel": "11"}
    assert parse_info("# RAFI_RF_SENSOR v2").kind == "BOOT"
    assert split_pc("1764200000.05\tB,1,2") == (1764200000.05, "B,1,2")
    assert split_pc("B,1,2\n") == (None, "B,1,2")


def test_mac_type():
    assert mac_type(CAM) == "global"
    assert mac_type("02:00:00:00:00:01") == "local"
    assert mac_type("ff:ff:ff:ff:ff:ff") == "group"


# ---------- 특징


def test_camera_features_and_score():
    esp = Esp()
    buf = SensorBuffer(35)
    for t, line in esp.scene(0, 40):
        buf.feed(line, t)
    [cam] = [f for f in buf.links(40.0, 30, 5.0) if f.snd == CAM]
    assert cam.src == "ba"
    assert cam.rcv == AP
    assert cam.rate == pytest.approx(90, abs=1)
    assert cam.rev_rate == pytest.approx(30, abs=5)
    assert cam.pkts_per_ba == pytest.approx(6.0)
    assert cam.peak_hz == pytest.approx(15, abs=0.1)
    assert cam.peak_strength > 300
    assert cam.floor3 > 0.9
    assert cam.rssi_tx == -50
    assert not cam.tx_is_ap


def test_ap_is_detected_from_beacons_and_ds_bits():
    esp = Esp()
    buf = SensorBuffer(35)
    for t, line in esp.scene(0, 40):
        buf.feed(line, t)
    assert AP in buf.aps and CAM not in buf.aps


def test_retransmitted_data_is_counted_once():
    buf = SensorBuffer(35)
    for i in range(60):
        line = f"D,{i * 500_000},6,{AP},{CAM},88,02,7,107,-40"  # 같은 순번이 0.5초마다 (2초 안이면 중복)
        buf.feed(line, i * 0.5)
    assert len(buf.data[(AP, CAM)]) == 15  # 30초 동안 2초마다 하나만 남는다


def test_periodicity_needs_30_events():
    import numpy as np

    hz, strength = periodicity(np.arange(29) / 10, 0.0, 30)
    assert hz != hz and strength != strength  # NaN


def test_floor_ratio():
    import numpy as np

    assert floor_ratio(np.zeros(30)) is None
    assert floor_ratio(np.ones(30)) == 1.0
    c = np.ones(30)
    c[:3] = 0
    assert floor_ratio(c) == 0.0


# ---------- rf.links


def test_links_message_validates_and_scores_camera():
    collector = make()
    messages = run(collector, Esp().scene(0, 60), until=60)
    assert messages[0].payload.links == []  # 창이 다 차기 전에는 보내지 않는다
    last = messages[-1]
    body = last.model_dump(mode="json")
    assert body["schema"] == "1.1"
    parsed = parse_sensor_message(json.loads(json.dumps(body)))
    [cam] = [link for link in parsed.payload.links if link.label == "W3"]
    assert cam.tx.startswith("d-") and cam.channel == 6 and cam.sensor == "s1"
    assert score_link(cam).points == 5.5
    assert cam.active_since is not None and cam.active_since < parsed.payload.window_end


def test_no_real_mac_leaves_the_pi():
    collector = make(config(registered=[{"name": "W3", "mac": CAM}]))
    messages = run(collector, Esp().scene(0, 50, upload=True), until=50)
    text = "".join(m.model_dump_json() for m in messages)
    for mac in (CAM, AP, LAP):
        assert mac not in text
        assert mac.replace(":", "") not in text


def test_only_registered_drops_other_links():
    cfg = config(registered=[{"name": "W3", "mac": CAM}])
    collector = make(cfg)
    links = run(collector, Esp().scene(0, 50, upload=True), until=50)[-1].payload.links
    cam = collector.pseudo.alias(CAM, links[0].active_since.date())
    assert links and all(cam in (link.tx, link.rx) for link in links)  # LAP → AP는 빠진다

    open_cfg = config(privacy={"only_registered": False})
    links = run(make(open_cfg), Esp().scene(0, 50, upload=True), until=50)[-1].payload.links
    assert any(link.rate > 500 for link in links)  # 업로드 링크도 보낸다


def test_upload_is_reported_but_not_candidate():
    collector = make(config(privacy={"only_registered": False}))
    links = run(collector, Esp().scene(0, 50, upload=True), until=50)[-1].payload.links
    [lap] = [link for link in links if link.rate > 500]
    assert lap.label is None and lap.pkts_per_ba == pytest.approx(30)
    assert not score_link(lap).candidate


def test_alias_is_stable_within_a_day_and_rotates():
    cfg = config()
    p = Pseudonymizer(SECRET, cfg.privacy, cfg.registered)
    a1 = p.alias(CAM, date(2026, 11, 27))
    assert a1 == p.alias(CAM, date(2026, 11, 27))
    assert a1 != p.alias(CAM, date(2026, 11, 28))
    assert a1 != Pseudonymizer(bytes(32), cfg.privacy, cfg.registered).alias(CAM, date(2026, 11, 27))
    fixed = Pseudonymizer(SECRET, config(privacy={"rotate": "none"}).privacy, [])
    assert fixed.alias(CAM, date(2026, 11, 27)) == fixed.alias(CAM, date(2027, 1, 1))


def test_channel_change_restarts_buffer():
    collector = make()
    run(collector, Esp().scene(0, 40), until=40)
    collector.handle_line("s1", "# CH 11", 40.1)
    assert collector.sensors["s1"].buffer.latest is None
    assert collector.sensors["s1"].channel == 11


def test_esp_reboot_restarts_buffer():
    collector = make()
    run(collector, Esp().scene(0, 40), until=40)
    collector.handle_line("s1", "# RAFI_RF_SENSOR v2", 40.1)
    assert collector.sensors["s1"].buffer.latest is None
    assert collector.sensors["s1"].fw == "v2"


# ---------- rf.status


def test_status_message():
    cfg = config(sensors={"s1": {"port": "/dev/null"}, "s2": {"port": "/dev/null2"}})
    collector = Collector(
        cfg,
        Pseudonymizer(SECRET, cfg.privacy, cfg.registered),
        system=lambda: {"throttled": "0x50000", "clock_synced": True},
    )
    collector.handle_line("s1", "# ID 40:4c:ca:00:00:01 fw=v2 ch=6", 1.0)
    collector.handle_line("s1", "S,1,1,10,3,0,0,0,0,0", 1.5)
    message = collector.status_message(2.0, datetime(2026, 11, 27, 14).astimezone(), 10.0, queue=4)
    body = parse_sensor_message(message.model_dump(mode="json")).payload
    assert body.sensor_ok  # 한 대라도 받고 있으면 동작 중
    assert body.error == "ESP 끊김: s2; 전원 부족 이력 (부팅 뒤, throttled=0x50000)"  # 대시보드 장비 카드에 뜬다
    assert body.throttled == "0x50000" and body.queue == 4
    s1, s2 = body.sensors
    assert s1.connected and s1.fw == "v2" and s1.channel == 6 and s1.buffer_drops == 3
    assert not s2.connected


# ---------- 설정·대기열


def test_config_rejects_window_not_multiple_of_three():
    with pytest.raises(ValueError):
        config(window_sec=31)


def test_disk_queue_keeps_order_and_drops_oldest(tmp_path):
    q = DiskQueue(tmp_path / "q.db", max_rows=3)
    for i in range(5):
        q.put({"i": i})
    assert len(q) == 3 and q.dropped == 2
    row_id, text = q.peek()
    assert json.loads(text) == {"i": 2}
    q.delete(row_id)
    assert json.loads(q.peek()[1]) == {"i": 3}
    reopened = DiskQueue(tmp_path / "q.db", max_rows=3)  # 재시작해도 남아 있다
    assert len(reopened) == 2


def test_replay_command_writes_valid_jsonl(tmp_path):
    import yaml

    from rafi.rf.collector.__main__ import main

    log = tmp_path / "s1.log"
    log.write_text(
        "".join(f"{PC0 + t:.6f}\t{line}\n" for t, line in Esp().scene(0, 50)), encoding="utf-8"
    )
    cfg = tmp_path / "pi.yaml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "device_id": "pi-1",
                "sensors": {"s1": {"port": "/dev/null"}},
                "registered": [{"name": "W3", "mac": CAM}],
                "privacy": {"secret_file": str(tmp_path / "secret")},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    out = tmp_path / "links.jsonl"
    assert main(["replay", "--config", str(cfg), "--log", f"s1={log}", "--jsonl", str(out)]) == 0
    messages = [parse_sensor_message(json.loads(line)) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(messages) == 24
    assert any(link.label == "W3" for link in messages[-1].payload.links)
    assert (tmp_path / "secret").stat().st_mode & 0o777 == 0o600


# ---------- 순회 (hop, feat-v2h)


def hop_lines(lines, channels, dwell):
    """고정 채널(6) 장면을 순회한 것처럼 자른다 (replay --simulate-hop과 같은 함수)."""
    from rafi.rf.collector.__main__ import simulate_hop
    from rafi.rf.collector.config import Hop

    stream = ((t, "s1", line) for t, line in lines)
    return [(t, line) for t, _, line in simulate_hop(stream, ["s1"], Hop(channels=channels, dwell_sec=dwell))]


def test_fixed_mode_sends_nothing_while_hopping():
    collector = make()  # hop 설정 없음: 채널이 바뀔 때마다 기록을 비운다
    messages = run(collector, hop_lines(Esp().scene(0, 60), [6, 1], 2.0), until=60)
    assert all(not m.payload.links for m in messages)


def test_hop_mode_scores_camera_like_fixed():
    collector = make(config(hop={"channels": [6, 1], "dwell_sec": 2.0}))
    messages = run(collector, hop_lines(Esp().scene(0, 60), [6, 1], 2.0), until=60)
    last = messages[-1].payload
    assert last.feature_version == "feat-v2h"
    [cam] = [link for link in last.links if link.label == "W3"]
    assert cam.channel == 6
    assert cam.observed_sec == pytest.approx(15, abs=1.5)  # 30초 중 절반
    assert cam.rate == pytest.approx(90, abs=3)  # 들은 시간으로 나눠 고정 채널과 같다
    assert cam.pkts_per_ba == pytest.approx(6.0)
    assert cam.floor3 > 0.9
    assert score_link(cam).points == 5.5


def test_hop_mode_upload_stays_non_candidate():
    """1500개/초 업로드를 5초씩 비우면 순번 범위(2048)를 넘는다. 돌아올 때 순번을 새로 세야 업로드가 카메라처럼 안 보인다."""
    cfg = config(hop={"channels": [6, 1], "dwell_sec": 5.0}, privacy={"only_registered": False})
    collector = make(cfg)
    messages = run(collector, hop_lines(Esp().scene(0, 60, camera=False, upload=True), [6, 1], 5.0), until=60)
    uploads = [link for m in messages for link in m.payload.links if link.rate > 500]
    assert uploads
    assert all(link.pkts_per_ba == pytest.approx(30, rel=0.02) for link in uploads)  # 순번을 새로 안 세면 26 근처로 틀어진다
    assert not any(score_link(link).candidate for link in uploads)


def test_hop_mode_ignores_late_events_from_previous_channel():
    collector = make(config(hop={"channels": [6, 1], "dwell_sec": 2.0}))
    esp = Esp()
    collector.handle_line("s1", esp.beacon(0.0), 0.0)
    collector.handle_line("s1", "# CH 1", 2.0)
    collector.handle_line("s1", esp.beacon(1.95), 2.01)  # 옮기기 직전 채널 6에서 잡혀 늦게 출력된 줄
    s = collector.sensors["s1"]
    assert [d[0] for d in s.dwells] == [6, 1]
    assert s.dwells[-1][2] is None


def test_hop_config_validation():
    with pytest.raises(ValueError):
        config(hop={"channels": [1, 6, 6]})
    with pytest.raises(ValueError):
        config(hop={"channels": list(range(1, 14)), "dwell_sec": 3.0})  # 한 바퀴 39초 > 창 30초


def test_hop_status_mode():
    collector = make(config(hop={"channels": [6, 1], "dwell_sec": 2.0}))
    collector.handle_line("s1", "# CH 1", 1.0)
    collector.handle_line("s1", "S,1,1,10,2,0,0,0,0,0", 1.5)
    [sensor] = collector.status_message(2.0, datetime(2026, 11, 27, 14).astimezone(), 10.0, None).payload.sensors
    assert sensor.mode == "hop" and sensor.channel == 1 and sensor.buffer_drops == 2


# ---------- 역할 나누기 (plan)


def plan_cfg(sensors: dict, **changes) -> CollectorConfig:
    return config(sensors=sensors, plan={"dwell_sec": 2, "min_observed_sec": 6}, **changes)


def test_plan_single_channel_sensor_matches_fixed():
    """창 내내 한 채널만 들은 ESP는 고정 방식과 같은 값을 낸다 (보정하지 않는다)."""
    lines = Esp().scene(0, 60)
    fixed = run(make(), lines, until=60)[-1].payload
    plan = run(make(plan_cfg({"s1": {"port": "/a", "role": "scan", "channels": [6]}})), lines, until=60)[-1].payload
    [a] = [x for x in fixed.links if x.label == "W3"]
    [b] = [x for x in plan.links if x.label == "W3"]
    assert plan.feature_version == "feat-v2h" and b.observed_sec is None
    for name in ("rate", "rev_rate", "peak_hz", "peak_strength", "pkts_per_ba", "floor3", "rssi_tx", "rssi_n"):
        assert getattr(a, name) == getattr(b, name), name


def test_follow_partial_dwell_floor_is_not_free():
    """따라간 직후처럼 긴 구간 하나만 들었을 때도 끊김이 지속성에 드러난다 (구간을 3초 조각으로 나눈다)."""
    esp = Esp()
    lines = [(t / 10, f"K,{esp.us(t / 10)},1,{OTHER},-60,X") for t in range(0, 400)]  # 0~40초: 채널 1
    lines.append((40.0, "# CH 6"))
    lines += esp.scene(40, 12) + esp.scene(58, 12)  # 52~58초에 카메라가 멈춘다
    cfg = plan_cfg({
        "scan": {"port": "/a", "role": "scan", "channels": [1]},
        "f1": {"port": "/b", "role": "rssi", "channel": 1},
    }, privacy={"only_registered": False})
    messages = run(make(cfg), sorted(lines), until=64, sensor="f1")
    at_64 = messages[31].payload  # 2초마다: 2, 4, …, 64초
    [cam] = [x for x in at_64.links if x.tx_is_ap is False and x.rate > 50]
    assert cam.observed_sec == pytest.approx(24, abs=0.5)  # 40초부터 들음
    assert cam.floor3 < 0.5  # 구간 하나로 셌으면 1.0이 나와 지속성 0.5점을 그냥 받는다


def test_plan_status_reports_roles_errors_and_follow():
    from rafi.rf.collector.planner import Planner

    cfg = plan_cfg({
        "scan-a": {"port": "/a", "role": "scan", "channels": [1, 6, 11], "mac": "40:4c:ca:00:00:01"},
        "rssi-2": {"port": "/b", "role": "rssi", "channel": 6},
    })
    collector = make(cfg)
    collector.planner = Planner(cfg, start=0.0)
    collector.handle_line("scan-a", "# ID 40:4c:ca:00:00:99 fw=v3 ch=6 cc=KR", 1.0)  # 케이블이 바뀌었다
    collector.handle_line("rssi-2", "# ID 40:4c:ca:00:00:02 fw=v2 ch=6", 1.0)  # 국가 코드 없음 (v2)
    collector.handle_line("rssi-2", "# ERR c13 ESP_ERR_INVALID_ARG", 1.2)
    body = collector.status_message(2.0, datetime(2026, 11, 29, 14).astimezone(), 10.0, None).payload
    a, r = body.sensors
    assert a.role == "scan" and a.channels == [1, 6, 11] and a.mode == "hop"
    assert "설정과 다른 ESP" in a.error
    assert r.role == "rssi" and r.mode == "fixed"
    assert "ESP 오류 ERR c13" in r.error and "12·13번" in r.error
    assert "감시하지 않는 채널" in body.error and body.uncovered == [2, 3, 4, 5, 7, 8, 9, 10, 12, 13]
    assert body.follow is None


def test_links_are_picked_round_robin_per_sensor():
    from rf_links_helpers import link as make_link

    from rafi.common.messages import RfLink
    from rafi.rf.collector.collector import _pick

    busy = [RfLink.model_validate(make_link(sensor="a", tx=f"d-{i:02d}", rate=500 - i)) for i in range(10)]
    quiet = [RfLink.model_validate(make_link(sensor="b", tx="d-cam", rate=30))]
    picked = _pick({"a": busy, "b": quiet}, 4)
    assert len(picked) == 4 and any(x.sensor == "b" for x in picked)
    assert [x.rate for x in picked] == sorted((x.rate for x in picked), reverse=True)


def test_quiet_channels_count_as_listened_before_first_event():
    """조용한 채널만 돌던 ESP에 카메라가 켜지면, 첫 이벤트 전 시간도 들은 시간이다 (창 30초를 다시 기다리지 않는다)."""
    lines = [(0.0, "# ID 40:4c:ca:00:00:01 fw=v3 ch=1 cc=KR")]
    lines += [(2.0 * k, f"# CH {1 if k % 2 == 0 else 9}") for k in range(1, 30)]
    for t, line in Esp().scene(20, 38):
        if int(t // 2) % 2 == 1 and line[0] in "BDK":  # 채널 9 체류 중인 프레임만 들린다
            p = line.split(",")
            p[2] = "9"
            lines.append((t, ",".join(p)))
    cfg = plan_cfg({"s1": {"port": "/a", "role": "scan", "channels": [1, 9]}})
    messages = run(make(cfg), sorted(lines, key=lambda x: x[0]), until=58)
    first = next(i for i, m in enumerate(messages) if any(x.label == "W3" for x in m.payload.links))
    assert 2.0 * (first + 1) <= 34  # 첫 줄(0초)부터 30초가 차면 바로 보낸다. 고치기 전에는 50초 근처
    s = make(cfg).sensors["s1"]
    assert s.pre == [] and s.first_mono is None



# ---------- 전원·시계·서버 연결 (데모 네트워크, 11/29)


def test_throttled_and_clock_problems():
    from rafi.rf.collector.collector import system_problems, throttled_problems

    assert throttled_problems("0x0") == [] and throttled_problems(None) == []
    assert throttled_problems("0x50005")[0].startswith("전원 부족 지금")
    assert "성능 제한 중" in throttled_problems("0x50005")[1]
    assert throttled_problems("0x50000") == ["전원 부족 이력 (부팅 뒤, throttled=0x50000)"]
    assert system_problems({"clock_synced": True}) == []
    assert system_problems({"clock_synced": None}) == []  # Pi가 아니면 모른다
    assert "NTP로 안 맞춰짐" in system_problems({"clock_synced": False})[0]
    applied = system_problems({"clock_synced": False, "clock_offset": -3600.4, "clock_applied": True})
    assert "서버 시계로 고쳐 보냄 (차이 -3600초)" in applied[0]


def test_plan_can_silence_uncovered_warning():
    cfg = plan_cfg({"scan": {"port": "/a", "role": "scan", "channels": [1, 6, 11]}})
    noisy = make(cfg).status_message(2.0, datetime(2026, 11, 29, 14).astimezone(), 10.0, None).payload
    assert "감시하지 않는 채널" in noisy.error
    quiet_cfg = config(sensors={"scan": {"port": "/a", "role": "scan", "channels": [1, 6, 11]}},
                       plan={"dwell_sec": 2, "warn_uncovered": False})
    quiet = make(quiet_cfg).status_message(2.0, datetime(2026, 11, 29, 14).astimezone(), 10.0, None).payload
    assert "감시하지 않는 채널" not in (quiet.error or "") and quiet.uncovered[:3] == [2, 3, 4]


def test_clock_offset_from_date_header():
    from email.utils import formatdate

    from rafi.rf.collector.sender import ClockOffset

    clock = ClockOffset()
    assert clock.value() is None
    local = 1_764_400_000.3
    for k in range(5):
        clock.add(formatdate(local + 120 + k, usegmt=True), local + k)  # 서버가 2분 빠르다
    assert clock.value() is not None and abs(clock.value() - 120.2) < 0.6
    clock.add("not a date", local)
    clock.add(None, local)
    assert abs(clock.value() - 120.2) < 0.6


def test_wall_clock_follows_server_only_without_ntp():
    from rafi.rf.collector.__main__ import WallClock
    from rafi.rf.collector.sender import ClockOffset

    class Fixed(ClockOffset):
        def value(self):
            return -3600.0

    no_ntp = WallClock(True, Fixed(), synced=lambda: False)
    t = no_ntp.now(0.0)
    assert abs((datetime.now().astimezone() - t).total_seconds() - 3600) < 5 and no_ntp.applied == -3600.0
    with_ntp = WallClock(True, Fixed(), synced=lambda: True)
    assert abs((datetime.now().astimezone() - with_ntp.now(0.0)).total_seconds()) < 5 and with_ntp.applied is None
    off = WallClock(False, Fixed(), synced=lambda: False)
    assert abs((datetime.now().astimezone() - off.now(0.0)).total_seconds()) < 5
    unknown = WallClock(True, Fixed(), synced=lambda: None)  # Pi가 아니면 고치지 않는다
    assert unknown.now(0.0) and unknown.applied is None


def test_preflight_parsers_and_server_check():
    import http.server
    import threading

    from rafi.rf.collector.preflight import (
        OK,
        STOP,
        WARN,
        channel_of,
        check_server,
        check_throttled,
        parse_iw_dev,
        parse_iw_link,
    )

    assert parse_iw_dev("phy#0\n\tInterface wlan0\n\t\tifindex 3\n") == ["wlan0"]
    assert parse_iw_link("Connected to aa:bb (on wlan0)\n\tSSID: RaFi-Hotspot\n\tfreq: 5180\n") == ("RaFi-Hotspot", 5180)
    assert parse_iw_link("Not connected.") == (None, None)
    assert channel_of(2437) == 6 and channel_of(2472) == 13 and channel_of(5180) is None
    assert check_throttled("0x0")[0] == OK
    assert check_throttled("0x50005")[0] == STOP
    assert check_throttled("0x50000")[0] == WARN

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = {"version": "ws-v1"} if self.path.endswith("/rf/params") else [{"device_id": "pi-1"}]
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        assert [r[0] for r in check_server(config(server=url))] == [OK]
        assert STOP in [r[0] for r in check_server(config(server=url, device_id="pi-9"))]
    finally:
        server.shutdown()
    assert check_server(config(server="http://127.0.0.1:9"), timeout=0.5)[0][0] == STOP


def test_restart_is_reported_once_in_sensor_error():
    collector = make()
    wall = datetime(2026, 11, 29, 14).astimezone()
    collector.handle_line("s1", "# RECONNECT", 1.0)  # 처음 연결: 잃은 기록이 없으니 알리지 않는다
    assert "기록 다시 시작" not in (collector.status_message(2.0, wall, 10.0, None).payload.sensors[0].error or "")
    collector.handle_line("s1", "# RECONNECT", 40.0)  # USB가 빠졌다 다시 꽂힘
    first = collector.status_message(41.0, wall, 10.0, None).payload.sensors[0]
    second = collector.status_message(51.0, wall, 10.0, None).payload.sensors[0]
    assert "기록 다시 시작" in (first.error or "") and "기록 다시 시작" not in (second.error or "")


def test_fixed_sensor_on_other_channel_is_reported():
    collector = make()
    wall = datetime(2026, 11, 29, 14).astimezone()
    want = collector.config.sensors["s1"].channel
    collector.handle_line("s1", f"# CH {want + 1}", 1.0)  # 명령이 먹지 않아 다른 채널에 있다
    error = collector.status_message(11.0, wall, 10.0, None).payload.sensors[0].error or ""
    assert f"채널이 설정과 다름 (설정 ch{want}, 지금 ch{want + 1})" in error


def test_find_server_scans_own_subnet(monkeypatch):
    from rafi.rf.collector import preflight

    text = (
        "1: lo    inet 127.0.0.1/8 scope host lo\n"
        "3: wlan0    inet 172.20.10.3/28 brd 172.20.10.15 scope global dynamic wlan0\n"
        "4: docker0    inet 172.17.0.1/16 scope global docker0\n"
    )
    nets = preflight.local_networks(text)
    assert [n for n, _ in nets] == ["wlan0"]
    hosts = preflight.scan_hosts(nets[0][1])
    assert len(hosts) == 13 and "172.20.10.3" not in hosts  # /28 = 14대 중 자기 빼고
    import ipaddress

    assert len(preflight.scan_hosts(ipaddress.ip_interface("10.0.5.7/16"))) == 253  # 넓은 망은 자기 /24만
    monkeypatch.setattr(preflight, "is_rafi", lambda url, timeout=0.5: "ws-v1" if url == "http://172.20.10.2:8000" else None)
    assert preflight.find_servers(8000, text) == [("wlan0", "http://172.20.10.2:8000", "ws-v1")]
