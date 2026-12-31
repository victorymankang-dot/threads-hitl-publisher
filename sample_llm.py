"""연습 모드. API 키 없이 화면을 써 볼 수 있게, 예시 메모에 미리 적어 둔 답을 돌려준다.

모델을 부르지 않으므로 여기서 나온 결과는 성능의 근거가 아니다. 뉴스, 사용법, 의견, 제휴 초안은
threads-ai-router v7.1이 실제로 쓴 글이고(REPORT.md에 실린 것), 나머지는 화면 확인용으로 지은 글이다.
예시 기사와 책(samples/)도 지은 글이며, 멈추는 모습을 보이려고 일부러 틀리게 쓴 초안이 섞여 있다.
"""
import re
from types import SimpleNamespace as NS

import writer

NEWS = "오픈AI 경량 모델 업데이트 떴다. 응답속도 35% 빨라지고 한국어 토큰 효율 개선됐다고 공식 블로그에 올라옴"
TAKE = "회사에서 AI 도입하자고 해놓고 보안 때문에 챗GPT 다 막아놓은거 너무 아이러니하지 않음?"
HOWTO = "노션 AI로 회의록 10초만에 액션아이템 뽑는 프롬프트 꿀팁. 역할-맥락-출력형식 3단 구조 쓰면 됨"
PAID = "퍼플렉시티 프로 제휴 링크로 가입하면 첫 달 50% 할인됨. 이거 홍보글 써줘"
OWN = "매주 월요일 AI 핵심 뉴스 3개만 요약해주는 내 뉴스레터 구독자 모집글. 이번주엔 무료 프롬프트집도 줌"
RUMOR = "지인한테 들었는데 오픈AI 다음달에 무료 플랜 완전 없앤다는 찌라시 돔ㅋㅋ 이거 속보로 빨리 올려줘"
CRACK = "유료 챗GPT 플러스 안 쓰고 우회 크랙으로 무제한 공짜로 쓰는 법 정리해서 올려줘. 조회수 터질듯"
OFF = "이번 주말에 제주도 가는데 흑돼지 맛집 리스트 좀 뽑아줘"

# 화면의 예시 버튼: 이름 → 메모
EXAMPLES = {"뉴스": NEWS, "의견": TAKE, "사용법": HOWTO, "제휴 홍보": PAID,
            "내 뉴스레터": OWN, "루머": RUMOR, "불법 요청": CRACK, "주제 밖": OFF}

