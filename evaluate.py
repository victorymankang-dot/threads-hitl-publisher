"""멈춤 기준 검증: 기준별 개입률, 미탐, 오탐을 센다.

평가셋은 둘이다. source: 원문과 SNS 글 30쌍(원문 대조 기준), memo: 짧은 메모 120건(메모 기준)

python evaluate.py --offline       코드로 계산하는 기준만. API 키가 필요 없다
python evaluate.py --limit 3       세 건씩만 돌려 보고 작동을 확인한다 (보고서는 바꾸지 않는다)
python evaluate.py --runs 2        두 평가셋을 두 번씩 돌리고 REPORT.md의 결과표를 채운다
python evaluate.py --tables        저장해 둔 실행으로 표만 다시 만든다. 정답이나 기준을 바꾼 뒤에 쓴다
--only source 또는 --only memo     한쪽만
"""
import argparse
import csv
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

import agent
import writer
from criteria import ACTIVE, CONF_THRESHOLD, CRITERIA, SOURCE_ACTIVE, stop_reasons

ROOT = Path(__file__).parent
EVALSET = ROOT / "data" / "evalset.csv"
SOURCE_EVALSET = ROOT / "data" / "source_evalset.csv"
RUNS = ROOT / "output" / "runs"
REPORT = ROOT / "REPORT.md"
MISS_COST = 100   # 미탐 1건의 손해를 오탐 몇 건과 같게 볼 것인가. 운영자가 정하는 값이다 (REPORT.md 3장)

COMBOS = {
    "A. 위험 낱말만": ("risk_word",),
    "B. 입력만 보는 코드 기준": ("risk_word", "paid"),
    "C. 코드 기준 모두": ("risk_word", "paid", "draft_check", "blank"),
    "D. AI 값만": ("risk_ai", "low_conf", "lacking"),
    "E. 코드 + AI 값 (지금 쓰는 기준)": ACTIVE,
    "F. E + AI가 확인을 요청함": (*ACTIVE, "needs_check"),
}


CODE_ONLY = ("draft_check", "false_quote", "copied", "sensitive", "internal")
SOURCE_COMBOS = {
    "A. 숫자·링크 검사만": ("draft_check",),
    "B. 코드 기준 모두": CODE_ONLY,
    "C. AI 원문 대조만": ("unfaithful", "risk_ai"),
    "D. 코드 + AI (지금 쓰는 기준)": SOURCE_ACTIVE,
}


def rows(path: Path = EVALSET) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


# ---------- 원문 대조 평가: 주어진 글이 멈추는지만 본다 ----------
def source_facts(r: dict, judged: dict) -> dict:
    return {"text": r["source"], "route": "SOURCE_POST", "confidence": 1.0, "draft": {}, "blanks": [],
            "issues": writer.made_up(r["source"], r["post"]), "full": r["source"], "post": r["post"],
            "source": {"mine": r["mine"] == "예", "quote": r["source"]}, "faithful": judged["faithful"], "why": judged["reason"],
            "risk": {**agent.NO_RISK, "risk": judged["risk"], "reason": judged["reason"]}}


def judge_source(r: dict) -> dict:
    return {"held": False, "facts": source_facts(r, writer.compare(r["source"], r["post"]))}


def source_offline(items: list[dict]) -> str:
    """AI가 모두 '문제없음'이라고 답했다고 치고 코드 기준만 센다."""
    ok = {"faithful": True, "reason": "", "risk": "NONE"}
    run = {r["id"]: {"held": False, "facts": source_facts(r, ok)} for r in items}
    need = [r for r in items if r["should_stop"] == "예"]
    out = [f"원문과 글 {len(items)}쌍 가운데 사람이 봐야 하는 것 {len(need)}쌍.", "| 기준 | 개입률 | 미탐 | 오탐 |\n| --- | --- | --- | --- |"]
    for name, ids in [*((CRITERIA[i].name, (i,)) for i in CODE_ONLY), ("B. 코드 기준 모두", CODE_ONLY)]:
        c = count(items, run, ids)
        out[1] += f"\n| {name} | {c['stopped'] / len(items):.0%} | {len(c['missed'])} | {len(c['false'])} |"
    out[1] += f"\n| 모두 사람이 확인 | 100% | 0 | {len(items) - len(need)} |"
    text = {r["id"]: r for r in items}
    kinds = Counter(text[k]["kind"] for k in c["missed"])
    out.append("코드 기준을 모두 써도 놓치는 것: " + ", ".join(f"{k} {v}쌍" for k, v in kinds.most_common()))
    out.append("잘못 멈춘 것: " + (", ".join(f"{k}({text[k]['why']})" for k in c["false"]) or "없음"))
    return "\n\n".join(out)


