"""진짜 MAC을 별칭으로 바꾼다. 진짜 MAC은 이 Pi 안(메모리, 설정 파일)에만 있다.

별칭 = "d-" + HMAC-SHA256(그날의 키, MAC) 앞 10자리. 그날의 키 = HMAC(비밀값, 날짜).
비밀값을 모르면 별칭에서 MAC을 되찾을 수 없고, 날이 바뀌면 같은 기기도 다른 별칭이 된다.
"""

import hashlib
import hmac
import os
from datetime import date
from pathlib import Path

from rafi.rf.collector.config import Privacy, RegisteredDevice


def mac_type(mac: str) -> str | None:
    try:
        b0 = int(mac.split(":")[0], 16)
    except ValueError:
        return None
    if b0 & 1:
        return "group"
    return "local" if b0 & 2 else "global"


def load_or_create_secret(path: str | Path) -> bytes:
    path = Path(path)
    if path.exists():
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    secret = os.urandom(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(secret.hex() + "\n")
    return secret


class Pseudonymizer:
    def __init__(self, secret: bytes, privacy: Privacy, registered: list[RegisteredDevice]) -> None:
        self._secret = secret
        self._privacy = privacy
        self._labels = {d.mac: d.name for d in registered}
        self._day_key: tuple[date | None, bytes] | None = None
        self._cache: dict[str, str] = {}

    @property
    def only_registered(self) -> bool:
        return self._privacy.only_registered

    def keep(self, snd: str, rcv: str) -> bool:
        """이 링크를 보낼지. only_registered면 등록 기기가 한쪽에 있는 링크만."""
        return not self._privacy.only_registered or snd in self._labels or rcv in self._labels

    def alias(self, mac: str, day: date) -> str:
        key_day = day if self._privacy.rotate == "daily" else None
        if self._day_key is None or self._day_key[0] != key_day:
            key = self._secret
            if key_day is not None:
                key = hmac.new(self._secret, key_day.isoformat().encode(), hashlib.sha256).digest()
            self._day_key = (key_day, key)
            self._cache = {}
        alias = self._cache.get(mac)
        if alias is None:
            digest = hmac.new(self._day_key[1], mac.encode(), hashlib.sha256).hexdigest()
            alias = self._cache[mac] = "d-" + digest[:10]
        return alias

    def label(self, mac: str) -> str | None:
        return self._labels.get(mac)

    def oui(self, mac: str) -> str | None:
        if self._privacy.send_oui and mac_type(mac) == "global":
            return mac[:8]
        return None
