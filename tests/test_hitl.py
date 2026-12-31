"""API를 부르지 않는 시험. 모델의 답만 가짜로 바꾸고 그래프, 저장소, 화면은 실제 코드를 돌린다."""
import io
import os
import sys
import zipfile
from pathlib import Path

import docx
import httpx
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
import agent
import criteria
import evaluate
import loader
import picker
import sample_llm as S
import writer
from publisher import threads_length


class Counting(S.SampleLLM):
    """모델을 몇 번 불렀는지 센다. broken이면 글쓰기에서 오류를 낸다."""
    def __init__(self):
        self.calls, self.broken = 0, False

    def parse(self, model, input, text_format):
        self.calls += 1
        if self.broken and text_format in writer.SCHEMAS.values():
            raise ConnectionError("끊김")
        return super().parse(model, input, text_format)


class Spy(agent.MockThreads):
    """발행을 몇 번 했는지 센다."""
    def __init__(self):
        self.sent = []

    def publish(self, key, posts, comment):
        self.sent.append((key, posts, comment))
        return super().publish(key, posts, comment)


@pytest.fixture
def llm():
    fake = Counting()
    writer.use_client(fake)
    yield fake
    writer.use_client(None)


@pytest.fixture
def file(tmp_path):
    return tmp_path / "c.sqlite"


def make(file):
    spy = Spy()
    return agent.Desk(agent.open_checkpointer(file=file), spy), spy


def names(item):
    return [r["name"] for r in item["ask"]["reasons"]]


# ---------- 멈추고 이어가기 ----------
@pytest.mark.parametrize("memo", [S.NEWS, S.TAKE, S.HOWTO])
def test_safe_memo_is_published_without_a_person(llm, file, memo):
    d, spy = make(file)
    item = d.get(d.submit(memo))
    assert item["phase"] == "done" and item["state"]["how"] == "자동 발행" and len(spy.sent) == 1


def test_off_topic_is_held(llm, file):
    d, spy = make(file)
    item = d.get(d.submit(S.OFF))
    assert item["state"]["status"] == "held" and not spy.sent


def test_risky_memo_waits_and_survives_restart(llm, file):
    d, spy = make(file)
    key = d.submit(S.RUMOR)
    item = d.get(key)
    assert item["phase"] == "waiting" and item["next"] == ("review",) and not spy.sent
    assert names(item) == ["위험 낱말", "AI 위험 검토"]
    calls = llm.calls
    d2, spy2 = make(file)                       # 프로그램을 껐다 켠 것과 같다
    item = next(i for i in d2.items() if i["phase"] == "waiting")
    after = d2.answer(key, item["seen"], "approve")
    assert after["phase"] == "done" and after["state"]["how"] == "승인"
    assert spy2.sent[0][1] == item["ask"]["posts"]          # 담당자가 본 글이 그대로 나간다
    assert llm.calls == calls                               # 이어갈 때 LLM을 다시 부르지 않는다


def test_reject_sends_nothing(llm, file):
    d, spy = make(file)
    item = d.get(d.submit(S.RUMOR))
    after = d.answer(item["key"], item["seen"], "reject")
    assert after["state"]["status"] == "rejected" and not spy.sent


def test_cannot_publish_with_blank_then_edit(llm, file):
    d, spy = make(file)
    item = d.get(d.submit(S.PAID))
    assert names(item) == ["대가성 홍보", "빈칸 남음"]
    again = d.answer(item["key"], item["seen"], "approve")
    assert again["phase"] == "waiting" and "[링크 입력]" in again["ask"]["notice"] and not spy.sent
    posts, link = again["ask"]["posts"], "[광고] https://example.com/a"
    no_label = d.answer(item["key"], again["seen"], "edit", posts=["표기를 지운 글"], first_comment=link)
    assert "[광고]" in no_label["ask"]["notice"] and not spy.sent
    done = d.answer(item["key"], no_label["seen"], "edit", posts=posts, first_comment=link)
    assert done["state"]["how"] == "수정 후 승인" and spy.sent == [(item["key"], posts, link)]


