"""승인 화면: streamlit run app.py"""
import hmac
import os
import re
from datetime import datetime
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

import agent
import loader
import picker
import sample_llm
import writer
from criteria import ACTIVE, CONF_THRESHOLD, CRITERIA, SOURCE_ACTIVE
from prompts import RISKS, TONES

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
if st.secrets.load_if_toml_exists():                       # 배포 설정의 Secrets를 환경변수로 옮긴다
    for name in ("OPENAI_API_KEY", "APP_PASSWORD", "DAILY_RUNS", "DATABASE_URL", "SAMPLE_MODE"):
        if name in st.secrets:
            os.environ[name] = str(st.secrets[name])
PASSWORD = os.environ.get("APP_PASSWORD", "")
ON_CLOUD = str(ROOT.resolve()).replace("\\", "/").startswith("/mount/src/")   # Streamlit Community Cloud
PUBLIC = ON_CLOUD or bool(PASSWORD)
DAILY_RUNS = int(os.environ.get("DAILY_RUNS", "100"))
SAMPLE = os.environ.get("SAMPLE_MODE") == "1" or not os.environ.get("OPENAI_API_KEY")   # 모델을 부르지 않는 연습 모드
MAX_CHARS = 2000            # 짧은 메모
MAX_PASTE = 200_000         # 붙여 넣는 글
MAX_POSTS = 10              # 한 번에 만드는 글 수

ROUTES = {"SOURCE_POST": "기사·책", "NEWS_BRIEF": "뉴스 요약", "TOOL_HOWTO": "사용법", "HOT_TAKE": "의견", "PROMO_CTA": "홍보", "OTHER": "주제 밖"}
STATUS = {"published": ("발행함", "green"), "rejected": ("반려함", "red"), "held": ("보류함", "gray")}
VIEWS = ["자료 넣기", "승인 대기", "처리 기록", "멈춤 기준"]


@st.cache_resource
def open_desk(sample: bool) -> agent.Desk:
    if sample:                                             # 연습 기록은 실제 기록과 섞이지 않게 다른 파일에 둔다
        from langgraph.checkpoint.sqlite import SqliteSaver
        import sqlite3
        file = agent.DB_FILE.with_name("practice.sqlite")
        file.parent.mkdir(parents=True, exist_ok=True)
        return agent.Desk(SqliteSaver(sqlite3.connect(file, check_same_thread=False)))
    return agent.Desk(agent.open_checkpointer())


@st.cache_resource
def usage() -> dict:
    """모든 접속자가 함께 쓰는 하루 실행 횟수. 앱이 다시 시작되면 0부터 센다."""
    return {"day": None, "runs": 0}


def take_run(n: int = 1) -> bool:
    if SAMPLE or not PUBLIC:
        return True
    today, u = datetime.now(agent.KST).date(), usage()
    if u["day"] != today:
        u.update(day=today, runs=0)
    if u["runs"] + n > DAILY_RUNS:
        return False
    u["runs"] += n
    return True


def require_password() -> None:
    if not PUBLIC or st.session_state.get("unlocked"):
        return
    if not PASSWORD:                                       # 비밀번호 없이 공개되는 일을 막는다
        st.error("배포 설정에 APP_PASSWORD가 없어 데모를 열지 않았습니다.")
        st.stop()
    with st.form("login"):
        typed = st.text_input("접속 비밀번호", type="password")
        if st.form_submit_button("들어가기"):
            if hmac.compare_digest(typed.encode(), PASSWORD.encode()):
                st.session_state["unlocked"] = True
                st.rerun()
            st.error("비밀번호가 맞지 않습니다.")
    st.stop()


def show_error(e: Exception) -> None:
    """배포한 화면에는 오류 내용을 보이지 않는다. 자세한 내용은 앱 로그에 남는다."""
    print(f"{type(e).__name__}: {e}")
    hide = PUBLIC and not SAMPLE
    st.session_state["flash"] = ("error", "실행하지 못했습니다. 잠시 뒤 다시 시도해 주세요." if hide else f"실행하지 못했습니다: {e}")


def go(view: str, key: str = None) -> None:
    st.session_state["view"] = view
    if key:
        st.session_state["open"] = key