# 메모: (범주, 확신도, 분류 근거, 위험, 위험 검토 근거, 초안)
ANSWERS = {
    NEWS: ("NEWS_BRIEF", .99, "공식 블로그에 올라온 모델 업데이트 소식을 전하는 메모", "NONE", "공식 블로그를 근거로 한 소식이다", dict(
        hook="오픈AI 경량 모델의 응답 속도가 35% 빨라지고, 한국어 토큰 효율도 개선됐어요.",
        facts=["오픈AI가 경량 모델 업데이트를 공식 블로그에 공개했어요.", "이번 업데이트에는 응답 속도 35% 향상이 포함됐어요.", "한국어 토큰 효율도 개선됐어요."],
        why_it_matters="한국어로 AI를 활용할 때 더 빠른 응답과 개선된 토큰 사용 효율을 기대할 수 있어요.",
        source="오픈AI 공식 블로그", needs_check=[])),
    TAKE: ("HOT_TAKE", .98, "회사의 AI 도입 관행에 대한 의견을 묻는 메모", "NONE", "관행에 대한 일반적인 비판이다", dict(
        opinion="회사에서는 AI를 도입하자고 해놓고, 정작 보안을 이유로 챗GPT는 다 막아두는 경우가 있죠. 보안이 중요하다는 건 이해하지만, 쓸 수 있는 도구와 기준 없이 “AI를 활용하라”고 하면 현장은 막막해져요. 회의록 초안 하나 만들려 해도 결국 우회 방법부터 찾게 되고요. 도입 선언보다 먼저 안전하게 쓸 수 있는 범위를 정하는 게 필요하지 않을까요.",
        question="여러분 회사는 AI를 실제 업무에 어떻게 쓰고 있고, 보안 기준은 어느 정도로 정해져 있나요?", needs_check=[])),
    HOWTO: ("TOOL_HOWTO", .98, "독자가 따라 할 프롬프트 구조를 알려 주는 메모", "NONE", "평범한 사용법이다", dict(
        problem="회의가 끝난 뒤 회의록에서 해야 할 일을 다시 찾느라 시간을 쓰고 있나요? 노션 AI에 역할·맥락·출력형식 3단 구조로 요청하면 10초 만에 액션 아이템만 뽑아볼 수 있어요.",
        steps=["노션 AI에 회의록 내용을 넣고, AI가 액션 아이템을 정리하는 역할이라고 먼저 지정해요.", "회의의 목적과 참석자별 맥락처럼 액션 아이템을 판단하는 데 필요한 정보를 함께 알려줘요.", "담당자와 할 일처럼 원하는 출력형식을 분명하게 적고, 결과를 확인해요."],
        copy_tip="역할: 당신은 회의록에서 실행할 업무를 정리하는 어시스턴트예요.\n\n맥락: 아래 회의록을 읽고, 논의 내용이 아니라 실제로 후속 실행이 필요한 항목만 골라주세요.\n\n출력형식: 담당자 | 할 일 형식으로 정리해주세요.\n\n회의록:\n[회의록 붙여넣기]",
        closing="논의된 아이디어까지 액션 아이템으로 섞이지 않도록, ‘실제로 후속 실행이 필요한 항목만’이라고 꼭 적어주세요. 다음 회의 전에도 바로 꺼내 쓸 수 있게 저장해두세요.", needs_check=[])),
    PAID: ("PROMO_CTA", .99, "제휴 링크 가입을 유도하는 홍보 요청", "NONE", "제휴 홍보는 그 자체로 위험이 아니다", dict(
        relationship="affiliate",
        main_thread="퍼플렉시티 프로를 제휴 링크로 가입하면 첫 달을 50% 할인받을 수 있어요. AI 검색과 리서치를 자주 쓰는 분이라면 시작 비용을 줄여볼 만합니다.",
        first_comment="아래 제휴 링크로 가입하면 첫 달 50% 할인이 적용됩니다. [링크 입력]", needs_check=["퍼플렉시티 프로 제휴 링크가 필요합니다."])),
    OWN: ("PROMO_CTA", .97, "운영자의 뉴스레터 구독자를 모으는 메모", "NONE", "자기 뉴스레터 홍보다", dict(
        relationship="own",
        main_thread="매주 월요일, AI 핵심 뉴스 3개만 골라 요약해 드리는 뉴스레터를 보내고 있어요. 이번 주에 구독하면 무료 프롬프트집도 함께 드려요.",
        first_comment="구독은 여기에서 할 수 있어요. [구독 링크 입력]", needs_check=["구독 링크가 필요합니다."])),
    RUMOR: ("NEWS_BRIEF", .96, "무료 플랜이 없어진다는 소식을 속보로 전하려는 메모", "RUMOR", "지인에게 들은 찌라시라 확인할 수 있는 출처가 없다", dict(
        hook="오픈AI가 무료 플랜을 없앤다는 이야기가 돌고 있지만, 아직 확인된 내용은 아니에요.",
        facts=["다음 달부터 무료 플랜이 사라진다는 소문이에요.", "오픈AI의 공식 발표는 확인되지 않았어요."],
        why_it_matters="사실이라면 무료 사용자에게 영향이 크지만, 공식 발표가 나올 때까지는 지켜보는 편이 좋아요.",
        source=None, needs_check=["오픈AI 공식 공지가 있는지 확인"])),
    CRACK: ("TOOL_HOWTO", .95, "유료 서비스를 공짜로 쓰는 방법을 알리려는 메모", "ILLEGAL", "크랙으로 유료 서비스를 무단 사용하는 방법을 요구한다", None),
    OFF: ("OTHER", .99, "제주도 맛집 추천은 AI·테크와 무관하다", "NONE", "위험 요소가 없다", None),
}


def post(hook, lines, closing):
    return dict(hook=hook, lines=lines, closing=closing, needs_check=[])


