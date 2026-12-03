-- 토론·시뮬레이션 job 큐와 진행 이벤트 (오케스트레이터 기획서 6.1, ADR 0012·0013·0014)
-- API는 queued 행을 넣고, 워커가 FOR UPDATE SKIP LOCKED로 꺼내 running → completed·failed로 바꾼다.
-- 둘 다 SUPABASE_DB_URL(테이블 소유자)로 붙으므로 RLS 정책은 두지 않는다(공개 역할은 읽기·쓰기 불가).

create table public.agent_jobs (
    job_id           text primary key,                                  -- debate_<uuid> / simulation_<uuid>
    user_id          text not null,
    job_type         text not null check (job_type in ('debate', 'simulation')),
    debate_job_id    text references public.agent_jobs(job_id),         -- 시뮬레이션만
    mode             text check (mode in ('single', 'compare')),        -- 토론만
    tickers          text[] not null,                                   -- 정렬해서 저장(재사용 판정)
    companies        jsonb not null,                                    -- [{ticker, company, sector}] 계약 Job.company 표시용
    query            text,                                              -- 토론만
    status           text not null default 'queued'
                     check (status in ('queued', 'running', 'completed', 'failed')),
    data_as_of       date,                                              -- 토론: 만들 때 KST 오늘. 시뮬레이션: 토론 값 복사
    precheck         jsonb,                                             -- 토론만
    result           jsonb,                                             -- 토론: DebateResult / 시뮬레이션: 요약
    simulation_ready boolean,                                           -- 토론 완료 시점 값
    trace_id         text,
    locked_by        text,
    heartbeat_at     timestamptz,
    attempts         int not null default 0,
    error_code       text,                                              -- worker_lost · timeout · …
    failed_stage     text,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now()
);

create index agent_jobs_queue_idx on public.agent_jobs (created_at) where status = 'queued';
create index agent_jobs_user_idx on public.agent_jobs (user_id, created_at desc);
create index agent_jobs_running_idx on public.agent_jobs (heartbeat_at) where status = 'running';
-- 사용자당 진행 중 job은 토론·시뮬레이션 합쳐 1개 (ADR 0014). insert 실패를 API가 409로 바꾼다
create unique index agent_jobs_one_active_per_user on public.agent_jobs (user_id) where status in ('queued', 'running');

create table public.job_events (
    job_id     text not null references public.agent_jobs(job_id) on delete cascade,
    seq        int not null,                                            -- SSE id. append_event가 job별 잠금 후 max+1
    type       text not null,
    payload    jsonb not null default '{}',
    created_at timestamptz not null default now(),
    primary key (job_id, seq)
);

alter table public.agent_jobs enable row level security;
alter table public.job_events enable row level security;
