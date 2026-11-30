"""실행 전 점검 (python -m rafi.rf.collector check --config ...). 수집기를 켜기 전에 Pi에서 돌린다.

보는 것: 설정, ESP 포트(와 --probe면 MAC·펌웨어·국가 코드), 서버 연결과 장비 등록, 전원(throttled),
시계(NTP), Pi Wi-Fi(연결된 대역·절전). 결과는 [OK] / [주의] / [중지]로 찍고, [중지]가 하나라도 있으면 1을 돌려준다.
--find-server: 서버에 닿지 않을 때 Pi가 붙은 네트워크(최대 /24)에서 RaFi 서버를 찾아 주소를 알려 준다
  (폰 핫스팟처럼 노트북 주소가 바뀌는 경우). 설정은 고치지 않는다.
"""

import ipaddress
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rafi.rf.collector import system
from rafi.rf.collector.config import CollectorConfig, load_collector_config

OK, WARN, STOP = "OK", "주의", "중지"


def parse_iw_dev(text: str) -> list[str]:
    """`iw dev` 출력에서 무선 인터페이스 이름들."""
    return re.findall(r"^\s*Interface\s+(\S+)", text or "", flags=re.M)


def parse_iw_link(text: str) -> tuple[str | None, int | None]:
    """`iw dev <if> link` → (SSID, 주파수 MHz). 연결 안 됐으면 (None, None)."""
    if not text or text.strip().startswith("Not connected"):
        return None, None
    ssid = re.search(r"^\s*SSID:\s*(.+)$", text, flags=re.M)
    freq = re.search(r"^\s*freq:\s*([\d.]+)", text, flags=re.M)
    return (ssid.group(1).strip() if ssid else None), (int(float(freq.group(1))) if freq else None)


def channel_of(freq: int) -> int | None:
    if 2412 <= freq <= 2472:
        return (freq - 2407) // 5
    if freq == 2484:
        return 14
    return None


def check_throttled(value: str | None) -> tuple[str, str]:
    if value is None:
        return OK, "전원: Pi가 아니거나 vcgencmd 없음 (건너뜀)"
    try:
        bits = int(value, 16)
    except ValueError:
        return WARN, f"전원: 읽을 수 없는 값 {value}"
    if bits & 0x1:
        return STOP, f"전원: 지금 전압 부족 (throttled={value}). Pi 전용 5.1 V 3 A 어댑터로 바꾼다"
    if bits & 0x10000:
        return WARN, (f"전원: 부팅 뒤 전압 부족이 있었음 (throttled={value}). "
                      "ESP를 꽂는 순간이었는지 보고, 다시 부팅해 0x0으로 시작한다")
    return OK, f"전원: 정상 (throttled={value})"


def check_wifi() -> list[tuple[str, str]]:
    out = []
    ifaces = parse_iw_dev(system._run(["iw", "dev"]) or "")
    if not ifaces:
        return [(OK, "Pi Wi-Fi: iw 없음 또는 무선 인터페이스 없음 (유선이면 정상)")]
    for name in ifaces:
        ssid, freq = parse_iw_link(system._run(["iw", "dev", name, "link"]) or "")
        if ssid is None:
            out.append((OK, f"Pi Wi-Fi {name}: 연결 안 됨 (유선으로 서버에 닿으면 정상)"))
            continue
        ch = channel_of(freq) if freq else None
        if ch is not None:
            out.append((WARN, f"Pi Wi-Fi {name}: '{ssid}' 2.4 GHz 채널 {ch}. ESP가 이 트래픽도 듣는다 → 5 GHz 핫스팟·공유기 권장"))
        else:
            out.append((OK, f"Pi Wi-Fi {name}: '{ssid}' {freq} MHz"))
        ps = system._run(["iw", "dev", name, "get", "power_save"]) or ""
        if "on" in ps.lower():
            out.append((WARN, f"Pi Wi-Fi {name}: 절전 켜짐 → 끊김·지연. `sudo iw dev {name} set power_save off`"))
    return out


def check_server(cfg: CollectorConfig, timeout: float = 3.0) -> list[tuple[str, str]]:
    if not cfg.server:
        return [(WARN, "서버: 설정에 server가 없음 (기록만 함)")]
    base = cfg.server.rstrip("/")
    try:
        with urllib.request.urlopen(base + "/api/v1/rf/params", timeout=timeout) as r:
            version = json.loads(r.read()).get("version")
        with urllib.request.urlopen(base + "/api/v1/devices", timeout=timeout) as r:
            ids = {d.get("device_id") for d in json.loads(r.read())}
    except urllib.error.HTTPError as e:
        return [(STOP, f"서버: {base} 응답 HTTP {e.code} (RF 판단이 들어간 서버인지 확인)")]
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
        return [(STOP, f"서버: {base}에 닿지 않음 ({e}). 같은 네트워크(핫스팟)인지, 서버를 0.0.0.0으로 띄웠는지, "
                       "노트북 방화벽에서 8000번을 열었는지 확인")]
    out = [(OK, f"서버: {base} 응답, 점수표 {version}")]
    if cfg.device_id not in ids:
        out.append((STOP, f"서버: 장비 '{cfg.device_id}'가 서버 설정 devices에 없음 (보내면 403)"))
    return out


def local_networks(text: str) -> list[tuple[str, ipaddress.IPv4Interface]]:
    """`ip -4 -o addr show` → [(인터페이스, 주소/망)]. lo·도커 같은 가상 장치는 뺀다."""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\S+)", line)
        if not m or m.group(1) == "lo" or m.group(1).startswith(("docker", "veth", "br-")):
            continue
        out.append((m.group(1), ipaddress.ip_interface(m.group(2))))
    return out


