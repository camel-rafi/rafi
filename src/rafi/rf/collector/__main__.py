"""Pi RF 수집기 실행.

  python -m rafi.rf.collector run --config data/rf_pi.yaml            # ESP를 읽어 서버로 보낸다
  python -m rafi.rf.collector replay --config data/rf_pi.yaml \\
      --log s1=run_1125.log --post http://127.0.0.1:8000 --jsonl out/links.jsonl   # 기록을 다시 흘려 본다
  python -m rafi.rf.collector ports [--probe]                          # 꽂힌 ESP 포트 이름 (--probe: MAC까지 물어 설정 줄 출력)
  python -m rafi.rf.collector check --config data/rf_pi.yaml [--probe] [--find-server]  # 켜기 전 점검: 포트·서버·전원·시계·Wi-Fi
"""

import argparse
import heapq
import json
import queue
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from rafi.rf.collector import system
from rafi.rf.collector.collector import Collector
from rafi.rf.collector.config import load_collector_config
from rafi.rf.collector.lines import parse_info, split_pc
from rafi.rf.collector.planner import Planner
from rafi.rf.collector.privacy import Pseudonymizer, load_or_create_secret
from rafi.rf.collector.sender import MESSAGES_PATH, ClockOffset, DiskQueue, QueueSender, post

CLOCK_CHECK_SEC = 60.0  # NTP 동기 여부를 다시 보는 간격
CLOCK_APPLY_SEC = 2.0  # 서버 시계와 이보다 크게 다를 때만 고친다


class WallClock:
    """보낼 시각. Pi 시계가 NTP로 안 맞춰졌고(인터넷 없는 핫스팟 등) 서버와 2초 넘게 차이 나면 서버 시계에 맞춘다.

    Pi 4에는 RTC가 없어 인터넷이 없으면 꺼졌던 시각부터 다시 간다. 그 시각으로 보내면 레이더 판단과 사건 시각이
    어긋나 융합(L2)이 안 되고 대시보드 시각도 틀린다. NTP가 되면(clock_synced True) 고치지 않는다.
    """

    def __init__(self, follow: bool, offset: ClockOffset | None, synced=system.clock_synced) -> None:
        self.follow, self.offset, self._synced = follow, offset, synced
        self.synced: bool | None = None
        self.applied: float | None = None
        self._checked = float("-inf")

    def now(self, mono: float) -> datetime:
        if mono - self._checked >= CLOCK_CHECK_SEC:
            self.synced, self._checked = self._synced(), mono
        local = datetime.now().astimezone()
        off = self.offset.value() if self.offset is not None else None
        if self.follow and self.synced is False and off is not None and abs(off) >= CLOCK_APPLY_SEC:
            if self.applied is None or abs(self.applied - off) >= 1.0:
                print(f"[시계] NTP가 안 되어 서버 시계로 고쳐 보냅니다 (차이 {off:+.1f}초)", file=sys.stderr, flush=True)
            self.applied = off
            return local + timedelta(seconds=off)
        self.applied = None
        return local


class JsonlWriter:
    def __init__(self, path: str | Path | None) -> None:
        self.f = None
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.f = open(path, "a", encoding="utf-8")

    def write(self, body: dict) -> None:
        if self.f:
            self.f.write(json.dumps(body, ensure_ascii=False) + "\n")
            self.f.flush()


def summary(body: dict) -> str:
    p = body["payload"]
    if body["type"] == "rf.links":
        top = ", ".join(f"{(x['label'] or x['tx'])}:{x['rate']:.0f}pps" for x in p["links"][:3])
        return f"[rf.links] {p['window_end'][11:19]} 링크 {len(p['links'])}개 {top}"
    sensors = " ".join(
        f"{s['sensor']}={'ch' + str(s['channel']) + ('*' if s.get('mode') == 'follow' else '') if s['connected'] else '끊김'}"
        for s in p["sensors"]
    )
    follow = p.get("follow")
    extra = f" 따라가기=ch{follow['channel']}" if follow else ""
    error = f" 문제={p['error']}" if p.get("error") else ""
    return f"[rf.status] {body['sent_at'][11:19]} {sensors}{extra} throttled={p['throttled']} queue={p['queue']}{error}"