def when(stamp: str) -> str:
    return datetime.fromisoformat(stamp).strftime("%m월 %d일 %H:%M") if stamp else ""


def plain(text: str) -> str:
    """모델이 쓴 글이 섞이는 자리에서 마크다운 기호를 풀어 둔다."""
    return re.sub(r"([\\`*_\[\]<>$~:#|])", r"\\\1", text)


def reason_lines(reasons: list) -> None:
    for r in reasons:
        st.markdown(f"**{r['name']}** · {plain(r['detail'])}")


def post_cards(posts: list, comment: str = None) -> None:
    for i, p in enumerate(posts, 1):
        with st.container(border=True):
            st.caption(f"글 {i}/{len(posts)} · {len(p)}자")
            st.text(p)
    if comment:
        with st.container(border=True):
            st.caption(f"첫 댓글 · {len(comment)}자")
            st.text(comment)


# ---------- 자료 넣기 ----------
SAMPLES = {"예시 기사": ("article.txt", "바닷물로 식히는 데이터센터"), "예시 책": ("book.md", "기다리는 정원사")}
LIMIT_MESSAGE = f"오늘 실행 한도({DAILY_RUNS}회)를 넘습니다. 글 수를 줄이거나 내일 다시 시도해 주세요."


def flash(kind: str, text: str) -> None:
    st.session_state["flash"] = (kind, text)


def open_doc(load) -> None:
    """자료를 읽어 다음 단계로 넘긴다. 아직 AI를 부르지 않는다."""
    st.session_state.pop("batch", None)
    try:
        with st.spinner("자료를 읽는 중입니다"):
            st.session_state["doc"] = load()
    except loader.LoadError as e:
        st.session_state.pop("doc", None)
        flash("warning", str(e))
    st.rerun()


def make_posts(doc: dict, sections: list, want: int, mine: bool, tone: str) -> None:
    if not take_run(want):
        flash("warning", LIMIT_MESSAGE)
        st.rerun()
    try:
        with st.status("핵심을 뽑는 중입니다", expanded=True) as box:
            st.write(f"{len(picker.chunks(sections))}조각으로 나눠 읽습니다.")
            got = picker.pick_from(sections, want)
            if not got["points"]:
                flash("warning", "SNS 글로 만들 만한 대목을 찾지 못했습니다. 다른 범위를 골라 주세요.")
                st.rerun()
            box.update(label="글을 쓰고 원문과 대조하는 중입니다")
            st.write(f"글감 {len(got['points'])}개를 찾았습니다." + (f" 원문에 없는 문장을 근거로 댄 {got['dropped']}개는 버렸습니다." if got["dropped"] else ""))
            st.session_state["batch"] = desk.submit_points(doc, got["points"], mine, tone)
            st.session_state.pop("doc", None)
    except Exception as e:
        show_error(e)
    st.rerun()


def submit_memo(text: str) -> None:
    if not text.strip():
        flash("warning", "메모를 적거나 예시를 골라 주세요.")
    elif len(text) > MAX_CHARS:
        flash("warning", f"메모는 {MAX_CHARS:,}자까지입니다. 지금 {len(text):,}자이니, 긴 글은 '글 붙여넣기'에 넣어 주세요.")
    elif not take_run():
        flash("warning", LIMIT_MESSAGE)
    else:
        try:
            with st.spinner("분류하고 글을 쓰는 중입니다"):
                st.session_state["batch"] = desk.submit(text)
        except Exception as e:
            show_error(e)
    st.rerun()


