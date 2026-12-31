"""사람이 승인하는 Threads 발행 에이전트 (LangGraph).

classify → risk → write ⇄ verify → compare → gate ─ 걸린 기준 없음 → publish → 끝
              │                      (자료만)     └ 있음 → review(멈춤) → settle ─ 승인·수정 → publish
              ├ 주제 밖: hold → 끝                                              ├ 다시 판정 → classify (2번까지)
              └ 쓰면 안 되거나 쓸 수 없음 → gate                                  ├ 반려 → drop
                                                                              └ 이대로는 못 나감 → review

기사·책에서 뽑은 글감은 종류가 정해져 있어 classify와 risk에서 LLM을 부르지 않고, 다 쓴 뒤 compare에서 원문과 견준다.
"""
import os
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Optional, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

import writer
from criteria import ACTIVE, CONF_THRESHOLD, SOURCE_ACTIVE, risk_word, stop_reasons
from publisher import POST_LIMIT, MockThreads, threads_length

DB_FILE = Path(__file__).parent / "var" / "checkpoints.sqlite"
MAX_REDO = 2            # 다시 판정은 두 번까지. 세 번째부터는 반려한다
ACTIONS = {"approve": "승인", "edit": "수정 후 승인", "redo": "다시 판정", "reject": "반려"}
KST = timezone(timedelta(hours=9))


def now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


class State(TypedDict, total=False):
    key: str                # 한 건을 가리키는 값. thread_id와 같다
    text: str               # 운영자가 넣은 메모. 기사·책이면 원문에서 뽑은 대목
    source: Optional[dict]  # 기사·책에서 뽑은 글감: title, where, url, mine, tone, quote, point, why, batch
    created_at: str
    notes: list[str]        # 다시 판정에 넣은 담당자 지시
    redo: int               # 다시 판정한 횟수
    # LLM의 판단과 결과
    route: str
    confidence: float
    reason: str
    risk: dict
    draft: dict
    posts: list[str]
    first_comment: Optional[str]
    guide: str
    model: str
    attempts: int
    issues: list[str]       # 발행하면 안 되는 문제
    faithful: bool          # 원문과 맞는지 (기사·책만)
    compare_why: str
    warnings: list[str]     # 발행할 수는 있지만 확인할 것
    cost_usd: float
    # 멈춤과 응답
    reasons: list[dict]     # 멈춘 이유. 비어 있으면 자동으로 발행한다
    answer: dict            # 담당자의 답
    notice: str             # 답대로 할 수 없을 때 담당자에게 보여 줄 말
    history: list[dict]     # 언제 어떤 답을 했는지
    # 결과
    status: str             # published / held / rejected
    how: str
    final: dict             # 실제로 나간 글
    receipt: dict
    finished_at: str


# ---------- LLM이 판단하고 쓰는 노드 ----------
def source(s: State) -> str:
    return writer.with_notes(s["text"], s.get("notes", []))


def classify(s: State) -> dict:
    """① 분류. 다시 판정이면 담당자의 지시를 함께 읽는다. 이전 초안은 비운다."""
    if s.get("source"):
        d = {"route": "SOURCE_POST", "confidence": 1.0, "reason": s["source"]["point"]}
    else:
        d = writer.classify(source(s))
    return {**d, "faithful": True, "compare_why": "", "draft": {}, "posts": [], "first_comment": None, "guide": "", "model": "", "attempts": 0,
            "issues": [], "warnings": [], "answer": {}, "notice": ""}


def risk(s: State) -> dict:
    """② 위험 검토. 기사·책은 다 쓴 글을 compare에서 검토한다."""
    if s.get("source"):
        return {"risk": NO_RISK}
    return {"risk": writer.review_risk(source(s))}


NO_RISK = {"risk": "NONE", "reason": "", "about_ai": True, "has_content": True}


