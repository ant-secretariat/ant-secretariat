export type Company = {
  ticker: string;
  company: string;
  sector: string;
  aliases?: string[];
};

export type InsightFeature = "price" | "macro" | "disclosure";

export type InsightBoardResult = {
  raw_data: unknown;
  llm_comment: string;
  badges: string[];
};

export type TrendReportResult = {
  ticker: string;
  company: string;
  as_of_date: string;
  cards: {
    summary?: string[];
    positive_factors?: Array<Record<string, unknown>>;
    risk_factors?: Array<Record<string, unknown>>;
    broker_differences?: Array<Record<string, unknown>>;
    target_price_trend?: Record<string, unknown>;
    news_issue_cards?: Array<Record<string, unknown>>;
    macro_comment?: string;
    [key: string]: unknown;
  };
  evidence: Array<Record<string, unknown>>;
  data_status: Record<string, unknown>;
};

export type JobStatus = "queued" | "running" | "completed" | "failed";

export type DebateJob = {
  job_id: string;
  user_id: string;
  job_type: "debate" | "simulation";
  ticker: string;
  company: string;
  sector: string;
  status: JobStatus;
  debate_job_id: string | null;
  data_as_of: string | null;
  simulation_ready: boolean | null;
  error_code: string | null;
  failed_stage: string | null;
  created_at: string;
  updated_at: string;
};

export type NextAction = { type: string; label?: string; payload?: Record<string, unknown> | null };
export type Reason = { code: string; message: string; next_action: NextAction | null };

export type JobStartedEnvelope = {
  status: "job_started";
  job: { job_id: string; reused: boolean };
};
export type RejectedEnvelope = { status: "rejected"; reason: Reason };

export type JobEvent = { seq: number; type: string; payload: Record<string, unknown> };

export type Claim = {
  claim_id: string;
  text: string;
  claim_type: string;
  evidence_ids: string[];
};

export type Evidence = {
  evidence_id: string;
  chunk_id?: string;
  document_type?: string;
  title: string;
  source?: string;
  author_org?: string | null;
  date: string | null;
  url?: string | null;
  content_preview?: string;
};

export type AgendaResult = {
  id: string;
  title: string;
  bull: { claims: Claim[]; confidence: string | null };
  bear: { bull_claim_ref: string | null; agreed_points: string[]; claims: Claim[]; confidence: string | null };
  verdict: { winner: string; reason: string; score: { bull: number; bear: number } | null };
  rebuttal_round?: number;
};

export type OverallVerdict = {
  stance: string;
  confidence: number | null;
  bull_score: number | null;
  bear_score: number | null;
  final_brief: string;
  caution: string | null;
  points_to_check: string[];
};

export type DebateResult = {
  meta: {
    data_as_of: string | null;
    generated_at: string;
    mode: string;
    company?: string;
    ticker?: string;
    data_richness?: string;
  };
  agendas: AgendaResult[];
  evidence: Evidence[];
  judge: { overall_verdict: OverallVerdict };
};

// 화면 표시용 근거 한 줄(DebateChat)
export type DebateArgument = {
  title?: string;
  content?: string;
  source?: string;
  source_title?: string;
  source_date?: string;
  confidence?: number;
  rebuttal_target?: string;
  relation_evidence?: Array<{ title: string; body: string }>;
};

export type PercentilePath = {
  p5?: number[];
  p25?: number[];
  p50?: number[];
  p75?: number[];
  p95?: number[];
  [key: string]: number[] | undefined;
};

export type SimulationResult = {
  ticker: string;
  current_price: number;
  summary: {
    median_return_pct: number;
    expected_volatility_annualized: number;
    var95_pct: number;
    prob_loss_10pct: number;
  };
  quantiles: Record<"p5" | "p25" | "p50" | "p75" | "p95", number>;
  fan_chart: PercentilePath;
  data_as_of: string | null;
};

export type SimulationFailure = { ticker: string; error_code: string; message: string };

export type SimulationRead = {
  job_id: string;
  simulation_job_id: string | null;
  status: JobStatus | null;
  simulation_result: SimulationResult | SimulationFailure | null;
};

export type UserContext = {
  user_id: string;
  risk_profile: string;
  investment_goal: string;
  investment_amount_range: string;
  investment_experience: string;
  interest_sectors: string[];
  onboarding_done: boolean;
};

export type TrendFeed = {
  cards: Record<string, { title: string; meta: string }>;
  changes: Array<{ ticker: string; company: string; text: string }>;
};
