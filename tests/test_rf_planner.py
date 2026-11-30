"""ESP 역할 나누기 (Pi 설정 plan): 채널 정하기와 따라가기 (rafi.rf.collector.planner)."""

from datetime import timedelta

import pytest
from rf_links_helpers import CAMERA, T0, UPLOAD, link, links_message

from rafi.common.messages import RfLinksMessage
from rafi.rf.collector.config import CollectorConfig
from rafi.rf.collector.planner import RESEND_SEC, Planner


def plan_config(**changes) -> CollectorConfig:
    """기준 칸 scan 5대(공유기 채널 5 고정 + 1~13 나눠 맡기) + 칸 2·3·4 rssi 1대씩."""
    data = {
        "device_id": "pi-1",
        "sensors": {
            "scan-ap": {"port": "/dev/a", "role": "scan", "channels": [5]},
            "scan-a": {"port": "/dev/b", "role": "scan", "channels": [1, 2, 3]},
            "scan-b": {"port": "/dev/c", "role": "scan", "channels": [4, 6, 7]},
            "scan-c": {"port": "/dev/d", "role": "scan", "channels": [8, 9, 10]},
            "scan-d": {"port": "/dev/e", "role": "scan", "channels": [11, 12, 13]},
            "rssi-2": {"port": "/dev/f", "role": "rssi", "channel": 5},
            "rssi-3": {"port": "/dev/g", "role": "rssi", "channel": 5},
            "rssi-4": {"port": "/dev/h", "role": "rssi", "channel": 5},
        },
        "plan": {"dwell_sec": 2, "follow": {"release_sec": 20, "pin_owner_sec": 60}},
    }
    data.update(changes)
    return CollectorConfig.model_validate(data)


def message(at_sec: float, links: list[dict]) -> RfLinksMessage:
    return RfLinksMessage.model_validate(links_message(T0 + timedelta(seconds=at_sec), links))


def camera_on(channel: int, sensor: str, **changes) -> dict:
    return link(sensor=sensor, channel=channel, **changes)


# ---------- 설정


def test_plan_covers_all_channels():
    assert plan_config().uncovered_channels() == []


def test_plan_validation():
    sensors = plan_config().model_dump()["sensors"]
    with pytest.raises(ValueError, match="channels"):
        plan_config(sensors={**sensors, "scan-a": {"port": "/dev/b", "role": "scan"}})
    with pytest.raises(ValueError, match="평소 채널"):
        plan_config(sensors={**sensors, "rssi-2": {"port": "/dev/f", "role": "rssi"}})
    with pytest.raises(ValueError, match="role"):
        plan_config(sensors={**sensors, "x": {"port": "/dev/x", "channel": 6}})
    with pytest.raises(ValueError, match="함께"):
        plan_config(hop={"channels": [1, 6]})
    with pytest.raises(ValueError, match="plan과 함께"):
        CollectorConfig.model_validate(
            {"device_id": "pi-1", "sensors": {"s1": {"port": "/dev/a", "role": "scan", "channels": [1]}}}
        )


def five_config() -> CollectorConfig:
    """ESP 5대로 칸 4개: 기준 칸에 공유기 채널 고정 scan 1대 + 칸마다 rssi 1대(평소에는 묶음을 돌며 감시)."""
    return CollectorConfig.model_validate({
        "device_id": "pi-1",
        "sensors": {
            "scan-ap": {"port": "/dev/a", "role": "scan", "channels": [5]},
            "rssi-1": {"port": "/dev/b", "role": "rssi", "channels": [1, 2, 3]},
            "rssi-2": {"port": "/dev/c", "role": "rssi", "channels": [4, 6, 7]},
            "rssi-3": {"port": "/dev/d", "role": "rssi", "channels": [8, 9, 10]},
            "rssi-4": {"port": "/dev/e", "role": "rssi", "channels": [11, 12, 13]},
        },
        "plan": {"dwell_sec": 2, "follow": {"release_sec": 20, "pin_owner_sec": 60}},
    })


def test_rssi_can_scan_when_idle():
    cfg = five_config()
    assert cfg.uncovered_channels() == []  # rssi 묶음도 감시로 센다
    sensors = cfg.model_dump()["sensors"]
    with pytest.raises(ValueError, match="하나만"):
        plan_config(sensors={**sensors, "rssi-1": {"port": "/dev/b", "role": "rssi", "channel": 5, "channels": [1, 2]}})
    p = Planner(cfg, start=0.0)
    assert [p.desired("rssi-3", t) for t in (0, 2, 4, 6)] == [8, 9, 10, 8]
    assert p.mode("rssi-3", 0) == "hop" and p.mode("scan-ap", 0) == "fixed"


