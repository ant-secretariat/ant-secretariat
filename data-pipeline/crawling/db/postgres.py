from __future__ import annotations

import os
import threading
from collections.abc import Iterable, Sequence
from typing import Any

import psycopg
from psycopg import sql

from crawling.config.settings import SETTINGS, Settings

# 프로세스 전체에서 동시에 열어 둘 DB 연결 수 상한(#123 리뷰). 묶음 안 조회를 스레드로 동시에 돌리고(get_agent_context),
# 워커가 토론 job 여러 개를 함께 돌리면 연결이 곱으로 늘어서, Supabase 연결 한도에 닿지 않게 여기 한 곳에서 막는다.
# 환경변수 DB_MAX_CONNECTIONS로 바꾼다. 다 차면 DB_CONNECT_WAIT_SECONDS 동안 기다리고, 넘으면 RuntimeError
# (부르는 쪽은 조회 실패로 처리한다. 무한히 기다리지 않는다)
# 기본 20: 토론 job 하나(아젠다 3개 묶음 동시)가 순간 약 16개를 열어서, job 하나는 기다리지 않게 둔다(11/30 실측)
MAX_CONNECTIONS = int(os.getenv("DB_MAX_CONNECTIONS", "20"))
CONNECT_WAIT_SECONDS = float(os.getenv("DB_CONNECT_WAIT_SECONDS", "30"))
_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
# 서버 쪽 prepared statement를 쓰지 않는다. Supabase Transaction pooler(포트 6543)는 트랜잭션마다 다른 서버 연결로
# 보낼 수 있어서, psycopg가 같은 문장을 5번째부터 자동으로 prepare하면 "prepared statement does not exist"로 실패한다.
# Session pooler(5432)에서도 그대로 동작한다(자동 prepare만 꺼져 반복 조회가 아주 조금 느려질 수 있음).
# 그 밖에 우리가 쓰는 임시 테이블(on commit drop)·행 잠금·advisory_xact_lock은 모두 트랜잭션 안에서만 쓰여 두 방식 모두 된다.
PREPARE_THRESHOLD = None


class _LimitedConnection(psycopg.Connection):
    """닫힐 때 연결 자리를 한 번만 돌려준다. with connect() as c: 가 끝나면 close()가 불린다."""

    _slot_held = False

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._slot_held:
                self._slot_held = False
                _slots.release()


def connect(settings: Settings | None = None) -> psycopg.Connection:
    settings = settings or SETTINGS
    if not settings.supabase_db_url:
        raise RuntimeError("SUPABASE_DB_URL이 설정되지 않았습니다 (data-pipeline/.env 확인)")
    if not _slots.acquire(timeout=CONNECT_WAIT_SECONDS):
        raise RuntimeError(f"DB 연결 상한({MAX_CONNECTIONS}개)에서 {CONNECT_WAIT_SECONDS:.0f}초를 기다렸지만 자리가 나지 않았습니다")
    try:
        # autocommit: upsert마다 자체 트랜잭션을 열어 임시 테이블이 커밋과 함께 사라지게 한다
        connection = _LimitedConnection.connect(settings.supabase_db_url, autocommit=True,
                                                prepare_threshold=PREPARE_THRESHOLD)
    except BaseException:
        _slots.release()
        raise
    connection._slot_held = True
    return connection


def dedupe(rows: Iterable[dict[str, Any]], key_columns: Sequence[str]) -> list[dict[str, Any]]:
    """같은 충돌 키가 여러 번 있으면 마지막 행만 남긴다.

    Postgres는 한 INSERT ... ON CONFLICT DO UPDATE에서 같은 행을 두 번 고칠 수 없어 전체가 실패한다.
    """
    return list({tuple(row[key] for key in key_columns): row for row in rows}.values())


def upsert(
    connection: psycopg.Connection,
    table: str,
    rows: Iterable[dict[str, Any]],
    key_columns: Sequence[str],
    update_columns: Sequence[str] | None = None,
    keep_existing_on_null: bool = False,
) -> int:
    """rows를 임시 테이블에 COPY한 뒤 한 번에 INSERT ... ON CONFLICT로 반영한다.

    update_columns를 주면 충돌 시 그 컬럼만 갱신한다. 같은 행을 여러 소스가
    나눠 채우는 경우(예: 시세는 종목별 조회, 거래대금은 날짜별 조회)에 쓴다.
    keep_existing_on_null이면 새 값이 null인 컬럼은 기존 값을 그대로 둔다. 외부 응답 일부가 비어도
    이미 저장된 값을 지우지 않게 할 때 쓴다("빈 응답을 전부 지움으로 해석하지 않는다").
    """
    rows = dedupe(rows, key_columns)
    if not rows:
        return 0

    columns = list(rows[0].keys())
    if update_columns is None:
        update_columns = [column for column in columns if column not in key_columns]

    column_list = sql.SQL(", ").join(map(sql.Identifier, columns))
    conflict_action = (
        sql.SQL("do update set {}").format(
            sql.SQL(", ").join(
                (
                    sql.SQL("{0} = coalesce(excluded.{0}, {1}.{0})").format(
                        sql.Identifier(column), sql.Identifier(table)
                    )
                    if keep_existing_on_null
                    else sql.SQL("{0} = excluded.{0}").format(sql.Identifier(column))
                )
                for column in update_columns
            )
        )
        if update_columns
        else sql.SQL("do nothing")
    )

    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "create temp table _stage (like {} including defaults) on commit drop"
            ).format(sql.Identifier(table))
        )
        with cursor.copy(
            sql.SQL("copy _stage ({}) from stdin").format(column_list)
        ) as copy:
            for row in rows:
                copy.write_row([row[column] for column in columns])
        cursor.execute(
            sql.SQL(
                "insert into {table} ({columns}) select {columns} from _stage "
                "on conflict ({keys}) {action}"
            ).format(
                table=sql.Identifier(table),
                columns=column_list,
                keys=sql.SQL(", ").join(map(sql.Identifier, key_columns)),
                action=conflict_action,
            )
        )
        return cursor.rowcount