def pick_source() -> None:
    kind = st.segmented_control("무엇으로 만들까요?", ["기사 링크", "파일", "글 붙여넣기", "짧은 메모"], default="기사 링크", required=True)
    if kind == "기사 링크":
        with st.form("link", border=False):
            url = st.text_input("기사 주소", placeholder="https://")
            if st.form_submit_button("기사 읽기", type="primary"):
                open_doc(lambda: loader.from_link(url))
    elif kind == "파일":
        up = st.file_uploader("책이나 문서", type=loader.FILE_TYPES, help="PDF, EPUB, Word, 텍스트. 스캔한 PDF는 읽을 수 없습니다.")
        if up and st.button("파일 읽기", type="primary"):
            open_doc(lambda: loader.from_file(up.name, up.getvalue()))
    elif kind == "글 붙여넣기":
        with st.form("paste", border=False):
            title = st.text_input("제목")
            text = st.text_area("본문", height=220)
            if st.form_submit_button("글 읽기", type="primary"):
                if len(text) > MAX_PASTE:
                    flash("warning", f"{MAX_PASTE:,}자까지 넣을 수 있습니다. 지금 {len(text):,}자이니 파일로 올려 주세요.")
                    st.rerun()
                open_doc(lambda: loader.from_text(text, title))
    else:
        st.caption("한두 줄짜리 메모로 뉴스, 사용법, 의견, 홍보 글을 씁니다. AI·테크 주제만 다룹니다.")
        names = list(sample_llm.EXAMPLES)
        for row in (names[:4], names[4:]):
            for col, name in zip(st.columns(4), row):
                if col.button(name, key=f"ex_{name}", width="stretch"):
                    submit_memo(sample_llm.EXAMPLES[name])
        with st.form("memo", border=False):
            text = st.text_area("메모", height=140, placeholder="기사 요약, 툴 메모, 의견, 홍보 요청을 적어 주세요. 개인정보는 넣지 마세요.")
            if st.form_submit_button("글 만들기", type="primary"):
                submit_memo(text)
    if kind != "짧은 메모":
        st.caption("자료가 없으면 지어낸 예시로 해 볼 수 있습니다.")
        for col, (name, (file, title)) in zip(st.columns(4), SAMPLES.items()):
            if col.button(name, key=f"sample_{name}", width="stretch"):
                open_doc(lambda: loader.from_file(file, (ROOT / "samples" / file).read_bytes()) | {"title": title})


def set_up(doc: dict) -> None:
    """읽은 자료에서 범위와 글 수를 정한다."""
    sections = doc["sections"]
    st.subheader("이 자료로 만들기")
    doc["title"] = st.text_input("제목 (글 끝에 출처로 붙습니다)", doc["title"]).strip() or doc["title"]
    if doc["url"]:
        st.caption(doc["url"])
    chosen = sections
    if len(sections) > 1:
        fits, used = [], 0
        for x in sections:                                 # 한도 안에 드는 만큼만 미리 골라 둔다
            used += len(picker.split(x["text"]))
            if used > picker.MAX_CHUNKS:
                break
            fits.append(x["name"])
        names = st.multiselect("어느 부분에서 뽑을까요?", [x["name"] for x in sections], fits)
        chosen = [x for x in sections if x["name"] in names]
    size, pieces = sum(len(x["text"]) for x in chosen), len(picker.chunks(chosen))
    st.caption(f"{size:,}자")
    left, right = st.columns(2)
    want = left.slider("만들 글 수", 1, MAX_POSTS, 3)
    tone = right.radio("말투", list(TONES), horizontal=True)
    mine = st.checkbox("내가 쓴 글입니다", help="남의 글이면 원문을 길게 옮긴 글을 멈춥니다.")
    with st.expander("읽은 내용 확인하기"):
        st.text("\n\n".join(x["text"] for x in chosen)[:3000])
    go_on, back = st.columns([3, 1])
    if back.button("다른 자료", width="stretch"):
        st.session_state.pop("doc")
        st.rerun()
    if pieces > picker.MAX_CHUNKS:
        st.warning("한 번에 읽기에는 너무 깁니다. 범위를 줄여 주세요.")
    elif go_on.button("핵심을 뽑아 글 만들기", type="primary", width="stretch", disabled=not chosen):
        make_posts(doc, chosen, want, mine, tone)


def outcome(item: dict) -> tuple[str, str]:
    if item["phase"] == "waiting":
        return "승인 대기", "orange"
    if item["phase"] == "broken":
        return "중간에 멎음", "red"
    return STATUS[item["state"]["status"]]


