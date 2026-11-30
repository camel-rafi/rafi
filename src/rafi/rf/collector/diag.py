"""수집 진단 기록. Pi에만 남기고 서버로 보내지 않는다 (메시지 규격·서버·대시보드는 그대로).

Pi 설정에 diag_dir를 주면 두 CSV를 쓴다 (실험 때만 켠다).

sensors.csv  상태 주기(status_sec)마다 ESP 한 줄. 수집 손실이 어디서 났는지 가른다.
  read_bytes, lines        Pi가 읽은 바이트와 줄 (ESP → USB → Pi)
  bad_lines, future_lines  형식이 깨진 줄, 시각이 깨진 줄 (Pi가 버림. 늦게 읽어 ESP가 줄 일부를 버리면 생긴다)
  overlong                 줄바꿈을 잃고 너무 길어진 조각
  esp_events, esp_drops    ESP 링에 넣은 이벤트와 공간이 없어 버린 이벤트 (S 줄 합)
  esp_drop_pct             esp_drops ÷ (esp_events + esp_drops) × 100
  s_lines, s_line_pct      받은 S 줄 (ESP가 1초마다 하나 보낸다) ÷ 기간 초 × 100. 모자라면 줄이 USB에서 사라진 것
  lag_s                    Pi가 ESP 줄을 받는 지연이 가장 빨랐을 때보다 몇 초 늘었나 (밀리면 커진다)
  queue                    Pi 안에서 아직 처리 못 한 줄 (모든 ESP 합)
  cpu_pct                  수집기 프로세스 CPU (100 = 코어 하나를 다 씀). 기간 동안 평균
  throttled                Pi 전원·온도 플래그

windows.csv  틱(step_sec)마다 ESP × 등록 기기 한 줄. 창이 왜 비었는지 가른다.
  state  창 준비 중   ESP 시각으로 window_sec가 아직 안 찼다 (시작·재연결 직후, 또는 Pi가 늦게 읽음)
         이벤트 없음  창 안에 그 기기의 BlockAck·데이터가 하나도 없다 (안 들림, 또는 수집 손실)
         링크 기준 미달 이벤트는 있지만 송신량이 min_rate 미만이거나 순회 중 들은 시간이 모자람
         관문 탈락   링크는 있지만 관문 3개 중 하나에서 탈락 (gate 열에 이유)
         점수 미달   관문은 넘었지만 점수가 후보 기준 미만
         후보        점수가 후보 기준 이상
  나머지 열은 그 기기가 보낸 링크(송신량이 가장 큰 것)의 특징과 점수. 이름은 등록 이름만 쓴다.
"""

import csv
import time
from pathlib import Path

from rafi.rf.ws import DEFAULT_PARAMS, load_ws_params, score_link

SENSOR_COLS = [
    "time", "sensor", "connected", "channel", "mode", "period_s", "read_bytes", "lines", "bad_lines",
    "future_lines", "overlong", "esp_events", "esp_drops", "esp_drop_pct", "s_lines", "s_line_pct", "lag_s",
    "queue", "cpu_pct", "throttled",
]
WINDOW_COLS = [
    "time", "sensor", "device", "channel", "state", "gate", "rate", "rev_rate", "ratio", "src", "peak_hz",
    "peak_strength", "pkts_per_ba", "floor3", "rssi_tx", "rssi_n", "observed_sec", "points", "candidate",
]


class _Csv:
    def __init__(self, path: Path, cols: list[str]) -> None:
        new = not path.exists() or path.stat().st_size == 0
        self.f = path.open("a", encoding="utf-8", newline="")
        self.w = csv.DictWriter(self.f, fieldnames=cols)
        if new:
            self.w.writeheader()

    def write(self, rows: list[dict]) -> None:
        self.w.writerows(rows)
        self.f.flush()


def _r(v, nd=2):
    return None if v is None else round(v, nd)


