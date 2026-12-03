// 화면 점검 전용 예시 데이터. 실제 수치나 실제 증권사 의견이 아니다.
import type {
  Company,
  DebateJob,
  DebateResult,
  InsightBoardResult,
  JobStartedEnvelope,
  RejectedEnvelope,
  SimulationRead,
  TrendFeed,
  TrendReportResult,
  UserContext,
} from "../types";

const companies: Company[] = [
  { ticker: "000660", company: "SK하이닉스", sector: "메모리_HBM" },
  { ticker: "005930", company: "삼성전자", sector: "메모리_HBM" },
  { ticker: "035420", company: "NAVER", sector: "인터넷_플랫폼" },
  { ticker: "035720", company: "카카오", sector: "인터넷_플랫폼" },
  { ticker: "097950", company: "CJ제일제당", sector: "음식료" },
];

const path = (start: number, end: number, n = 31) =>
  Array.from({ length: n }, (_, i) => start + ((end - start) * i) / (n - 1));

const claim = (claim_id: string, text: string, evidence_ids: string[]) => ({ claim_id, text, claim_type: "fact", evidence_ids });

const debateResult: DebateResult = {
  meta: { data_as_of: "2026-11-05", generated_at: "2026-11-05T09:00:00+09:00", mode: "single", company: "삼성전자", ticker: "005930" },
  evidence: [
    { evidence_id: "S1", title: "A증권 리포트", date: "2026-11-04" },
    { evidence_id: "S2", title: "B증권 리포트", date: "2026-11-02" },
    { evidence_id: "S3", title: "C증권 리포트", date: "2026-11-01" },
  ],
  judge: {
    overall_verdict: {
      stance: "neutral",
      confidence: null,
      bull_score: 6,
      bear_score: 6,
      final_brief: "양쪽 근거가 비슷해요. 회복 속도를 더 확인해 보세요. 메모리 가격 회복은 양쪽 모두 인정해요.",
      caution: null,
      points_to_check: ["다음 분기 메모리 가격 흐름", "환율이 실적에 주는 영향"],
    },
  },
  agendas: [
    {
      id: "macro",
      title: "산업 및 매크로 환경",
      bull: {
        confidence: null,
        claims: [
          claim("macro-B1", "원화 약세 구간에서 영업이익이 늘어난 사례가 많아요.", ["S1"]),
          claim("macro-B2", "가격과 환율이 함께 움직인 분기에 이익 개선 폭이 컸어요.", ["S2"]),
        ],
      },
      bear: {
        confidence: null,
        bull_claim_ref: "macro-B1",
        agreed_points: [],
        claims: [claim("macro-R1", "수입 장비와 소재 비용도 함께 오르는 구간이에요.", ["S2"])],
      },
      verdict: { winner: "neutral", reason: "영향의 크기를 단정하기 어려워요. 환율과 원가를 함께 봐야 해요.", score: { bull: 3, bear: 3 } },
    },
    {
      id: "risk",
      title: "리스크 요인",
      bull: { confidence: null, claims: [claim("risk-B1", "고객사 재고가 낮아졌다는 자료가 늘고 있어요.", ["S3"])] },
      bear: {
        confidence: null,
        bull_claim_ref: "risk-B1",
        agreed_points: [],
        claims: [claim("risk-R1", "완성품 수요가 약하면 메모리 회복도 늦어질 수 있어요.", ["S1"])],
      },
      verdict: { winner: "neutral", reason: "단기 수요 지표가 더 필요해요.", score: { bull: 3, bear: 3 } },
    },
  ],
};

const job = (over: Partial<DebateJob>): DebateJob => ({
  job_id: "mock-done",
  user_id: "mock",
  job_type: "debate",
  ticker: "005930",
  company: "삼성전자",
  sector: "메모리_HBM",
  status: "completed",
  debate_job_id: null,
  data_as_of: "2026-11-05",
  simulation_ready: true,
  error_code: null,
  failed_stage: null,
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  ...over,
});