def show_batch(batch: str, everything: list) -> None:
    mine = [i for i in everything if i["key"] == batch or (i["state"].get("source") or {}).get("batch") == batch]
    count = [outcome(i)[0] for i in mine]
    st.subheader(f"글 {len(mine)}개를 처리했습니다")
    for col, name in zip(st.columns(3), ("발행함", "승인 대기", "보류함")):
        col.metric({"발행함": "자동 발행", "보류함": "자동 보류"}.get(name, name), f"{count.count(name)}개", border=True)
    for item in mine:
        s, (label, color) = item["state"], outcome(item)
        with st.container(border=True, key=f"{'stopped' if item['phase'] == 'waiting' else 'result'}_{item['key']}"):
            st.badge(label, color=color)
            if s.get("source"):
                st.markdown(f"**{plain(s['source']['point'])}**")
            if s.get("reasons") and item["phase"] == "waiting":
                reason_lines(s["reasons"])
            if s.get("posts"):
                with st.expander("글 보기", expanded=len(mine) == 1):
                    post_cards(s["posts"], s["first_comment"])
            elif s.get("status") == "held":
                st.text(s["reason"])
            if item["phase"] != "done":
                st.button("승인 화면 열기", key=f"go_{item['key']}", type="primary", on_click=go, args=("승인 대기", item["key"]))


def view_input(everything: list) -> None:
    left, right = st.columns([1, 1], gap="large")
    with left:
        if "doc" in st.session_state:
            set_up(st.session_state["doc"])
        else:
            pick_source()
    with right:
        if batch := st.session_state.get("batch"):
            show_batch(batch, everything)
        else:
            st.info("기사 링크나 책 파일을 넣으면 핵심을 뽑아 Threads 글로 만듭니다. 원문과 맞는 글은 바로 발행하고, 어긋나거나 민감한 글은 멈춰서 물어봅니다.")


# ---------- 승인 대기 ----------
def respond(item: dict, action: str, **extra) -> None:
    if action == "redo" and not take_run():
        st.session_state["flash"] = ("warning", f"오늘 실행 한도({DAILY_RUNS}회)를 모두 썼습니다.")
        st.rerun()
    try:
        with st.spinner("다시 판정하는 중입니다" if action == "redo" else "처리하는 중입니다"):
            after = desk.answer(item["key"], item["seen"], action, **extra)
        if after["phase"] == "waiting" and after["ask"]["notice"]:
            pass                                           # 이유는 상세 화면에 나온다
        elif after["phase"] == "waiting":
            st.session_state["flash"] = ("success", "지시를 넣어 다시 판정했습니다. 새 결과를 확인해 주세요.")
        else:
            st.session_state["flash"] = ("success", f"{after['state']['how']}: 멈춘 자리부터 이어서 끝까지 처리했습니다.")
    except agent.StaleAnswer as e:
        st.session_state["flash"] = ("warning", str(e))
    except Exception as e:
        show_error(e)
    st.rerun()