def make_collector(args, connected=None, with_system=True) -> Collector:
    config = load_collector_config(args.config)
    secret = load_or_create_secret(config.privacy.secret_file)
    pseudo = Pseudonymizer(secret, config.privacy, config.registered)
    sys_info = (lambda: {"throttled": system.throttled(), "clock_synced": system.clock_synced()}) if with_system else None
    if config.privacy.only_registered and not config.registered:
        print("[주의] only_registered인데 registered가 비어 있어 아무 링크도 보내지 않습니다", file=sys.stderr)
    return Collector(config, pseudo, connected=connected, system=sys_info)


def cmd_run(args) -> int:
    from rafi.rf.collector.serial_io import SerialSensor

    lines: queue.SimpleQueue = queue.SimpleQueue()
    config = load_collector_config(args.config)
    readers = {name: SerialSensor(name, cfg, lines, config.serial_read) for name, cfg in config.sensors.items()}
    collector = make_collector(args, connected=lambda name: readers[name].connected)
    disk = DiskQueue(config.queue_file, config.queue_max)
    sender = QueueSender(config.server, disk, Path(config.queue_file).with_name("rf_rejected.jsonl")) if config.server else None
    wall = WallClock(config.clock_follow_server, sender.clock if sender else None)
    collector._system = lambda: {
        "throttled": system.throttled(),
        "clock_synced": wall.synced,
        "clock_offset": sender.clock.value() if sender else None,
        "clock_applied": wall.applied is not None,
    }
    jsonl = JsonlWriter(config.save_jsonl)
    diag = None
    if config.diag_dir:
        from rafi.rf.collector.diag import Diagnostics

        diag = Diagnostics(config, collector, readers, lines, throttled=system.throttled)
        print(f"[진단] {config.diag_dir}/sensors.csv · windows.csv에 기록합니다 (서버로는 보내지 않음)")
    for r in readers.values():
        r.start()
    if sender:
        sender.start()
    planner = Planner(config) if (config.hop or config.plan) else None
    collector.planner = planner
    print(f"[시작] {config.device_id} · ESP {len(readers)}대 · {describe(config)} · {config.step_sec:g}초마다 · "
          f"서버 {config.server or '없음'}")
    if config.serial_read == "line":
        print("[주의] serial_read: line (1129e까지의 읽기, A/B 비교용). 데모·본 측정은 bulk", file=sys.stderr)
    if config.plan is not None and config.uncovered_channels():
        print(f"[주의] 감시하지 않는 채널: {config.uncovered_channels()}", file=sys.stderr)

    def emit(message) -> None:
        body = message.model_dump(mode="json")
        if body["type"] == "rf.links":
            jsonl.write(body)
        if sender:
            disk.put(body)
        if not args.quiet:
            print(summary(body), flush=True)

    start = time.monotonic()
    next_tick = start + config.step_sec
    next_status = start + 1.0
    last_status = start
    if planner is not None:
        planner.start = start

    def steer(now: float) -> None:
        """목표 채널이 바뀐 ESP에 명령을 보낸다 (ESP가 '# CH' 줄로 답한다). 연결이 늦은 ESP는 연결되면 받는다."""
        if planner is None:
            return
        reported = {name: s.channel for name, s in collector.sensors.items()}
        for name, channel in planner.commands(now, reported):
            if not readers[name].send(f"c{channel}"):
                planner.forget(name)  # 아직 연결 전: 다음에 다시 보낸다

    try:
        while True:
            wake = min(next_tick, next_status, planner.next_boundary(time.monotonic()) if planner else float("inf"))
            timeout = max(0.0, wake - time.monotonic())
            try:
                sensor, line, mono = lines.get(timeout=timeout)
                done = 0
                while True:  # 쌓인 줄을 한꺼번에 처리한다 (틱 시각이 되면 멈추고 계산부터)
                    if line == "# RECONNECT" and planner is not None:
                        planner.forget(sensor)  # 다시 연결된 ESP에는 목표 채널을 다시 보낸다
                    collector.handle_line(sensor, line, mono)
                    done += 1
                    if done % 1000 == 0 and time.monotonic() >= wake:
                        break
                    sensor, line, mono = lines.get_nowait()
            except queue.Empty:
                pass
            now = time.monotonic()
            steer(now)
            if now >= next_tick:
                message = collector.links_message(now, wall.now(now))
                emit(message)
                if diag is not None:
                    diag.windows(message, now, message.sent_at.isoformat())
                if planner is not None:
                    for text in planner.observe(message, now):
                        print(text, flush=True)
                    steer(now)  # 따라가기가 바뀌었으면 바로 옮긴다
                next_tick += config.step_sec
                if next_tick < now:  # 계산이 밀렸으면 건너뛴다 (틱을 몰아서 보내지 않는다)
                    next_tick = now + config.step_sec
            if now >= next_status:
                if diag is not None:  # 상태 보고가 줄 수를 0으로 되돌리기 전에 센다
                    rows = diag.status(wall.now(now).isoformat())
                    if not args.quiet:
                        print(diag_summary(rows), flush=True)
                emit(collector.status_message(now, wall.now(now), now - last_status, len(disk) if sender else None))
                last_status = now
                next_status = now + config.status_sec
    except KeyboardInterrupt:
        print("[끝]")
    finally:
        for r in readers.values():
            r.stop()
        if sender:
            sender.flush()
            sender.stop()
    return 0


