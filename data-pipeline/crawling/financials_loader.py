"""DART 주요 재무계정을 Supabase financials에 적재한다.

    python -m crawling.financials_loader --backfill          # 최근 3개 사업연도 + 올해
    python -m crawling.financials_loader --recent            # 작년·올해만 다시 받기 (공시 시즌 갱신)

--all을 붙이면 T1/T2가 아니라 상장 전종목을 대상으로 한다.

지배주주 순이익(net_income_owners)은 회사마다 전체 재무제표를 따로 받아야 해서(연도당 회사 수 × 4번 호출) T1/T2만 받는다.
--all이면 받지 않고, --skip-owners면 건너뛴다. 실패해도 주요계정 적재는 그대로 두고 종료 코드로 알린다.
호출이 느려서(GitHub Actions에서 한 번에 수 초) 이미 받은 보고서는 다시 받지 않는다. 주요계정의 연결 보고서
접수번호가 DB의 지배주주 행 접수번호와 같으면 건너뛰고, 새 보고서·정정공시만 받는다. 4분기 손익은 3분기 누적이
있어야 계산돼 3·4분기는 함께 받는다. OWNER_CHUNK개 회사마다 저장하고 진행 상황을 남긴다.

같은 접수번호는 덮어쓰고, 정정공시로 접수번호가 바뀌면 새 줄로 쌓는다. DART는 최신
버전만 주므로 원래 값을 남기려면 공시 시즌에 정정이 나오기 전에 받아 두어야 한다.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg

from crawling.collectors.dart_financials import DartFinancialsClient, financial_rows
from crawling.config.settings import SETTINGS
from crawling.db.postgres import connect, upsert
from crawling.config.clock import today_kst

logger = logging.getLogger(__name__)

OWNER_CHUNK = 20   # 지배주주 값을 이 회사 수마다 저장한다(시간 초과로 멈춰도 받은 만큼은 남게)
OWNER_ACCOUNTS = ["net_income_owners", "total_equity_owners"]
Q3, Q4 = "11014", "11011"


def load(connection: psycopg.Connection, years: list[int], all_tickers: bool, owners: bool = True) -> None:
    targets = _targets(connection, all_tickers)
    corp_codes = sorted(set(targets.values()))
    logger.info("재무 적재: %s년, 대상 %s종목", ", ".join(map(str, years)), len(corp_codes))

    client = DartFinancialsClient(SETTINGS)
    failed: list[int] = []
    for year in years:
        # 한 해가 실패해도 다음 해는 계속 받는다. 실패한 해는 마지막에 종료 코드로 알린다
        try:
            raw_rows = client.fetch_year(corp_codes, year)
            rows = financial_rows(raw_rows, set(targets))
            upsert(
                connection,
                "financials",
                rows,
                key_columns=["ticker", "fiscal_year", "quarter", "fs_div", "account", "rcept_no"],
            )
        except Exception as exc:
            logger.error("%s년 재무 적재 실패: %s", year, exc)
            failed.append(year)
            continue
        quarters = Counter(row["quarter"] for row in rows)
        logger.info(
            "%s년: %s행, 종목 %s개, 분기별 %s",
            year,
            len(rows),
            len({row["ticker"] for row in rows}),
            dict(sorted(quarters.items())),
        )
        if owners and not all_tickers and not _load_owners(connection, client, targets, year, raw_rows):
            failed.append(year)
    if failed:
        raise SystemExit(f"재무 적재 실패 연도: {failed}")


def _load_owners(connection: psycopg.Connection, client: DartFinancialsClient, targets: dict[str, str], year: int,
                 main_raw: list[dict]) -> bool:
    """한 사업연도의 지배주주 순이익. 4분기 단독값·접수번호 규칙은 주요계정과 같다(financial_rows)."""
    try:
        reports = _owner_reports_to_fetch(main_raw, _owner_saved(connection, year), targets)
        corps = [corp for corp in targets.values() if corp in reports]
        corp_to_ticker = {corp: ticker for ticker, corp in targets.items()}
        calls = sum(len(codes) for codes in reports.values())
        logger.info("%s년 지배주주: 새로 받을 보고서 %s건 (회사 %s개)", year, calls, len(corps))
        saved: list[dict] = []
        for start in range(0, len(corps), OWNER_CHUNK):
            chunk = {corp: corp_to_ticker[corp] for corp in corps[start : start + OWNER_CHUNK]}
            rows = financial_rows(client.fetch_owner_income(chunk, year, reports), set(targets))
            upsert(connection, "financials", rows,
                   key_columns=["ticker", "fiscal_year", "quarter", "fs_div", "account", "rcept_no"])
            saved.extend(rows)
            logger.info("%s년 지배주주: 회사 %s/%s", year, min(start + OWNER_CHUNK, len(corps)), len(corps))
    except Exception as exc:
        logger.error("%s년 지배주주 순이익 적재 실패: %s", year, exc)
        return False
    logger.info("%s년 지배주주 순이익: %s행, 종목 %s개", year, len(saved), len({row["ticker"] for row in saved}))
    return True


def _owner_saved(connection: psycopg.Connection, year: int) -> set[tuple[str, str]]:
    """DB에 이미 있는 지배주주 행의 (종목, 접수번호)."""
    return set(connection.execute(
        "select distinct ticker, rcept_no from financials where fiscal_year = %s and account = any(%s)",
        (year, OWNER_ACCOUNTS),
    ).fetchall())


def _owner_reports_to_fetch(main_raw: list[dict], saved: set[tuple[str, str]],
                            targets: dict[str, str]) -> dict[str, set[str]]:
    """회사 고유번호 → 새로 받을 보고서 코드.

    주요계정 연결(CFS) 보고서가 있는데 같은 접수번호의 지배주주 행이 없으면 받는다. 연결 보고서가 없는 회사
    (별도만 내는 회사)와 아직 안 나온 보고서는 받지 않는다. 4분기 손익은 3분기 누적으로 계산하므로 3·4분기 중
    하나를 받으면 다른 하나도 받는다.
    """
    issued: dict[str, dict[str, str]] = {}
    for raw in main_raw:
        ticker = (raw.get("stock_code") or "").strip()
        if raw.get("fs_div") == "CFS" and ticker in targets:
            issued.setdefault(targets[ticker], {})[raw["reprt_code"]] = raw["rcept_no"]
    reports: dict[str, set[str]] = {}
    ticker_of = {corp: ticker for ticker, corp in targets.items()}
    for corp, by_report in issued.items():
        codes = {code for code, rcept_no in by_report.items() if (ticker_of[corp], rcept_no) not in saved}
        if codes & {Q3, Q4}:
            codes |= {Q3, Q4} & set(by_report)
        if codes:
            reports[corp] = codes
    return reports


def _targets(connection: psycopg.Connection, all_tickers: bool) -> dict[str, str]:
    """보통주 종목코드 → DART 고유번호. 우선주는 보통주와 재무제표가 같아 뺀다."""
    query = "select ticker, corp_code from companies where listed and not is_preferred and corp_code is not null"
    if not all_tickers:
        query += " and tier in ('T1', 'T2')"
    return dict(connection.execute(query).fetchall())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DART 재무제표 Supabase 적재")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--backfill", action="store_true", help="최근 여러 사업연도 적재")
    mode.add_argument("--recent", action="store_true", help="작년·올해만 다시 받기")
    parser.add_argument("--years", type=int, default=3, help="--backfill 사업연도 수 (올해 제외)")
    parser.add_argument("--all", action="store_true", help="T1/T2가 아니라 상장 전종목 대상")
    parser.add_argument("--skip-owners", action="store_true", help="지배주주 순이익(전체 재무제표 API)은 받지 않음")
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    # httpx는 요청 URL을 INFO로 남기는데, DART는 인증키가 URL에 들어간다
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = parse_args()
    if not SETTINGS.dart_api_key:
        raise SystemExit("DART_API_KEY가 설정되지 않았습니다 (data-pipeline/.env 확인)")
    this_year = today_kst().year
    first = this_year - (args.years if args.backfill else 1)
    with connect() as connection:
        load(connection, list(range(first, this_year + 1)), args.all, owners=not args.skip_owners)


if __name__ == "__main__":
    main()
