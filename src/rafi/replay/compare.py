"""재생 결과 경보와 그때 실제로 난 경보(alerts.jsonl) 비교.

경보 번호는 DB마다 다르므로 시작 순서대로 짝짓는다. 비교하는 것: 등급, 칸, 구역, 근거 출처(레이더/RF).
시각은 재생 시각으로 옮겨졌으므로 비교하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Row:
    index: int
    recorded: dict | None
    replayed: dict | None

    @property
    def same(self) -> bool:
        return self.recorded is not None and self.replayed is not None and key(self.recorded) == key(self.replayed)


def key(alert: dict) -> tuple:
    return (alert["grade"], alert["room"], alert.get("roi"), tuple(sorted({e["source"] for e in alert["evidence"]})))


def final_alerts(lines: list[dict]) -> list[dict]:
    """alerts.jsonl은 생성·갱신이 모두 들어 있다. 경보마다 마지막 상태만 남긴다 (시작 순서).

    기록 중에 새로 생긴(alert.created) 경보만 남긴다. 기록 전부터 있던 경보는 갱신만 들어 있고
    재생 서버(빈 DB)는 다시 만들 수 없으므로 비교하지 않는다.
    """
    created = {line["alert"]["alert_id"] for line in lines if line.get("type") == "alert.created"}
    latest: dict[int, dict] = {}
    for line in lines:
        alert = line["alert"]
        if alert["alert_id"] in created:
            latest[alert["alert_id"]] = alert
    return sorted(latest.values(), key=lambda a: (a["started_at"], a["alert_id"]))


def carried_over(lines: list[dict]) -> int:
    """기록 전부터 있다가 기록 중에 갱신된 경보 수 (비교에서 빠진다)."""
    created = {line["alert"]["alert_id"] for line in lines if line.get("type") == "alert.created"}
    return len({line["alert"]["alert_id"] for line in lines} - created)


def note_carried_over(lines: list[dict]) -> str:
    count = carried_over(lines)
    if not count:
        return ""
    return (
        f"\n  (기록 전부터 있던 경보 {count}건은 비교에서 뺐습니다."
        " 재생 서버는 빈 DB에서 시작하므로 그 경보에 합쳐졌던 신호는 새 경보로 나올 수 있습니다)"
    )


def compare(recorded_lines: list[dict], replayed: list[dict]) -> list[Row]:
    recorded = final_alerts(recorded_lines)
    replayed = sorted(replayed, key=lambda a: (a["started_at"], a["alert_id"]))
    return [
        Row(i, recorded[i] if i < len(recorded) else None, replayed[i] if i < len(replayed) else None)
        for i in range(max(len(recorded), len(replayed)))
    ]


def describe(alert: dict | None) -> str:
    if alert is None:
        return "(없음)"
    sources = "+".join(sorted({e["source"] for e in alert["evidence"]}))
    return f"{alert['grade']} {alert['room']}/{alert.get('roi') or '위치 미상'} [{sources}]"


def report(rows: list[Row]) -> str:
    if not rows:
        return "경보: 그때도 지금도 없음 (일치)"
    lines = [f"경보 비교: 그때 {sum(r.recorded is not None for r in rows)}건 / 재생 {sum(r.replayed is not None for r in rows)}건"]
    for row in rows:
        mark = "일치" if row.same else "다름"
        lines.append(f"  {row.index + 1}. [{mark}] 그때 {describe(row.recorded)}  →  재생 {describe(row.replayed)}")
    same = sum(r.same for r in rows)
    lines.append(f"  결과: {same}/{len(rows)} 일치")
    return "\n".join(lines)
