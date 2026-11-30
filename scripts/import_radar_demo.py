"""RadarStudio 저장 예측을 대시보드 클립으로 변환한다. 원본은 수정하지 않는다."""

import argparse
import hashlib
import json
from pathlib import Path


def convert(sample: dict, source_hash: str) -> dict:
    if sample["schema"] != "radarstudio_demo_v1":
        raise ValueError("지원하지 않는 자료 형식")
    if sample["skeleton_coordinate_frame"] != "camera_world_relative_hips":
        raise ValueError("지원하지 않는 관절 좌표계")
    display = sample["display"]
    rotation = display["skeleton_rotation"]
    order, signs = display["skeleton_axis_order"], display["skeleton_axis_sign"]
    frames = []
    for frame in sample["frames"]:
        skeleton = frame["skeleton"]
        if skeleton is None:
            frames.append([frame["time_ms"], None, None])
            continue
        xyz = []
        for point in skeleton["joints_3d"]:
            local = [point[axis] * sign for axis, sign in zip(order, signs, strict=True)]
            rotated = [sum(a * b for a, b in zip(row, local, strict=True)) * 100 for row in rotation]
            # 미리보기의 z-up 좌표를 기존 pelvis (x 오른쪽, y 아래, z 깊이) 형식으로 저장.
            xyz.extend(round(v, 4) for v in [rotated[0], -rotated[2], rotated[1]])
        frames.append([frame["time_ms"], xyz, "".join("1" if v else "0" for v in skeleton["joint_valid"])])
    names = sample["joint_names"]
    return {
        "format": "rafi-pose-clip/1", "source": "radar_estimate",
        "session_id": sample["session_id"], "source_sha256": source_hash,
        "note": "레이더 예측 실측 촬영 자료. 경보 구간·위치·머리 형상은 화면 시연용이며 실제 검출 결과가 아니다.",
        "event_id_prefix": "radar-1-pose-demo-radar12-", "start": None,
        "event_offset_ms": 0, "duration_ms": sample["duration_ms"],
        "frame": "pelvis", "units": "cm", "presmoothed": True,
        "display_calibrated": False, "display_head": "torso-derived",
        "placement": {
            "basis": "fixture_ankle_midpoint",
            "fixture": "toilet", "yaw_deg": 160,
            "offset_cm": {"x": 9, "y": 0}, "ankle_height_cm": 4,
            "provenance": "video_visual_alignment",
            "note": "영상의 변기 앞 양발 위치를 기준으로 정렬. 실측 외부 보정이나 이동 궤적이 아니다.",
        },
        "joints": names, "bones": sample["connections"],
        "hands": [names.index(n) for n in ("left_wrist", "right_wrist")],
        "feet": [names.index(n) for n in ("left_ankle", "right_ankle")],
        "frames": frames,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    clip = convert(json.loads(raw), hashlib.sha256(raw).hexdigest())
    args.output.write_text(json.dumps(clip, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(clip['frames'])} frames -> {args.output}")