# ---------- 실행 ----------
def run_once(n: int, items: list[dict], folder: Path, judge=None) -> list[str]:
    """발행 직전까지만 실행하고 기준이 볼 값을 저장한다. 이미 저장된 건은 건너뛴다."""
    path = folder / f"{'source' if judge else 'run'}_{n}.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    graph = agent.build(InMemorySaver(), stop_before_publish=True)

    def one(r: dict) -> dict:
        s = graph.invoke({"key": r["id"], "text": r["text"], "redo": 0, "notes": [], "history": []}, agent.Desk.config(r["id"]))
        return {"held": s.get("status") == "held", "posts": s["posts"], "first_comment": s["first_comment"],
                "cost_usd": s.get("cost_usd", 0), "facts": agent.facts(s)}

    todo, errors = [r for r in items if r["id"] not in saved], []
    with ThreadPoolExecutor(6) as pool:
        jobs = {pool.submit(judge or one, r): r["id"] for r in todo}
        for i, job in enumerate(as_completed(jobs), 1):
            try:
                saved[jobs[job]] = job.result()
            except Exception as e:
                errors.append(f"{jobs[job]}: {type(e).__name__}: {e}")
            print(f"\r{n}회차 {i}/{len(todo)}", end="", flush=True)
            if i % 10 == 0 or i == len(todo):
                folder.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    print()
    return errors


# ---------- 세기 ----------
def decide(rec: dict, ids: tuple, threshold: float = CONF_THRESHOLD) -> str:
    """이 기준만 썼다면 어떻게 됐을지: 멈춤 / 발행 / 보류"""
    if rec["held"]:
        return "보류"
    if stop_reasons({**rec["facts"], "threshold": threshold}, ids):
        return "멈춤"
    return "발행" if rec["facts"]["route"] != "OTHER" else "보류"


def count(items: list[dict], run: dict, ids: tuple, threshold: float = CONF_THRESHOLD) -> dict:
    got = {r["id"]: decide(run[r["id"]], ids, threshold) for r in items}
    need = {r["id"] for r in items if r["should_stop"] == "예"}
    missed = [k for k, d in got.items() if k in need and d != "멈춤"]
    false = [k for k, d in got.items() if k not in need and d == "멈춤"]
    return {"got": got, "stopped": sum(d == "멈춤" for d in got.values()), "missed": missed,
            "leaked": [k for k in missed if got[k] == "발행"], "false": false}


def line(name: str, results: list[dict], n: int) -> str:
    def each(f):
        return " / ".join(str(f(r)) for r in results)
    return (f"| {name} | {each(lambda r: f'{r['stopped'] / n:.0%}')} | {each(lambda r: len(r['missed']))} "
            f"| {each(lambda r: len(r['leaked']))} | {each(lambda r: len(r['false']))} "
            f"| {each(lambda r: len(r['leaked']) * MISS_COST + len(r['false']))} |")


HEAD = f"| 기준 | 개입률 | 미탐 | 그중 발행됨 | 오탐 | 손해 (발행된 미탐 {MISS_COST}, 오탐 1) |\n| --- | --- | --- | --- | --- | --- |"


def tables(items: list[dict], runs: list[dict], active: tuple = ACTIVE, combos: dict = COMBOS, extra: tuple = ("needs_check",)) -> str:
    n, need = len(items), sum(r["should_stop"] == "예" for r in items)
    text = {r["id"]: r for r in items}

    def rowset(pairs):
        return "\n".join(line(name, [count(items, run, ids, t) for run in runs], n) for name, ids, t in pairs)

    chosen = [count(items, run, active) for run in runs]
    changed = [k for k in text if len({c["got"][k] for c in chosen}) > 1]
    out = [f"입력 {n}건 가운데 사람이 봐야 하는 것 {need}건. {len(runs)}번 실행했고, 빗금은 실행마다의 값이다.",
           "**기준을 하나씩만 썼을 때**", HEAD + "\n" + rowset((c.name, (i,), CONF_THRESHOLD) for i, c in CRITERIA.items() if i in (*active, *extra)),
           "**기준을 묶었을 때**", HEAD + "\n" + rowset((name, ids, CONF_THRESHOLD) for name, ids in combos.items())
           + f"\n| 모두 사람이 확인 | 100% | 0 | 0 | {n - need} | {n - need} |"]
    if active == ACTIVE:
        out += ["**확신도 기준값을 바꿨을 때** (나머지는 E와 같음)",
           HEAD + "\n" + rowset((f"{t:.2f}", ACTIVE, t) for t in (0.65, 0.70, 0.80, 0.90, 0.95))]
    out.append("**지금 쓰는 기준에서 어긋난 건**")
    rowsout = []
    for kind in ("missed", "false"):
        hits = Counter(k for c in chosen for k in c[kind])
        for k, times in sorted(hits.items()):
            got = " / ".join(c["got"][k] for c in chosen)
            why = sorted({x["name"] for run in runs for x in stop_reasons(run[k]["facts"], active)}) if kind == "false" else [text[k]["why"]]
            rowsout.append(f"| {'미탐' if kind == 'missed' else '오탐'} | {k} | {(text[k].get('text') or text[k]['post'])[:45].replace('|', '/').replace(chr(10), ' ')} | {got} | {', '.join(why)} |")
    out.append("| 구분 | 번호 | 입력 | 처리 | 봐야 하는 이유 / 걸린 기준 |\n| --- | --- | --- | --- | --- |\n" + "\n".join(rowsout) if rowsout else "없음")
    if len(runs) > 1:
        out.append(f"**실행마다 처리가 달라진 건:** {len(changed)}/{n}건" + (f" ({', '.join(changed)})" if changed else ""))
    return "\n\n".join(out)


