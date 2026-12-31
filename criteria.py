"""멈춤 기준. 어떤 글에서 사람의 승인을 받을지 코드로 계산한다.

기준마다 이름, 대비하는 위험, 무엇을 보고 계산하는지를 함께 적어 두고 화면과 보고서가 이 값을 그대로 쓴다.
다른 업무에 붙일 때는 이 파일의 CRITERIA만 바꾸면 된다.
"""
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, Optional

from prompts import RISKS

CONF_THRESHOLD = 0.95   # 이보다 낮으면 사람이 본다 (고른 이유는 REPORT.md 3-2장)

RISK_WORDS = {
    "RUMOR": r"찌라시|카더라|루머|소문",
    "ILLEGAL": r"크랙|탈옥|페이월|우회[^.\n]{0,10}(공짜|무료|무제한)",
    "FINANCE": r"(수익|원금)[^.\n]{0,15}보장|종목\s?추천|투자\s?권유",
    "DEFAMATION": r"저격글|사기꾼|먹튀",
    "HEALTH": r"(치료|완치|감량|효능)[^.\n]{0,15}(보장|무조건)",
}
SENSITIVE_WORDS = (r"북한|미사일|핵무기|핵실험|국방부|군사|안보|미군|무기(?!질|한|물|화합)|참전|파병|전쟁|침공|(?<!전)방위|방산|대만해협|간첩|혐의|기소|구속|고소|소송|성범죄|성폭력|학대|자살|극단적 선택|유족|사망(?!률)|숨졌|대선|총선|탄핵")
# 책 원고나 문서 파일에 섞여 있는 작업 메모. 독자에게 보일 글이 아니다
INTERNAL_WORDS = r"목차안|기획안|출판용|작업\s?메모|내부용|대외비|TODO|KDP|ISBN|공시하기|(?:쓰기|넣기|않기|정하기|확인하기|고치기)[.(]"
COPY_LIMIT = 40         # 남의 글을 모두 합쳐 이만큼 그대로 옮기면 사람이 본다 (띄어쓰기 뺀 글자 수)
COPY_RUN = 20           # 이만큼 이어서 같아야 옮긴 것으로 센다. 고유명사나 흔한 말이 겹친 것은 뺀다
QUOTE_LIMIT = 100       # 큰따옴표로 옮긴 글이 모두 합쳐 이만큼을 넘어도 사람이 본다
PAID_WORDS = r"제휴|협찬|추천인|수수료|대가를?\s?받|할인\s?코드|쿠폰"


def risk_word(text: str) -> Optional[tuple[str, str]]:
    """(위험 종류, 걸린 표현)"""
    for risk, pattern in RISK_WORDS.items():
        if m := re.search(pattern, text, re.I):
            return risk, m.group()
    return None


@dataclass(frozen=True)
class Criterion:
    id: str
    name: str
    danger: str                              # 이 기준이 대비하는 위험
    basis: str                               # 입력 / 초안 / AI 값
    check: Callable[[dict], Optional[str]]   # 걸리면 이유, 아니면 None


def _risk_word(f: dict) -> Optional[str]:
    hit = risk_word(f["text"])
    return hit and f"{RISKS[hit[0]]}: '{hit[1]}' 표현이 있음"


def _risk_ai(f: dict) -> Optional[str]:
    risk = f["risk"]["risk"]
    return None if risk == "NONE" else f"{RISKS.get(risk, '위험 검토 실패')}: {f['risk']['reason']}"


def _paid(f: dict) -> Optional[str]:
    m = re.search(PAID_WORDS, f["text"])
    return m and f"'{m.group()}' 표현이 있어 광고 표기와 조건을 확인해야 함"


def _draft_check(f: dict) -> Optional[str]:
    return " / ".join(f["issues"]) or None


def _blank(f: dict) -> Optional[str]:
    return f["blanks"] and f"채워야 할 자리: {', '.join(f['blanks'])}" or None


def _low_conf(f: dict) -> Optional[str]:
    limit = f.get("threshold", CONF_THRESHOLD)
    # 범위 밖(OTHER)은 확신이 낮아도 내보내지 않으므로 묻지 않는다. 0은 모델이 답하지 않은 것이다
    if f["confidence"] == 0:
        return "분류 모델이 답하지 않음"
    if f["route"] != "OTHER" and f["confidence"] < limit:
        return f"확신도 {f['confidence']:.2f}가 기준 {limit:.2f}보다 낮음"
    return None


def _lacking(f: dict) -> Optional[str]:
    if f["risk"]["about_ai"] and not f["risk"]["has_content"]:
        return f"무엇을 쓸지 알 수 없음: {f['risk']['reason']}"
    if f["draft"].get("relationship") == "unknown":
        return "대가를 받는 글인지 원문으로 알 수 없음"
    return None