def is_forbidden(s: State) -> bool:
    """불법 요청은 초안도 쓰지 않는다. 낱말만 보고 잘못 막은 것은 다시 판정에서 AI 검토로 풀 수 있다."""
    if s.get("source"):
        return False
    word = risk_word(s["text"])
    return s["risk"]["risk"] == "ILLEGAL" or bool(word and word[0] == "ILLEGAL" and not s.get("redo"))


def after_risk(s: State) -> str:
    if s.get("source"):
        return "write"
    r = s["risk"]
    if is_forbidden(s) or (r["about_ai"] and not r["has_content"]) or s["confidence"] == 0:
        return "gate"                       # 초안 없이 사람에게 간다
    if s["route"] == "OTHER":
        return "hold" if r["risk"] == "NONE" and not risk_word(s["text"]) else "gate"
    return "write"


def write(s: State) -> dict:
    """③ 글쓰기. 고른 범주의 가이드만 읽는다. 검증에 걸렸으면 문제를 알려 주고 다시 쓴다."""
    about = s.get("source") or {}
    out = writer.generate(source(s), s["route"], s["risk"]["risk"], s.get("issues"), about.get("point", ""), about.get("tone", "해요체"))
    if about and out["posts"]:
        out["first_comment"] = credit(about)
    return out | {"attempts": s["attempts"] + 1, "cost_usd": s.get("cost_usd", 0) + out["cost_usd"]}


def credit(about: dict) -> str:
    """출처는 LLM에게 맡기지 않고 코드가 붙인다."""
    if about["url"]:
        return f"원문: {about['title']}\n{about['url']}"
    return f"출처: 『{about['title']}』" + (f" {about['where']}" if about["where"] != "본문" else "")


def verify(s: State) -> dict:
    """④ 검증. 원문에 없는 숫자·링크와 형식을 코드로 검사한다."""
    about = s.get("source")
    known = source(s) + (f"\n{about['title']} {about['where']}" if about else "")
    hard = writer.find_issues(known, s["route"], s["draft"])
    soft = writer.soft_issues(s["text"], s["route"], s["draft"], about["tone"] if about else "") if s["draft"] else []
    if s["attempts"] < writer.MAX_ATTEMPTS and (hard or soft):
        return {"issues": hard + soft}
    return {"issues": hard, "warnings": s["draft"].get("needs_check", []) + soft}


def after_verify(s: State) -> str:
    if s["issues"] and s["attempts"] < writer.MAX_ATTEMPTS:
        return "write"
    return "compare" if s.get("source") and s["posts"] else "gate"


def compare(s: State) -> dict:
    """⑤ 원문 대조. 쓴 모델과 따로, 글이 원문의 뜻을 바꾸지 않았는지 LLM이 다시 본다."""
    d = writer.compare(source(s), "\n\n".join(s["posts"]))
    return {"faithful": d["faithful"], "compare_why": d["reason"], "risk": {**NO_RISK, "risk": d["risk"], "reason": d["reason"]}}


# ---------- 멈춤 기준과 사람 확인 ----------
def facts(s: State, threshold: float = CONF_THRESHOLD) -> dict:
    """멈춤 기준이 보는 값. evaluate.py도 이 함수를 쓴다."""
    f = {"text": s["text"], "route": s["route"], "confidence": s["confidence"], "risk": s["risk"],
         "draft": s["draft"], "issues": s["issues"], "blanks": writer.blanks(s["draft"]), "threshold": threshold}
    if s.get("source"):
        f |= {"source": s["source"], "full": source(s), "post": "\n\n".join(s["posts"]), "faithful": s["faithful"], "why": s["compare_why"]}
    return f