class Diagnostics:
    def __init__(self, config, collector, readers: dict, lines_queue, throttled=None) -> None:
        self.config, self.collector, self.readers, self.queue = config, collector, readers, lines_queue
        self.throttled = throttled or (lambda: None)
        folder = Path(config.diag_dir)
        folder.mkdir(parents=True, exist_ok=True)
        self.sensors_csv = _Csv(folder / "sensors.csv", SENSOR_COLS)
        self.windows_csv = _Csv(folder / "windows.csv", WINDOW_COLS)
        ws = config.diag_ws or (config.plan.follow.ws if config.plan is not None else None)
        self.params = load_ws_params(ws) if ws else DEFAULT_PARAMS
        self.devices = {r.name: r.mac.lower() for r in config.registered}
        self.prev: dict[str, dict] = {}
        self.prev_cpu = (time.monotonic(), time.process_time())

    # ---------- 상태 주기

    def counters(self, name: str) -> dict:
        r = self.readers.get(name)
        s = self.collector.sensors[name]
        bufs = list(s.buffers.values()) if self.collector.multi else [s.buffer]
        out = {
            "read_bytes": getattr(r, "bytes_in", 0), "lines": getattr(r, "lines_in", 0),
            "overlong": getattr(r, "overlong", 0),
            "bad_lines": sum(b.bad for b in bufs) + s.bad, "future_lines": sum(b.future for b in bufs),
        }
        if self.collector.multi:  # 순회·역할 나눔은 S 줄을 ESP 단위로 센다
            out.update(esp_events=s.esp_events, esp_drops=s.esp_drops, s_lines=s.s_lines)
        else:
            b = s.buffer
            out.update(esp_events=b.esp_events, esp_drops=b.esp_drops, s_lines=b.s_lines)
        return out

    def status(self, wall_iso: str) -> list[dict]:
        now_m, now_c = time.monotonic(), time.process_time()
        period = max(1e-6, now_m - self.prev_cpu[0])
        cpu = (now_c - self.prev_cpu[1]) / period * 100
        self.prev_cpu = (now_m, now_c)
        try:
            depth = self.queue.qsize()
        except (AttributeError, NotImplementedError):
            depth = None
        throttled = self.throttled()
        rows = []
        for name, s in self.collector.sensors.items():
            cur = self.counters(name)
            before = self.prev.get(name, {k: 0 for k in cur})
            d = {k: cur[k] - before.get(k, 0) for k in cur}
            self.prev[name] = cur
            tried = d["esp_events"] + d["esp_drops"]
            r = self.readers.get(name)
            rows.append({
                "time": wall_iso, "sensor": name, "connected": bool(getattr(r, "connected", True)),
                "channel": s.channel, "mode": self.collector.sensor_mode(s), "period_s": round(period, 2),
                **d,
                "esp_drop_pct": round(d["esp_drops"] / tried * 100, 2) if tried else None,
                "s_line_pct": round(d["s_lines"] / period * 100, 1),
                "lag_s": _r(self.collector.sensor_lag(s)), "queue": depth, "cpu_pct": round(cpu, 1),
                "throttled": throttled,
            })
        self.sensors_csv.write(rows)
        return rows

    # ---------- 틱마다

    def windows(self, message, mono: float, wall_iso: str) -> list[dict]:
        cfg = self.config
        by_sensor: dict[str, list] = {}
        for link in message.payload.links:
            by_sensor.setdefault(link.sensor, []).append(link)
        rows = []
        for name, s in self.collector.sensors.items():
            ready, t_end = self.collector.window_ready(s, mono)
            mine = by_sensor.get(name, [])
            for device, mac in self.devices.items():
                row = {"time": wall_iso, "sensor": name, "device": device, "channel": s.channel}
                sent = [link for link in mine if link.label == device]  # label은 보낸 쪽 등록 이름
                if not ready:
                    row["state"] = "창 준비 중"
                elif sent:
                    link = max(sent, key=lambda x: x.rate)
                    result = score_link(link, self.params)
                    row.update(
                        channel=link.channel, rate=_r(link.rate), rev_rate=_r(link.rev_rate), ratio=_r(result.ratio),
                        src=link.src, peak_hz=_r(link.peak_hz), peak_strength=_r(link.peak_strength, 1),
                        pkts_per_ba=_r(link.pkts_per_ba), floor3=_r(link.floor3), rssi_tx=link.rssi_tx,
                        rssi_n=link.rssi_n, observed_sec=_r(link.observed_sec), points=result.points,
                        candidate=result.candidate,
                    )
                    if not result.passed:
                        row["state"], row["gate"] = "관문 탈락", result.reasons[0].removeprefix("관문 탈락: ")
                    else:
                        row["state"] = "후보" if result.candidate else "점수 미달"
                elif self.collector.has_events(s, mac, t_end - cfg.window_sec, t_end):
                    row["state"] = "링크 기준 미달"
                else:
                    row["state"] = "이벤트 없음"
                rows.append(row)
        self.windows_csv.write(rows)
        return rows

