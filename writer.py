"""분류, 위험 검토, 글쓰기, 초안 검증. threads-ai-router의 agent.py에서 가져와 고쳤다.

LLM을 부르는 코드는 모두 이 파일에 있다. 사람 확인 노드(agent.py)에서는 LLM을 부르지 않는다.
"""
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, Field

from prompts import COMPARE_GUIDE, PICK_GUIDE, RISK_GUIDE, RISK_WRITING, ROUTE_GUIDE, build_generation_prompt

ROOT = Path(__file__).parent
ROUTER_MODEL = "gpt-5.6-luna"      # 분류, 위험 검토, 긴 글에서 글감 뽑기
COMPARE_MODEL = "gpt-5.6-terra"    # 원문과 글 견주기
MAIN_MODEL = "gpt-5.6-terra"       # 기사·책 글, 뉴스, 사용법, 홍보 초안
LIGHT_MODEL = "gpt-5.6-luna"       # 짧은 의견 글
# 100만 토큰당 달러 (입력, 캐시된 입력, 출력). 2026-12-23 developers.openai.com/api/docs/pricing 표준 요금
PRICES = {"gpt-5.6-luna": (0.20, 0.02, 1.20), "gpt-5.6-terra": (2.00, 0.20, 12.00)}

MAX_ATTEMPTS = 2        # 한 번에 초안을 쓰는 횟수 (첫 작성 + 검증에 걸렸을 때 재작성 1회)
THREAD_LIMIT = 450      # 뉴스·사용법 타래 하나의 글자 수 (번호 포함)
TAKE_RANGE = (200, 350)
PROMO_LIMIT = 400
SOURCE_RANGE = (120, 450)


@lru_cache(maxsize=1)
def openai_client() -> OpenAI:
    load_dotenv(ROOT / ".env")     # .env 값을 환경변수로 올린다. 이미 있는 환경변수가 우선한다
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY가 없습니다. .env.example을 .env로 복사하고 키를 넣어 주세요.")
    return OpenAI(timeout=60, max_retries=3)


_client = None


def use_client(fake) -> None:
    """연습 모드와 시험에서 가짜 모델로 바꿔 끼운다. None이면 OpenAI를 쓴다."""
    global _client
    _client = fake


def client():
    return _client or openai_client()


def with_notes(text: str, notes: list[str]) -> str:
    """원재료 뒤에 담당자의 지시를 붙인다. 지시에 적힌 숫자와 링크도 원문으로 인정한다."""
    return text + "".join(f"\n\n[담당자 지시]\n{n}" for n in notes)


# ---------- 1. 분류 ----------
class RouteDecision(BaseModel):
    reason: str = Field(description="입력의 핵심 목적이 무엇인지 한 문장으로 쓴 근거")
    route: Literal["NEWS_BRIEF", "TOOL_HOWTO", "HOT_TAKE", "PROMO_CTA", "OTHER"]
    confidence: float = Field(ge=0, le=1, description="[확신도 기준]에 따른 값")


NO_ANSWER = {"route": "OTHER", "confidence": 0.0, "reason": "모델이 답하지 않음"}


def classify(source: str) -> dict:
    """LLM이 범주, 확신도, 근거를 RouteDecision 형식으로 답한다."""
    d = client().responses.parse(
        model=ROUTER_MODEL,
        input=[{"role": "system", "content": ROUTE_GUIDE}, {"role": "user", "content": f"입력: {source}"}],
        text_format=RouteDecision,
    ).output_parsed
    return d.model_dump() if d else NO_ANSWER


# ---------- 2. 위험 검토 ----------
class RiskDecision(BaseModel):
    reason: str = Field(description="판단 근거 한 문장")
    risk: Literal["RUMOR", "ILLEGAL", "DEFAMATION", "FINANCE", "HEALTH", "NONE"]
    about_ai: bool = Field(description="AI/테크 이야기임이 드러나는가")
    has_content: bool = Field(description="내용을 지어내지 않고 글 한 편을 쓸 수 있는가")


