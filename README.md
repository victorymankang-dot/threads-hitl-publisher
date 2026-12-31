# 원문을 확인하는 Threads 발행 에이전트

기사 링크나 책 파일을 넣으면 핵심을 뽑아 Threads 글 여러 편을 씁니다. 글마다 **원문의 어느 대목에서 나왔는지** 붙이고 원문과 견주어, 맞는 글은 바로 발행하고 어긋나거나 민감한 글은 **발행 직전에 멈춰** 담당자의 답을 기다립니다.

앞 과제 [threads-ai-router](https://github.com/victorymankang-dot/threads-ai-router)를 넓힌 프로젝트입니다. 발행은 **모의 발행**이라 실제 Threads 계정에는 올라가지 않습니다. 설계와 검증 결과는 [REPORT.md](REPORT.md)에 있습니다.

**웹 데모:** [threads-hitl-publisher-3zm5blwceyagjwghscu8he.streamlit.app](https://threads-hitl-publisher-3zm5blwceyagjwghscu8he.streamlit.app/) (접속 비밀번호 필요, 따로 전달)

![원문 대목과 나갈 글을 나란히 보여 주는 승인 화면](docs/demo_3_waiting.png)

## 넣을 수 있는 것

| 자료 | 조건 |
| --- | --- |
| 기사 링크 | 로그인 없이 열리는 웹 페이지 |
| 파일 | PDF, EPUB, Word(docx), 텍스트(txt, md). 장이나 쪽 범위를 고를 수 있음 |
| 글 붙여넣기 | 20만 자까지 |
| 짧은 메모 | 2,000자까지. AI·테크 주제의 뉴스, 사용법, 의견, 홍보 글 |

한 번에 읽는 양은 약 24만 자(6,000자씩 40조각)까지이고, 글은 한 번에 1~10편을 만듭니다. 스캔한 PDF와 한글(hwp) 파일은 읽지 못합니다. 남의 글을 넣을 때는 저작권을 확인해 주세요.

## 실행

Python 3.12 이상이 필요합니다.

**Windows:** `setup.bat`을 두 번 누르면 설치와 시험을 마치고 `.env`를 열어 줍니다. 그다음 `run_app.bat`을 누릅니다.

**직접 실행:**

```bash
python -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env              # Windows: copy .env.example .env
streamlit run app.py
```

`.env`의 `OPENAI_API_KEY`가 비어 있으면 **연습 모드**로 열립니다. 모델을 부르지 않고 예시 기사와 책에 미리 적어 둔 답을 보여 주므로, 키 없이도 멈춤과 승인을 끝까지 해 볼 수 있습니다. 내 자료로 글을 만들려면 키가 필요하고 요금이 나옵니다.

## 써 보기

1. **예시 기사**를 누르고 **핵심을 뽑아 글 만들기**를 누릅니다. 글 3편 가운데 1편은 자동 발행되고 2편은 멈춥니다.
2. "바닷속 서버는 고장도 적었다"의 **승인 화면 열기**를 누릅니다. 원문은 원인을 추정이라고 했는데 글은 밝혀졌다고 써서 멈췄습니다.
3. 글을 고쳐서 승인하거나, 지시를 적어 다시 판정하거나, 반려합니다.
4. 프로그램을 껐다 켜도 **승인 대기** 목록이 그대로 있습니다.

## 다른 명령

```bash
python -m pytest -q               # 시험 (API 키 불필요)
python evaluate.py --offline      # 코드로 계산하는 기준 세기 (API 키 불필요)
python evaluate.py --limit 3      # 세 건씩만 돌려 보기
python evaluate.py --runs 2       # 평가셋 둘을 두 번씩, REPORT.md 결과표 채우기
python evaluate.py --tables       # 정답이나 기준을 바꾼 뒤 표만 다시 만들기
```

## 파일

| 파일 | 내용 |
| --- | --- |
| `loader.py` | 링크와 파일에서 본문과 장 읽기 |
| `picker.py` | 긴 글에서 글감 뽑기 (LangGraph `Send`) |
| `writer.py`, `prompts.py`, `guides/` | 글쓰기, 초안 검증, 원문 대조 |
| `criteria.py` | 멈춤 기준. 기준마다 막으려는 위험과 계산 방법 |
| `agent.py` | 발행 그래프, 사람 확인, 이어가기, 저장소 |
| `publisher.py` | 발행처. 지금은 모의 발행 |
| `app.py` | 웹 화면 |
| `evaluate.py`, `data/` | 기준 비교와 평가셋 둘 |
| `samples/`, `sample_llm.py` | 연습 모드의 자료와 답. 모두 지어낸 글 |
| `tests/` | 시험 |

## 웹에 배포하기 (Streamlit Community Cloud)

Python 3.12 이상을 고르고 앱 설정의 Secrets에 아래 값을 넣습니다. `APP_PASSWORD`가 없으면 앱이 열리지 않습니다.

```toml
OPENAI_API_KEY = "..."
APP_PASSWORD = "..."
DAILY_RUNS = "100"
DATABASE_URL = "postgresql://..."
```

`DATABASE_URL`이 없으면 대기 건을 파일(`var/checkpoints.sqlite`)에 저장합니다. 배포한 앱에서는 다시 시작될 때 이 파일이 사라질 수 있으므로 Postgres 주소를 넣는 편이 안전합니다. 접속한 사람은 모두 같은 대기 목록을 봅니다. API 키와 비밀번호는 저장소에 올리지 않습니다.