def diag_summary(rows: list[dict]) -> str:
    """진단 한 줄: ESP별 초당 줄·깨진 줄·ESP 링 드롭·S 줄 비율·지연, 수집기 CPU."""
    parts = []
    for r in rows:
        period = r["period_s"] or 1
        drop = "-" if r["esp_drop_pct"] is None else f"{r['esp_drop_pct']:.1f}%"
        lag = "-" if r["lag_s"] is None else f"{r['lag_s']:.1f}s"
        parts.append(f"{r['sensor']} {r['lines'] / period:.0f}줄/s 깨짐{r['bad_lines'] + r['future_lines']} "
                     f"링드롭{drop} S{r['s_line_pct']:.0f}% 지연{lag}")
    cpu = rows[0]["cpu_pct"] if rows else 0
    queue_n = rows[0]["queue"] if rows else 0
    return f"[수집] {' · '.join(parts)} · CPU {cpu:.0f}% · 대기 {queue_n}줄"


def describe(config) -> str:
    if config.plan is not None:
        scan = ", ".join(f"{n}={s.channels}" for n, s in config.sensors.items() if s.role == "scan")
        rssi = ", ".join(f"{n}={s.channels}" if s.channels else f"{n}=ch{s.channel}"
                         for n, s in config.sensors.items() if s.role == "rssi")
        follow = "따라가기 켬" if config.plan.follow.enabled else "따라가기 끔"
        return f"역할 나눔 · scan {scan} · rssi {rssi or '없음'} · {config.plan.dwell_sec:g}초씩 · {follow}"
    if config.hop is not None:
        return f"순회 {config.hop.channels} {config.hop.dwell_sec:g}초씩"
    return "고정 " + ", ".join(f"{n}=ch{c.channel}" for n, c in config.sensors.items())


def read_log(sensor: str, path: str):
    """(PC 시각, 센서, 줄). PC 시각이 없는 줄은 앞 줄의 시각을 쓴다."""
    last = 0.0
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            pc, line = split_pc(raw)
            if pc is None:
                pc = last
            last = pc
            yield pc, sensor, line