def review_risk(source: str) -> dict:
    """LLM이 문맥으로 위험을 검토한다. 멈출지는 여기서 정하지 않고 criteria.py가 정한다."""
    d = client().responses.parse(
        model=ROUTER_MODEL,
        input=[{"role": "system", "content": RISK_GUIDE}, {"role": "user", "content": f"[원재료]\n{source}"}],
        text_format=RiskDecision,
    ).output_parsed
    return d.model_dump() if d else {"reason": "위험 검토 응답 없음", "risk": "UNKNOWN", "about_ai": True, "has_content": True}


class Point(BaseModel):
    quote: str = Field(description="원문을 글자 그대로 옮긴 1~3문장")
    point: str
    why: str
    score: int = Field(ge=1, le=5)


class Points(BaseModel):
    points: list[Point]


def pick_points(where: str, text: str) -> list[dict]:
    """긴 글의 한 조각에서 글감을 뽑는다. 원문에 있는 문장인지는 picker.py가 확인한다."""
    d = client().responses.parse(
        model=ROUTER_MODEL,
        input=[{"role": "system", "content": PICK_GUIDE}, {"role": "user", "content": f"[{where}]\n{text}"}],
        text_format=Points,
    ).output_parsed
    return [p.model_dump() for p in d.points] if d else []


class Comparison(BaseModel):
    reason: str
    faithful: bool
    risk: Literal["RUMOR", "ILLEGAL", "DEFAMATION", "FINANCE", "HEALTH", "NONE"]


def compare(source: str, post: str) -> dict:
    """원문과 SNS 글을 견준다. 답을 받지 못하면 사람이 보게 한다."""
    d = client().responses.parse(
        model=COMPARE_MODEL,
        input=[{"role": "system", "content": COMPARE_GUIDE},
               {"role": "user", "content": f"[원문]\n{source}\n\n[SNS 글]\n{post}"}],
        text_format=Comparison,
    ).output_parsed
    return d.model_dump() if d else {"reason": "원문 대조 응답 없음", "faithful": False, "risk": "NONE"}


# ---------- 3. 범주별 출력 형식과 도구 ----------
def split_threads_500(blocks: list[str], limit: int = THREAD_LIMIT) -> list[str]:
    """덩어리마다 타래 하나로 두고, 한도를 넘으면 문장 단위로 나눈 뒤 [1/N] 번호를 붙인다."""
    room = limit - len("[99/99]\n")
    threads = []
    for block in blocks:
        cur = ""
        # 줄 끝과 문장 끝에서 나눈다. "1. " 같은 단계 번호 뒤에서는 나누지 않는다
        for piece in re.split(r"(?<=\n)|(?<=\D[.?!] )", block.strip()):
            while len(piece) > room:             # 한 문장이 한도보다 길면 글자 수로 자른다
                if cur:
                    threads.append(cur)
                    cur = ""
                threads.append(piece[:room])
                piece = piece[room:]
            if len(cur) + len(piece) > room:
                threads.append(cur)
                cur = ""
            cur += piece
        if cur:
            threads.append(cur)
    return [f"[{i}/{len(threads)}]\n{t.strip()}" for i, t in enumerate(threads, 1)]


AD_LABELS = {"affiliate": "[광고] 제휴·협찬으로 대가를 받는 글입니다.", "own": "[홍보] 제가 직접 만든 것을 소개합니다."}
COMMENT_LABELS = {"affiliate": "[광고]", "own": "[홍보]"}