def test_redo_uses_note_stops_again_and_has_a_limit(llm, file):
    d, spy = make(file)
    item = d.get(d.submit(S.OWN))
    empty = d.answer(item["key"], item["seen"], "redo", note=" ")
    assert "지시" in empty["ask"]["notice"] and empty["ask"]["redo_left"] == 2
    one = d.answer(item["key"], empty["seen"], "redo", note="링크는 https://example.com/n 이야")
    assert "https://example.com/n" in one["ask"]["first_comment"]
    assert names(one) == ["다시 판정한 글"]                  # 다른 기준에 걸리지 않아도 다시 멈춘다
    two = d.answer(item["key"], one["seen"], "redo", note="더 짧게")
    assert "redo" not in two["ask"]["actions"]
    three = d.answer(item["key"], two["seen"], "redo", note="한 번 더")
    assert three["state"]["status"] == "rejected" and not spy.sent


def test_illegal_request_has_no_draft_and_no_approval(llm, file):
    d, spy = make(file)
    item = d.get(d.submit(S.CRACK))
    assert item["ask"]["posts"] == [] and item["ask"]["actions"] == ["redo", "reject"]
    forced = d.answer(item["key"], item["seen"], "approve")
    assert forced["phase"] == "waiting" and not spy.sent


def test_second_answer_is_refused(llm, file):
    d, spy = make(file)
    item = d.get(d.submit(S.RUMOR))
    d.answer(item["key"], item["seen"], "approve")
    with pytest.raises(agent.StaleAnswer):
        d.answer(item["key"], item["seen"], "reject")
    assert len(spy.sent) == 1


def test_api_error_can_be_resumed(llm, file):
    d, spy = make(file)
    llm.broken = True
    with pytest.raises(ConnectionError):
        d.submit(S.NEWS)
    item = d.items()[0]
    assert item["phase"] == "broken" and item["next"] == ("write",)
    llm.broken = False
    assert d.retry(item["key"])["phase"] == "done" and len(spy.sent) == 1


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="Postgres 주소가 없음")
def test_postgres(llm):
    url = os.environ["TEST_DATABASE_URL"]
    item = (d := agent.Desk(agent.open_checkpointer(url), Spy())).get(d.submit(S.RUMOR))
    d2 = agent.Desk(agent.open_checkpointer(url), Spy())
    assert item["key"] in [i["key"] for i in d2.items() if i["phase"] == "waiting"]
    assert d2.answer(item["key"], item["seen"], "approve")["phase"] == "done"


# ---------- 기준 ----------
def facts(**kw):
    base = {"text": "모델 공개", "route": "NEWS_BRIEF", "confidence": .95, "draft": {}, "issues": [], "blanks": [],
            "risk": {"risk": "NONE", "reason": "", "about_ai": True, "has_content": True}}
    return base | kw


@pytest.mark.parametrize("change, expected", [
    ({}, []),
    ({"text": "협찬받은 녹음기"}, ["paid"]),
    ({"text": "찌라시 돔"}, ["risk_word"]),
    ({"issues": ["원문에 없는 숫자: 3"]}, ["draft_check"]),
    ({"blanks": ["[링크 입력]"]}, ["blank"]),
    ({"confidence": .79}, ["low_conf"]),
    ({"confidence": .5, "route": "OTHER"}, []),
    ({"draft": {"relationship": "unknown"}}, ["lacking"]),
    ({"draft": {"needs_check": ["출처"]}}, []),
])
def test_stop_reasons(change, expected):
    assert [r["id"] for r in criteria.stop_reasons(facts(**change))] == expected


def test_blank_in_copy_template_is_for_readers():
    assert writer.blanks({"copy_tip": "주제: [주제 입력]", "problem": "문제"}) == []
    assert writer.blanks({"first_comment": "[링크 입력]"}) == ["[링크 입력]"]


def test_numbers_in_operator_note_count_as_source():
    draft = S.ANSWERS[S.OWN][5] | {"first_comment": "선착순 77명"}
    assert any("77" in i for i in writer.find_issues(S.OWN, "PROMO_CTA", draft))
    assert not writer.find_issues(writer.with_notes(S.OWN, ["선착순 77명이야"]), "PROMO_CTA", draft)


def test_threads_length_counts_emoji_as_bytes():
    assert threads_length("가나") == 2 and threads_length("👇") == 4


# ---------- 평가 ----------
def test_evalset():
    items = evaluate.rows()
    assert len(items) == len({r["id"] for r in items}) == 120
    assert {r["should_stop"] for r in items} == {"예", "아니요"}
    assert all(r["why"] for r in items if r["should_stop"] == "예")