def simulate_hop(stream, sensors, hop):
    """고정 채널 기록을 순회한 것처럼 바꾼다: 체류 시간마다 모든 센서에 '# CH n'을 넣고,
    그때 듣고 있지 않은 채널의 이벤트 줄은 버린다 (실험 1a를 실제 수집기 코드로 돌리기 위한 것)."""
    channels, dwell = hop.channels, hop.dwell_sec
    next_switch, index = None, -1
    for pc, sensor, line in stream:
        if next_switch is None:
            next_switch = pc
        while pc >= next_switch:
            index = (index + 1) % len(channels)
            for name in sensors:
                yield next_switch, name, f"# CH {channels[index]}"
            next_switch += dwell
        if line and line[0] in "BXDAK":
            parts = line.split(",", 3)
            if len(parts) < 3 or not parts[2].isdigit() or int(parts[2]) != channels[index]:
                continue
        elif line.startswith("# CH"):
            continue  # 원래 기록의 채널 줄은 버린다
        yield pc, sensor, line


def cmd_replay(args) -> int:
    collector = make_collector(args, with_system=False)
    config = collector.config
    logs = []
    for item in args.log:
        sensor, _, path = item.partition("=")
        if sensor not in config.sensors or not path:
            print(f"--log는 센서=파일 형식이고 센서는 설정에 있어야 합니다: {item}", file=sys.stderr)
            return 2
        logs.append(read_log(sensor, path))
    jsonl = JsonlWriter(args.jsonl)
    url = args.post.rstrip("/") + MESSAGES_PATH if args.post else None
    counts = {"rf.links": 0, "rf.status": 0, "rejected": 0, "failed": 0, "links": 0}

    def emit(message) -> None:
        body = message.model_dump(mode="json")
        counts[body["type"]] += 1
        if body["type"] == "rf.links":
            counts["links"] += len(body["payload"]["links"])
            jsonl.write(body)
        if url:
            code = post(url, json.dumps(body, ensure_ascii=False), 5.0)
            if 400 <= code < 500:
                counts["rejected"] += 1
                print(f"[거부] HTTP {code}: {summary(body)}", file=sys.stderr)
            elif not 200 <= code < 300:
                counts["failed"] += 1
        if args.verbose:
            print(summary(body))

    first = None
    next_tick = next_status = last_status = None
    wall_start = time.monotonic()
    stream = heapq.merge(*logs, key=lambda x: x[0])
    if args.simulate_hop:
        if config.hop is None:
            print("--simulate-hop에는 설정의 hop이 필요합니다", file=sys.stderr)
            return 2
        stream = simulate_hop(stream, list(config.sensors), config.hop)
    for pc, sensor, line in stream:
        if first is None:
            first = pc
            next_tick, next_status, last_status = pc + config.step_sec, pc + 1.0, pc
        while next_tick <= pc:
            if args.speed > 0:  # 실제 속도로 재생
                wait = (next_tick - first) / args.speed - (time.monotonic() - wall_start)
                if wait > 0:
                    time.sleep(wait)
            emit(collector.links_message(next_tick, datetime.fromtimestamp(next_tick).astimezone()))
            if next_status <= next_tick:
                emit(collector.status_message(next_tick, datetime.fromtimestamp(next_tick).astimezone(), next_tick - last_status, None))
                last_status, next_status = next_tick, next_tick + config.status_sec
            next_tick += config.step_sec
        collector.handle_line(sensor, line, pc)
    print(f"[재생 끝] rf.links {counts['rf.links']}개 (링크 {counts['links']}개), rf.status {counts['rf.status']}개"
          + (f", 거부 {counts['rejected']}, 실패 {counts['failed']}" if url else ""))
    return 1 if counts["rejected"] else 0


