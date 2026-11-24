"""대시보드 색 토큰의 명암비를 잰다.

style.css의 :root(라이트)와 :root[data-theme="dark"](다크)에서 토큰을 읽어,
화면에서 실제로 겹쳐 쓰이는 조합만 WCAG 명암비로 계산한다.

기준
  글자    4.5:1 필수(AA), 7:1 목표(AAA)
  비텍스트 3:1 필수 (테두리·포커스 링 등, WCAG 2.2 SC 1.4.11)

쓰는 법
  python scripts/check_contrast.py           # 표로 보기
  python scripts/check_contrast.py --strict  # 목표 미달이 있으면 1로 끝남 (CI용)

토큰 값을 바꿨으면 이걸 돌려서 기준을 지키는지 확인한다.
자세한 배경은 docs/dashboard-design.md 참고.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

CSS = pathlib.Path(__file__).resolve().parent.parent / "src" / "rafi" / "dashboard" / "static" / "style.css"

TEXT_TARGET = 7.0  # AAA
TEXT_FLOOR = 4.5  # AA — 이 아래는 실패로 본다
NONTEXT_FLOOR = 3.0

# 화면에서 실제로 겹치는 조합만 넣는다 (쓰이지 않는 조합을 재면 숫자가 의미를 잃는다)
TEXT_PAIRS = [
    ("본문", "text", "surface"),
    ("본문 (페이지 바탕)", "text", "bg"),
    ("보조 텍스트", "muted", "surface"),
    ("보조 텍스트 (연한 면)", "muted", "surface-2"),
    ("칩 글자", "muted", "fixture"),
    ("링크·강조", "accent", "surface"),
    ("L2 글자", "l2-text", "surface"),
    ("L2 글자 (L2 면)", "l2-text", "l2-bg"),
    ("L1 글자 (L1 면)", "l1-text", "l1-bg"),
    ("L3 글자 (L3 면)", "l3-text", "l3-bg"),
    ("정상 (정상 면)", "ok-text", "ok-bg"),
    ("오류 (오류 면)", "bad-text", "bad-bg"),
    ("채운 L2 위 글자", "on-l2", "l2"),
    ("채운 L1 위 글자", "on-l1", "l1"),
    ("채운 L3 위 글자", "on-l3", "l3"),
    ("선택된 메뉴 글자", "surface", "text"),
]

NONTEXT_PAIRS = [
    ("테두리", "line-strong", "surface"),
    ("강조 선", "rule-strong", "surface"),
    ("포커스 링", "focus", "surface"),
    ("포커스 링 (페이지 바탕)", "focus", "bg"),
]

# 구조적으로 목표를 넘길 수 없어 AA로 두기로 한 조합.
# 밝은 적색 채움 위의 어두운 글자는 7:1이 불가능하다. 채움을 주황 쪽으로 옮기면
# 넘길 수 있지만 '확인 필요'(황색)와 가까워져 등급 구분이 흐려진다.
# 굵은 12px은 WCAG에서 일반 텍스트이므로 요구치는 AA 4.5:1이고 이를 충족한다.
ACCEPTED_AA = {("다크", "채운 L2 위 글자")}


def _linear(channel: float) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def ratio(a: str, b: str) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def read_tokens(css: str, block_pattern: str) -> dict[str, str]:
    match = re.search(block_pattern, css, re.S)
    if not match:
        raise SystemExit(f"토큰 블록을 못 찾았다: {block_pattern}")
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{3,8})", match.group(0)))


def grade(value: float) -> str:
    if value >= 7:
        return "AAA"
    if value >= 4.5:
        return "AA "
    if value >= 3:
        return "3:1"
    return "미달"


def check(theme: str, tokens: dict[str, str]) -> list[str]:
    problems: list[str] = []
    print(f"\n{'=' * 64}\n{theme}\n{'=' * 64}")

    print(f"  글자 (필수 {TEXT_FLOOR}:1 / 목표 {TEXT_TARGET}:1)")
    worst = (99.0, "")
    for label, fg, bg in TEXT_PAIRS:
        if fg not in tokens or bg not in tokens:
            problems.append(f"{theme} · {label}: 토큰 없음 (--{fg} / --{bg})")
            continue
        value = ratio(tokens[fg], tokens[bg])
        worst = min(worst, (value, label))
        note = ""
        if value < TEXT_FLOOR:
            note = "  <-- 필수 미달"
            problems.append(f"{theme} · {label}: {value:.2f}:1 (필수 {TEXT_FLOOR})")
        elif value < TEXT_TARGET:
            if (theme, label) in ACCEPTED_AA:
                note = "  <-- AA (의도된 예외)"
            else:
                note = "  <-- 목표 미달"
                problems.append(f"{theme} · {label}: {value:.2f}:1 (목표 {TEXT_TARGET})")
        print(f"    {label:<22} {tokens[fg]} on {tokens[bg]}  {value:5.2f}:1 {grade(value)}{note}")
    print(f"    {'최저':<22} {'':>19}  {worst[0]:5.2f}:1  ({worst[1]})")

    print(f"  비텍스트 (필수 {NONTEXT_FLOOR}:1)")
    for label, fg, bg in NONTEXT_PAIRS:
        if fg not in tokens or bg not in tokens:
            problems.append(f"{theme} · {label}: 토큰 없음 (--{fg} / --{bg})")
            continue
        value = ratio(tokens[fg], tokens[bg])
        ok = value >= NONTEXT_FLOOR
        if not ok:
            problems.append(f"{theme} · {label}: {value:.2f}:1 (필수 {NONTEXT_FLOOR})")
        print(f"    {label:<22} {tokens[fg]} on {tokens[bg]}  {value:5.2f}:1  {'OK' if ok else '미달 <--'}")

    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="대시보드 색 토큰 명암비 검사")
    parser.add_argument("--strict", action="store_true", help="기준 미달이 있으면 1로 끝낸다")
    args = parser.parse_args()

    css = CSS.read_text(encoding="utf-8")
    problems = check("라이트", read_tokens(css, r":root \{.*?\n\}"))
    problems += check("다크", read_tokens(css, r':root\[data-theme="dark"\] \{.*?\n\}'))

    print()
    if problems:
        print(f"기준 미달 {len(problems)}건:")
        for line in problems:
            print(f"  - {line}")
        return 1 if args.strict else 0
    print("모든 조합이 기준을 지킨다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