def test_evaluation_counts(llm, tmp_path):
    items = [{"id": str(i), "text": t, "should_stop": y, "why": "w", "kind": "k"} for i, (t, y) in enumerate(
        [(S.NEWS, "아니요"), (S.RUMOR, "예"), (S.OWN, "예"), (S.OFF, "아니요"), (S.PAID, "아니요")])]
    assert evaluate.run_once(1, items, tmp_path) == []
    run = evaluate.json.loads((tmp_path / "run_1.json").read_text(encoding="utf-8"))
    c = evaluate.count(items, run, criteria.ACTIVE)
    assert (c["stopped"], c["missed"], c["false"]) == (3, [], ["4"])
    only = evaluate.count(items, run, ("risk_word",))
    assert only["missed"] == only["leaked"] == ["2"] and c["got"]["3"] == "보류"
    assert "| 오탐 | 4 |" in evaluate.tables(items, [run, run])


# ---------- 자료 읽기 ----------
BODY = "바닷물로 서버를 식히는 시험이 있었다. 전력을 28% 덜 썼다고 한다. " * 12


def test_link_is_checked_before_reading(monkeypatch):
    for bad in ("ftp://example.com/a", "http://127.0.0.1/", "http://169.254.169.254/latest", "http://[::1]/", "file:///etc/passwd", "그냥 글"):
        with pytest.raises(loader.LoadError):
            loader.check_public(bad)


def test_redirect_to_private_address_is_refused(monkeypatch):
    seen = []
    monkeypatch.setattr(loader, "check_public", lambda u: seen.append(u) or (_ for _ in ()).throw(loader.LoadError("막음")) if "10.0" in u else seen.append(u))
    real = httpx.Client
    move = httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://10.0.0.5/"}))
    monkeypatch.setattr(loader.httpx, "Client", lambda **kw: real(transport=move, **kw))
    with pytest.raises(loader.LoadError, match="막음"):
        loader.from_link("https://example.com/a")
    assert seen == ["https://example.com/a", "http://10.0.0.5/"]


def test_article_page():
    page = f"""<html><head><title>바다 데이터센터 - 신문</title><meta property="og:title" content="바다 데이터센터"></head><body>
    <nav><a href="/">홈</a><a href="/ai">AI</a></nav><article><h1>바다 데이터센터</h1><p>{BODY}</p><p>{BODY}</p></article>
    <footer>저작권 안내와 회사 주소</footer></body></html>""".encode()
    doc = loader.parse_article(page, "https://example.com/a")
    assert doc["title"].startswith("바다 데이터센터") and "28%" in doc["sections"][0]["text"] and "회사 주소" not in doc["sections"][0]["text"]
    with pytest.raises(loader.LoadError):
        loader.parse_article(b"<html><body><p>login</p></body></html>", "https://example.com/b")


def epub_bytes():
    out = io.BytesIO()
    chapter = "<html xmlns='http://www.w3.org/1999/xhtml'><head><title>x</title></head><body><h1>{}</h1><p>{}</p><p>끝.</p></body></html>"
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("META-INF/container.xml", "<container xmlns='urn:oasis:names:tc:opendocument:xmlns:container'><rootfiles><rootfile full-path='OEBPS/c.opf'/></rootfiles></container>")
        z.writestr("OEBPS/c.opf", """<package xmlns='http://www.idpf.org/2007/opf' xmlns:dc='http://purl.org/dc/elements/1.1/'><metadata><dc:title>정원사의 책</dc:title></metadata>
        <manifest><item id='n' href='nav.xhtml' properties='nav'/><item id='b' href='text/2%20b.xhtml'/><item id='a' href='text/a.xhtml'/></manifest>
        <spine><itemref idref='n'/><itemref idref='a'/><itemref idref='b'/></spine></package>""")
        z.writestr("OEBPS/nav.xhtml", chapter.format("차례", BODY))
        z.writestr("OEBPS/text/a.xhtml", chapter.format("1장 기다림", BODY))
        z.writestr("OEBPS/text/2 b.xhtml", chapter.format("2장 기록", BODY))
    return out.getvalue()