def detail(item: dict) -> None:
    a, tag = item["ask"], f"{item['key']}_{item['seen']}"
    if a["notice"]:
        st.error(a["notice"])
    why, what = st.columns(2, gap="medium")
    with why.container(border=True, key="stopped"):
        st.markdown(":material/pause_circle: **멈춘 이유**")
        reason_lines(a["reasons"])
    with what.container(border=True, key="effect"):
        st.markdown(":material/send: **승인하면**" if a["posts"] else ":material/block: **승인할 수 없음**")
        st.text(a["effect"])

    actions = a["actions"]
    if "approve" in actions:
        yes, no = st.columns(2)
        if yes.button("승인하고 발행", key=f"ok_{tag}", type="primary", width="stretch"):
            respond(item, "approve")
    else:
        no = st.container()
    if no.button("반려", key=f"no_{tag}", width="stretch"):
        respond(item, "reject")

    left, right = st.columns(2, gap="medium")
    with left:
        about = a["source"]
        st.markdown("**원문 대목**" if about else "**원문 메모**")
        with st.container(border=True):
            if about:
                before, _, after = a["text"].partition(about["quote"])
                st.caption(f"{about['title']} · {about['where']}")
                st.markdown(f"{plain(before)}:orange-background[{plain(about['quote'])}]{plain(after)}".replace("\n", "  \n"))
                if about["url"]:
                    st.link_button("원문 열기", about["url"])
            else:
                st.text(a["text"])
        for n in a["notes"]:
            with st.container(border=True):
                st.caption("담당자 지시")
                st.text(n)
        st.markdown("**AI의 판단과 근거**")
        with st.container(border=True):
            if about:
                st.caption("고른 이유")
                st.text(about["why"])
                st.caption(f"원문 대조: {'원문과 맞음' if a['faithful'] else '원문과 다름'}")
                st.text(a["compare_why"] or "초안이 없어 대조하지 않음")
            else:
                st.caption(f"글의 종류: {ROUTES[a['route']]} (확신도 {a['confidence']:.0%})")
                st.text(a["reason"])
                st.caption(f"위험 검토: {RISKS.get(a['risk']['risk'], '걸린 위험 없음' if a['risk']['risk'] == 'NONE' else '응답 없음')}")
                st.text(a["risk"]["reason"])
            if a["guide"]:
                st.caption(f"읽은 작성 가이드: {a['guide']}")
        if a["warnings"]:
            st.markdown("**AI가 확인을 요청한 것**")
            for w in dict.fromkeys(a["warnings"]):
                st.text(f"• {w}")
    with right:
        st.markdown("**나갈 글**")
        if a["posts"]:
            post_cards(a["posts"], a["first_comment"])
        else:
            st.info("초안이 없습니다.")

    if "edit" in actions:
        with st.expander("글을 고쳐서 승인하기", expanded=bool(a["notice"])):
            with st.form(f"edit_{tag}", border=False):
                posts = [st.text_area(f"글 {i}", p, height=180, key=f"p{i}_{tag}") for i, p in enumerate(a["posts"], 1)]
                comment = st.text_area("첫 댓글", a["first_comment"], height=90, key=f"c_{tag}") if a["first_comment"] else None
                if st.form_submit_button("고친 글로 발행", type="primary"):
                    respond(item, "edit", posts=posts, first_comment=comment)
    if "redo" in actions:
        with st.expander(f"지시를 적어 다시 판정하기 ({a['redo_left']}번 남음)", expanded=not a["posts"]):
            with st.form(f"redo_{tag}", border=False):
                note = st.text_area("지시", height=90, key=f"n_{tag}", placeholder="예: 원인은 아직 추정이라고 밝혀 줘. 첫 줄을 질문으로 바꿔 줘.")
                if st.form_submit_button("AI에게 다시 맡기기"):
                    respond(item, "redo", note=note)
    else:
        st.caption(f"다시 판정은 {agent.MAX_REDO}번까지입니다. 고쳐서 승인하거나 반려해 주세요.")


def view_waiting(waiting: list, broken: list) -> None:
    for item in broken:
        with st.container(border=True):
            st.markdown(f":material/error: **중간에 멎은 건** · {when(item['state'].get('created_at'))}")
            st.text((item["state"].get("source") or {}).get("point") or item["state"].get("text", "")[:200])
            if st.button("멎은 단계부터 다시 실행", key=f"retry_{item['key']}"):
                try:
                    with st.spinner("이어서 실행하는 중입니다"):
                        desk.retry(item["key"])
                except Exception as e:
                    show_error(e)
                st.rerun()
    if not waiting:
        st.info("승인을 기다리는 글이 없습니다.")
        return
    opened = next((i for i in waiting if i["key"] == st.session_state.get("open")), waiting[0])
    left, right = st.columns([1, 3], gap="large")
    with left:
        st.caption("프로그램을 껐다 켜도 남아 있습니다.")
        for item in waiting:
            a = item["ask"]
            with st.container(border=True, key=f"{'picked' if item is opened else 'item'}_{item['key']}"):
                st.caption(f"{when(item['state']['created_at'])} · {ROUTES[a['route']]}")
                label = a["source"]["point"] if a["source"] else a["text"]
                st.text(label[:60] + ("…" if len(label) > 60 else ""))
                st.caption(", ".join(r["name"] for r in a["reasons"]))
                st.button("열기", key=f"open_{item['key']}", disabled=item is opened, on_click=go, args=("승인 대기", item["key"]))
    with right:
        detail(opened)