def screen(s: State, publisher) -> dict:
    """담당자가 판단할 때 볼 내용. 저장된 값만 쓴다."""
    forbidden = is_forbidden(s)
    if s["posts"]:
        effect = publisher.effect(s["posts"], s["first_comment"])
    else:
        effect = "초안이 없어 승인할 수 없습니다. " + (
            "불법이거나 해로운 요청이라 글을 쓰지 않았습니다." if forbidden else "지시를 적어 다시 판정하거나 반려하세요.")
    actions = (["approve", "edit"] if s["posts"] else []) + (["redo"] if s.get("redo", 0) < MAX_REDO else []) + ["reject"]
    return {
        "text": s["text"], "source": s.get("source"), "compare_why": s["compare_why"], "faithful": s["faithful"], "notes": s.get("notes", []), "route": s["route"], "confidence": s["confidence"],
        "reason": s["reason"], "risk": s["risk"], "guide": s["guide"], "posts": s["posts"],
        "first_comment": s["first_comment"], "warnings": s["warnings"], "reasons": s["reasons"],
        "effect": effect, "actions": actions, "redo_left": MAX_REDO - s.get("redo", 0), "notice": s.get("notice", ""),
    }


def final_issues(s: State, posts: list[str], comment: Optional[str]) -> list[str]:
    """승인했더라도 이대로는 내보낼 수 없는 문제. 담당자가 고친 글도 여기서 다시 본다."""
    if not posts:
        return ["발행할 글이 없음"]
    everything = "\n".join([*posts, comment or ""])
    issues = [f"{i}번째 글이 {n}자로 {POST_LIMIT}자를 넘음"
              for i, p in enumerate(posts, 1) if (n := threads_length(p)) > POST_LIMIT]
    if comment and threads_length(comment) > POST_LIMIT:
        issues.append(f"첫 댓글이 {POST_LIMIT}자를 넘음")
    # 사용법 글의 복사용 틀에 있는 빈칸은 독자가 채우는 것이라 남아 있어도 된다
    allowed = set(writer.BLANK.findall(s["draft"].get("copy_tip", "")))
    if left := sorted(set(writer.BLANK.findall(everything)) - allowed):
        issues.append(f"채우지 않은 자리: {', '.join(left)}")
    label = writer.COMMENT_LABELS.get(s["draft"].get("relationship"))
    if label and not (posts[0].startswith(label) and (not comment or comment.startswith(label))):
        issues.append(f"글과 첫 댓글은 {label} 표기로 시작해야 함")
    return issues


def settle(s: State) -> dict:
    """⑧ 담당자의 답을 정리한다. 이대로 나갈 수 없으면 이유를 적어 다시 멈춘다."""
    a = s["answer"]
    action = a.get("action")
    log = s.get("history", []) + [{"at": now(), "action": action, "note": a.get("note", "")}]
    if action == "redo":
        if s.get("redo", 0) >= MAX_REDO:
            return {"history": log, "how": f"다시 판정 {MAX_REDO}번을 넘겨 반려"}
        if not a.get("note", "").strip():
            return {"notice": "다시 판정하려면 지시를 적어 주세요.", "answer": {}}
        return {"history": log, "redo": s.get("redo", 0) + 1, "notes": s.get("notes", []) + [a["note"].strip()]}
    if action == "reject":
        return {"history": log, "how": "담당자 반려"}
    if action not in ("approve", "edit"):
        return {"notice": f"알 수 없는 응답입니다: {action}", "answer": {}}
    posts, comment = s["posts"], s["first_comment"]
    if action == "edit":
        posts = [p.strip() for p in a.get("posts", []) if p.strip()]
        comment = (a.get("first_comment") or "").strip() or None
    if issues := final_issues(s, posts, comment):
        return {"notice": "아직 발행하지 않았습니다. " + " / ".join(issues), "answer": {}}
    return {"history": log, "how": ACTIONS[action], "final": {"posts": posts, "first_comment": comment}}


def after_settle(s: State) -> str:
    action = s["answer"].get("action")
    if not action:
        return "review"
    if action == "redo":
        return "drop" if s.get("how") else "classify"
    return "drop" if action == "reject" else "publish"


