"""RF 가중 점수표 (rf/ws.py)."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from rf_links_helpers import CAMERA, UPLOAD, link

from rafi.common.messages import RfLink
from rafi.rf.ws import DEFAULT_PARAMS, WsParams, load_ws_params, score_link

REPO_WS = Path(__file__).parents[1] / "config" / "rf_ws.yaml"


def score(**changes):
    return score_link(RfLink.model_validate(link(**changes)))


def test_repo_file_is_ws_v1_defaults():
    params = load_ws_params(REPO_WS)
    assert params == DEFAULT_PARAMS
    assert params.version == "ws-v1"
    assert params.max_points == 5.5


def test_camera_link_gets_full_points():
    result = score_link(RfLink.model_validate(CAMERA))
    assert result.points == 5.5
    assert result.score == 1.0
    assert result.candidate


def test_upload_is_not_candidate():
    result = score_link(RfLink.model_validate(UPLOAD))
    assert result.points == 0.5  # 지속성만
    assert not result.candidate


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"rate": 19.9}, "송신량"),
        ({"peak_hz": 7.9}, "피크"),
        ({"peak_hz": 32.1}, "피크"),
        ({"peak_hz": None}, "피크"),
        ({"rate": 40.0, "rev_rate": 30.0}, "방향 비"),  # 영상통화처럼 양방향
    ],
)
def test_gates(changes, reason):
    result = score(**changes)
    assert result.points == 0
    assert reason in result.reasons[0]


def test_band_edges_are_inclusive():
    assert score(peak_hz=8.0).points == 5.5
    assert score(peak_hz=32.0).points == 5.5


def test_ratio_uses_rev_floor():
    # 반대 방향이 0이면 0.5로 나눈다 (키트 analyze_pkt와 같음)
    assert score(rate=20.0, rev_rate=0.0).ratio == 40.0


@pytest.mark.parametrize(
    ("strength", "beat"),
    [(99.9, 0), (100, 2), (299, 2), (300, 3), (None, 0)],
)
def test_beat_levels(strength, beat):
    assert score(peak_strength=strength).points == beat + 2 + 0.5


@pytest.mark.parametrize("hz", [9.766, 19.53, 29.30, 9.67])
def test_beacon_multiples_get_no_beat(hz):
    assert score(peak_hz=hz).points == 2.5


def test_packets_per_ba_only_counts_for_ba_links():
    assert score(pkts_per_ba=6.0).points == 5.5
    assert score(pkts_per_ba=6.01).points == 3.5
    assert score(src="data", pkts_per_ba=None).points == 3.5


def test_floor():
    assert score(floor3=0.5).points == 5.5
    assert score(floor3=0.49).points == 5.0
    assert score(floor3=None).points == 5.0


def test_cut():
    assert score(peak_strength=150).candidate  # 2 + 2 + 0.5 = 4.5
    assert not score(peak_strength=150, floor3=0.0, pkts_per_ba=8).candidate  # 2점


def test_skip_ap_tx_option():
    params = WsParams(version="try", gates={"skip_ap_tx": True})
    assert score_link(RfLink.model_validate(link(tx_is_ap=True)), params).points == 0
    assert score_link(RfLink.model_validate(link(tx_is_ap=True))).points == 5.5


def test_tuned_file_needs_new_version(tmp_path):
    data = yaml.safe_load(REPO_WS.read_text(encoding="utf-8"))
    data["cut"] = 3.5
    path = tmp_path / "ws.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="version"):
        load_ws_params(path)

    data["version"] = "ws-v2-try1"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    params = load_ws_params(path)
    assert params.cut == 3.5
    three_and_half = RfLink.model_validate(link(pkts_per_ba=8))  # 주기성 3 + 지속성 0.5
    assert score_link(three_and_half, params).candidate
    assert not score_link(three_and_half).candidate


def test_max_points_follows_items():
    params = WsParams(version="try", floor={"min": 0.5, "points": 1.0})
    assert params.max_points == 6.0
    assert score_link(RfLink.model_validate(CAMERA), params).score == 1.0


@pytest.mark.parametrize(
    "changes",
    [
        {"cut": 6.0},  # 만점보다 큼
        {"gates": {"band_hz": [32, 8]}},
        {"beat": {"levels": []}},
        {"unknown": 1},  # 오타는 거부
    ],
)
def test_invalid_params_are_rejected(changes):
    with pytest.raises(ValidationError):
        WsParams.model_validate({"version": "try", **changes})