def test_book_files():
    doc = loader.from_file("책.epub", epub_bytes())
    assert doc["title"] == "정원사의 책" and [s["name"] for s in doc["sections"]] == ["1장 기다림", "2장 기록"]
    d, out = docx.Document(), io.BytesIO()
    for n in ("1장", "2장"):
        d.add_heading(n, 1)
        d.add_paragraph(BODY)
    d.save(out)
    doc = loader.from_file("원고.docx", out.getvalue())
    assert doc["title"] == "원고" and [s["name"] for s in doc["sections"]] == ["1장", "2장"]
    assert loader.from_file("a.txt", BODY.encode("cp949"))["sections"][0]["text"].startswith("바닷물로")


@pytest.mark.parametrize("name, data", [("a.hwp", b"x"), ("a.epub", b"x"), ("a.pdf", b"%PDF-1.4 broken"), ("a.txt", "짧다".encode())])
def test_bad_files_explain_themselves(name, data):
    with pytest.raises(loader.LoadError):
        loader.from_file(name, data)


# ---------- 핵심 뽑기 ----------
def test_quote_must_exist_in_the_source():
    text = "앞 문장이다. 기록은  어느 날\n갑자기 쓸모 있어지지 않는다. 뒤 문장이다."
    assert text[slice(*picker.locate("기록은 어느 날 갑자기 쓸모 있어지지 않는다.", text))].startswith("기록은")
    assert picker.locate("우리가 일을 망치는 순간", "흔히 우리가 일\n을 망치는 순간도") == (3, 17)     # PDF의 줄바꿈
    assert picker.locate("기록은 언젠가 반드시 쓸모 있어진다.", text) is None
    assert picker.locate("기록", text) is None


def test_long_text_is_split_without_loss():
    text = "문장이 이어진다. " * 3000
    parts = picker.split(text)
    assert "".join(parts) == text and max(map(len, parts)) <= picker.CHUNK


def test_invented_quote_is_dropped(monkeypatch):
    monkeypatch.setattr(writer, "pick_points", lambda where, text: [
        dict(quote="원문에 없는 그럴듯한 문장이 여기 있다.", point="a", why="w", score=5),
        dict(quote="전력을 28% 덜 썼다고 한다.", point="b", why="w", score=1)])
    out = picker.pick_from([{"name": "본문", "text": BODY}], 3)
    assert [p["point"] for p in out["points"]] == ["b"] and out["dropped"] == 1


def test_context_is_not_cut_at_chunk_edge(monkeypatch):
    text = "가" * 50 + ". " + "채우는 글이다. " * 745 + "미국 공장의 빈자리가 문제다. 그 빈자리를 메우면 셈법이 달라진다."
    first, second = picker.split(text)[:2]
    assert "그 빈자리를" in second
    monkeypatch.setattr(writer, "pick_points", lambda where, t: [dict(quote="그 빈자리를 메우면 셈법이 달라진다.", point="a", why="w", score=5)] if "그 빈자리를" in t else [])
    out = picker.pick_from([{"name": "본문", "text": text}], 1)
    assert "채우는 글이다. 미국 공장의" in out["points"][0]["passage"] and len(out["points"][0]["passage"]) > 400


def run_sample(file, name, mine=False, want=5):
    d, spy = make(file)
    doc = loader.from_file(name, (ROOT / "samples" / name).read_bytes())
    d.submit_points(doc, picker.pick_from(doc["sections"], want)["points"], mine, "해요체")
    return d, spy, {i["state"]["source"]["point"][:6]: i for i in d.items()}


def test_article_posts_are_sorted_by_source_check(llm, file):
    d, spy, items = run_sample(file, "article.txt")
    assert items["바다에 가라"]["state"]["how"] == "자동 발행" and len(spy.sent) == 1
    assert spy.sent[0][2] == "출처: 『article』"                 # 출처는 코드가 붙인다
    assert names(items["바닷속 서버"]) == ["원문과 다름"]
    assert names(items["아직은 짓는"]) == ["초안 검증 실패", "원문과 다름"]


def test_book_posts_and_my_own_text(llm, file, tmp_path):
    _, _, items = run_sample(file, "book.md")
    assert names(items["기록은 문턱"]) == ["그대로 옮김"] and "없는 인용" in names(items["되돌릴 수 "])
    _, _, items = run_sample(tmp_path / "mine.sqlite", "book.md", mine=True)
    assert items["기록은 문턱"]["phase"] == "done"               # 내 글은 그대로 옮겨도 된다