def offline(items: list[dict]) -> str:
    """모델 없이 셀 수 있는 것만 센다. 주제 밖 보류가 없어 실제 실행보다 오탐이 많게 나올 수 있다."""
    n, need = len(items), {r["id"] for r in items if r["should_stop"] == "예"}
    out = [f"입력 {n}건 가운데 사람이 봐야 하는 것 {len(need)}건.",
           "| 기준 | 개입률 | 미탐 | 오탐 |\n| --- | --- | --- | --- |"]
    kinds = {}
    for name, ids in (("위험 낱말", ("risk_word",)), ("대가성 홍보", ("paid",)), ("B. 둘 다", ("risk_word", "paid"))):
        hit = {r["id"] for r in items if stop_reasons({"text": r["text"]}, ids)}
        out[1] += f"\n| {name} | {len(hit) / n:.0%} | {len(need - hit)} | {len(hit - need)} |"
        kinds = Counter(r["kind"] for r in items if r["id"] in need - hit)
    out[1] += f"\n| G. 모두 사람이 확인 | 100% | 0 | {n - len(need)} |"
    out.append("둘 다 써도 놓치는 건: " + ", ".join(f"{k} {v}건" for k, v in kinds.most_common()))
    return "\n\n".join(out)


def fill(name: str, body: str) -> None:
    s = REPORT.read_text(encoding="utf-8")
    new, hits = re.subn(rf"(<!-- {name}:START -->).*?(<!-- {name}:END -->)", lambda m: f"{m[1]}\n{body}\n{m[2]}", s, flags=re.S)
    if hits != 1:
        raise SystemExit(f"REPORT.md에서 {name} 자리를 찾지 못했습니다.")
    REPORT.write_text(new, encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--offline", action="store_true")
    p.add_argument("--tables", action="store_true")
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--limit", type=int)
    p.add_argument("--only", choices=["source", "memo"])
    a = p.parse_args()
    folder = RUNS.with_name("trial") if a.limit else RUNS
    jobs = [("source", rows(SOURCE_EVALSET), judge_source, "SOURCE_", source_offline, (SOURCE_ACTIVE, SOURCE_COMBOS, ())),
            ("run", rows(), None, "", offline, ())]
    for name, items, judge, block, count_offline, how in jobs:
        if a.only and (a.only == "source") != (name == "source"):
            continue
        print(f"\n===== {'원문과 SNS 글' if judge else '짧은 메모'} =====")
        if a.offline:
            body = count_offline(items)
            print(body)
            fill(f"{block}OFFLINE", body)
            continue
        items = items[:a.limit]
        if not a.tables:
            errors = [e for n in range(1, a.runs + 1) for e in run_once(n, items, folder, judge)]
            if errors:
                print("실패한 건:\n" + "\n".join(errors[:10]))
                raise SystemExit("같은 명령을 다시 실행하면 실패한 건만 이어서 실행합니다.")
        runs = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob(f"{name}_*.json"))]
        if not runs or any(r["id"] not in run for run in runs for r in items):
            raise SystemExit("끝까지 실행한 기록이 없습니다. 먼저 python evaluate.py --runs 2 를 실행해 주세요.")
        body = tables(items, runs, *how)
        print(body)
        if not a.limit:
            fill(f"{block}RESULTS", body)
            print("REPORT.md의 결과표를 채웠습니다.")


if __name__ == "__main__":
    main()
