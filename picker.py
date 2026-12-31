"""핵심 뽑기: 긴 글을 조각으로 나눠 동시에 읽고, 글감이 될 대목을 원문 그대로 뽑는다 (LangGraph Send).

split ─ Send: 조각마다 → pick(LLM) → choose(코드) → 끝

LLM이 뽑은 문장이 원문에 글자 그대로 없으면 버린다. 뒤의 모든 단계가 이 문장을 근거로 삼기 때문이다.
"""
import operator
import re
from difflib import SequenceMatcher
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

import writer

CHUNK = 6000            # 한 번에 읽는 글자 수
MAX_CHUNKS = 40         # 한 자료에서 읽는 조각 수의 한도
SKIP = re.compile(r"[\s\"'“”‘’]")
CONTEXT = 500           # 뽑은 문장의 앞뒤로 함께 넘기는 글자 수


class PickState(TypedDict, total=False):
    sections: list[dict]
    want: int
    found: Annotated[list, operator.add]
    dropped: Annotated[int, operator.add]
    points: list[dict]


def split(text: str, size: int = CHUNK) -> list[str]:
    """문단 끝에서 나눈다. 문단이 너무 길면 문장 끝에서 나눈다."""
    out, cur = [], ""
    for piece in re.split(r"(?<=\n)|(?<=[.?!] )", text):
        if cur and len(cur) + len(piece) > size:
            out.append(cur)
            cur = ""
        cur += piece
    return [c for c in [*out, cur] if c.strip()]


def chunks(sections: list[dict]) -> list[dict]:
    return [{"where": s["name"], "text": c, "whole": s["text"]} for s in sections for c in split(s["text"])]


def locate(quote: str, text: str) -> tuple[int, int] | None:
    """원문에서 뽑은 문장의 자리. 띄어쓰기와 줄바꿈, 따옴표의 차이만 봐준다.
    PDF는 낱말 중간에서도 줄이 바뀌므로 띄어쓰기를 모두 빼고 견준다."""
    kept = [i for i, c in enumerate(text) if not SKIP.match(c)]
    needle = SKIP.sub("", quote)
    if len(needle) < 10 or (at := "".join(text[i] for i in kept).find(needle)) < 0:
        return None
    return kept[at], kept[at + len(needle) - 1] + 1


def passage(text: str, start: int, end: int) -> str:
    """뽑은 문장과 그 앞뒤. 문장이 잘리지 않게 가까운 문장 끝에서 자른다."""
    left, right = max(0, start - CONTEXT), min(len(text), end + CONTEXT)
    if left and (m := re.search(r"[.?!]\s|\n", text[left:start])):
        left += m.end()
    if right < len(text):
        ends = [m.end() for m in re.finditer(r"[.?!](?=\s)|\n", text[end:right])]
        right = end + ends[-1] if ends else right
    return text[left:right].strip()


def build():
    def fan_out(s: PickState):
        return [Send("pick", c) for c in chunks(s["sections"])]

    def pick(c: dict) -> dict:
        good, dropped = [], 0
        for p in writer.pick_points(c["where"], c["text"]):
            if span := locate(p["quote"], c["whole"]):   # 앞뒤 문맥이 조각 경계에서 잘리지 않게 장 전체에서 찾는다
                good.append({**p, "quote": c["whole"][slice(*span)], "where": c["where"], "passage": passage(c["whole"], *span)})
            else:
                dropped += 1
        return {"found": good, "dropped": dropped}

    def choose(s: PickState) -> dict:
        """점수가 높은 것부터 고르되, 비슷한 글감은 하나만 남긴다."""
        points = []
        for p in sorted(s.get("found", []), key=lambda p: -p["score"]):
            if len(points) < s["want"] and all(SequenceMatcher(None, p["point"], q["point"]).ratio() < 0.6 for q in points):
                points.append(p)
        return {"points": points}

    g = StateGraph(PickState)
    g.add_node("pick", pick)
    g.add_node("choose", choose)
    g.add_conditional_edges(START, fan_out, ["pick"])
    g.add_edge("pick", "choose")
    g.add_edge("choose", END)
    return g.compile()


def pick_from(sections: list[dict], want: int) -> dict:
    """{"points": 글감, "dropped": 원문에 없어 버린 수}"""
    out = build().invoke({"sections": sections, "want": want, "found": [], "dropped": 0}, {"max_concurrency": 6})
    return {"points": out["points"], "dropped": out["dropped"]}
