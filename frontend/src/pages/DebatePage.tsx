import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ApiError, api } from "../api/client";
import { DebateChat, plainNames } from "../components/DebateChat";
import { SimulationChart, simulationStats } from "../components/SimulationChart";
import {
  AiNote,
  Ant,
  Button,
  Chip,
  DebateStepper,
  Disclaimer,
  ErrorText,
  OptionCard,
  Skeleton,
  Tip,
  TopBar,
} from "../components/ui";
import { profiles, sectorLabel } from "../data/onboarding";
import { AGENDA_TITLES, debateStep, eventsToChat, isOutOfScope, resultToChat, stepBanner, stepHeadline } from "../lib/debate";
import { useJobEvents } from "../lib/useJobEvents";
import { useAppStore } from "../store/appStore";
import type { Company, DebateJob, JobEvent, Reason, SimulationResult } from "../types";

const terminal = new Set(["completed", "failed"]);
const topics = ["목표주가가 오른 근거", "최근 쟁점", "위험 요인"];
const scopeTopics = ["최근 리포트의 쟁점", "목표주가가 바뀐 근거", "환율이 바뀌면 받는 영향"];

export function DebatePage() {
  const { jobId } = useParams();
  return jobId ? <JobView jobId={jobId} /> : <StartView />;
}