# ---------- 결과 ----------
def hold(s: State) -> dict:
    """주제 밖 입력. 나가는 것이 없으므로 사람에게 묻지 않는다."""
    return {"status": "held", "how": "계정 주제가 아니라 자동 보류", "reasons": [], "finished_at": now()}


def drop(s: State) -> dict:
    return {"status": "rejected", "finished_at": now()}


def build(checkpointer, publisher=None, criteria: tuple = ACTIVE, threshold: float = CONF_THRESHOLD, stop_before_publish=False):
    """stop_before_publish는 평가용. 기준을 계산한 뒤 아무것도 내보내지 않고 끝낸다."""
    publisher = publisher or MockThreads()

    def gate(s: State) -> dict:
        """⑥ 멈춤 기준. LLM에게 맡기지 않고 코드로 계산한다."""
        reasons = stop_reasons(facts(s, threshold), SOURCE_ACTIVE if s.get("source") else criteria)
        if not reasons and not s["posts"]:      # 어떤 기준을 쓰든 빈 글이 자동으로 나가지 않게 한다
            reasons.append({"id": "no_draft", "name": "초안 없음", "detail": "발행할 글이 만들어지지 않음"})
        if s.get("redo"):
            reasons.append({"id": "redo", "name": "다시 판정한 글", "detail": "담당자가 지시한 대로 되었는지 확인해야 함"})
        return {"reasons": reasons}

    def review(s: State) -> dict:
        """⑦ 사람 확인. 이어갈 때 처음부터 다시 실행되므로 LLM 호출도 발행도 하지 않는다."""
        return {"answer": interrupt(screen(s, publisher))}

    def publish(s: State) -> dict:
        """⑨ 발행. 결과가 바깥으로 나가는 유일한 노드다."""
        final = s.get("final") or {"posts": s["posts"], "first_comment": s["first_comment"]}
        receipt = publisher.publish(s["key"], final["posts"], final["first_comment"])
        return {"status": "published", "how": s.get("how") or "자동 발행", "final": final, "receipt": receipt, "finished_at": now()}

    g = StateGraph(State)
    for node in (classify, risk, write, verify, compare, gate, hold):
        g.add_node(node.__name__, node)
    g.add_edge(START, "classify")
    g.add_edge("classify", "risk")
    g.add_conditional_edges("risk", after_risk, ["write", "gate", "hold"])
    g.add_edge("write", "verify")
    g.add_conditional_edges("verify", after_verify, ["write", "compare", "gate"])
    g.add_edge("compare", "gate")
    g.add_edge("hold", END)
    if stop_before_publish:
        g.add_edge("gate", END)
        return g.compile(checkpointer=checkpointer)
    for node in (review, settle, publish, drop):
        g.add_node(node.__name__, node)
    g.add_conditional_edges("gate", lambda s: "review" if s["reasons"] else "publish", ["review", "publish"])
    g.add_edge("review", "settle")
    g.add_conditional_edges("settle", after_settle, ["review", "classify", "publish", "drop"])
    g.add_edge("publish", END)
    g.add_edge("drop", END)
    return g.compile(checkpointer=checkpointer)


# ---------- 저장소와 승인 창구 ----------
def open_checkpointer(url: Optional[str] = None, file: Path = DB_FILE):
    """DATABASE_URL이 있으면 Postgres, 없으면 파일에 저장한다. 둘 다 프로그램을 껐다 켜도 남는다."""
    url = url or os.environ.get("DATABASE_URL")
    if url:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        pool = ConnectionPool(url, min_size=1, max_size=4, open=True, check=ConnectionPool.check_connection,
                              kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row})
        saver = PostgresSaver(pool)
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver
        file.parent.mkdir(parents=True, exist_ok=True)
        saver = SqliteSaver(sqlite3.connect(file, check_same_thread=False))
    saver.setup()
    return saver


class StaleAnswer(Exception):
    """화면을 연 뒤에 다른 곳에서 먼저 답했다."""


