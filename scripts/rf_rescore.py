"""저장된 rf.links를 다른 점수표로 다시 채점한다 (서버를 켜지 않고 조정 결과를 미리 본다).

입력은 서버 DB(data/rafi.db의 messages 표)나 Pi가 저장한 JSONL(--save-jsonl)이다.
점수표는 --ws로 여러 개 줄 수 있고, 첫 번째를 기준으로 기기별 후보 틱·사건 수를 나란히 보여준다.

예)
  python scripts/rf_rescore.py --db data/rafi.db --ws config/rf_ws.yaml --ws config/rf_ws_try.yaml
  python scripts/rf_rescore.py --jsonl pi_links.jsonl --ws config/rf_ws.yaml --out out/rescore
  python scripts/rf_rescore.py --db data/rafi.db --since 2026-11-27T14:00:00+09:00 --device pi-1

나오는 파일 (--out을 주면): 점수표마다 ticks_<version>.csv(틱·기기별 점수), events_<version>.csv(사건)
점수표 파일을 바꿔도 서버에 적용되지 않는다. 적용은 config/rf_ws.yaml 맨 위 설명을 따른다.
"""

import argparse
import csv
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from rafi.common.messages import RfLinksMessage, parse_sensor_message
from rafi.rf.judge_ws import WsJudge
from rafi.rf.ws import DEFAULT_PARAMS, WsParams, load_ws_params


def read_db(path: Path) -> list[dict]:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    rows = db.execute("SELECT raw_json FROM messages WHERE type = 'rf.links' ORDER BY rowid")
    out = [json.loads(raw) for (raw,) in rows]
    db.close()
    return out


def read_jsonl(path: Path) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                data = json.loads(line)
                if data.get("type") == "rf.links":
                    out.append(data)
    return out


def load_messages(args: argparse.Namespace) -> list[RfLinksMessage]:
    raw: list[dict] = []
    for path in args.db or []:
        raw += read_db(Path(path))
    for path in args.jsonl or []:
        raw += read_jsonl(Path(path))
    messages, bad = [], 0
    for data in raw:
        try:
            message = parse_sensor_message(data)
        except ValidationError:
            bad += 1
            continue
        if args.device and message.device_id not in args.device:
            continue
        end = message.payload.window_end
        if (args.since and end < args.since) or (args.until and end > args.until):
            continue
        messages.append(message)
    if bad:
        print(f"[주의] 규격에 맞지 않아 건너뛴 메시지 {bad}개", file=sys.stderr)
    # 같은 틱이 DB와 JSONL에 모두 있으면 한 번만 쓴다
    unique = {(m.device_id, m.payload.window_end): m for m in messages}
    return sorted(unique.values(), key=lambda m: (m.payload.window_end, m.device_id))


def rescore(messages: list[RfLinksMessage], params: WsParams) -> tuple[list[dict], list[dict]]:
    judge = WsJudge(params)
    ticks: list[dict] = []
    events: dict[str, dict] = {}
    for message in messages:
        device_id, payload = message.device_id, message.payload
        detections = judge.update(device_id, payload)
        _, scores = judge.latest[device_id]
        for s in scores:
            ticks.append(
                {
                    "window_end": payload.window_end.isoformat(),
                    "device_id": device_id,
                    "tx": s.tx,
                    "label": s.label or "",
                    "sensor": s.sensor,
                    "channel": s.channel,
                    "points": s.points,
                    "score": round(s.score, 4),
                    "candidate": int(s.candidate),
                    "in_event": int(s.in_event),
                    "reasons": " / ".join(s.reasons),
                }
            )
        labels = {link.tx: link.label for link in payload.links if link.label}
        for detection, _room in detections:
            event = events.setdefault(
                detection.event_id,
                {
                    "event_id": detection.event_id,
                    "device_id": device_id,
                    "tx": detection.device,
                    "label": labels.get(detection.device, ""),
                    "start": detection.event_start,
                    "end": detection.event_end,
                    "max_score": detection.score,
                    "messages": 0,
                },
            )
            event["end"] = max(event["end"], detection.event_end)
            event["max_score"] = max(event["max_score"], detection.score)
            event["messages"] += 1
    rows = []
    for event in events.values():
        rows.append(
            {
                **event,
                "start": event["start"].isoformat(),
                "end": event["end"].isoformat(),
                "duration_s": round((event["end"] - event["start"]).total_seconds(), 1),
            }
        )
    return ticks, rows


