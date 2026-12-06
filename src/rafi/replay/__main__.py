"""실험 기록 재생: 기록 폴더 하나를 그때와 같은 간격으로 다시 흘려보낸다.

  python -m rafi.replay data/experiments/20261204-173122
  python -m rafi.replay <기록 폴더> --port 8001 --points-port 29172

하는 일
  1. 재생 전용 서버를 띄운다 (기본 http://127.0.0.1:8001). 기록에 저장된 rafi.yaml·RF 점수표를 쓰고,
     DB는 data/replays/<기록 id>-<재생 시각>/에 새로 만든다. 실제 서버의 DB와 섞이지 않는다.
  2. 레이더·RF 메시지를 원래 간격대로 보낸다 (시각은 재생 시각으로 옮긴다). RF 점수와 융합은 서버가 다시 한다.
  3. 자세를 원래 간격대로 넣는다 (실시간 자세 화면, 경보의 자세 다시 보기).
  4. 포인트클라우드가 있으면 --points-port(기본 29172)와 --http-port(기본 8000)를 열어 둔다. Radar Studio의
     Auto Connect를 누르면 에뮬레이터처럼 이 PC를 장치로 찾아 붙고, 그때부터 포인트클라우드가 나온다.
  5. 시각 메모는 그 시각이 되면 여기 출력한다.
  6. 끝나면 새로 난 경보를 그때 경보와 비교해 출력하고, 서버는 Ctrl+C를 누를 때까지 켜 둔다 (화면을 더 볼 수 있게).

재생은 실제 속도(1배)만 한다. RF 점수와 융합 시간창이 서버의 실제 시각으로 돌아서, 빠르게 돌리면 판단이 달라진다.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx
import uvicorn

from rafi.replay import compare
from rafi.replay.player import Player
from rafi.replay.points import PointsServer
from rafi.replay.recording import Line, Recording, load
from rafi.rf.ws import WsParams
from rafi.server.app import create_app
from rafi.server.replay_state import ReplayNote, ReplayState

DEFAULT_OUT = Path("data/replays")
SETTLE_SEC = 5.0  # 다 보낸 뒤 서버가 마지막 판단을 마칠 때까지 기다리는 시간


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rafi.replay", description="실험 기록 재생")
    ap.add_argument("folder", help="기록 폴더 (meta.json이 있는 곳)")
    ap.add_argument("--host", default="127.0.0.1", help="재생 서버 주소 (다른 PC에서 대시보드를 보려면 0.0.0.0)")
    ap.add_argument("--port", type=int, default=8001, help="재생 서버 포트 (기본 8001)")
    ap.add_argument("--points-host", default="0.0.0.0", help="포인트클라우드 포트를 열 주소 (Studio가 LAN 주소로 찾으므로 기본 0.0.0.0)")
    ap.add_argument("--points-port", type=int, default=29172, help="Studio가 붙을 포인트클라우드 포트. 0이면 열지 않음")
    ap.add_argument("--http-port", type=int, default=8000, help="Studio Auto Connect가 장치로 알아보는 HTTP 응답 포트. 0이면 열지 않음")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="재생 DB를 만들 폴더")
    ap.add_argument("--now", action="store_true", help="Enter를 기다리지 않고 바로 재생")
    ap.add_argument("--exit", action="store_true", help="비교를 출력하고 서버를 끈다")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)  # 파일로 돌려 받아도 줄마다 바로 보이게

    try:
        recording = load(args.folder)
    except (FileNotFoundError, ValueError, KeyError) as e:
        print(f"[오류] 기록을 읽지 못했습니다: {e}", file=sys.stderr)
        return 1
    print_summary(recording)

    folder = Path(args.out) / f"{recording.meta['id']}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    try:
        app = build_app(recording, folder)
    except ValueError as e:
        print(f"[오류] {e}", file=sys.stderr)
        return 1

    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="replay-server", daemon=True)
    thread.start()
    if not wait_started(server, thread):
        print(f"[오류] 재생 서버를 켜지 못했습니다. 포트 {args.port}가 쓰이고 있으면 --port로 바꾸세요.", file=sys.stderr)
        return 1
    url = f"http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port}"
    print(f"재생 대시보드: {url}/")
    print(f"재생 DB: {folder}")

    points = open_points(recording, args.points_host, args.points_port, args.http_port)

    client = httpx.Client(base_url=url, timeout=10)
    # 재생 대시보드의 '재생 중' 줄에 보일 상태. 바뀔 때마다 서버에 알린다
    state = ReplayState(
        recording_id=recording.meta["id"],
        memo=recording.meta.get("memo", ""),
        recorded_at=recording.started_at,
        duration_s=round(recording.duration_s, 1),
        status="waiting",
    )

    def publish(**changes) -> None:
        nonlocal state
        state = state.model_copy(update=changes)
        post_put(client, "/api/v1/replay/state", state.model_dump(mode="json"))

    def on_note(line: Line) -> None:
        print_note(line)
        note = ReplayNote(offset_s=max(0.0, line.offset_s), at=line.data["at"], text=line.data["text"])
        publish(notes=[*state.notes, note])

    publish()
    player = Player(
        recording,
        post_message=lambda body: post(client, "/api/v1/messages", body),
        post_pose=lambda frame: post(client, "/api/v1/replay/pose", frame)[0],
        points=points,
        on_note=on_note,
        on_progress=progress_printer(recording.duration_s),
        on_start=lambda at: publish(status="playing", started_at=at),
    )
    try:
        if not args.now:
            input("대시보드(와 Studio)를 열고 Enter를 누르면 재생을 시작합니다… ")
        print(f"재생 시작 ({fmt(recording.duration_s)})")
        result = player.run()
    except KeyboardInterrupt:
        player.stop()
        print("\n재생을 멈췄습니다.")
        result = player.result
        result.stopped = True
    publish(status="stopped" if result.stopped else "done")

    print(
        f"보냄: 메시지 {result.messages} · 자세 {result.pose} · 포인트클라우드 {result.points} · 메모 {result.notes}"
        + (f" · 받지 않은 메시지 {len(result.rejected)}" if result.rejected else "")
    )
    for reason in result.rejected[:10]:
        print(f"  [받지 않음] {reason}")

    if not result.stopped:
        time.sleep(SETTLE_SEC)
    replayed = client.get("/api/v1/alerts", params={"limit": 500}).json()
    text = compare.report(compare.compare(recording.alerts, replayed)) + compare.note_carried_over(recording.alerts)
    if result.stopped:
        text += "\n  (끝까지 재생하지 않아 비교가 맞지 않을 수 있습니다)"
    print(text)
    (folder / "replay_report.txt").write_text(text + "\n", encoding="utf-8")

    if not args.exit:
        print(f"서버를 켜 둡니다: {url}/  (끄려면 Ctrl+C)")
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    server.should_exit = True
    thread.join(timeout=10)
    if points:
        points.close()
    client.close()
    return 0


def build_app(recording: Recording, folder: Path):
    """기록에 남은 설정 그대로 재생 서버를 만든다."""
    config_yaml = recording.meta.get("config_yaml")
    if not config_yaml:
        raise ValueError("기록에 서버 설정(config_yaml)이 없습니다")
    folder.mkdir(parents=True, exist_ok=True)
    config_path = folder / "rafi.yaml"
    config_path.write_text(config_yaml, encoding="utf-8")
    try:
        params = WsParams.model_validate(recording.meta.get("rf_params") or {})
    except ValueError as e:
        raise ValueError(f"기록의 RF 점수표를 읽지 못했습니다: {e}") from e
    return create_app(config_path, folder / "rafi.db", rf_params=params, replay=True)


def wait_started(server: uvicorn.Server, thread: threading.Thread, timeout: float = 15.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if server.started:
            return True
        if not thread.is_alive():
            return False
        time.sleep(0.05)
    return False


def open_points(recording: Recording, host: str, port: int, http_port: int = 0) -> PointsServer | None:
    if recording.points_path is None:
        print("포인트클라우드: 이 기록에는 없습니다")
        return None
    if port == 0:
        print("포인트클라우드: 열지 않음 (--points-port 0)")
        return None
    try:
        points = PointsServer(host, port, http_port or None)
    except OSError as e:
        print(f"[주의] 포인트클라우드 포트 {host}:{port}를 열지 못해 포인트클라우드 없이 재생합니다 ({e}).")
        print("       중계기나 에뮬레이터가 그 포트를 쓰고 있으면 끄거나 --points-port로 바꾸세요.")
        return None
    if points.http_error is not None:
        print(f"[주의] HTTP 포트 {host}:{http_port}를 열지 못했습니다 ({points.http_error}).")
        print("       Studio의 Auto Connect가 이 PC를 못 찾을 수 있습니다. 에뮬레이터·중계기를 끄거나 --http-port를 확인하세요.")
    elif http_port:
        print(f"포인트클라우드: Radar Studio에서 Auto Connect를 누르세요 (스트림 {port}, HTTP {http_port})")
    else:
        print(f"포인트클라우드: Radar Studio를 {host}:{port}에 붙이세요")
    return points


def post(client: httpx.Client, path: str, body: dict) -> tuple[int, str]:
    try:
        response = client.post(path, json=body)
    except httpx.HTTPError as e:
        return 599, type(e).__name__
    detail = "" if response.status_code < 300 else response.text[:200]
    return response.status_code, detail


def post_put(client: httpx.Client, path: str, body: dict) -> None:
    try:
        client.put(path, json=body)
    except httpx.HTTPError:
        pass  # 화면 표시용이라 실패해도 재생은 계속한다


def print_summary(recording: Recording) -> None:
    meta = recording.meta
    print(f"기록 {meta['id']} · {meta['started_at'][:19].replace('T', ' ')} 시작 · {fmt(recording.duration_s)}")
    if meta.get("memo"):
        print(f"  메모: {meta['memo']}")
    counts = meta.get("counts", {})
    print(
        f"  메시지 {len(recording.messages)} · 자세 {len(recording.pose)} · 포인트클라우드 {counts.get('points', 0)}"
        f" · 경보 {len(recording.alerts)} · 시각 메모 {len(recording.notes)}"
    )
    if not meta.get("ended_at"):
        print("  (끝나지 않은 기록: 서버가 도중에 꺼졌습니다. 남은 데까지 재생합니다)")


def print_note(line: Line) -> None:
    at = line.data["at"][11:19]
    print(f"[메모 {fmt(line.offset_s)} · 그때 {at}] {line.data['text']}", flush=True)


def progress_printer(total: float):
    state = {"next": 10.0}

    def show(offset: float) -> None:
        if offset >= state["next"]:
            state["next"] = offset + 10.0
            print(f"  … {fmt(offset)} / {fmt(total)}", flush=True)

    return show


def fmt(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


if __name__ == "__main__":
    raise SystemExit(main())
