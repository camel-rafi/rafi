"""Raspberry Pi RF 수집기 (schema 1.1).

ESP32-C6 여러 대(USB)가 보내는 프레임 줄을 받아 링크별 특징(feat-v1)을 2초마다 계산해
rf.links로 서버에 보낸다. 점수와 경보 판단은 서버(rafi.rf.ws, rafi.rf.judge_ws)가 한다.
진짜 MAC은 Pi 밖으로 나가지 않는다 (privacy.py가 별칭으로 바꾼다).

실행: python -m rafi.rf.collector run --config data/rf_pi.yaml
"""

FEATURE_VERSION = "feat-v1"  # 채널 고정
FEATURE_VERSION_HOP = "feat-v2h"  # 채널 순회 + 배율 보정
