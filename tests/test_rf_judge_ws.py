"""rf.links 틱을 사건으로 묶기 (rf/judge_ws.py)."""

from datetime import timedelta

from rf_links_helpers import CAMERA, T0, UPLOAD, link, links_payload, ticks

from rafi.common.messages import RfLinks
from rafi.rf.judge_ws import WsJudge
from rafi.rf.ws import DEFAULT_PARAMS, WsParams


def feed(judge, times, links, device_id="pi-1"):
    out = []
    for at in times:
        out += judge.update(device_id, RfLinks.model_validate(links_payload(at, links)))
    return out


def test_two_candidate_ticks_start_an_event():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(2)
    assert feed(judge, t[:1], [CAMERA]) == []
    [(detection, room)] = feed(judge, t[1:], [CAMERA])
    assert room is None
    assert detection.source == "rf"
    assert detection.device == "d-cam01"
    assert detection.method == "ws-v1"
    assert detection.score == 1.0
    assert detection.event_start == t[0] - timedelta(seconds=30)  # 첫 후보 창의 시작
    assert detection.event_end == t[1]
    assert detection.rssi_mean == -48.0
    assert detection.event_id
    assert "W3" in detection.reasons[0]


def test_non_candidates_never_start_events():
    judge = WsJudge(DEFAULT_PARAMS)
    assert feed(judge, ticks(20), [UPLOAD]) == []


def test_single_hit_between_misses_does_not_start():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(4)
    assert feed(judge, [t[0]], [CAMERA]) == []
    assert feed(judge, [t[1]], []) == []
    assert feed(judge, [t[2]], [CAMERA]) == []
    assert len(feed(judge, [t[3]], [CAMERA])) == 1


def test_updates_keep_event_id_and_follow_update_sec():
    judge = WsJudge(DEFAULT_PARAMS)
    out = feed(judge, ticks(12), [CAMERA])  # 0~22초
    # 2초에 시작, 그 뒤 10초마다 (12초, 22초)
    assert [d.event_end - T0 for d, _ in out] == [timedelta(seconds=s) for s in (2, 12, 22)]
    assert len({d.event_id for d, _ in out}) == 1


def test_event_ends_after_three_misses_with_final_update():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(10)
    out = feed(judge, t[:5], [CAMERA])  # 2초에 시작, 8초까지 후보
    assert len(out) == 1
    assert feed(judge, t[5:7], [UPLOAD]) == []  # 2번 놓침: 아직 진행 중
    [(final, _)] = feed(judge, t[7:8], [UPLOAD])  # 3번째: 끝
    assert final.event_id == out[0][0].event_id
    assert final.event_end == t[4]  # 마지막 후보 틱
    # 다시 후보가 나오면 새 사건
    later = feed(judge, ticks(2, t[9]), [CAMERA])
    assert len(later) == 1
    assert later[0][0].event_id != final.event_id


def test_short_gap_does_not_split_event():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(8)
    out = feed(judge, t[:3], [CAMERA])
    out += feed(judge, t[3:5], [])  # 2틱 사라짐 (off_ticks 3 미만)
    out += feed(judge, t[5:8], [CAMERA])
    assert len({d.event_id for d, _ in out}) == 1


def test_missing_link_counts_as_miss():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(6)
    feed(judge, t[:2], [CAMERA])
    assert len(feed(judge, t[2:5], [])) == 0  # 2초 시작 후 바뀐 구간이 없으면 마지막 판단은 없다
    assert judge._tracks == {}


def test_stale_gap_starts_new_event():
    judge = WsJudge(DEFAULT_PARAMS)
    first = feed(judge, ticks(3), [CAMERA])
    later = feed(judge, ticks(2, T0 + timedelta(seconds=60)), [CAMERA])
    ids = {d.event_id for d, _ in first} | {d.event_id for d, _ in later}
    assert len(ids) == 2


def test_best_sensor_wins_and_sets_room():
    judge = WsJudge(DEFAULT_PARAMS, {("pi-1", "s2"): "stall-2"})
    weak = link(sensor="s1", peak_strength=150, rssi_tx=-70)  # 4.5점
    strong = link(sensor="s2", rssi_tx=-40)  # 5.5점
    out = feed(judge, ticks(2), [weak, strong])
    [(detection, room)] = out
    assert room == "stall-2"
    assert "s2" in detection.reasons[0]


def test_devices_and_pis_are_tracked_separately():
    judge = WsJudge(DEFAULT_PARAMS)
    other = link(tx="d-cam02", label=None)
    out = feed(judge, ticks(2), [CAMERA, other])
    assert {d.device for d, _ in out} == {"d-cam01", "d-cam02"}
    assert len(feed(judge, ticks(2), [CAMERA], device_id="pi-2")) == 1