const fan = { p5: path(100, 86), p25: path(100, 94), p50: path(100, 101), p75: path(100, 108), p95: path(100, 117) };
const simulation: SimulationRead["simulation_result"] = {
  ticker: "005930",
  current_price: 100,
  summary: { median_return_pct: 1, expected_volatility_annualized: 0.3, var95_pct: -14, prob_loss_10pct: 0.12 },
  quantiles: { p5: 86, p25: 94, p50: 101, p75: 108, p95: 117 },
  fan_chart: fan,
  data_as_of: "2026-11-05",
};
// 시뮬레이션 job: 버튼을 누른 뒤 약 3초 계산한다
const simStarted: Record<string, number> = {};

const running = job({ job_id: "mock-running", status: "running", created_at: new Date(Date.now() - 72_000).toISOString() });

let liveStart = 0;
let liveCompany = "삼성전자";
/** 화면 점검용: 시작 후 약 10초 뒤 완료된다. mock에는 진행 이벤트(SSE)가 없다. */
function liveJob(): DebateJob {
  liveStart ||= Date.now();
  const base = { company: liveCompany, created_at: new Date(liveStart).toISOString(), job_id: "mock-running" };
  return job(Date.now() - liveStart >= 10_000 ? base : { ...base, status: "running" });
}

const jobs: DebateJob[] = [
  running,
  job({ job_id: "mock-done", company: "SK하이닉스", ticker: "000660", created_at: "2026-11-04T21:15:00+09:00" }),
  job({ job_id: "mock-nosim", company: "NAVER", ticker: "035420", simulation_ready: false, created_at: "2026-11-03T19:02:00+09:00" }),
  job({ job_id: "mock-failed", company: "카카오", ticker: "035720", status: "failed", error_code: "llm_unavailable", created_at: "2026-11-01T08:30:00+09:00" }),
];

const report: TrendReportResult = {
  ticker: "005930",
  company: "삼성전자",
  as_of_date: "2026-11-05",
  data_status: {},
  evidence: [
    { evidence_id: "S1", title: "메모리 업황 점검", author_org: "A증권", date: "2026-11-04", content: "메모리 가격은 재고 조정을 거치며 회복 구간에 들어섰다는 판단입니다.", url: "https://example.com/a" },
    { evidence_id: "S2", title: "반도체 4분기 전망", author_org: "B증권", date: "2026-11-02", content: "회복 시점은 고객사 재고 소진 속도에 달려 있다고 봅니다." },
    { evidence_id: "S3", title: "메모리 수요 점검", author_org: "C증권", date: "2026-11-01", content: "고대역폭 메모리 주문이 늘고 있습니다." },
  ],
  cards: {
    summary: ["증권사들은 메모리 가격 회복을 공통으로 보고 있어요. 다만 회복 속도는 의견이 갈려요. [S1, S2]"],
    positive_factors: [{ title: "주문 증가", description: "고대역폭 메모리 주문이 늘고 있다는 분석이 많아요. [S3]", evidence: ["S3"] }],
    risk_factors: [{ title: "수요", description: "스마트폰 수요가 예상보다 약하면 회복이 늦어질 수 있어요. [S2]", evidence: ["S2"] }],
    broker_differences: [{ broker: "A증권", view: "내년 상반기 회복을 전망해요." }, { broker: "B증권", view: "하반기 회복을 전망해요." }],
    target_price_trend: { comment: "최근 3개월 동안 리포트 4건 중 3건이 목표주가를 올렸어요.", series: [10, 12, 16, 19] },
    news_issue_cards: [{ title: "투자", description: "신규 공장 투자 계획이 여러 매체에 보도됐어요. [S1]", evidence: ["S1"] }],
  },
};

let saved = false;
const wait = <T,>(value: T) => new Promise<T>((resolve) => setTimeout(() => resolve(value), 60));