def scan_hosts(iface: ipaddress.IPv4Interface) -> list[str]:
    """찾을 주소들: 망이 /24보다 넓으면 자기 주소가 든 /24만 본다. 자기 주소는 뺀다."""
    net = iface.network if iface.network.prefixlen >= 24 else ipaddress.ip_network(f"{iface.ip}/24", strict=False)
    return [str(h) for h in net.hosts() if h != iface.ip]


def is_rafi(url: str, timeout: float = 0.5) -> str | None:
    """그 주소가 RaFi 서버면 점수표 버전, 아니면 None."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/v1/rf/params", timeout=timeout) as r:
            return json.loads(r.read()).get("version") or "?"
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return None


def find_servers(port: int, text: str | None = None) -> list[tuple[str, str, str]]:
    """Pi가 붙은 망에서 RaFi 서버 찾기 → [(인터페이스, URL, 점수표 버전)]."""
    if text is None:
        text = system._run(["ip", "-4", "-o", "addr", "show"]) or ""
    found = []
    for name, iface in local_networks(text):
        urls = [f"http://{h}:{port}" for h in scan_hosts(iface)]
        with ThreadPoolExecutor(max_workers=64) as pool:
            for url, version in zip(urls, pool.map(is_rafi, urls), strict=True):
                if version:
                    found.append((name, url, version))
    return found


def check_find(cfg: CollectorConfig) -> list[tuple[str, str]]:
    port = urllib.parse.urlparse(cfg.server).port if cfg.server else None
    found = find_servers(port or 8000)
    if not found:
        return [(STOP, f"서버 찾기: Pi가 붙은 망에서 {port or 8000}번에 응답하는 RaFi 서버가 없음 "
                       "(노트북이 같은 핫스팟에 붙었는지, 서버·방화벽 확인)")]
    out = []
    for name, url, version in found:
        same = cfg.server and cfg.server.rstrip("/") == url
        out.append((OK if same else WARN, f"서버 찾기: {url} ({name}, 점수표 {version})"
                    + ("" if same else f" → 설정 server를 이 주소로 바꾼다 (지금 {cfg.server})")))
    return out


def check_ports(cfg: CollectorConfig, probe: bool) -> list[tuple[str, str]]:
    out = []
    for name, s in cfg.sensors.items():
        if os.name != "nt" and not Path(s.port).exists():
            out.append((STOP, f"ESP {name}: 포트 없음 {s.port} (케이블·전원, `ls -l /dev/serial/by-id/`)"))
            continue
        if not probe:
            out.append((OK, f"ESP {name}: 포트 있음"))
            continue
        from rafi.rf.collector.__main__ import probe as probe_port

        ident = probe_port(s.port)
        if ident is None:
            out.append((STOP, f"ESP {name}: ID 응답 없음 (수집기가 이미 켜져 있으면 끄고 다시)"))
            continue
        mac, fw, cc = ident.get("mac", ""), ident.get("fw", "?"), ident.get("cc", "")
        if s.mac and mac != s.mac:
            out.append((STOP, f"ESP {name}: 설정과 다른 ESP (…{mac[-5:]}, 설정 …{s.mac[-5:]})"))
        elif cc != "KR":
            out.append((WARN, f"ESP {name}: fw={fw} 국가 코드 {cc or '없음'} → 12·13번을 못 들을 수 있음 (펌웨어 v3)"))
        else:
            out.append((OK, f"ESP {name}: …{mac[-5:]} fw={fw} cc={cc}"))
    return out


def run_check(config_path: str, probe: bool = False, find: bool = False) -> int:
    results: list[tuple[str, str]] = []
    try:
        cfg = load_collector_config(config_path)
        results.append((OK, f"설정: {config_path} (ESP {len(cfg.sensors)}대, 장비 {cfg.device_id})"))
    except Exception as e:  # 설정 오류는 무엇이든 보여 주고 멈춘다
        print(f"[{STOP}] 설정: {e}")
        return 1
    results += check_ports(cfg, probe)
    server = check_server(cfg)
    results += server
    if find or any(level == STOP and text.startswith("서버: ") and "닿지 않음" in text for level, text in server):
        results += check_find(cfg)
    results.append(check_throttled(system.throttled()))
    synced = system.clock_synced()
    if synced is True:
        results.append((OK, "시계: NTP 동기됨"))
    elif synced is False:
        note = "서버 시계로 고쳐 보냄(clock_follow_server)" if cfg.clock_follow_server else "시각이 틀릴 수 있음"
        results.append((WARN, f"시계: NTP 안 됨 (인터넷 없는 핫스팟?) → {note}"))
    else:
        results.append((OK, "시계: 확인 못 함 (Pi가 아님)"))
    results += check_wifi()
    if cfg.plan is not None and cfg.uncovered_channels():
        level = WARN if cfg.plan.warn_uncovered else OK
        results.append((level, f"채널: 감시하지 않는 채널 {cfg.uncovered_channels()}"
                               + ("" if cfg.plan.warn_uncovered else " (warn_uncovered: false, 의도한 것)")))
    for level, text in results:
        print(f"[{level}] {text}")
    stops = sum(1 for level, _ in results if level == STOP)
    warns = sum(1 for level, _ in results if level == WARN)
    print(f"\n{'시작 불가' if stops else '시작 가능'}: 중지 {stops}개, 주의 {warns}개")
    return 1 if stops else 0
