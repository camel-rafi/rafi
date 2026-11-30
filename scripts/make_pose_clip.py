"""RadarStudio 대시보드 샘플(sample.json)에서 자세만 뽑아 대시보드 자세 클립으로 바꾼다.

형식은 docs/pose-clip.md를 따른다. 영상과 레이더 점은 담지 않는다.
사건 앞뒤로 정한 길이만 남긴다 (기본: 사건 시작 10초 전 ~ 끝 5초 뒤).

예 (rafi 폴더에서):
  python scripts/make_pose_clip.py "...\\dashboard_sample\\sample.json" ^
      src/rafi/dashboard/static/demo/pose/sample-20261116.json --event 21.5 35.5
"""

import argparse
import json
from pathlib import Path

FORMAT = "rafi-pose-clip/1"

# MediaPipe Pose 33개 관절 (번호 순서)
MEDIAPIPE_JOINTS = [
    "nose", "left_eye_inner", "left_eye", "left_eye_outer", "right_eye_inner", "right_eye",
    "right_eye_outer", "left_ear", "right_ear", "mouth_left", "mouth_right",
    "left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_wrist", "right_wrist",
    "left_pinky", "right_pinky", "left_index", "right_index", "left_thumb", "right_thumb",
    "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle", "right_ankle",
    "left_heel", "right_heel", "left_foot_index", "right_foot_index",
]
FACE = range(0, 11)  # 얼굴 관절끼리의 선은 그리지 않고 머리 원으로 대신한다


def convert(sample: dict, event_s: tuple[float, float], before_s: float, after_s: float, event_id_prefix: str) -> dict:
    if sample.get("skeleton_frame") != "camera_world_relative_hips":
        raise SystemExit(f"지원하지 않는 자세 좌표입니다: {sample.get('skeleton_frame')}")
    start_ms = (event_s[0] - before_s) * 1000
    end_ms = (event_s[1] + after_s) * 1000

    frames = []
    for camera in sample["camera_frames"]:
        t = camera["recording_time_ms"]
        if not start_ms <= t <= end_ms:
            continue
        skeleton = camera["skeleton"]
        if skeleton is None:
            frames.append([round(t - start_ms), None, None])  # 이 장면은 자세를 못 찾음
            continue
        xyz = [round(v * 100) for joint in skeleton["joints_3d"] for v in joint]  # m → cm
        valid = "".join("1" if ok else "0" for ok in skeleton["joint_valid"])
        frames.append([round(t - start_ms), xyz, valid])
    if not frames:
        raise SystemExit("남은 장면이 없습니다. --event 범위를 확인하세요")

    bones = [[a, b] for a, b in sample["connections"] if not (a in FACE and b in FACE)]
    return {
        "format": FORMAT,
        "source": "camera_reference",
        "note": f"카메라 영상에서 MediaPipe로 추정한 참조 자세 (RadarStudio {sample['session_id']}). 시연 자료",
        "event_id_prefix": event_id_prefix,
        "start": None,  # 시연 자료는 실제 시각이 없다. 사건 시작에 맞춘다
        "event_offset_ms": round(before_s * 1000),
        "duration_ms": round(end_ms - start_ms),
        "frame": "pelvis",
        "units": "cm",
        "joints": MEDIAPIPE_JOINTS,
        "bones": bones,
        "head": [7, 8],
        "hands": [15, 16],
        "hand_detail": [17, 18, 19, 20, 21, 22],
        "feet": [27, 28, 29, 30, 31, 32],
        "frames": frames,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="RadarStudio 샘플 → 대시보드 자세 클립")
    parser.add_argument("sample", type=Path, help="RadarStudio dashboard_sample/sample.json")
    parser.add_argument("out", type=Path, help="만들 클립 파일")
    parser.add_argument("--event", type=float, nargs=2, metavar=("START", "END"), required=True,
                        help="녹화 안에서 사건으로 보일 구간(초)")
    parser.add_argument("--before", type=float, default=10, help="사건 시작 전 남길 초 (기본 10)")
    parser.add_argument("--after", type=float, default=5, help="사건 끝 뒤 남길 초 (기본 5)")
    parser.add_argument("--event-id-prefix", default="radar-1-pose-demo-",
                        help="이 접두어로 시작하는 레이더 사건에 붙는다 (가짜 송신기 pose-demo)")
    args = parser.parse_args()

    sample = json.loads(args.sample.read_text(encoding="utf-8"))
    if sample.get("schema") != "radarstudio_dashboard_sample_v1":
        raise SystemExit(f"지원하지 않는 샘플 형식입니다: {sample.get('schema')}")
    clip = convert(sample, tuple(args.event), args.before, args.after, args.event_id_prefix)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(clip, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{args.out}: 장면 {len(clip['frames'])}개, {clip['duration_ms'] / 1000:.1f}초, "
          f"{args.out.stat().st_size / 1024:.0f}KB")


if __name__ == "__main__":
    main()