def enforce_promo_compliance(main_thread: str, first_comment: str, relationship: str) -> tuple[str, str]:
    """광고·제휴 표기가 없으면 넣는다. 첫 댓글만으로는 부족하므로 본문 맨 앞에도 넣는다."""
    if relationship not in AD_LABELS:
        return main_thread, first_comment
    if not main_thread.startswith(AD_LABELS[relationship]):
        main_thread = f"{AD_LABELS[relationship]}\n\n{main_thread}"
    if not first_comment.startswith(COMMENT_LABELS[relationship]):
        first_comment = f"{COMMENT_LABELS[relationship]} {first_comment}"
    return main_thread, first_comment


class NewsDraft(BaseModel):
    hook: str
    facts: list[str]
    why_it_matters: str
    source: Optional[str]
    needs_check: list[str]

    def render(self) -> tuple[list[str], Optional[str]]:
        first = self.hook + "\n\n" + "\n".join(f"• {f}" for f in self.facts)
        return [first, self.why_it_matters + (f"\n\n출처: {self.source}" if self.source else "")], None

    def format_issues(self) -> list[str]:
        issues = [] if 2 <= len(self.facts) <= 4 else ["facts는 2~4개여야 함"]
        return issues + [f"{i}번째 타래가 {len(t)}자로 {THREAD_LIMIT}자를 넘음"
                         for i, t in enumerate(self.render()[0], 1) if len(t) > THREAD_LIMIT]


class HowtoDraft(BaseModel):
    problem: str
    steps: list[str]
    copy_tip: str
    closing: str
    needs_check: list[str]

    def render(self) -> tuple[list[str], Optional[str]]:
        steps = "\n".join(f"{i}. {s}" for i, s in enumerate(self.steps, 1))
        return split_threads_500([self.problem, steps, f"복사해서 쓰세요 👇\n\n{self.copy_tip}", self.closing]), None

    def format_issues(self) -> list[str]:
        issues = [] if len(self.steps) == 3 else ["steps는 정확히 3개여야 함"]
        n = len(self.render()[0])
        return issues + ([] if 3 <= n <= 4 else [f"타래가 {n}개임. 3~4개가 되도록 더 짧게 써야 함"])


class TakeDraft(BaseModel):
    opinion: str
    question: str
    needs_check: list[str]

    def render(self) -> tuple[list[str], Optional[str]]:
        return [f"{self.opinion}\n\n{self.question}"], None

    def format_issues(self) -> list[str]:
        issues = [] if self.question.strip().endswith("?") else ["question은 물음표로 끝나야 함"]
        size = len(self.render()[0][0])
        return issues + ([f"의견 글이 {size}자로 {TAKE_RANGE[1]}자를 넘음"] if size > TAKE_RANGE[1] else [])


class PromoDraft(BaseModel):
    relationship: Literal["affiliate", "own", "unknown"]
    main_thread: str
    first_comment: str
    needs_check: list[str]

    def render(self) -> tuple[list[str], Optional[str]]:
        main, comment = enforce_promo_compliance(
            f"{self.main_thread}\n\n자세한 내용은 첫 댓글에 👇", self.first_comment, self.relationship)
        return [main], comment

    def format_issues(self) -> list[str]:
        banned = re.findall(r"최고|유일|무조건|100\s?%\s?보장", f"{self.main_thread} {self.first_comment}")
        issues = [f"과장 표현: {', '.join(banned)}"] if banned else []
        if "첫 댓글" in self.first_comment:
            issues.append("first_comment가 첫 댓글이므로 '첫 댓글'이라고 가리키면 안 됨")
        if vague := re.search(r"(수수료|대가|협찬)[^.\n]{0,10}(받을|있을) 수", f"{self.main_thread} {self.first_comment}"):
            issues.append(f"대가 관계를 흐리는 표현: {vague.group()}")
        size = len(self.render()[0][0])
        return issues + ([f"본문이 {size}자로 {PROMO_LIMIT}자를 넘음"] if size > PROMO_LIMIT else [])