def cmd_ports(args) -> int:
    try:
        from serial.tools import list_ports
    except ImportError:
        print("pyserial이 필요합니다: pip install pyserial", file=sys.stderr)
        return 2
    by_id = Path("/dev/serial/by-id")
    paths = []
    if by_id.exists():
        print("설정에는 아래 이름을 쓴다 (꽂는 순서가 바뀌어도 같다):")
        for p in sorted(by_id.iterdir()):
            print(f"  {p}  →  {p.resolve()}")
            paths.append(str(p))
    for port in list_ports.comports():
        print(f"  {port.device}  {port.description}  serial={port.serial_number}")
    if not args.probe:
        return 0
    targets = paths or [port.device for port in list_ports.comports()]
    print("\n# sensors: 아래 줄을 설정에 붙여 넣고 role·channels(scan) 또는 channel(rssi)을 채운다")
    for i, port in enumerate(targets, 1):
        ident = probe(port)
        if ident is None:
            print(f"#  {port}: ID 응답 없음 (RaFi 펌웨어가 아니거나 다른 프로그램이 포트를 쓰는 중)")
            continue
        mac, fw, cc = ident.get("mac", ""), ident.get("fw", "?"), ident.get("cc", "?")
        print(f"  e{i}: {{port: {port}, mac: \"{mac}\"}}   # fw={fw} cc={cc}")
    return 0


def probe(port: str, wait: float = 3.0) -> dict | None:
    """포트에 'i'를 보내 '# ID' 줄을 받는다."""
    import serial

    try:
        with serial.Serial(port, 115200, timeout=0.2) as ser:
            ser.write(b"i\n")
            end = time.monotonic() + wait
            while time.monotonic() < end:
                text = ser.readline().decode("utf-8", "replace").strip()
                if text.startswith("# ID"):
                    return parse_info(text).values
    except (OSError, ValueError):
        return None
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rafi.rf.collector", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="ESP를 읽어 서버로 보낸다")
    run.add_argument("--config", required=True)
    run.add_argument("--quiet", action="store_true", help="보낸 메시지를 화면에 찍지 않는다")
    replay = sub.add_parser("replay", help="저장한 ESP 기록을 다시 흘려 본다 (pc_logger 형식)")
    replay.add_argument("--config", required=True)
    replay.add_argument("--log", action="append", required=True, help="센서=기록파일 (센서마다 하나)")
    replay.add_argument("--post", help="서버 주소 (예: http://127.0.0.1:8000)")
    replay.add_argument("--jsonl", help="rf.links를 저장할 JSONL")
    replay.add_argument("--speed", type=float, default=0.0, help="1이면 실제 속도, 0이면 최대한 빨리")
    replay.add_argument("--simulate-hop", action="store_true",
                        help="고정 채널 기록을 설정의 hop 순서대로 순회한 것처럼 잘라 넣는다 (실험 1a)")
    replay.add_argument("-v", "--verbose", action="store_true")
    check = sub.add_parser("check", help="켜기 전 점검: 설정·ESP 포트·서버·전원·시계·Wi-Fi")
    check.add_argument("--config", required=True)
    check.add_argument("--probe", action="store_true", help="ESP마다 ID를 물어 MAC·펌웨어·국가 코드 확인 (수집기를 끈 상태에서)")
    check.add_argument("--find-server", action="store_true",
                       help="Pi가 붙은 망(최대 /24)에서 RaFi 서버를 찾아 주소를 알려 준다 (서버에 닿지 않으면 저절로 한다)")
    ports = sub.add_parser("ports", help="꽂힌 ESP 포트 이름 보기")
    ports.add_argument("--probe", action="store_true", help="ESP마다 MAC을 물어 설정에 붙여 넣을 줄을 찍는다")
    args = parser.parse_args(argv)
    if args.cmd == "check":
        from rafi.rf.collector.preflight import run_check

        return run_check(args.config, args.probe, args.find_server)
    return {"run": cmd_run, "replay": cmd_replay, "ports": cmd_ports}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