# ---------- 처리 기록 ----------
def view_done(done: list) -> None:
    how = [i["state"].get("how") for i in done]
    numbers = {"자동 발행": how.count("자동 발행"), "승인 후 발행": how.count("승인") + how.count("수정 후 승인"),
               "반려": sum(i["state"].get("status") == "rejected" for i in done), "자동 보류": sum(i["state"].get("status") == "held" for i in done)}
    for col, (name, n) in zip(st.columns(4), numbers.items()):
        col.metric(name, f"{n}건", border=True)
    st.caption("모의 발행이라 실제 Threads 계정에는 올라가지 않습니다.")
    for item in done:
        s = item["state"]
        label, color = STATUS[s["status"]]
        with st.expander(f":{color}-badge[{label}] {s['how']} · {when(s['finished_at'])} · {plain((s['source'] or {}).get('point') or s['text'][:40])}"):
            st.caption(f"{s['source']['title']} · {s['source']['where']}" if s["source"] else "원문 메모")
            st.text(s["source"]["quote"] if s["source"] else s["text"])
            if s.get("receipt"):
                st.caption(f"{s['receipt']['channel']} · {s['receipt']['post_id']}")
            if s.get("final"):
                post_cards(s["final"]["posts"], s["final"]["first_comment"])
            for h in s.get("history", []):
                st.text(f"{when(h['at'])}  {agent.ACTIONS.get(h['action'], h['action'])}" + (f": {h['note']}" if h["note"] else ""))


# ---------- 멈춤 기준 ----------
def view_criteria() -> None:
    st.markdown("아래 기준 가운데 하나라도 걸리면 발행 직전에 멈춥니다. 멈출지는 AI가 정하지 않고 코드가 계산합니다.")
    for name, ids in (("기사와 책", SOURCE_ACTIVE), ("짧은 메모", ACTIVE)):
        st.markdown(f"**{name}**")
        st.table([{"기준": CRITERIA[i].name, "막으려는 위험": CRITERIA[i].danger, "계산에 쓰는 값": CRITERIA[i].basis} for i in ids])
    st.caption(f"확신도 기준은 {CONF_THRESHOLD:.0%}입니다. 다시 판정한 글은 기준에 걸리지 않아도 한 번 더 멈춥니다. 기준별 비교는 REPORT.md 3장에 있습니다.")


st.set_page_config(page_title="Threads 발행 승인", page_icon="🧵", layout="wide")
st.html("""<style>
.stMainBlockContainer {padding-top: 4.5rem;}
.stMainBlockContainer h1 {font-size: 1.8rem; padding: 0;}
.st-key-stopped p, .st-key-effect p {margin-bottom: 0;}
.st-key-stopped [data-testid="stMarkdownContainer"], .st-key-effect [data-testid="stMarkdownContainer"] {margin-bottom: 0;}
[class*="st-key-stopped"] {background: rgba(232, 113, 10, .10); border-color: #e8710a !important;}
.st-key-effect {background: rgba(200, 40, 40, .07); border-color: #c62828 !important;}
[class*="st-key-picked_"] {border-color: #1f6f5c !important; background: rgba(31, 111, 92, .08);}
</style>""")
st.title("Threads 발행 승인")
st.caption("기사 링크나 책 파일에서 핵심을 뽑아 Threads 글로 만듭니다. 원문과 맞는 글은 바로 발행하고, 위험한 글은 발행 직전에 멈춰 사람의 답을 기다립니다.")
require_password()
if SAMPLE:
    st.warning("연습 모드입니다. AI를 부르지 않고 예시 자료에 미리 적어 둔 답을 보여 줍니다.", icon=":material/school:")
writer.use_client(sample_llm.SampleLLM() if SAMPLE else None)
desk = open_desk(SAMPLE)
everything = desk.items()
waiting = [i for i in everything if i["phase"] == "waiting"]
broken = [i for i in everything if i["phase"] == "broken"]
done = [i for i in everything if i["phase"] == "done"]

st.session_state.setdefault("view", VIEWS[0])
counts = {"승인 대기": len(waiting) + len(broken), "처리 기록": len(done)}
view = st.segmented_control("화면", VIEWS, key="view", required=True, label_visibility="collapsed",
                            format_func=lambda v: f"{v} {counts[v]}" if v in counts else v)
if message := st.session_state.pop("flash", None):
    getattr(st, message[0])(message[1])
{"자료 넣기": lambda: view_input(everything), "승인 대기": lambda: view_waiting(waiting, broken),
 "처리 기록": lambda: view_done(done), "멈춤 기준": view_criteria}[view]()
