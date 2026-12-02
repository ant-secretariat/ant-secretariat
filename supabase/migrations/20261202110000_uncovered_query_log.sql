-- 커버하지 못한 질의 로그 (오케스트레이터 기획서 7장, 계약 UncoveredQueryEvent). T0 수집 우선순위 큐의 입력이다.
-- 질문 원문과 사용자 ID는 넣지 않는다: 가린 문장(query_masked)과 HMAC 사용자 해시(user_hash)만 둔다(헌법 원칙 IV).

create table public.uncovered_query_log (
    id           bigint generated always as identity primary key,
    user_hash    text not null,
    query_masked text not null,
    gate         smallint not null check (gate in (1, 2, 3)),     -- 1 관문1(종목), 2·3 precheck
    reason_code  text not null,
    entity       text,                                            -- 확정된 종목코드가 있으면 반드시
    sector       text,
    created_at   timestamptz not null default now()
);

create index uncovered_query_log_entity_idx on public.uncovered_query_log (entity, created_at desc);

alter table public.uncovered_query_log enable row level security;