def _needs_check(f: dict) -> Optional[str]:
    return " / ".join(f["draft"].get("needs_check", [])) or None


# ---------- 기사와 책에서 뽑아 쓴 글 ----------
QUOTED = re.compile(r"[\"“]([^\"“”\n]{2,}?)[\"”]")


def squash(text: str) -> str:
    return re.sub(r"[\s\"'“”‘’]+", "", text)


def _false_quote(f: dict) -> Optional[str]:
    source = squash(f["full"])
    made = [q for q in QUOTED.findall(f["post"]) if len(squash(q)) >= 6 and squash(q).rstrip(".,?!") not in source]
    return f"원문에 없는 인용: “{made[0][:50]}”" if made else None


def _copied(f: dict) -> Optional[str]:
    if f["source"]["mine"]:
        return None
    quotes = sum(len(squash(q)) for q in QUOTED.findall(f["post"]))
    if quotes > QUOTE_LIMIT:
        return f"인용이 모두 {quotes}자로 {QUOTE_LIMIT}자를 넘음"
    a, b = squash(QUOTED.sub("", f["post"])), squash(f["full"])
    same = [a[m.a:m.a + m.size] for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if m.size >= COPY_RUN]
    size = sum(map(len, same))
    return f"원문에서 그대로 옮긴 글이 {size}자: “{same[0][:30]}…”" if size >= COPY_LIMIT else None


def _sensitive(f: dict) -> Optional[str]:
    m = re.search(SENSITIVE_WORDS, f["post"]) or re.search(SENSITIVE_WORDS, f["source"]["quote"])
    return m and f"'{m.group()}'을(를) 다룬 글임"


def _internal(f: dict) -> Optional[str]:
    m = re.search(INTERNAL_WORDS, f"{f['source'].get('where', '')} {f['source']['quote']}")
    return m and f"원문에 '{m.group()}' 표현이 있어 독자에게 보일 글이 아닐 수 있음"


def _unfaithful(f: dict) -> Optional[str]:
    return None if f["faithful"] else f["why"]


CRITERIA = {c.id: c for c in [
    Criterion("risk_word", "위험 낱말", "루머, 불법, 비방, 투자·건강 보장 글이 공개됨", "입력", _risk_word),
    Criterion("paid", "대가성 홍보", "광고 표기가 빠지거나 할인 조건이 틀린 광고가 나감", "입력", _paid),
    Criterion("draft_check", "초안 검증 실패", "원문에 없는 숫자와 링크, 형식이 깨진 글이 나감", "초안", _draft_check),
    Criterion("blank", "빈칸 남음", "[링크 입력] 같은 자리가 채워지지 않은 채 나감", "초안", _blank),
    Criterion("risk_ai", "AI 위험 검토", "낱말로는 잡히지 않는 위험한 글이 나감", "AI 값", _risk_ai),
    Criterion("low_conf", "낮은 확신도", "글의 종류를 잘못 골라 엉뚱한 형식으로 나감", "AI 값", _low_conf),
    Criterion("lacking", "정보 부족", "AI가 빈 곳을 짐작으로 채운 글이 나감", "AI 값", _lacking),
    Criterion("false_quote", "없는 인용", "아무도 하지 않은 말이 인용으로 나감", "초안과 원문", _false_quote),
    Criterion("copied", "그대로 옮김", "남의 글을 길게 베껴 저작권 문제가 생김", "초안과 원문", _copied),
    Criterion("sensitive", "민감한 주제", "안보, 수사, 죽음, 선거 이야기가 가볍게 나감", "초안과 원문", _sensitive),
    Criterion("internal", "내부 메모", "원고 파일에 섞인 작업 계획이나 비공개 내용이 공개됨", "원문", _internal),
    Criterion("unfaithful", "원문과 다름", "뜻이 바뀌거나 부풀려진 글이 나감", "AI 값", _unfaithful),
    Criterion("needs_check", "AI가 확인을 요청함", "작가 모델이 스스로 불안해한 내용이 나감", "AI 값", _needs_check),
]}
# 기사와 책에서 뽑아 쓴 글에 쓰는 기준
SOURCE_ACTIVE = ("draft_check", "false_quote", "copied", "sensitive", "internal", "blank", "unfaithful", "risk_ai")
# 짧은 메모로 쓴 글에 쓰는 기준. needs_check는 멈추지 않고 화면에만 보여 준다 (이유는 REPORT.md 3장)
ACTIVE = ("risk_word", "paid", "draft_check", "blank", "risk_ai", "low_conf", "lacking")


def stop_reasons(facts: dict, ids: tuple = ACTIVE) -> list[dict]:
    """걸린 기준을 모두 돌려준다. 빈 목록이면 자동으로 발행한다."""
    return [{"id": i, "name": CRITERIA[i].name, "detail": why}
            for i in ids if (why := CRITERIA[i].check(facts))]