def summarize(results: dict[str, tuple[list[dict], list[dict]]]) -> None:
    versions = list(results)
    per_tx: dict[tuple[str, str], dict] = defaultdict(dict)
    for version, (ticks, events) in results.items():
        for t in ticks:
            entry = per_tx[(t["device_id"], t["tx"])]
            entry.setdefault("label", t["label"])
            entry.setdefault("seen", 0)
            if version == versions[0]:
                entry["seen"] += 1
            entry[version] = entry.get(version, [0, 0])
            entry[version][0] += t["candidate"]
        for e in events:
            entry = per_tx[(e["device_id"], e["tx"])]
            entry[version] = entry.get(version, [0, 0])
            entry[version][1] += 1

    header = f"{'Pi':8} {'기기':14} {'이름':10} {'틱':>6}  " + "  ".join(f"{v[:18]:>18}" for v in versions)
    print(header)
    print(f"{'':8} {'':14} {'':10} {'':>6}  " + "  ".join(f"{'후보틱/사건':>18}" for _ in versions))
    rows = sorted(per_tx.items(), key=lambda kv: -max(kv[1].get(v, [0, 0])[0] for v in versions))
    for (device_id, tx), entry in rows:
        if not any(entry.get(v, [0, 0])[0] for v in versions):
            continue  # 어느 점수표로도 후보가 아닌 기기는 줄인다
        cells = "  ".join(f"{'{}/{}'.format(*entry.get(v, [0, 0])):>18}" for v in versions)
        print(f"{device_id:8} {tx:14} {entry.get('label', '')[:10]:10} {entry.get('seen', 0):>6}  {cells}")
    quiet = sum(1 for e in per_tx.values() if not any(e.get(v, [0, 0])[0] for v in versions))
    print(f"(후보가 한 번도 없던 기기 {quiet}개는 생략)")


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", action="append", help="서버 DB (data/rafi.db). 여러 번 줄 수 있다")
    parser.add_argument("--jsonl", action="append", help="Pi가 저장한 JSONL. 여러 번 줄 수 있다")
    parser.add_argument("--ws", action="append", help="점수표 YAML. 없으면 ws-v1 기본값. 여러 번 주면 비교")
    parser.add_argument("--device", action="append", help="이 Pi(device_id)만")
    parser.add_argument("--since", type=datetime.fromisoformat, help="window_end가 이 시각 이후 (시간대 포함)")
    parser.add_argument("--until", type=datetime.fromisoformat, help="window_end가 이 시각 이전")
    parser.add_argument("--out", type=Path, help="CSV를 쓸 폴더")
    args = parser.parse_args(argv)
    if not args.db and not args.jsonl:
        parser.error("--db 또는 --jsonl이 필요합니다")

    try:
        params_list = [load_ws_params(p) for p in args.ws] if args.ws else [DEFAULT_PARAMS]
    except (OSError, ValueError) as e:  # 파일 없음, 값 오류, version을 안 바꾼 조정
        parser.error(str(e))
    versions = [p.version for p in params_list]
    if len(set(versions)) != len(versions):
        parser.error(f"점수표 version이 겹칩니다: {versions}")

    messages = load_messages(args)
    if not messages:
        print("rf.links 메시지가 없습니다")
        return 1
    first, last = messages[0].payload.window_end, messages[-1].payload.window_end
    print(f"rf.links {len(messages)}틱 · {first:%m-%d %H:%M:%S} ~ {last:%m-%d %H:%M:%S}")
    for params in params_list:
        print(f"  {params.version}: 만점 {params.max_points:g}, 후보 {params.cut:g}점 이상, "
              f"시작 {params.event.on_ticks}틱 / 끝 {params.event.off_ticks}틱")

    results = {params.version: rescore(messages, params) for params in params_list}
    summarize(results)

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for version, (ticks, events) in results.items():
            write_csv(args.out / f"ticks_{version}.csv", ticks)
            write_csv(args.out / f"events_{version}.csv", events)
        print(f"CSV: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
