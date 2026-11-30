"""ESP 줄 읽기. 형식은 firmware/rafi_rf_sensor (= 실험용 rafi_pkt_log와 같은 줄)."""

from dataclasses import dataclass

WRAP = 1 << 32


class Unwrap:
    """32비트 µs 시각(약 71분마다 0으로 돌아감)을 이어 붙인다. 키트 analyze_pkt.parse와 같은 동작."""

    def __init__(self) -> None:
        self.base, self.prev = 0, None

    def __call__(self, raw: int) -> int:
        if self.prev is not None:
            if raw < self.prev - WRAP // 2:  # 0으로 돌아감
                self.base += WRAP
            elif raw > self.prev + WRAP // 2:  # 돌아가기 직전 값이 늦게 도착
                return raw + self.base - WRAP
        self.prev = raw
        return raw + self.base


@dataclass(frozen=True)
class Info:
    """'#'로 시작하는 알림 줄."""

    kind: str  # ID, CH, BOOT, MARK, 기타
    values: dict[str, str]
    text: str


def parse_info(line: str) -> Info:
    """예: '# ID 40:4c:ca:00:00:01 fw=v2 ch=6', '# CH 6', '# RAFI_RF_SENSOR v2'."""
    parts = line[1:].split()
    if not parts:
        return Info("", {}, line)
    head = parts[0]
    if head == "ID":
        values = {"mac": parts[1].lower() if len(parts) > 1 else ""}
        for p in parts[2:]:
            if "=" in p:
                k, v = p.split("=", 1)
                values[k] = v
        return Info("ID", values, line)
    if head == "CH" and len(parts) > 1:
        return Info("CH", {"channel": parts[1]}, line)
    if head.startswith("RAFI_"):
        return Info("BOOT", {"fw": parts[1] if len(parts) > 1 else ""}, line)
    return Info(head, {}, line)


def split_pc(raw: str) -> tuple[float | None, str]:
    """pc_logger 기록('PC시각<TAB>줄')이면 PC 시각을 떼어 낸다."""
    raw = raw.rstrip("\r\n")
    if "\t" in raw:
        a, b = raw.split("\t", 1)
        try:
            return float(a), b
        except ValueError:
            pass
    return None, raw