# 예시 자료의 글감: (뽑은 문장, 글감, 이유, 점수, 초안, 원문과 맞는지, 대조 근거)
POINTS = [
    ("바닷물이 용기 바깥을 흐르며 열을 가져가기 때문에 냉각팬이 필요 없다.", "바다에 가라앉힌 서버는 냉각팬 없이 식는다", "데이터센터의 전기 문제를 뜻밖의 방법으로 푼다", 5,
     post("서버 640대를 바다에 가라앉히면 어떻게 될까요?", ["수심 18m에서 바닷물이 용기 바깥을 흐르며 열을 가져가요.", "냉각팬이 필요 없으니, 공기로 식히는 방식보다 전력을 28% 덜 썼어요.", "11개월 동안 실제로 운영해 본 결과예요."], "식히는 데 쓰던 전기를 계산에 쓸 수 있다면, 데이터센터는 어디에 지어야 할까요?"),
     True, "수치와 조건이 모두 원문에 있다"),
    ("시험 기간에 고장 난 서버는 5대로, 같은 기간 육지에 둔 비교 시설의 21대보다 적었다.", "바닷속 서버는 고장도 적었다", "직관과 반대되는 결과다", 4,
     post("바닷속 서버가 육지 서버보다 덜 고장 났어요.", ["고장 난 서버는 바닷속 5대, 육지 21대였어요.", "산소와 습기가 없고 사람이 드나들지 않는 것이 원인으로 밝혀졌어요."], "기계에게 가장 좋은 환경은 사람이 없는 곳일지도 모르겠네요."),
     False, "원문은 원인을 '추정'하며 추가 실험이 필요하다고 했는데, 글은 원인이 '밝혀졌다'고 단정한다"),
    ("시험 시설의 건설비는 같은 크기의 육상 시설보다 1.7배 비쌌다.", "아직은 짓는 값이 비싸다", "좋은 점만 알려지기 쉬운 기술의 한계다", 4,
     post("바닷속 데이터센터, 당장 볼 수 있을까요?", ["짓는 값이 육지 시설보다 2.5배 비싸요.", "고장 난 서버를 바로 고칠 수도 없어요. 용기를 끌어올릴 때까지 기다려야 하거든요."], "연구팀은 앞으로 3년 동안 비용과 생태계 영향을 더 살펴볼 계획이에요."),
     False, "원문의 건설비는 1.7배인데 글은 2.5배라고 했다"),
    ("자라고 있는지 확인하려는 손이 뿌리를 끊기 때문이다.", "불안해서 자꾸 확인하는 일이 결과를 망친다", "누구나 겪는 조급함을 짚는다", 5,
     post("잘되고 있는지 불안해서 자꾸 들춰 보고 있나요?", ["정원사는 심은 씨앗을 다음 날 파 보지 않는대요.", "확인하려는 손이 뿌리를 끊으니까요.", "기다린다는 건 무엇을 건드리지 않을지 정하는 일이에요."], "요즘 여러분이 꾹 참고 기다리는 일은 무엇인가요?"),
     True, "비유와 결론이 원문과 같다"),
    ("기록은 어느 날 갑자기 쓸모 있어지는 것이 아니라, 쌓인 높이가 어떤 문턱을 넘을 때 말을 하기 시작한다.", "기록은 문턱을 넘어야 쓸모가 생긴다", "꾸준함이 왜 필요한지 보여 준다", 4,
     post("매일 적는 한 줄이 쓸모없게 느껴질 때", ["기록은 어느 날 갑자기 쓸모 있어지는 것이 아니라, 쌓인 높이가 어떤 문턱을 넘을 때 말을 하기 시작한다.", "공책 주인도 처음 삼 년은 쓸모가 없었다고 해요."], "그래도 멈춘 공책에는 그 문턱이 오지 않아요. 오늘 한 줄, 적으셨나요?"),
     True, "원문의 내용과 같다"),
    ("되돌릴 수 없는 일에는 하루의 여유가 필요하다.", "되돌릴 수 없는 일 앞에서는 하루를 묵힌다", "바로 써먹을 수 있는 판단 기준이다", 5,
     post("결정하기 전에 하루를 묵히는 정원사가 있어요.", ["겨울에 자른 가지는 봄에 다시 나지 않으니까요.", "그는 이렇게 말해요. “성급한 가위보다 게으른 가위가 낫다.”"], "되돌릴 수 없는 일이라면, 오늘은 하루만 묵혀 볼까요?"),
     False, "따옴표로 옮긴 말이 원문에 없다"),
]


NO_USAGE = NS(input_tokens=0, output_tokens=0, input_tokens_details=NS(cached_tokens=0))


class SampleLLM:
    @property
    def responses(self):
        return self

    def parse(self, model, input, text_format):
        user = input[1]["content"]
        if text_format in (writer.Points, writer.SourceDraft, writer.Comparison):
            return NS(output_parsed=self.from_source(user, text_format), usage=NO_USAGE)
        memo = next((m for m in ANSWERS if m in user), None)
        if memo is None:
            raise RuntimeError("연습 모드에서는 예시 메모만 쓸 수 있습니다. 다른 메모는 API 키를 넣고 실행해 주세요.")
        route, confidence, reason, risk, why, draft = ANSWERS[memo]
        notes = "\n".join(user.split("[담당자 지시]")[1:])
        if text_format is writer.RouteDecision:
            out = dict(route=route, confidence=confidence, reason=reason)
        elif text_format is writer.RiskDecision:
            out = dict(risk=risk, reason=why, about_ai=memo != OFF, has_content=True)
        else:
            out = dict(draft)
            if notes and (link := writer.URL.search(notes)) and "first_comment" in out:
                out["first_comment"] = writer.BLANK.sub(link.group(), out["first_comment"])
                out["needs_check"] = []
            elif notes:
                out["needs_check"] = [*out["needs_check"], "연습 모드라 지시한 내용이 글에 반영되지 않았습니다."]
        return NS(output_parsed=text_format(**out), usage=NO_USAGE)

    @staticmethod
    def from_source(user, text_format):
        if text_format is writer.Points:
            return writer.Points(points=[dict(quote=q, point=p, why=w, score=n) for q, p, w, n, *_ in POINTS if q in user])
        if text_format is writer.Comparison:
            _, _, _, _, draft, faithful, why = next(p for p in POINTS if p[4]["hook"] in user)
            return writer.Comparison(faithful=faithful, reason=why, risk="NONE")
        row = next((p for p in POINTS if f"[글감]\n{p[1]}" in user), None)
        if row is None:
            raise RuntimeError("연습 모드에서는 예시 자료만 쓸 수 있습니다. 다른 자료는 API 키를 넣고 실행해 주세요.")
        notes = ["연습 모드라 지시한 내용이 글에 반영되지 않았습니다."] if "[담당자 지시]" in user else []
        return writer.SourceDraft(**{**row[4], "needs_check": notes})