def test_late_tick_is_ignored():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(3)
    feed(judge, [t[0], t[2]], [CAMERA])
    assert feed(judge, [t[1]], [CAMERA]) == []


def test_event_rule_comes_from_params():
    params = WsParams(version="try", event={"on_ticks": 3, "off_ticks": 1, "update_sec": 100})
    judge = WsJudge(params)
    t = ticks(5)
    assert feed(judge, t[:2], [CAMERA]) == []
    [(start, _)] = feed(judge, t[2:3], [CAMERA])
    assert start.method == "try"
    assert feed(judge, t[3:4], [CAMERA]) == []
    [(end, _)] = feed(judge, t[4:5], [])
    assert end.event_end == t[3]


def test_latest_scores_are_kept_for_tuning():
    judge = WsJudge(DEFAULT_PARAMS)
    feed(judge, ticks(1), [UPLOAD, CAMERA])
    at, scores = judge.latest["pi-1"]
    assert at == T0
    assert [s.tx for s in scores] == ["d-cam01", "d-lap01"]
    assert scores[0].candidate and not scores[0].in_event


def test_hop_links_note_observed_time():
    judge = WsJudge(DEFAULT_PARAMS)
    [(detection, _)] = feed(judge, ticks(2), [link(observed_sec=15.0)])
    assert any("15초 들음" in r for r in detection.reasons)


# ---------- 칸이 여러 개일 때 RSSI로 칸 정하기


ROOMS = {
    ("pi-1", "scan-c"): "stall-1",  # 기준 칸 (scan ESP들)
    ("pi-1", "scan-ap"): "stall-1",
    ("pi-1", "rssi-2"): "stall-2",
    ("pi-1", "rssi-3"): "stall-3",
}


def test_multi_room_waits_for_rssi_comparison_then_picks_loudest_room():
    from rafi.rf.judge_ws import RoomRule

    judge = WsJudge(DEFAULT_PARAMS, ROOMS, RoomRule(compare_ticks=2, wait_sec=12))
    t = ticks(6)
    scan_only = [link(sensor="scan-c", rssi_tx=-68)]
    followed = [*scan_only, link(sensor="rssi-2", rssi_tx=-63), link(sensor="rssi-3", rssi_tx=-47)]
    assert feed(judge, t[:2], scan_only) == []  # 후보 2틱이지만 다른 칸 ESP가 아직 안 들었다
    assert feed(judge, t[2:3], followed) == []  # 비교 틱 1개
    [(detection, room)] = feed(judge, t[3:4], followed)
    assert room == "stall-3"
    note = next(r for r in detection.reasons if r.startswith("칸 "))
    assert "stall-3" in note and "-47" in note and "stall-2" in note and "구분 약함" not in note


def test_multi_room_falls_back_after_wait():
    from rafi.rf.judge_ws import RoomRule

    judge = WsJudge(DEFAULT_PARAMS, ROOMS, RoomRule(wait_sec=6))
    out = feed(judge, ticks(5), [link(sensor="scan-c", rssi_tx=-60)])
    [(detection, room)] = out
    assert room == "stall-1"
    assert any("칸 비교 없음" in r for r in detection.reasons)
    assert detection.event_start == T0 - timedelta(seconds=30)  # 시작 시각은 미루지 않는다


def test_multi_room_weak_margin_is_flagged_and_few_samples_ignored():
    from rafi.rf.judge_ws import RoomRule

    judge = WsJudge(DEFAULT_PARAMS, ROOMS, RoomRule(margin_db=3, min_rssi_n=5))
    links = [
        link(sensor="scan-c", rssi_tx=-60),
        link(sensor="rssi-2", rssi_tx=-59),
        link(sensor="rssi-3", rssi_tx=-40, rssi_n=3),  # 표본이 적어 비교에서 뺀다
    ]
    [(detection, room)] = feed(judge, ticks(2), links)
    assert room == "stall-2"
    assert any("구분 약함" in r for r in detection.reasons)


def test_single_room_device_does_not_wait():
    judge = WsJudge(DEFAULT_PARAMS, {("pi-1", "s1"): "stall-1", ("pi-1", "s2"): "stall-1"})
    assert len(feed(judge, ticks(2), [link(sensor="s1")])) == 1


def test_latest_scores_show_room_rssi():
    judge = WsJudge(DEFAULT_PARAMS, ROOMS)
    feed(judge, ticks(1), [link(sensor="scan-c", rssi_tx=-70), link(sensor="rssi-3", rssi_tx=-45)])
    [score] = judge.latest["pi-1"][1]
    assert score.rooms == {"stall-1": -70, "stall-3": -45}