def test_idle_scanning_rssi_gather_on_any_channel_and_go_back():
    p = Planner(five_config(), start=0.0)
    log = p.observe(message(10, [camera_on(9, "rssi-3")]), 10.0)  # 칸 3의 ESP가 묶음을 돌다 찾음
    assert "따라가기 시작" in log[0] and p.follow.owner is None  # 묶음을 맡은 scan ESP가 없다
    assert {p.desired(n, 10.0) for n in ("rssi-1", "rssi-2", "rssi-3", "rssi-4")} == {9}
    assert p.mode("rssi-1", 10.0) == "follow" and p.desired("scan-ap", 10.0) == 5
    p.observe(message(31, []), 31.0)
    assert p.follow is None and p.desired("rssi-1", 32.0) == 2  # 다시 묶음을 돈다 (32초 = 16번째 체류 → 2)
    log = p.observe(message(40, [camera_on(5, "scan-ap")]), 40.0)  # 공유기 채널: rssi가 그 채널에 없으니 모인다
    assert log and p.follow.channel == 5 and p.follow.owner == "scan-ap"
    assert {p.desired(n, 40.0) for n in ("rssi-1", "rssi-2", "rssi-3", "rssi-4")} == {5}


def test_min_points_keeps_everyday_traffic_from_gathering():
    cfg = five_config().model_dump()
    cfg["plan"]["follow"]["min_points"] = 3
    p = Planner(CollectorConfig.model_validate(cfg), start=0.0)
    weak = camera_on(5, "scan-ap", peak_strength=50.0, floor3=0.1)  # 관문은 넘지만 2점 (영상 보기·업로드 정도)
    assert p.observe(message(10, [weak]), 10.0) == [] and p.follow is None
    p.observe(message(12, [camera_on(9, "rssi-3")]), 12.0)
    log = p.observe(message(33, [weak | {"channel": 9, "sensor": "rssi-3"}]), 33.0)  # 약한 링크는 따라가기를 잇지 않는다
    assert "3점 이상인 링크 없음" in log[0] and p.follow is None


def test_uncovered_channels_are_listed():
    sensors = plan_config().model_dump()["sensors"]
    del sensors["scan-d"]
    assert plan_config(sensors=sensors).uncovered_channels() == [11, 12, 13]


# ---------- 채널 정하기


def test_scan_sensors_rotate_and_rssi_stay_home():
    p = Planner(plan_config(), start=0.0)
    assert [p.desired("scan-a", t) for t in (0, 2, 4, 6)] == [1, 2, 3, 1]
    assert [p.desired("scan-ap", t) for t in (0, 2, 4)] == [5, 5, 5]
    assert {p.desired(n, 7.0) for n in ("rssi-2", "rssi-3", "rssi-4")} == {5}
    assert p.mode("scan-a", 0) == "hop" and p.mode("scan-ap", 0) == "fixed" and p.mode("rssi-2", 0) == "fixed"


def test_commands_only_when_target_changes():
    p = Planner(plan_config(), start=0.0)
    first = dict(p.commands(0.0))
    assert len(first) == 8 and first["scan-c"] == 8 and first["rssi-3"] == 5
    assert p.commands(0.5) == []
    changed = dict(p.commands(2.0))
    assert set(changed) == {"scan-a", "scan-b", "scan-c", "scan-d"}  # 한 채널 ESP와 rssi는 그대로


def test_resend_when_esp_reports_other_channel():
    p = Planner(plan_config(), start=0.0)
    p.commands(0.0)
    assert p.commands(0.5, {"rssi-2": 6}) == []  # 방금 보냈으면 기다린다
    assert p.commands(RESEND_SEC + 0.1, {"rssi-2": 6}) == [("rssi-2", 5)]  # ESP가 재부팅되어 다른 채널에 있다
    p.forget("rssi-3")
    assert ("rssi-3", 5) in p.commands(RESEND_SEC + 0.2)


