"""
한국어 문장 조각 — 받침에 맞는 조사.

사용자 문장에 티커·종목명을 넣을 때 조사를 고정으로 쓰면 'AAPL 는'·'삼성 는' 이 된다
(ISSUES Q-12). 말이 무엇으로 끝나는지에 따라 고른다:

  · 한글 음절 — 받침이 있으면 앞 것(은·이·을·과), 없으면 뒤 것(는·가·를·와).
    '으로/로' 는 ㄹ 받침이면 '로' 다 (서울로).
  · 숫자 — 읽는 소리로. 0 영 · 1 일 · 3 삼 · 6 육 · 7 칠 · 8 팔 은 받침이 있고
    2 이 · 4 사 · 5 오 · 9 구 는 없다 (1·7·8 은 ㄹ).
  · 라틴 문자·그 밖 — 읽는 법이 하나로 정해지지 않는다. 'NAVER' 는 '네이버' 로 읽어
    받침이 없지만 글자 이름 규칙(R=알)으로는 받침이 있다. 어느 규칙을 골라도 틀리는 이름이
    생기므로 두 형태를 같이 쓴다 — '은(는)' · '이(가)' · '을(를)' · '(으)로'.

말 끝의 괄호 덧말은 건너뛴다 — '삼성전자(005930)' 의 조사는 '삼성전자' 에 붙는다 (한글
맞춤법의 관례). 따옴표·공백도 건너뛴다.
"""
from __future__ import annotations

# 받침 있음 / 없음
_PAIRS = {
    "은는": ("은", "는"),
    "이가": ("이", "가"),
    "을를": ("을", "를"),
    "과와": ("과", "와"),
    "아야": ("아", "야"),
    "으로": ("으로", "로"),
}

# 숫자 읽는 소리의 받침 — (받침 있음, ㄹ 받침)
_DIGIT_FINAL = {
    "0": (True, False),   # 영
    "1": (True, True),    # 일
    "2": (False, False),  # 이
    "3": (True, False),   # 삼
    "4": (False, False),  # 사
    "5": (False, False),  # 오
    "6": (True, False),   # 육
    "7": (True, True),    # 칠
    "8": (True, True),    # 팔
    "9": (False, False),  # 구
}

_RIEUL = 8          # 종성 인덱스 ㄹ
_CLOSERS = "'\"’”」』 \t"


def _strip_tail(word: str) -> str:
    """조사가 실제로 붙는 말 — 끝의 따옴표·공백과 괄호 덧말을 걷어 낸다."""
    w = (word or "").rstrip(_CLOSERS)
    while w.endswith(")"):
        depth, i = 0, len(w) - 1
        while i >= 0:
            if w[i] == ")":
                depth += 1
            elif w[i] == "(":
                depth -= 1
                if depth == 0:
                    break
            i -= 1
        if i <= 0:           # 짝이 없거나 말 전체가 괄호 — 걷어 내지 않는다
            break
        w = w[:i].rstrip(_CLOSERS)
    return w


def final_consonant(word: str) -> "tuple[bool, bool] | None":
    """(받침이 있는가, 그 받침이 ㄹ 인가). 소리를 정할 수 없으면 None."""
    w = _strip_tail(word)
    if not w:
        return None
    last = w[-1]
    code = ord(last) - 0xAC00
    if 0 <= code < 11172:
        jong = code % 28
        return jong != 0, jong == _RIEUL
    if last in _DIGIT_FINAL:
        return _DIGIT_FINAL[last]
    return None


def josa(word: str, pair: str) -> str:
    """`word` 뒤에 받침에 맞는 조사를 붙인다. pair: "은는" · "이가" · "을를" · "과와" · "아야" · "으로".

    소리를 정할 수 없는 말(라틴 문자·기호로 끝남)은 두 형태를 같이 쓴다: "AAPL은(는)".
    """
    if pair not in _PAIRS:
        raise ValueError(f"모르는 조사 짝: {pair!r}")
    with_final, without = _PAIRS[pair]
    w = word or ""
    fc = final_consonant(w)
    if fc is None:
        return f"{w}(으)로" if pair == "으로" else f"{w}{with_final}({without})"
    has_final, rieul = fc
    if pair == "으로":
        return w + ("로" if (not has_final or rieul) else "으로")
    return w + (with_final if has_final else without)
