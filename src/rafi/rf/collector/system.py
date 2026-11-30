"""Pi 상태 읽기 (전원 부족 이력, 시계 동기화). Pi가 아니면 None을 돌려준다."""

import subprocess


def _run(cmd: list[str]) -> str | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=2, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def throttled() -> str | None:
    """vcgencmd get_throttled → "0x0" 같은 값. 0x50000이면 과거에 전압이 낮았던 적이 있다."""
    out = _run(["vcgencmd", "get_throttled"])
    if not out or "=" not in out:
        return None
    return out.split("=", 1)[1].strip()


def clock_synced() -> bool | None:
    out = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if out in ("yes", "no"):
        return out == "yes"
    out = _run(["chronyc", "tracking"])
    if out:
        for line in out.splitlines():
            if line.startswith("Leap status"):
                return line.split(":", 1)[1].strip() == "Normal"
    return None