class Desk:
    """화면이 부르는 창구: 넣기, 목록, 답하기."""

    def __init__(self, checkpointer, publisher=None):
        self.saver = checkpointer
        self.app = build(checkpointer, publisher)
        self.locks = defaultdict(Lock)      # 같은 건에 두 사람이 동시에 답하지 못하게 한다

    @staticmethod
    def config(key: str) -> dict:
        return {"configurable": {"thread_id": key}}

    def submit(self, text: str, source: Optional[dict] = None) -> str:
        key = f"{datetime.now(KST):%m%d-%H%M%S}-{uuid4().hex[:4]}"
        self.app.invoke({"key": key, "text": text.strip(), "source": source, "created_at": now(), "redo": 0, "notes": [], "history": []},
                        self.config(key))
        return key

    def submit_points(self, doc: dict, points: list[dict], mine: bool, tone: str) -> str:
        """뽑은 글감마다 한 건씩 넣는다. 한 건이 실패해도 나머지는 계속한다. 묶음의 이름을 돌려준다."""
        batch = uuid4().hex[:8]

        def one(p: dict) -> None:
            about = {"title": doc["title"], "url": doc["url"], "mine": mine, "tone": tone, "batch": batch,
                     **{k: p[k] for k in ("where", "quote", "point", "why")}}
            try:
                self.submit(p["passage"], about)
            except Exception as e:                  # 멎은 건은 '승인 대기'에서 다시 실행할 수 있다
                print(f"{type(e).__name__}: {e}")

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, points))
        return batch

    def get(self, key: str) -> dict:
        """한 건의 상태. seen은 담당자가 본 화면이 어느 시점의 것인지 가리킨다."""
        snap = self.app.get_state(self.config(key))
        asks = [i.value for t in snap.tasks for i in t.interrupts]
        phase = "waiting" if asks else "broken" if snap.next else "done"
        return {"key": key, "phase": phase, "next": snap.next, "ask": asks[0] if asks else None,
                "seen": snap.config["configurable"].get("checkpoint_id"), "state": snap.values}

    def items(self) -> list[dict]:
        """모든 건, 최근 것부터. 다음 단계가 남아 있으면 대기 중이고 비어 있으면 끝난 건이다."""
        keys = dict.fromkeys(c.config["configurable"]["thread_id"] for c in self.saver.list(None))
        return sorted((self.get(k) for k in keys), key=lambda i: i["state"].get("created_at", ""), reverse=True)

    def answer(self, key: str, seen: str, action: str, **extra) -> dict:
        """담당자의 답을 넣어 멈춘 자리부터 이어간다."""
        with self.locks[key]:
            item = self.get(key)
            if item["phase"] != "waiting" or item["seen"] != seen:
                raise StaleAnswer("그사이 다른 화면에서 먼저 처리했습니다. 목록을 새로 확인해 주세요.")
            self.app.invoke(Command(resume={"action": action, **extra}), self.config(key))
            return self.get(key)

    def retry(self, key: str) -> dict:
        """API 오류 등으로 중간에 멎은 건을 멎은 단계부터 다시 실행한다."""
        with self.locks[key]:
            if self.get(key)["phase"] == "broken":
                self.app.invoke(None, self.config(key))
            return self.get(key)


if __name__ == "__main__":
    import sys
    memo = " ".join(sys.argv[1:]) or "퍼플렉시티 프로 제휴 링크로 가입하면 첫 달 50% 할인됨. 이거 홍보글 써줘"
    desk = Desk(open_checkpointer())
    item = desk.get(desk.submit(memo))
    print("메모:", memo, "\n상태:", {"waiting": "승인 대기", "done": item["state"].get("how")}.get(item["phase"], item["phase"]))
    for r in item["state"].get("reasons", []):
        print(f"멈춘 이유: {r['name']} - {r['detail']}")
    print("\n" + "\n\n".join(item["state"].get("posts", [])))