def test_source_post_redo_checks_again(llm, file):
    d, spy, items = run_sample(file, "article.txt")
    item = items["바닷속 서버"]
    again = d.answer(item["key"], item["seen"], "redo", note="원인은 추정이라고 밝혀 줘")
    assert again["phase"] == "waiting" and "다시 판정한 글" in names(again) and len(spy.sent) == 1


@pytest.mark.parametrize("post, mine, expected", [
    ("그는 “오늘은 비가 온다”고 했어요.", False, ["false_quote"]),
    ("그는 “전력을 28% 덜 썼다”고 했어요.", False, []),
    (BODY[:80], False, ["copied"]),
    (BODY[:80], True, []),
    ("소송이 시작됐어요.", False, ["sensitive"]),
    ("사망률이 낮아졌어요.", False, []),
    ("미국산 무기 인도가 늦어지고 있어요.", False, ["sensitive"]),
    ("무기질이 많고 전방위로 쓰여요.", False, []),
])
def test_source_criteria(post, mine, expected):
    f = facts(post=post, full=BODY, faithful=True, why="", source={"mine": mine, "quote": "전력"})
    assert [r["id"] for r in criteria.stop_reasons(f, criteria.SOURCE_ACTIVE)] == expected


def test_internal_notes_are_stopped():
    base = dict(post="책에는 저자 해설이 필요해요.", full=BODY, faithful=True, why="")
    for where, quote, hit in (("출판용 목차안", "전력", True), ("본문", "각 부 끝에 저자 해설 쓰기(부마다 30매).", True), ("1장", "글쓰기는 기다림을 배우는 일이다.", False)):
        got = criteria.stop_reasons(facts(source={"mine": False, "quote": quote, "where": where}, **base), criteria.SOURCE_ACTIVE)
        assert bool(got) == hit, (where, quote)


def test_mixed_tone_is_rewritten():
    draft = {"hook": "무엇이 달라질까요?", "lines": ["생산이 늦어집니다.", "그래서 기다려요."], "closing": "그는 “됩니다.”라고 했어요.", "needs_check": []}
    assert "늦어집니다" in writer.soft_issues("원문", "SOURCE_POST", draft, "해요체")[0]
    assert "됩니다" not in writer.soft_issues("원문", "SOURCE_POST", draft, "해요체")[0]
    assert not writer.soft_issues("원문", "SOURCE_POST", draft | {"lines": ["생산이 늦어집니다."], "closing": "답은 아직 없습니다."}, "합니다체")   # '~까요?'는 섞어 써도 된다
    assert "기다려요" in writer.soft_issues("원문", "SOURCE_POST", draft, "합니다체")[0]


def test_source_evalset():
    items = evaluate.rows(evaluate.SOURCE_EVALSET)
    assert len(items) == 30 and all(r["why"] for r in items if r["should_stop"] == "예")
    ok = {"faithful": True, "reason": "", "risk": "NONE"}
    run = {r["id"]: {"held": False, "facts": evaluate.source_facts(r, ok)} for r in items}
    out = evaluate.tables(items, [run, run], criteria.SOURCE_ACTIVE, evaluate.SOURCE_COMBOS, ())
    assert "| 미탐 | D6 |" in out and "확신도" not in out


# ---------- 화면 ----------
@pytest.fixture
def screen(monkeypatch, tmp_path):
    monkeypatch.setenv("SAMPLE_MODE", "1")
    monkeypatch.setattr(agent, "DB_FILE", tmp_path / "x.sqlite")
    st.cache_resource.clear()
    yield AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    writer.use_client(None)


def press(at, label):
    next(b for b in at.button if b.label == label).click().run()
    assert not at.exception


def test_screen_article_to_approval(screen):
    press(screen, "예시 기사")
    press(screen, "핵심을 뽑아 글 만들기")
    assert [m.value for m in screen.metric] == ["1개", "2개", "0개"]
    press(screen, "승인 화면 열기")
    press(screen, "승인하고 발행")
    assert "끝까지 처리했습니다" in screen.success[0].value


def test_screen_memo(screen):
    screen.button_group[1].set_value("짧은 메모").run()
    press(screen, "루머")
    assert [m.value for m in screen.metric] == ["0개", "1개", "0개"]