# ---------- 사건 중 칸 이동 (rf_room.move_db) · 최신 틱 근거

STALLS = {("pi-1", "scan-c"): "stall-1", ("pi-1", "rssi-2"): "stall-2"}


def two_stalls(stall1: float, stall2: float, **changes) -> list[dict]:
    return [link(sensor="scan-c", rssi_tx=stall1, **changes), link(sensor="rssi-2", rssi_tx=stall2, **changes)]


def move_rule(**changes):
    from rafi.rf.judge_ws import RoomRule

    return RoomRule(**{"move_db": 3, "move_ticks": 3, "move_window": 4, "move_hold_sec": 0, **changes})


def test_room_stays_by_default_after_camera_moves():
    from rafi.rf.judge_ws import RoomRule

    judge = WsJudge(DEFAULT_PARAMS, STALLS, RoomRule())
    t = ticks(30)
    out = feed(judge, t[:10], two_stalls(-40, -60)) + feed(judge, t[10:], two_stalls(-62, -38))
    assert {room for _, room in out} == {"stall-1"}  # 예전과 같다: 시작한 칸에 머문다
    assert len({d.event_id for d, _ in out}) == 1


def test_camera_move_ends_event_and_starts_new_one_in_new_room():
    judge = WsJudge(DEFAULT_PARAMS, STALLS, move_rule())
    t = ticks(30)
    before = feed(judge, t[:10], two_stalls(-40, -60))
    assert {room for _, room in before} == {"stall-1"}
    first_id = before[0][0].event_id

    waiting = feed(judge, t[10:12], two_stalls(-62, -38))  # 이동 표 2개: 아직 안 옮긴다 (정기 갱신만)
    assert all(d.event_id == first_id and room == "stall-1" for d, room in waiting)
    [(old, old_room), (new, new_room)] = feed(judge, t[12:13], two_stalls(-62, -38))  # 3개째
    assert (old.event_id, old_room) == (first_id, "stall-1")
    assert any(r.startswith("칸 이동: ") and "stall-2에서 새 사건" in r for r in old.reasons)
    assert new_room == "stall-2" and new.event_id != first_id
    assert new.event_start == t[12] - timedelta(seconds=30)  # 새 사건은 옮긴 틱의 창에서 시작한다
    assert any(r.startswith("칸 stall-2: stall-1에서 옮겨 옴") for r in new.reasons)

    after = feed(judge, t[13:], two_stalls(-62, -38))
    assert after and all(d.event_id == new.event_id and room == "stall-2" for d, room in after)


def test_small_or_scattered_lead_does_not_move():
    judge = WsJudge(DEFAULT_PARAMS, STALLS, move_rule())
    t = ticks(40)
    out = feed(judge, t[:6], two_stalls(-50, -60))
    out += feed(judge, t[6:20], two_stalls(-55, -53))  # 2번 칸이 2 dB만 앞섬 (기준 3 dB 미만)
    for i, at in enumerate(t[20:]):  # 3 dB 이상 앞선 틱이 4틱 중 2틱뿐
        out += feed(judge, [at], two_stalls(-60, -50) if i % 2 else two_stalls(-50, -60))
    assert {room for _, room in out} == {"stall-1"}
    assert len({d.event_id for d, _ in out}) == 1


def test_room_is_held_for_move_hold_sec():
    judge = WsJudge(DEFAULT_PARAMS, STALLS, move_rule(move_hold_sec=30))
    t = ticks(40)
    start = feed(judge, t[:2], two_stalls(-40, -60))  # 사건 시작 (t[1])
    moved = feed(judge, t[2:], two_stalls(-62, -38))
    switch = [d for d, room in moved if room == "stall-2"][0]
    assert {d.event_id for d, room in start} != {switch.event_id}
    switch_tick = switch.event_end
    assert (switch_tick - t[1]).total_seconds() >= 30  # 시작 뒤 30초 동안은 옮기지 않았다


def test_evidence_follows_latest_tick_but_score_keeps_best():
    judge = WsJudge(DEFAULT_PARAMS)
    t = ticks(12)
    feed(judge, t[:2], [link()])
    out = feed(judge, t[2:], [link(rate=60.0, rev_rate=10.0, floor3=0.2)])  # 송신량이 줄고 지속성 점수를 잃었다
    detection, _ = out[-1]
    assert any("송신량 60 pps" in r for r in detection.reasons)
    assert any("최근 5점" in r and "최고 5.5/5.5점" in r for r in detection.reasons)
    first, _ = feed(WsJudge(DEFAULT_PARAMS), t[:2], [link()])[0]
    assert detection.score == first.score  # 판단 점수는 최고점을 쓴다 (갱신마다 흔들리지 않게)
