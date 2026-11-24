"""청소 시간대 설정.

설정 파일(config/rafi.yaml)의 값이 기본이다. 관리자가 대시보드에서 바꾸면 DB의 settings 표에 저장하고,
서버를 다시 켜도 그 값을 쓴다. 설정 파일은 고치지 않는다 (주석과 서식을 지키기 위함이다).

경보의 "청소 시간대" 표시는 경보를 만들거나 갱신할 때 정한다. 그래서 값을 바꿔도
이미 저장된 경보의 표시는 그대로이고, 그 뒤에 만들어지거나 갱신되는 경보부터 새 값으로 판단한다.
"""

import json
import logging
from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from rafi.common.messages import CleaningSchedule, CleaningWindow, CleaningWindows
from rafi.server.config import Config
from rafi.server.storage import Storage

SETTING_KEY = "cleaning_windows"
_windows = TypeAdapter(CleaningWindows)
log = logging.getLogger(__name__)


class CleaningSettings:
    def __init__(self, config: Config) -> None:
        self._config = config
        self._defaults = list(config.cleaning_windows)
        self._updated_at: datetime | None = None

    def load(self, storage: Storage) -> None:
        """서버를 켤 때 저장된 값이 있으면 그 값으로 바꾼다."""
        saved = storage.get_setting(SETTING_KEY)
        if saved is None:
            return
        value, updated_at = saved
        try:
            windows = _windows.validate_python(json.loads(value))
        except (ValueError, ValidationError):
            log.warning("저장된 청소 시간대를 읽지 못해 설정 파일 값을 씁니다: %s", value)
            return
        self._apply(windows, updated_at)

    def schedule(self) -> CleaningSchedule:
        return CleaningSchedule(
            windows=self._config.cleaning_windows,
            source="config" if self._updated_at is None else "admin",
            updated_at=self._updated_at,
        )

    def update(self, storage: Storage, windows: list[CleaningWindow], now: datetime) -> CleaningSchedule:
        value = json.dumps([w.model_dump(mode="json") for w in windows])
        storage.set_setting(SETTING_KEY, value, now)
        self._apply(windows, now)
        return self.schedule()

    def reset(self, storage: Storage) -> CleaningSchedule:
        """설정 파일 값으로 되돌린다."""
        storage.delete_setting(SETTING_KEY)
        self._apply(self._defaults, None)
        return self.schedule()

    def _apply(self, windows: list[CleaningWindow], updated_at: datetime | None) -> None:
        self._config.cleaning_windows = list(windows)
        self._updated_at = updated_at
