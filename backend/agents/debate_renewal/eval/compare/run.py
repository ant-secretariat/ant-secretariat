"""비교 모드 기준선 실행기 (#45, #188): 비교셋 쌍마다 비교 토론을 두 제시 순서로 돌려 판정 분포를 잰다.

    cd backend
    python -m agents.debate_renewal.eval.compare.run --out <폴더> [--cache <폴더>] [--ids p01,p02] [--one-order]

- 지표: 축 판정 `tie` 비율, 종목 판정 `neutral` 비율, 제시 순서를 바꿨을 때 축 판정이 달라진 비율(#127 9번),
  축 이유에 두 종목 근거를 모두 인용한 비율(`both_cited`, tie만 따로), 단일 전환 수, 지연·토큰, 1회 수정·뺀 주장.
  tie 자체는 정상 결과로 보고, 이유에 두 종목 근거가 없는 "빈 tie"를 줄이는 것이 목표다(#188).
- `--rescore`: 저장된 실행 결과(JSON)로 인용 지표만 다시 계산한다. LLM을 부르지 않는다.
- 같은 근거: `--cache`를 주면 받은 근거 묶음을 (쌍, 종목, 아젠다, 질문)마다 저장하고 다음 실행에서 다시 쓴다.
  프롬프트 전후 비교는 같은 캐시로 돌린다. 캐시와 출력에는 근거 본문이 들어 있어 git에 올리지 않는다.
  다만 근거 부족 루프의 보완 검색은 LLM이 쓴 주장 문장이 질문이라, 출력이 바뀌면 캐시에 없어서 새로 조회한다.
  그래서 첫 검색 근거는 같지만 보완 근거까지 완전히 같다고 보장하지는 않는다.
- 채점 메모(pairs.json, 운영 흐름에는 넣지 않음): `focus`(질문한 축), `expected`(근거 차이가 분명한 쌍에만 사람이
  정한 축 정답), `relation`(계열사·모자회사처럼 근거가 겹치는 경계 쌍). 지표는 `summarize` 참고.
- 제시 순서: `presentation_order(trace_id)`가 정한다. 두 순서가 나오는 trace_id를 골라 같은 쌍을 두 번 돌린다.
- 한 실행 실패는 failures.jsonl에 남기고 다음으로 간다. 이미 있는 (쌍, 순서)는 건너뛴다.
- 데이터 함수는 기본 로더 안에서만 import한다. 단 `core.config`는 맨 위에서 먼저 읽는다: debate_renewal import
  체인이 crawling 설정을 먼저 만들면 backend/.env의 DB 주소가 안 보인다.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Optional

import core.config  # noqa: F401,I001  backend/.env를 crawling 설정보다 먼저 읽는다
from agents.debate_renewal.compare_flow import presentation_order
from agents.debate_renewal.schemas import CompanyMeta

logger = logging.getLogger(__name__)
PAIRS = Path(__file__).with_name("pairs.json")
_EVIDENCE_REF = re.compile(r"(?<![A-Za-z0-9])S\d+(?!\d)")


def cited_tickers(axis: dict) -> list[str]:
    """축 이유(reason)가 인용한 evidence_id가 어느 종목 토론의 근거인지. 두 종목 토론에 모두 쓰인 근거는 둘 다로 센다."""
    owner: dict[str, set[str]] = {}
    for ticker, debate in (axis.get("per_company") or {}).items():
        for side in ("bull", "bear"):
            for claim in (debate.get(side) or {}).get("claims") or []:
                for ev in claim.get("evidence_ids") or []:
                    owner.setdefault(ev, set()).add(ticker)
    reason = (axis.get("axis_verdict") or {}).get("reason") or ""
    return sorted({t for ref in _EVIDENCE_REF.findall(reason) for t in owner.get(ref, ())})


def order_trace_ids(pair_id: str, companies: list[CompanyMeta]) -> dict[str, str]:
    """두 제시 순서(사용자 순서 그대로 'ab', 뒤집힘 'ba')가 나오는 trace_id를 하나씩 고른다."""
    found: dict[str, str] = {}
    for n in range(100):
        trace_id = f"cmp-{pair_id}-{n}"
        key = "ab" if presentation_order(companies, trace_id)[0].ticker == companies[0].ticker else "ba"
        found.setdefault(key, trace_id)
        if len(found) == 2:
            return found
    raise RuntimeError("두 제시 순서를 만드는 trace_id를 찾지 못함")


def run_row(pair: dict, order: str, run, secs: float) -> dict:
    r = run.result
    row = {"pair": pair["id"], "order": order, "secs": round(secs, 1), "mode": r.meta.mode,
           "calls": len(run.usage), "prompt_tokens": sum(u["prompt_tokens"] or 0 for u in run.usage),
           "completion_tokens": sum(u["completion_tokens"] or 0 for u in run.usage),
           "repaired": run.repaired, "removed": len(run.removed_claim_ids),
           "selected": [a.value for a in r.selected_agendas], "axes": {}, "stances": {}}
    if r.comparison:
        row["axes"] = {ax.agenda_id.value: ax.axis_verdict.stronger for ax in r.comparison.axes if ax.axis_verdict}
        row["cited"] = {ax["agenda_id"]: cited_tickers(ax) for ax in r.comparison.model_dump(mode="json")["axes"]
                        if ax.get("axis_verdict")}
        row["stances"] = {t: v.stance for t, v in r.judge.per_company_verdict.items()}
    return row


def _axis_metrics(compare: list[dict], rate) -> dict:
    axes = [s for r in compare for s in r["axes"].values()]
    both = [(s, len(r["cited"].get(a, [])) == 2) for r in compare if "cited" in r for a, s in r["axes"].items()]
    return {"axes": len(axes), "tie_rate": rate(axes.count("tie"), len(axes)),
            "both_cited_rate": rate(sum(ok for _, ok in both), len(both)),
            "tie_both_cited_rate": rate(sum(ok for s, ok in both if s == "tie"), sum(s == "tie" for s, _ in both))}


def summarize(rows: list[dict], pairs: Optional[dict[str, dict]] = None) -> dict:
    """실행 줄 → 지표. 순서 뒤집힘은 두 순서가 모두 있는 쌍의 같은 축끼리 비교한다.

    `pairs`(쌍 id → 비교셋 항목)를 주면 채점용 메모를 함께 쓴다(#192 리뷰):
    - `focus`: 질문한 축이 precheck에서 뽑혔는지(`focus_selected_rate`), 그 축만의 tie·인용 비율
    - `expected`: 사람이 정한 축 정답과 `stronger`의 일치율(`expected_match_rate`)
    - `relation`: 계열사·모자회사처럼 근거가 겹치는 경계 쌍은 `by_relation`에서 따로 본다(없으면 competitor)
    """
    pairs = pairs or {}
    rate = lambda hits, total: round(hits / total, 3) if total else None
    compare = [r for r in rows if r["mode"] == "compare"]
    stances = [s for r in compare for s in r["stances"].values()]
    by_pair: dict[str, dict[str, dict]] = {}
    for r in compare:
        by_pair.setdefault(r["pair"], {})[r["order"]] = r["axes"]
    flips = [ab[a] != ba[a] for runs in by_pair.values() if {"ab", "ba"} <= set(runs)
             for ab, ba in [(runs["ab"], runs["ba"])] for a in ab if a in ba]
    focus_rows = [(r, pairs[r["pair"]]["focus"]) for r in compare
                  if pairs.get(r["pair"], {}).get("focus") and "selected" in r]
    focus_axes = [(r["axes"][f], len(r.get("cited", {}).get(f, [])) == 2) for r, f in focus_rows if f in r["axes"]]
    expected = [r["axes"][a] == want for r in compare for a, want in (pairs.get(r["pair"], {}).get("expected") or {}).items()
                if a in r["axes"]]
    relations: dict[str, list[dict]] = {}
    for r in compare:
        relations.setdefault(pairs.get(r["pair"], {}).get("relation") or "competitor", []).append(r)
    secs = [r["secs"] for r in rows]
    tokens = [r["prompt_tokens"] + r["completion_tokens"] for r in rows]
    return {
        "runs": len(rows), "compare_runs": len(compare), "single_fallback": len(rows) - len(compare),
        **_axis_metrics(compare, rate),
        "stance": dict(Counter(stances)), "neutral_rate": rate(stances.count("neutral"), len(stances)),
        "order_pairs": len(flips), "order_flip_rate": rate(sum(flips), len(flips)),
        "focus_selected_rate": rate(sum(f in r["selected"] for r, f in focus_rows), len(focus_rows)),
        "focus_axes": len(focus_axes), "focus_tie_rate": rate(sum(s == "tie" for s, _ in focus_axes), len(focus_axes)),
        "focus_both_cited_rate": rate(sum(ok for _, ok in focus_axes), len(focus_axes)),
        "expected_axes": len(expected), "expected_match_rate": rate(sum(expected), len(expected)),
        "by_relation": {k: _axis_metrics(v, rate) for k, v in sorted(relations.items())},
        "secs_p50": statistics.median(secs) if secs else None, "secs_max": max(secs) if secs else None,
        "tokens_p50": statistics.median(tokens) if tokens else None,
        "repaired": sum(r["repaired"] for r in rows), "removed_claims": sum(r["removed"] for r in rows),
    }


def _cached(fetch, cache: Optional[Path], pair_id: str):
    if cache is None:
        return fetch

    async def call(company, agenda, query, as_of):
        key = hashlib.sha1(f"{pair_id}|{company.ticker}|{agenda.value}|{query}|{as_of}".encode()).hexdigest()[:16]
        path = cache / f"{pair_id}-{company.ticker}-{agenda.value}-{key}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        got = await fetch(company, agenda, query, as_of)
        path.write_text(json.dumps(got, ensure_ascii=False, default=str), encoding="utf-8")
        return got
    return call


async def run_pair(pair: dict, as_of: str, orders: list[str], out: Path, cache: Optional[Path], done: set) -> list[dict]:
    from agents.debate_renewal.contracts import DataTier
    from agents.debate_renewal.precheck import company_context, data_status_provider, precheck
    from agents.debate_renewal.service import run_debate
    from orchestrator.debate import _data_tier
    from processing.functions.extract_company_mentions import extract_company_mentions
    from processing.functions.get_agent_context import get_agent_context
    from processing.functions.resolve_company import resolve_company

    resolved = {t: await asyncio.to_thread(resolve_company, t) for t in pair["tickers"]}
    pre = precheck(pair["query"], [company_context(resolved[t]) for t in pair["tickers"]],
                   data_status=data_status_provider(resolved), company_mentioned=True)
    if pre.verdict == "reject" or pre.mode != "compare":
        raise RuntimeError(f"precheck {pre.verdict} {pre.mode} {pre.reject_reason}")
    companies = [CompanyMeta(ticker=t, company=resolved[t]["company"], sector=resolved[t].get("sector") or "",
                             data_tier=DataTier(_data_tier(resolved[t]["data_status"]))) for t in pair["tickers"]]

    async def fetch(company, agenda, query, d):
        got = await asyncio.to_thread(get_agent_context, ticker=company.ticker, agent_type="debate", query=query or None,
                                      intent=agenda.value, as_of=d, data_status=resolved[company.ticker]["data_status"])
        if (got.get("documents") or {}).get("reason"):  # 근거 조건이 달라지므로 실패로 두고 다시 돌린다
            raise RuntimeError(f"문서 검색 실패: {company.ticker} {agenda.value}")
        return got

    rows, traces = [], order_trace_ids(pair["id"], companies)
    for order in orders:
        if (pair["id"], order) in done:
            continue
        started = time.perf_counter()
        run = await run_debate(query=pair["query"], companies=companies, precheck=pre,
                               fetch_evidence=_cached(fetch, cache, pair["id"]), trace_id=traces[order],
                               data_as_of=as_of, mentions=extract_company_mentions(pair["query"]))
        row = run_row(pair, order, run, time.perf_counter() - started)
        (out / f"{pair['id']}-{order}.json").write_text(run.result.model_dump_json(indent=1), encoding="utf-8")
        with (out / "rows.jsonl").open("a", encoding="utf-8") as f:  # 순서마다 바로 남겨 ba가 실패해도 ab는 남는다
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        print(f"{pair['id']} {order} {row['mode']} {row['secs']}s axes={row['axes']} stances={row['stances']}", flush=True)
    return rows


def rescore(out: Path) -> list[dict]:
    """rows.jsonl의 각 실행을 저장된 결과 JSON으로 다시 읽어 `cited`·`selected`를 채운다."""
    rows = []
    for line in (out / "rows.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        path = out / f"{row['pair']}-{row['order']}.json"
        if row["mode"] == "compare" and path.exists():
            result = json.loads(path.read_text(encoding="utf-8"))
            row["cited"] = {ax["agenda_id"]: cited_tickers(ax) for ax in result["comparison"]["axes"] if ax.get("axis_verdict")}
            row["selected"] = result["selected_agendas"]
        rows.append(row)
    (out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return rows


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--cache", type=Path)
    ap.add_argument("--ids")
    ap.add_argument("--one-order", action="store_true", help="사용자 순서(ab)만 돌림")
    ap.add_argument("--rescore", action="store_true", help="저장된 결과로 인용 지표만 다시 계산")
    args = ap.parse_args(argv)
    spec = json.loads(PAIRS.read_text(encoding="utf-8"))
    by_id = {p["id"]: p for p in spec["pairs"]}
    if args.rescore:
        summary = {"version": spec["version"], **summarize(rescore(args.out), by_id)}
        (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 0
    pairs = [p for p in spec["pairs"] if not args.ids or p["id"] in args.ids.split(",")]
    orders = ["ab"] if args.one_order else ["ab", "ba"]
    args.out.mkdir(parents=True, exist_ok=True)
    if args.cache:
        args.cache.mkdir(parents=True, exist_ok=True)
    rows_path = args.out / "rows.jsonl"
    read_rows = lambda: [json.loads(x) for x in rows_path.read_text(encoding="utf-8").splitlines()] if rows_path.exists() else []
    done = {(r["pair"], r["order"]) for r in read_rows()}
    failed = 0
    for pair in pairs:
        try:
            asyncio.run(run_pair(pair, spec["as_of"], orders, args.out, args.cache, done))
        except Exception as exc:  # 한 쌍 실패는 격리한다(AGENTS.md 8)
            failed += 1
            logger.warning("compare eval failed pair=%s err=%s", pair["id"], type(exc).__name__)
            with (args.out / "failures.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"pair": pair["id"], "error": type(exc).__name__, "detail": str(exc)[:300]},
                                   ensure_ascii=False) + "\n")
    summary = {"version": spec["version"], **summarize(read_rows(), by_id)}
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 1 if pairs and failed / len(pairs) > 0.2 else 0


if __name__ == "__main__":
    sys.exit(main())
