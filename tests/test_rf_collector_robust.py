"""11/29 H1+ 수집 손실 대응: 한꺼번에 읽기, 깨진 줄 거르기, 진단 기록."""

import csv
import queue
from datetime import datetime

from test_rf_collector import AP, CAM, PC0, Esp, config, make, run

import rafi.rf.collector.features as features
from rafi.rf.collector.diag import Diagnostics
from rafi.rf.collector.serial_io import MAX_LINE, SerialSensor


def cam_links(messages, after: float = 0.0):
    """메시지마다 W3 송신 링크가 있었는지 (창 끝 ESP 시각 기준이 아니라 메시지 순서대로)."""
    return [any(link.label == "W3" for link in m.payload.links) for m in messages]


def test_reader_joins_split_lines_and_drops_overlong():
    q: queue.SimpleQueue = queue.SimpleQueue()
    r = SerialSensor("s1", config().sensors["s1"], q)
    rest = r.feed_bytes(b"B,1,6,aa\r\nD,2,6,", 1.0)  # 줄 하나 반 도착
    rest = r.feed_bytes(rest + b"bb\r\n" + b"x" * (MAX_LINE + 10) + b"\n# CH 6\n", 2.0)
    got = []
    while not q.empty():
        got.append(q.get()[1])
    assert got == ["B,1,6,aa", "D,2,6,bb", "# CH 6"] and rest == b""
    assert r.lines_in == 3 and r.overlong == 1


def test_malformed_lines_are_counted_and_ignored():
    collector = make()
    esp = Esp()
    good = esp.scene(0, 60)
    bad = [
        (20.0, "B,20000000,6,a4:bb:cc"),  # 잘림
        (20.1, "D,20100000,6,a4:bb:cc:00:00:01,a4:bb:cc:00:00:10,88,02,7,107,-4B,20100500,6"),  # 두 줄이 붙음
        (20.2, "B,2020000O,6,x,y,0,1,ffff,-40"),  # 숫자가 깨짐
        (20.3, "K,20300000,6,zz,-33,LAB"),
        (20.4, "D,99999999999,6,a4:bb:cc:00:00:01,a4:bb:cc:00:00:10,88,02,7,107,-40"),  # 32비트 밖
    ]
    clean = run(make(), good, until=60)
    noisy = run(collector, sorted(good + bad), until=60)
    assert collector.sensors["s1"].buffer.bad == 5
    assert [m.payload.links for m in noisy][-1] == [m.payload.links for m in clean][-1] or (
        [(x.rate, x.rev_rate) for x in noisy[-1].payload.links] == [(x.rate, x.rev_rate) for x in clean[-1].payload.links]
    )


def future_line(t_real: float, jump: float) -> str:
    """형식은 멀쩡한데 시각만 깨진 BlockAck (두 줄의 숫자가 이어 붙은 경우)."""
    us = int((t_real + jump) * 1e6) & 0xFFFFFFFF
    return f"B,{us},6,{CAM},{AP},0,100,3f00000000000000,-40"


def test_one_future_timestamp_no_longer_blanks_the_sensor(monkeypatch):
    """11/29 W3 e4: 정상 창 다음부터 양방향 링크가 함께 끝까지 사라졌다. 깨진 미래 시각 한 줄이면 똑같이 된다."""
    lines = sorted(Esp().scene(0, 100) + [(50.0, future_line(50.0, 120.0))])
    collector = make()
    seen = cam_links(run(collector, lines, until=100))
    assert all(seen[16:]) and collector.sensors["s1"].buffer.future == 1  # 30초 창이 찬 뒤로 끊기지 않는다

    monkeypatch.setattr(features, "FUTURE_SLACK_SEC", 1e9)  # 거르지 않으면 (1129e까지의 동작)
    old = cam_links(run(make(), lines, until=100))
    assert all(old[16:24]) and not any(old[26:])  # 50초 뒤로 링크가 다시 나오지 않는다