function StartView() {
  const navigate = useNavigate();
  const client = useQueryClient();
  const userId = useAppStore((state) => state.userId) ?? "";
  const setCurrentJobId = useAppStore((state) => state.setCurrentJobId);
  const companies = useQuery({ queryKey: ["companies"], queryFn: api.companies });
  const context = useQuery({
    queryKey: ["user-context", userId],
    queryFn: () => api.userContext(userId),
    retry: false,
  });
  const [sector, setSector] = useState<string>();
  const [company, setCompany] = useState<Company>();
  const [topic, setTopic] = useState<string>();
  const [text, setText] = useState("");
  const [screen, setScreen] = useState<"form" | "scope">("form");
  const [rejected, setRejected] = useState<Reason>();

  const all = companies.data ?? [];
  const sectors = context.data?.interest_sectors?.length
    ? context.data.interest_sectors
    : [...new Set(all.map((c) => c.sector))];
  const activeSector = sector ?? sectors[0];
  const inSector = all.filter((c) => c.sector === activeSector);
  const activeCompany = company && company.sector === activeSector ? company : inSector[0];

  const start = useMutation({
    mutationFn: (p: { company: string; query: string }) => api.startDebate({ user_id: userId, ...p }),
    onSuccess: (data) => {
      if (data.status === "rejected") return setRejected(data.reason);
      setCurrentJobId(data.job.job_id);
      client.invalidateQueries({ queryKey: ["user-jobs", userId] });
      navigate(`/debate/${data.job.job_id}`);
    },
  });
  const run = (company: string, query: string) => {
    setRejected(undefined);
    setScreen("form");
    start.mutate({ company, query });
  };
  // 이미 진행 중인 토론이 있으면(409) 그 토론으로 안내한다
  const existingJob =
    start.error instanceof ApiError && start.error.reason?.next_action?.type === "view_existing_job"
      ? String(start.error.reason.next_action.payload?.job_id ?? "")
      : "";

  const begin = (override?: string) => {
    const query = override ?? (text.trim() || topic || `${activeCompany!.company}의 최근 쟁점`);
    if (isOutOfScope(query)) return setScreen("scope");
    run(activeCompany!.company, query);
  };

  if (rejected) {
    const action = rejected.next_action;
    const alternatives = (action?.payload?.alternatives ?? []) as Array<{ ticker: string; company: string }>;
    const topicIds = (action?.payload?.topics ?? []) as string[];
    return (
      <div className="screen">
        <TopBar title="찬반 토론" back={() => setRejected(undefined)} />
        <Ant kind="alert" size={100} />
        <h2 className="display gap-top">{rejected.message}</h2>
        {action?.type === "check_back_later" ? (
          <>
            <p className="lead">내일 다시 확인해 주세요.</p>
            <Button variant="secondary" onClick={() => navigate(`/trend-report/${activeCompany?.ticker}`)}>
              트렌드 리포트 보기
            </Button>
          </>
        ) : null}
        {alternatives.length ? (
          <>
            <p className="lead">이 종목은 바로 살펴볼 수 있어요.</p>
            <div className="chips">
              {alternatives.map((a) => (
                <Chip key={a.ticker} selected={false} onClick={() => run(a.company, `${a.company}의 최근 쟁점`)}>
                  {a.company}
                </Chip>
              ))}
            </div>
          </>
        ) : null}
        {topicIds.length && activeCompany ? (
          <>
            <p className="lead">아래 주제는 함께 살펴볼 수 있어요.</p>
            <div className="options" role="radiogroup" aria-label="살펴볼 수 있는 주제">
              {topicIds.map((t) => (
                <OptionCard
                  key={t}
                  selected={false}
                  onClick={() => run(activeCompany.company, `${activeCompany.company} ${AGENDA_TITLES[t] ?? t}`)}
                >
                  {AGENDA_TITLES[t] ?? t}
                </OptionCard>
              ))}
            </div>
          </>
        ) : null}
      </div>
    );
  }

  if (screen === "scope") {
    return (
      <div className="screen">
        <TopBar title="찬반 토론" back={() => setScreen("form")} />
        <Ant kind="analysis" size={100} />
        <h2 className="display gap-top">
          단기 주가 예측은
          <br />
          도와드리기 어려워요
        </h2>
        <p className="lead">아래 주제는 함께 살펴볼 수 있어요.</p>
        <div className="options" role="radiogroup" aria-label="살펴볼 수 있는 주제">
          {scopeTopics.map((t) => (
            <OptionCard key={t} selected={false} onClick={() => begin(`${activeCompany?.company} ${t}`)}>
              {t}
            </OptionCard>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="screen">
      <TopBar title="찬반 토론" settings />
      <div className="hero-row">
        <Ant kind="analysis" size={84} />
        <h2 className="display">
          어떤 종목을
          <br />
          같이 볼까요?
        </h2>
      </div>
      {companies.isLoading ? <Skeleton /> : null}
      {companies.error ? <ErrorText>종목 목록을 불러오지 못했어요.</ErrorText> : null}

      <h3 className="field-label">내 관심 산업</h3>
      <div className="chips">
        {sectors.map((s) => (
          <Chip key={s} selected={s === activeSector} onClick={() => setSector(s)}>
            {sectorLabel(s)}
          </Chip>
        ))}
      </div>

      <h3 className="field-label">종목</h3>
      <div className="chips">
        {inSector.map((c) => (
          <Chip key={c.ticker} selected={c.ticker === activeCompany?.ticker} onClick={() => setCompany(c)}>
            {c.company}
          </Chip>
        ))}
      </div>

      <h3 className="field-label">궁금한 주제 (선택)</h3>
      <div className="chips">
        {topics.map((t) => (
          <Chip key={t} selected={t === topic} onClick={() => setTopic(t === topic ? undefined : t)}>
            {t}
          </Chip>
        ))}
      </div>

      <div className="field">
        <label htmlFor="ask">직접 물어보기 (선택)</label>
        <input
          id="ask"
          maxLength={100}
          value={text}
          placeholder="100자까지 쓸 수 있어요"
          onChange={(e) => setText(e.target.value)}
        />
        <p className="helper">비워두면 기본 질문으로 시작해요.</p>
      </div>

      {start.error ? <ErrorText>{start.error.message || "토론을 시작하지 못했어요. 다시 시도해 주세요."}</ErrorText> : null}
      {existingJob ? (
        <Button variant="secondary" onClick={() => navigate(`/debate/${existingJob}`)}>
          진행 중인 토론 보기
        </Button>
      ) : null}
      <Button disabled={!activeCompany || start.isPending} onClick={() => begin()}>
        {start.isPending ? "시작하고 있어요" : "토론 시작"}
      </Button>
      <p className="caption gap-top-sm">약 2~3분 걸리고, 이력에 저장돼요.</p>
      <Disclaimer />
    </div>
  );
}

function JobView({ jobId }: { jobId: string }) {
  const job = useQuery({
    queryKey: ["debate-job", jobId],
    queryFn: () => api.debateJob(jobId),
    refetchInterval: (q) => {
      const status = q.state.data?.status;
      // 진행은 SSE로 받고, 폴링은 연결이 안 될 때를 위한 예비다
      return status && terminal.has(status) ? false : 5000;
    },
  });
  const running = job.data?.status === "queued" || job.data?.status === "running";
  const events = useJobEvents(jobId, running, () => job.refetch());

  if (job.isLoading) {
    return (
      <div className="screen">
        <TopBar title="토론" back="/debate" />
        <Skeleton />
      </div>
    );
  }
  if (job.error || !job.data) {
    return (
      <div className="screen">
        <TopBar title="토론" back="/debate" />
        <ErrorText>토론을 불러오지 못했어요.</ErrorText>
        <Button variant="secondary" onClick={() => job.refetch()}>
          다시 시도
        </Button>
      </div>
    );
  }
  const data = job.data;
  return data.status === "queued" || data.status === "running" || data.status === "failed" ? (
    <ProgressView job={data} events={events} />
  ) : (
    <ResultView job={data} />
  );
}

function ProgressView({ job, events }: { job: DebateJob; events: JobEvent[] }) {
  const step = debateStep(events);
  const seconds = useElapsed(job.created_at);
  const agendas = eventsToChat(events);
  const typing = step === 1 ? "bull" : step === 2 ? "bear" : step >= 3 ? "judge" : undefined;

  return (
    <div className="screen">
      <TopBar title={`${job.company} 토론`} back="/history" />
      <DebateStepper current={step} />
      {job.status === "failed" ? (
        <ErrorText>분석을 마치지 못했어요. 이력에서 다시 시도해 주세요.</ErrorText>
      ) : (
        <>
          {step === 0 ? (
            <div className="hero-row">
              <Ant kind="analysis" size={84} />
              <h2 className="display">{stepHeadline[step]}</h2>
            </div>
          ) : (
            <h2 className="chat-status">{stepBanner[step]}</h2>
          )}
          <p className="caption">
            {Math.floor(seconds / 60)}분 {seconds % 60}초 지났어요. 보통 2~3분 걸려요.
          </p>
          <DebateChat agendas={agendas} typing={typing} live />
          <Tip>다른 화면을 봐도 분석은 계속돼요. 이력에서 다시 열 수 있어요.</Tip>
        </>
      )}
      <Disclaimer />
    </div>
  );
}

function useElapsed(iso: string) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return Math.max(0, Math.floor((now - new Date(iso).getTime()) / 1000));
}

function ResultView({ job }: { job: DebateJob }) {
  const result = useQuery({ queryKey: ["debate-result", job.job_id], queryFn: () => api.debateResult(job.job_id) });
  const userId = useAppStore((state) => state.userId) ?? "";
  const context = useQuery({
    queryKey: ["user-context", userId],
    queryFn: () => api.userContext(userId),
    retry: false,
  });
  const focus = profiles[context.data?.risk_profile ?? ""]?.focus;
  const verdict = result.data?.judge.overall_verdict;
  const brief = plainNames(verdict?.final_brief ?? "");
  const [headline, ...rest] = brief.split(/(?<=[.!?요다])\s+/);
  const keyPoints = verdict?.points_to_check.slice(0, 2) ?? [];

  return (
    <div className="screen">
      <TopBar title={`${job.company} 토론 결과`} back="/history" />
      {result.isLoading ? <Skeleton /> : null}
      {result.error ? (
        <>
          <ErrorText>토론 결과를 불러오지 못했어요.</ErrorText>
          <Button variant="secondary" onClick={() => result.refetch()}>
            다시 시도
          </Button>
        </>
      ) : null}
      {result.data ? (
        <>
          <section className="verdict">
            <h2>{headline || "판정 결과를 정리했어요."}</h2>
            {rest.length ? <p>{rest.join(" ")}</p> : null}
          </section>

          <SimulationSection job={job} />

          {keyPoints.length ? (
            <section className="focus">
              <h3>먼저 확인할 것</h3>
              <p>온보딩 답변에 맞춰 {focus ?? "확인할 내용"}을 앞에 뒀어요. 결론은 성향과 관계없이 같아요.</p>
              {keyPoints.map((k) => (
                <strong key={k}>{k}</strong>
              ))}
            </section>
          ) : null}

          <h2 className="section-title">토론 내용</h2>
          <DebateChat agendas={resultToChat(result.data)} />
        </>
      ) : null}

      <FeedbackCard jobId={job.job_id} />
      <AiNote />
      <Disclaimer />
    </div>
  );
}

/** 시뮬레이션은 버튼으로 만드는 별도 job이다(ADR 0013). */
function SimulationSection({ job }: { job: DebateJob }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const sim = useQuery({
    queryKey: ["simulation", job.job_id],
    queryFn: () => api.simulation(job.job_id),
    enabled: Boolean(job.simulation_ready),
    refetchInterval: (q) => {
      const status = q.state.data?.status;
      return status === "queued" || status === "running" ? 2000 : false;
    },
  });
  const start = useMutation({
    mutationFn: () => api.simulate(job.job_id),
    onSuccess: () => client.invalidateQueries({ queryKey: ["simulation", job.job_id] }),
  });
  const make = () => {
    setOpen(true);
    start.mutate();
  };

  const status = sim.data?.status;
  const result = sim.data?.simulation_result;
  if (open && status === "completed" && result && "fan_chart" in result) return <SimulationCard simulation={result} />;

  let caption = "결과는 판정 아래에 이어서 보여드려요.";
  let button = <Button onClick={make}>가격 시나리오 만들기</Button>;
  if (!job.simulation_ready) {
    caption = "이 종목은 시뮬레이션을 지원하지 않아요.";
    button = <Button disabled>가격 시나리오 만들기</Button>;
  } else if (start.isPending || status === "queued" || status === "running") {
    caption = "시뮬레이션을 계산하고 있어요.";
    button = <Button disabled>계산하고 있어요</Button>;
  } else if (status === "completed") {
    button = <Button onClick={() => setOpen(true)}>가격 시나리오 보기</Button>;
  } else if (status === "failed" && result && "error_code" in result) {
    // 시세 이력이 부족하면 다시 해도 같은 결과라 다시 시도를 주지 않는다
    caption = result.error_code === "insufficient_history" ? "시세 이력이 부족해 시뮬레이션을 만들 수 없어요." : result.message;
    button =
      result.error_code === "insufficient_history" ? <Button disabled>가격 시나리오 만들기</Button> : <Button onClick={make}>다시 계산하기</Button>;
  }
  const rejected = start.data?.status === "rejected" ? start.data.reason.message : start.error?.message;

  return (
    <section className="card sim-cta">
      <h3>이 위험이 가격에 어느 범위로 나타날까요?</h3>
      <p className="caption">{caption}</p>
      {rejected ? <ErrorText>{rejected}</ErrorText> : null}
      {button}
    </section>
  );
}

function SimulationCard({ simulation }: { simulation: SimulationResult }) {
  const paths = simulation.fan_chart;
  const stats = simulationStats(paths, simulation.current_price);
  return (
    <section className="card sim">
      <h3>
        {stats ? `${stats.days}일 ` : ""}가격 범위{stats ? ` (${stats.lowName}~${stats.highName})` : ""}
      </h3>
      <SimulationChart paths={paths} />
      {stats ? <p className="caption">오늘부터 {stats.days}일. 가운데 점선은 중앙값이에요.</p> : null}
      {stats ? (
        <dl>
          <div>
            <dt>
              {stats.lowName}~{stats.highName} 범위
            </dt>
            <dd>
              {stats.low} ~ {stats.high}
            </dd>
          </div>
          <div>
            <dt>하위 {stats.lowName.slice(1)}% 손실 기준</dt>
            <dd>{stats.low}</dd>
          </div>
        </dl>
      ) : null}
      <p className="sim-note">
        이 결과는 과거 데이터와 가정에 기반한 가상의 시나리오이며, 미래 수익률이나 가격을 예측·보장하지 않습니다.
      </p>
    </section>
  );
}

const feedbackReasons = ["사실 오류", "근거 없음", "오래된 정보", "이해 어려움"];

function FeedbackCard({ jobId }: { jobId: string }) {
  const [vote, setVote] = useState<"up" | "down">();
  const [reason, setReason] = useState<string>();
  const send = useMutation({
    mutationFn: (payload: { helpful: boolean; reason?: string }) => api.sendFeedback(jobId, payload),
  });
  return (
    <section className="card feedback">
      <h3>이 결과가 도움이 됐나요?</h3>
      <div className="vote">
        <button
          type="button"
          aria-pressed={vote === "up"}
          className={vote === "up" ? "selected" : ""}
          onClick={() => {
            setVote("up");
            setReason(undefined);
            send.mutate({ helpful: true });
          }}
        >
          <ThumbsUp size={24} aria-hidden /> 도움됨
        </button>
        <button
          type="button"
          aria-pressed={vote === "down"}
          className={vote === "down" ? "selected" : ""}
          onClick={() => {
            setVote("down");
            send.mutate({ helpful: false });
          }}
        >
          <ThumbsDown size={24} aria-hidden /> 아쉬움
        </button>
      </div>
      {vote === "down" ? (
        <div className="chips">
          {feedbackReasons.map((r) => (
            <Chip
              key={r}
              selected={reason === r}
              onClick={() => {
                setReason(r);
                send.mutate({ helpful: false, reason: r });
              }}
            >
              {r}
            </Chip>
          ))}
        </div>
      ) : null}
      {send.error ? <ErrorText>의견을 저장하지 못했어요.</ErrorText> : null}
    </section>
  );
}