export const mockApi = {
  health: () => wait({ status: "ok" }),
  companies: () => wait(companies),
  createUser: (userId: string) => wait({ user_id: userId, created: true }),
  resetUser: (userId: string) => (saved = false, wait)({ user_id: userId, deleted_jobs: jobs.length, deleted_user: true }),
  saveOnboarding: (_payload: Record<string, unknown>): Promise<Record<string, unknown>> => {
    saved = true;
    return wait({ risk_profile: "moderate" });
  },
  userContext: (userId: string): Promise<UserContext> =>
    wait({
      user_id: userId,
      risk_profile: "moderate",
      investment_goal: "mid_term",
      investment_amount_range: "",
      investment_experience: "beginner",
      interest_sectors: ["메모리_HBM", "인터넷_플랫폼"],
      onboarding_done: userId === "mock" || saved, // 새 사용자는 온보딩부터 시작한다.
    }),
  insightBoard: (payload: { companies: string[] }): Promise<InsightBoardResult> =>
    wait(
      payload.companies[0] === "NAVER"
        ? { raw_data: null, badges: ["-0.8%", "공시 2건"], llm_comment: "오늘 새 공시가 올라왔어요. 내용을 먼저 확인해 보세요." }
        : { raw_data: null, badges: ["+1.2%", "공시 1건", "환율 변동"], llm_comment: "실적 발표 전후로 가격 움직임이 커졌어요." },
    ),
  trendReport: (payload: { company: string }) =>
    wait(payload.company === "카카오" ? { ...report, company: "카카오", cards: {}, evidence: [] } : { ...report, company: payload.company }),
  startDebate: (payload: { company: string }): Promise<JobStartedEnvelope | RejectedEnvelope> => {
    if (payload.company === "카카오") {
      return wait({
        status: "rejected",
        reason: {
          code: "data_collecting",
          message: "아직 자료를 모으는 중이에요",
          next_action: { type: "check_back_later" },
        },
      });
    }
    liveStart = Date.now();
    liveCompany = payload.company;
    return wait({ status: "job_started", job: { job_id: "mock-running", reused: false } });
  },
  debateJob: (jobId: string) => {
    if (jobId === "mock-running") return wait(liveJob());
    const found = jobs.find((j) => j.job_id === jobId);
    return found ? wait(found) : Promise.reject(new Error("not found"));
  },
  debateResult: (_jobId: string) => wait(debateResult),
  simulate: (jobId: string): Promise<JobStartedEnvelope | RejectedEnvelope> => {
    simStarted[jobId] = Date.now();
    return wait({ status: "job_started", job: { job_id: `${jobId}-sim`, reused: false } });
  },
  simulation: (jobId: string): Promise<SimulationRead> => {
    const at = simStarted[jobId];
    if (!at) return wait({ job_id: jobId, simulation_job_id: null, status: null, simulation_result: null });
    const done = Date.now() - at >= 3000;
    return wait({
      job_id: jobId,
      simulation_job_id: `${jobId}-sim`,
      status: done ? "completed" : "running",
      simulation_result: done ? simulation : null,
    });
  },
  jobEventsUrl: (_jobId: string): string | null => null,
  userJobs: (_userId: string) => wait(jobs),
  sendFeedback: (_jobId: string, _payload: { helpful: boolean; reason?: string }): Promise<Record<string, unknown>> => wait({}),
  trendFeed: (_userId: string): Promise<TrendFeed> =>
    wait({
      cards: {
        "000660": { title: "HBM 공급 소식을 정리했어요", meta: "11월 5일 기준, 근거 8건" },
        "035420": { title: "광고 실적 전망이 달라졌어요", meta: "11월 5일 기준, 근거 5건" },
      },
      changes: [
        { ticker: "005930", company: "삼성전자", text: "오늘 새 리포트 2건이 나왔어요." },
        { ticker: "000660", company: "SK하이닉스", text: "증권사 1곳이 목표주가를 바꿨어요." },
        { ticker: "035420", company: "NAVER", text: "증권사마다 보는 시각차가 커요." },
      ],
    }),
};