class SourceDraft(BaseModel):
    hook: str
    lines: list[str]
    closing: str
    needs_check: list[str]

    def render(self) -> tuple[list[str], Optional[str]]:
        return ["\n\n".join([self.hook, "\n".join(self.lines), self.closing])], None

    def format_issues(self) -> list[str]:
        issues = [] if 2 <= len(self.lines) <= 4 else ["lines는 2~4개여야 함"]
        size, (low, high) = len(self.render()[0][0]), SOURCE_RANGE
        return issues + ([] if size <= high else [f"글이 {size}자로 {high}자를 넘음"]) + ([] if size >= low else [f"글이 {size}자로 {low}자보다 짧음"])


SCHEMAS = {"SOURCE_POST": SourceDraft, "NEWS_BRIEF": NewsDraft, "TOOL_HOWTO": HowtoDraft, "HOT_TAKE": TakeDraft, "PROMO_CTA": PromoDraft}


# ---------- 4. 글쓰기 ----------
def unescape(v):
    """모델이 줄바꿈 대신 글자 '\\n'을 쓴 것을 되돌린다."""
    if isinstance(v, list):
        return [unescape(i) for i in v]
    return v.replace("\\n", "\n") if isinstance(v, str) else v


def generate(source: str, route: str, risk: str = "NONE", issues: Optional[list[str]] = None, point: str = "", tone: str = "해요체") -> dict:
    """고른 범주의 가이드 1개와 출력 형식만 넣어 초안을 쓴다. 비용도 함께 돌려준다."""
    model = MODELS[route]
    guide, system = build_generation_prompt(route, tone)
    if risk in RISK_WRITING:
        system += f"\n[조심해서 쓸 것]\n{RISK_WRITING[risk]}"
    user = f"[원문]\n{source}" + (f"\n\n[글감]\n{point}" if point else "")
    if issues:
        user += "\n\n[이전 초안의 문제. 고쳐서 다시 쓴다]\n- " + "\n- ".join(issues)
    res = client().responses.parse(
        model=model,
        input=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        text_format=SCHEMAS[route],
    )
    u, (p_in, p_cached, p_out) = res.usage, PRICES[model]
    cached = u.input_tokens_details.cached_tokens
    cost = ((u.input_tokens - cached) * p_in + cached * p_cached + u.output_tokens * p_out) / 1e6
    out = {"guide": guide, "model": model, "cost_usd": cost}
    if res.output_parsed is None:
        return out | {"draft": {}, "posts": [], "first_comment": None}
    draft = SCHEMAS[route](**{k: unescape(v) for k, v in res.output_parsed.model_dump().items()})
    posts, comment = draft.render()
    return out | {"draft": draft.model_dump(), "posts": posts, "first_comment": comment}


MODELS = {"SOURCE_POST": MAIN_MODEL, "NEWS_BRIEF": MAIN_MODEL, "TOOL_HOWTO": MAIN_MODEL, "HOT_TAKE": LIGHT_MODEL, "PROMO_CTA": MAIN_MODEL}


# ---------- 5. 초안 검증 ----------
URL = re.compile(r"(?:https?://|www\.)[^\s)>\]\"']+")


# 독자에게 보이면 안 되는 작성 메모. 뉴스와 홍보는 '원문'을 가리킬 일이 없어 넓게 잡는다.
# 의견 글은 "원문을 끝까지 읽나요?"처럼 정상으로 쓰일 수 있어 좁게 잡고, 사용법 글은 검사하지 않는다.
MEMO_WIDE = re.compile(r"원문|원재료|제공된 (?:정보|내용)")
MEMO_NARROW = re.compile(r"(원문|원재료|제공된 (?:정보|내용))[^.\n]{0,20}(없|않|확인)")
MEMO = {"SOURCE_POST": MEMO_NARROW, "NEWS_BRIEF": MEMO_WIDE, "PROMO_CTA": MEMO_WIDE, "HOT_TAKE": MEMO_NARROW}
# 메모일 수도, 독자에게 하는 말일 수도 있는 표현. 한 번 다시 쓰게 하고 남으면 확인 목록에 적는다
MAYBE_MEMO = re.compile(r"확인이 필요|확인해야 (?:해요|합니다)")
# 수치가 아닌 번호: 줄 앞의 "1. "과 복사용 틀의 "예시 1", "입력 2"
LABEL = re.compile(r"(?m)^\s*\d+[.)]\s|(?:예시|입력|출력)\s?[1-9](?!\d|[.,]\d|\s?[%배초분개건원])")


def numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", text)}


def written_text(draft: dict) -> str:
    """단계·타래 번호와 광고 표기가 붙기 전의 원문."""
    fields = [v for k, v in draft.items() if k not in ("needs_check", "relationship") and v]
    return "\n".join("\n".join(v) if isinstance(v, list) else v for v in fields)


def made_up(text: str, written: str) -> list[str]:
    """원문에 없는 숫자와 링크."""
    issues = []
    if extra := numbers(LABEL.sub("", written)) - numbers(text):
        issues.append(f"원문에 없는 숫자: {', '.join(sorted(extra))}")
    if extra := {u.rstrip('.,') for u in URL.findall(written)} - {u.rstrip('.,') for u in URL.findall(text)}:
        issues.append(f"원문에 없는 링크: {', '.join(sorted(extra))}")
    return issues


def find_issues(text: str, route: str, draft: dict) -> list[str]:
    """게시하면 안 되는 문제: 원문에 없는 숫자·링크, 형식과 글자 수 위반."""
    if not draft:
        return ["초안이 비어 있음"]
    written = written_text(draft)
    issues = SCHEMAS[route](**draft).format_issues()
    issues += made_up(text, written)
    memo = MEMO[route].search(written) if route in MEMO else None
    if memo and memo.group() not in text:
        issues.append(f"작성 메모가 본문에 섞임: '{memo.group()}'. 본문에서 빼고 needs_check에만 적어야 함")
    return issues


OFF_TONE = {"해요체": re.compile(r"[^\s]*니다(?=[.?!]|$)", re.M), "합니다체": re.compile(r"[^\s]*(?<!까)요(?=[.?!]|$)", re.M)}


def soft_issues(text: str, route: str, draft: dict, tone: str = "") -> list[str]:
    """한 번 고쳐 보되, 남아도 넘기지 않고 확인 목록에 적는 문제."""
    source = re.sub(r"\d+\s?(?:단계|타래)", "", URL.sub("", text))     # '3단계로' 같은 작성 지시는 뺀다
    issues = []
    if route != "SOURCE_POST" and (missing := sorted(numbers(source) - numbers(written_text(draft)))):
        issues.append(f"원문의 숫자가 본문에서 빠짐: {', '.join(missing)}")
    if route in ("NEWS_BRIEF", "PROMO_CTA") and (memo := MAYBE_MEMO.search(written_text(draft))):
        issues.append(f"작성 메모로 보이는 표현이 있음: '{memo.group()}'. 메모라면 needs_check로 옮겨야 함")
    if tone and (off := OFF_TONE[tone].findall(re.sub(r"[\"“][^\"”]*[\"”]", "", written_text(draft)))):
        issues.append(f"{tone}로 쓰지 않은 문장이 있음: {', '.join(off[:3])}")
    if route == "HOT_TAKE" and (size := len(TakeDraft(**draft).render()[0][0])) < TAKE_RANGE[0]:
        issues.append(f"의견 글이 {size}자로 {TAKE_RANGE[0]}자보다 짧음")
    return issues


# 운영자가 채워야 할 빈칸. 사용법 글의 복사용 틀에 있는 빈칸은 독자가 채우는 것이라 뺀다
BLANK = re.compile(r"\[[^\[\]\n]{0,20}입력\]")


def blanks(draft: dict) -> list[str]:
    return sorted(set(BLANK.findall(written_text({k: v for k, v in draft.items() if k != "copy_tip"}))))
