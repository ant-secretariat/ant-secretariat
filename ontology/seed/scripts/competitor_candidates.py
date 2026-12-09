"""T1 종목끼리 경쟁 관계(COMPETES_WITH) 후보 표 만들기 (#142: 사람이 판정하기 전 단계, 자동 연결하지 않음).

    python ontology/seed/scripts/competitor_candidates.py [--out ontology/seed/competitor_review.csv]
        [--kind-file corplist.html] [--as-of YYYY-MM-DD] [--min-similarity 0.6] [--per-ticker 3]

- 재료: KRX KIND 상장법인목록의 업종·주요제품(파일을 안 주면 내려받음), WICS 중분류(companies.sector_l2),
  시가총액(price_data), 두 종목이 함께 나오는 문서 조각(document_chunks).
- 제품 유사도: "업종 / 주요제품" 문장을 Upstage 임베딩(문서용 모델)으로 바꿔 코사인 유사도를 잰다.
- 후보 규칙(넓게 뽑고 사람이 거름): 같은 KIND 업종 또는 같은 WICS 중분류이고, 제품 유사도가 --min-similarity 이상이거나
  한쪽 종목에서 유사도 상위 --per-ticker 안.
  업종이 달라도 경쟁 단어가 있는 함께 나온 조각이 많은 쌍을 더해 보았지만, 대부분 일반 시장 기사(예: 카카오–한진칼)라 뺐다.
- 지주사 구분(holding_type: legal·financial·business, 시드 v0.8)을 붙인다. KIND 업종이 지주사와 금융지주 모두
  "기타 금융업"이라, 둘 다 지주사인 쌍은 금융지주끼리만 후보로 둔다. 한쪽만 지주사인 쌍은 남기고 표시만 한다.
- 같은 기업집단(affiliate)은 표시만 한다. 계열사는 함께 나오는 일이 많지만 경쟁이 아닌 경우가 많다(현대차·기아처럼 경쟁도 있음).
- 함께 나오는 조각: 한 종목의 조각 본문에 다른 종목 이름(또는 별칭)이 나오는 것. chunk_id만 적고 본문은 적지 않는다.
  경쟁 단어가 있는 조각을 앞에, 그다음 리포트 → 뉴스 → 공시, 최근 순으로 최대 CHUNK_IDS개.
- 판정 칸(decision·overlap·overlap_products·evidence_chunk_ids·note·share_a_pct·share_b_pct)은 비워 두고, 유민이 채운다(#142 Q3).
- 읽기만 한다. DB 주소·API 키는 환경변수(backend/.env, data-pipeline/.env)에서 읽고 출력하지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

SEED = Path(__file__).resolve().parents[1]
ROOT = SEED.parents[1]
DEFAULT_OUT = SEED / "competitor_review.csv"
KIND_URL = "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
EMBEDDING_MODEL = "solar-embedding-1-large-passage"
# 알려진 경쟁 쌍(삼성전자–SK하이닉스 0.70, HD한국조선해양–삼성중공업 0.64 등)이 들어오는 선(11/30 확인)
MIN_SIMILARITY = 0.6
PER_TICKER = 3
CHUNK_IDS = 5
COMPETE_WORDS = re.compile(r"경쟁|점유율|맞수|라이벌|추격|양강|2강|3강|과점|선두 ?다툼")
DOC_ORDER = {"report": 0, "news": 1, "disclosure": 2}
# 주요제품을 낱말로 나눌 때 버리는 일반 낱말
STOP_WORDS = {"등", "외", "및", "기타", "제조", "제조업", "판매", "서비스", "사업", "부문", "업", "제품", "용", "관련",
              "개발", "도매", "소매", "임대", "공급", "생산", "정비", "부품"}
PARTICLES = "은는이가을를의와과도에로만"
# 기업집단: 이름이 이 앞글자로 시작하면 같은 집단(정확히 같은 이름만 맞추는 것은 따로)
GROUP_PREFIXES = {"삼성": ("삼성",), "SK": ("SK",), "LG": ("LG",), "HD현대": ("HD",), "한화": ("한화",),
                  "포스코": ("POSCO", "포스코"), "에코프로": ("에코프로",), "카카오": ("카카오",), "두산": ("두산",),
                  "CJ": ("CJ",), "GS": ("GS",), "LS": ("LS",), "롯데": ("롯데",), "한진": ("한진", "대한항공"),
                  "현대차": ("현대차", "기아", "현대모비스", "현대글로비스", "현대건설", "현대로템", "현대제철", "현대오토에버")}
GROUP_EXACT = {"KT": "KT", "KT&G": "KT&G"}
DECISION_COLUMNS = ["decision", "overlap", "overlap_products", "evidence_chunk_ids", "note", "share_a_pct", "share_b_pct"]


def _load_env() -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / "backend" / ".env")
    load_dotenv(ROOT / "data-pipeline" / ".env")


# ───────────────────────── 계산 (DB 없이 테스트) ─────────────────────────

def business_group(name: str) -> str | None:
    if name in GROUP_EXACT:
        return GROUP_EXACT[name]
    for group, prefixes in GROUP_PREFIXES.items():
        if name.startswith(prefixes):
            return group
    return None


def product_terms(text: str) -> set[str]:
    """주요제품 문장 → 낱말 집합. 쉼표·가운뎃점·괄호·슬래시로 나누고 일반 낱말은 버린다."""
    parts = re.split(r"[,，·/()\[\]\s]+|및|등", text or "")
    return {p.strip() for p in parts if len(p.strip()) >= 2 and p.strip() not in STOP_WORDS}


def overlap_terms(a: str, b: str) -> list[str]:
    """두 주요제품 문장에 같이 나오는 낱말. 한쪽 낱말이 다른 쪽 낱말 안에 들어 있어도 센다(예: 반도체 ⊂ 메모리반도체)."""
    ta, tb = product_terms(a), product_terms(b)
    found = {x for x in ta if any(x in y for y in tb)} | {y for y in tb if any(y in x for x in ta)}
    return sorted(found)


def name_pattern(names: list[str]) -> re.Pattern:
    """종목 이름(별칭 포함)을 본문에서 찾는 식. 짧은 이름(3글자 미만)은 앞뒤가 글자·&가 아닐 때만 맞춘다(예: SK가 SK하이닉스에, KT가 KT&G에 맞지 않게).
    이름 뒤의 조사(은·는·이·가 …)는 허용한다."""
    parts = []
    for name in sorted({n for n in names if n}, key=len, reverse=True):
        escaped = re.escape(name)
        if len(name) < 3:
            parts.append(rf"(?<![0-9A-Za-z가-힣&]){escaped}(?![0-9A-Za-z가-힣&])"
                         rf"|(?<![0-9A-Za-z가-힣&]){escaped}[{PARTICLES}](?![가-힣])")
        else:
            parts.append(escaped)
    return re.compile("|".join(parts))


def cosine_matrix(vectors):
    import numpy as np
    m = np.asarray(vectors, dtype=float)
    m = m / np.linalg.norm(m, axis=1, keepdims=True)
    return m @ m.T


def co_mentions(chunks: list[dict], patterns: dict[str, re.Pattern]) -> dict[tuple[str, str], list[dict]]:
    """chunks: chunk_id·ticker·document_type·published_at·body. 조각의 종목(ticker)과 본문에 이름이 나온 다른 종목을 쌍으로."""
    found = defaultdict(list)
    for chunk in chunks:
        body = chunk.get("body") or ""
        compete = bool(COMPETE_WORDS.search(body))
        for other, pattern in patterns.items():
            if other == chunk["ticker"] or not pattern.search(body):
                continue
            pair = tuple(sorted((chunk["ticker"], other)))
            found[pair].append({"chunk_id": chunk["chunk_id"], "document_type": chunk["document_type"],
                                "published_at": chunk.get("published_at"), "compete": compete})
    return found


def pick_chunk_ids(items: list[dict], limit: int = CHUNK_IDS) -> list[str]:
    seen, ordered = set(), []
    for item in sorted(items, key=lambda x: (not x["compete"], DOC_ORDER.get(x["document_type"], 9),
                                             -(x["published_at"].toordinal() if x["published_at"] else 0))):
        if item["chunk_id"] not in seen:
            seen.add(item["chunk_id"])
            ordered.append(item["chunk_id"])
    return ordered[:limit]


def candidate_rows(companies: list[dict], similarity, mentions: dict, min_similarity: float = MIN_SIMILARITY,
                   per_ticker: int = PER_TICKER) -> list[dict]:
    """companies: ticker·name·sector_l2·kind_industry·main_products·market_cap(억 원), similarity[i][j]."""
    index = {c["ticker"]: i for i, c in enumerate(companies)}
    def same_industry(a, b):
        # 둘 다 지주사면 금융지주끼리만 같은 업종으로 본다(지주사·금융지주가 모두 KIND "기타 금융업"이라 LG–SK가 묶임)
        ha, hb = a.get("holding_type"), b.get("holding_type")
        if ha and hb and not (ha == hb == "financial"):
            return False, False
        return (bool(a["kind_industry"]) and a["kind_industry"] == b["kind_industry"],
                bool(a["sector_l2"]) and a["sector_l2"] == b["sector_l2"])
    top = {}
    for a in companies:
        peers = [b for b in companies if b is not a and any(same_industry(a, b))]
        peers.sort(key=lambda b: -similarity[index[a["ticker"]]][index[b["ticker"]]])
        top[a["ticker"]] = {b["ticker"] for b in peers[:per_ticker]}
    rows = []
    for a, b in itertools.combinations(sorted(companies, key=lambda c: c["ticker"]), 2):
        same_kind, same_l2 = same_industry(a, b)
        sim = float(similarity[index[a["ticker"]]][index[b["ticker"]]])
        if not (same_kind or same_l2) or not (sim >= min_similarity or b["ticker"] in top[a["ticker"]]
                                               or a["ticker"] in top[b["ticker"]]):
            continue
        items = mentions.get((a["ticker"], b["ticker"]), [])
        group_a, group_b = business_group(a["name"]), business_group(b["name"])
        rows.append({
            "ticker_a": a["ticker"], "name_a": a["name"], "ticker_b": b["ticker"], "name_b": b["name"],
            "product_similarity": round(sim, 3),
            "same_kind_industry": same_kind, "same_sector_l2": same_l2,
            "affiliate": group_a is not None and group_a == group_b,
            "holding_type_a": a.get("holding_type") or "", "holding_type_b": b.get("holding_type") or "",
            "kind_industry_a": a["kind_industry"], "kind_industry_b": b["kind_industry"],
            "sector_l2_a": a["sector_l2"], "sector_l2_b": b["sector_l2"],
            "main_products_a": a["main_products"], "main_products_b": b["main_products"],
            "overlap_term_candidates": "; ".join(overlap_terms(a["main_products"], b["main_products"])),
            "co_mention_chunks": len({x["chunk_id"] for x in items}),
            "compete_word_chunks": sum(1 for x in items if x["compete"]),
            "chunk_id_candidates": "; ".join(pick_chunk_ids(items)),
            "market_cap_a_eok": a["market_cap"], "market_cap_b_eok": b["market_cap"],
            **{column: "" for column in DECISION_COLUMNS},
        })
    rows.sort(key=lambda r: (r["ticker_a"], -r["product_similarity"]))
    return rows


# ───────────────────────── 읽기 ─────────────────────────

def load_kind(kind_file: Path | None) -> dict[str, dict]:
    sys.path.insert(0, str(ROOT / "data-pipeline"))
    from crawling.analytics.ontology_inputs import parse_kind_corp_list
    if kind_file:
        raw = kind_file.read_bytes()
    else:
        import httpx
        raw = httpx.get(KIND_URL, timeout=60, headers={"User-Agent": "Mozilla/5.0"}).content
    return {r.get("종목코드", ""): r for r in parse_kind_corp_list(raw.decode("euc-kr", errors="replace"))}


def load_db(as_of: date | None):
    sys.path.insert(0, str(ROOT / "data-pipeline"))
    from crawling.db.postgres import connect
    with connect() as connection:
        connection.read_only = True
        day = connection.execute("select max(trade_date) from price_data where trade_date <= coalesce(%s, current_date)",
                                 (as_of,)).fetchone()[0]
        companies = connection.execute(
            "select c.ticker, c.name, coalesce(c.aliases, '{}'), c.sector_l2, p.market_cap "
            "from companies c left join price_data p on p.ticker = c.ticker and p.trade_date = %s "
            "where c.is_core order by c.ticker", (day,)).fetchall()
        chunks = connection.execute(
            "select chunk_id, ticker, document_type, published_at::date, body from document_chunks "
            "where is_active and ticker in (select ticker from companies where is_core) "
            "and (%s::date is null or published_at::date <= %s)", (as_of, as_of)).fetchall()
    return day, companies, [dict(zip(("chunk_id", "ticker", "document_type", "published_at", "body"), c)) for c in chunks]


def embed(texts: list[str]) -> list[list[float]]:
    import os
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["UPSTAGE_API_KEY"], base_url="https://api.upstage.ai/v1", max_retries=2)
    return [client.embeddings.create(model=EMBEDDING_MODEL, input=t).data[0].embedding for t in texts]


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--kind-file", type=Path)
    p.add_argument("--as-of", type=date.fromisoformat)
    p.add_argument("--min-similarity", type=float, default=MIN_SIMILARITY)
    p.add_argument("--per-ticker", type=int, default=PER_TICKER)
    a = p.parse_args(argv)
    import logging
    logging.getLogger("httpx").setLevel(logging.WARNING)
    _load_env()
    kind = load_kind(a.kind_file)
    day, rows, chunks = load_db(a.as_of)
    companies = []
    for ticker, name, aliases, l2, cap in rows:
        k = kind.get(ticker, {})
        companies.append({"ticker": ticker, "name": name, "aliases": list(aliases), "sector_l2": l2 or "",
                          "kind_industry": k.get("업종", ""), "main_products": k.get("주요제품", ""),
                          "market_cap": round(cap / 1e8) if cap else None})
    seed = json.loads((SEED / "ontology_seed.json").read_text(encoding="utf-8"))
    holding = {n["ticker"]: n.get("holding_type") for n in seed["nodes"]["companies_t1"] if n.get("is_holding")}
    for c in companies:
        c["holding_type"] = holding.get(c["ticker"])
    texts = [f"{c['kind_industry']} / {c['main_products'] or c['name']}" for c in companies]
    similarity = cosine_matrix(embed(texts))
    patterns = {c["ticker"]: name_pattern([c["name"], *c["aliases"]]) for c in companies}
    mentions = co_mentions(chunks, patterns)
    out = candidate_rows(companies, similarity, mentions, a.min_similarity, a.per_ticker)
    with a.out.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(out[0]))
        writer.writeheader()
        writer.writerows(out)
    print(f"{a.out}: 기준일 {day}, T1 {len(companies)}종목, 조각 {len(chunks)}개, 후보 {len(out)}쌍")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