def test_stuck_sensor_is_detected_even_while_targets_keep_changing():
    from rafi.rf.collector.planner import STUCK_SEC

    p = Planner(plan_config(), start=0.0)
    ok = {name: p.desired(name, 0.0) for name in p.config.sensors}
    p.commands(0.0)
    reported = dict(ok, **{"scan-c": 8})  # scan-c가 8에 멈춰 있다 (명령을 받지 못함)
    now = 0.0
    while now < STUCK_SEC + 2.5:
        now += 0.5
        reported.update({n: p.desired(n, now) for n in p.config.sensors if n != "scan-c"})  # 나머지는 곧바로 따른다
        p.commands(now, reported)
    assert p.stuck("scan-c", now) in (9, 10)  # 목표가 2초마다 바뀌어도 처음 못 따른 시각부터 센다
    assert p.stuck("scan-a", now) is None and p.stuck("rssi-2", now) is None
    p.forget("scan-c")  # 끊김·재연결: 'ESP 끊김'으로 알리므로 여기서는 지운다
    assert p.stuck("scan-c", now) is None


def test_hop_moves_all_sensors_together():
    cfg = CollectorConfig.model_validate(
        {"device_id": "pi-1", "sensors": {"s1": {"port": "/a"}, "s2": {"port": "/b"}},
         "hop": {"channels": [5, 1, 9], "dwell_sec": 2}}
    )
    p = Planner(cfg, start=10.0)
    assert dict(p.commands(10.0)) == {"s1": 5, "s2": 5}
    assert dict(p.commands(12.0)) == {"s1": 1, "s2": 1}
    assert dict(p.commands(14.0)) == {"s1": 9, "s2": 9}
    assert p.next_boundary(14.5) == 16.0


# ---------- 따라가기


def test_follow_starts_on_gate_pass_and_pins_owner():
    p = Planner(plan_config(), start=0.0)
    log = p.observe(message(10, [camera_on(9, "scan-c")]), 10.0)
    assert log and "따라가기 시작" in log[0]
    assert p.follow.channel == 9 and p.follow.owner == "scan-c"
    assert {p.desired(n, 10.0) for n in ("rssi-2", "rssi-3", "rssi-4")} == {9}
    assert p.desired("scan-c", 12.0) == 9 and p.mode("scan-c", 12.0) == "follow"
    assert p.desired("scan-c", 71.0) in (8, 9, 10) and p.mode("scan-c", 71.0) == "hop"  # 60초 뒤 묶음으로 돌아감
    assert p.desired("scan-a", 12.0) == 1  # 다른 scan ESP는 그대로 돈다 (12초 = 6번째 체류 → 1)
    view = p.follow_view()
    assert view.channel == 9 and view.owner == "scan-c"


def test_follow_ignores_gate_failures_and_home_channel():
    p = Planner(plan_config(), start=0.0)
    assert p.observe(message(10, [{**UPLOAD, "sensor": "scan-c", "channel": 9, "peak_hz": 3.0}]), 10.0) == []
    assert p.observe(message(12, [camera_on(5, "scan-ap")]), 12.0) == []  # rssi ESP가 이미 모두 채널 5에 있다
    assert p.follow is None


def test_follow_releases_after_quiet():
    p = Planner(plan_config(), start=0.0)
    p.observe(message(10, [camera_on(9, "scan-c")]), 10.0)
    p.observe(message(20, [camera_on(9, "rssi-3")]), 20.0)  # 따라간 rssi ESP가 들어도 이어진다
    assert p.observe(message(39, []), 39.0) == []
    log = p.observe(message(41, []), 41.0)
    assert "따라가기 끝" in log[0] and p.follow is None
    assert p.desired("rssi-2", 41.0) == 5


def test_follow_switch_rule():
    p = Planner(plan_config(), start=0.0)
    weak = camera_on(9, "scan-c", peak_strength=50.0, floor3=0.1)  # 관문 통과, 2점
    p.observe(message(10, [weak]), 10.0)
    log = p.observe(message(12, [weak, camera_on(12, "scan-d", tx="d-cam02")]), 12.0)
    assert "옮김" in log[0] and p.follow.channel == 12 and p.follow.owner == "scan-d"
    log = p.observe(message(14, [CAMERA | {"sensor": "rssi-2", "channel": 12}, camera_on(3, "scan-a", tx="d-cam03")]), 14.0)
    assert log == [] and p.follow.channel == 12  # 지금 채널이 후보면 다른 후보가 나와도 그대로


def test_follow_can_be_turned_off():
    p = Planner(plan_config(plan={"follow": {"enabled": False}}), start=0.0)
    assert p.observe(message(10, [camera_on(9, "scan-c")]), 10.0) == []
    assert p.follow is None