def test_many_future_lines_resync():
    """알림 없이 ESP 시각이 실제로 앞으로 뛰면(재부팅 등) 영영 막히지 않고 다시 맞춘다."""
    collector = make()
    esp = Esp()
    lines = esp.scene(0, 40)
    jumped = [(t - 960, line) for t, line in Esp(seed=2).scene(1000, 40)]  # ESP 시각은 1000초부터, Pi는 40초부터
    run(collector, lines + jumped, until=80)
    buf = collector.sensors["s1"].buffer
    assert buf.future >= features.FUTURE_RESYNC - 1 and buf.latest > 1000


def test_hop_drops_lines_with_impossible_channel():
    cfg = config(sensors={"s1": {"port": "/dev/null", "role": "scan", "channels": [6, 11]}},
                 plan={"dwell_sec": 2, "follow": {"enabled": False}})
    collector = make(cfg)
    collector.handle_line("s1", "# CH 6", 0.0)
    collector.handle_line("s1", Esp().beacon(0.1), 0.1)
    s = collector.sensors["s1"]
    collector.handle_line("s1", f"B,200000,99,{CAM},{AP},0,1,0100000000000000,-40", 0.2)
    assert s.bad == 1 and 99 not in s.buffers and s.channel == 6


class FakeReader:
    def __init__(self) -> None:
        self.connected, self.bytes_in, self.lines_in, self.overlong = True, 0, 0, 0


def test_diagnostics_record_window_states_and_counters(tmp_path):
    cfg = config(diag_dir=str(tmp_path / "diag"))
    collector = make(cfg)
    reader = FakeReader()
    diag = Diagnostics(cfg, collector, {"s1": reader}, queue.SimpleQueue(), throttled=lambda: "0x0")
    esp = Esp()
    lines = esp.scene(0, 40, camera=False) + esp.scene(40, 60)  # 40초까지 카메라 꺼짐
    lines.append((5.0, "S,5000000,5000,300,12,0,0,10,20,30"))
    next_tick = 2.0
    for t, line in sorted(lines):  # run()과 같지만 틱마다 진단을 남긴다
        while next_tick <= t:
            m = collector.links_message(next_tick, datetime.fromtimestamp(PC0 + next_tick).astimezone())
            diag.windows(m, next_tick, m.sent_at.isoformat())
            next_tick += 2.0
        collector.handle_line("s1", line, t)
    reader.bytes_in, reader.lines_in = 12345, 678
    [row] = diag.status("2026-11-29T16:00:00+09:00")
    assert row["read_bytes"] == 12345 and row["esp_events"] == 300 and row["esp_drops"] == 12
    assert row["esp_drop_pct"] == round(12 / 312 * 100, 2) and row["s_lines"] == 1
    with (tmp_path / "diag" / "windows.csv").open(encoding="utf-8") as f:
        states = [r["state"] for r in csv.DictReader(f) if r["device"] == "W3"]
    assert states[0] == "창 준비 중" and "이벤트 없음" in states and states[-1] == "후보"
    assert (tmp_path / "diag" / "sensors.csv").exists()


def test_hop_restart_resets_lag_after_esp_reboot():
    """11/29 S1에서 RST한 두 보드의 진단 '지연'이 재부팅 전 가동 시간(636초)으로 남았다."""
    cfg = config(sensors={"s1": {"port": "/dev/null", "role": "scan", "channels": [6]}},
                 plan={"dwell_sec": 2, "follow": {"enabled": False}})
    collector = make(cfg)
    esp = Esp()
    collector.handle_line("s1", "# CH 6", 0.0)
    for i in range(20):  # 재부팅 전: ESP 시각 = Pi 시각 + 600초 (오래 켜져 있던 보드)
        collector.handle_line("s1", esp.beacon(600 + i * 0.1), i * 0.1)
    s = collector.sensors["s1"]
    assert collector.sensor_lag(s) is not None and abs(collector.sensor_lag(s)) < 0.5
    collector.handle_line("s1", "# RAFI_RF_SENSOR v3", 3.0)  # RST: ESP 시각이 0부터
    for i in range(20):
        collector.handle_line("s1", esp.beacon(1 + i * 0.1), 4 + i * 0.1)
    assert abs(collector.sensor_lag(s)) < 0.5  # 예전에는 약 600초
