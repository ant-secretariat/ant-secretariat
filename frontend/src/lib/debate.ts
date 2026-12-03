import type { ChatAgenda } from "../components/DebateChat";
import type { Claim, DebateArgument, DebateJob, DebateResult, JobEvent } from "../types";

// 진행 이벤트가 몇 단계까지 왔는지. 아젠다끼리 병렬이라 가장 멀리 간 이벤트를 쓴다.
const eventStep: Record<string, number> = {
  data_collected: 1,
  bull_completed: 2,
  bear_completed: 3,
  judge_completed: 4,
  verifying: 4,
  completed: 5,
};

/** DebateStepper 단계: 자료 0, 찬성 1, 반대 2, 판정 3, 완료 4(끝나면 5). */
export function debateStep(events: JobEvent[]) {
  return events.reduce((step, e) => {
    const s = e.type === "claim_completed" ? (e.payload.role === "bear" ? 2 : 1) : eventStep[e.type] ?? 0;
    return Math.max(step, s);
  }, 0);
}

// 서버 AgendaId → 화면 이름 (precheck/engine.py AGENDA_TITLES와 같은 값)
export const AGENDA_TITLES: Record<string, string> = {
  valuation: "실적 및 밸류에이션",
  macro: "산업 및 매크로 환경",
  risk: "리스크 요인",
  growth: "성장 동력",
  shareholder_return: "주주환원",
  flow: "수급·투자자 동향",
};

/** 진행 중: claim_completed 이벤트를 아젠다별 대화로 모은다. */
export function eventsToChat(events: JobEvent[]): ChatAgenda[] {
  const byId = new Map<string, ChatAgenda>();
  for (const e of events) {
    if (e.type !== "claim_completed") continue;
    const id = String(e.payload.agenda_id);
    const role = e.payload.role === "bear" ? "bear" : "bull";
    const agenda = byId.get(id) ?? { id, title: AGENDA_TITLES[id] ?? id, bull: { arguments: [] }, bear: { arguments: [] } };
    agenda[role]!.arguments!.push({ content: (e.payload.claim as Claim).text });
    byId.set(id, agenda);
  }
  return [...byId.values()];
}

/** 결과: DebateResult v3를 대화 화면 모양으로. 근거는 첫 근거의 제목·날짜만 보여 준다. */
export function resultToChat(result: DebateResult): ChatAgenda[] {
  const evidence = new Map(result.evidence.map((e) => [e.evidence_id, e]));
  const toArg = (c: Claim): DebateArgument => {
    const ev = evidence.get(c.evidence_ids[0]);
    return { content: c.text, source_title: ev?.title, source_date: ev?.date ?? undefined };
  };
  return result.agendas.map((a) => {
    const target = a.bull.claims.find((c) => c.claim_id === a.bear.bull_claim_ref)?.text;
    const bear = a.bear.claims.map(toArg);
    if (bear[0] && target) bear[0].rebuttal_target = target;
    return { id: a.id, title: a.title, bull: { arguments: a.bull.claims.map(toArg) }, bear: { arguments: bear }, reasoning: a.verdict.reason };
  });
}

export const stepHeadline = [
  "자료를 모으고 있어요",
  "찬성 측이 근거를\n찾고 있어요",
  "반대 측이 위험 요인을\n찾고 있어요",
  "양쪽 근거를\n판정하고 있어요",
  "결과를 정리하고 있어요",
];

export const stepBanner = [
  "자료를 모으고 있어요",
  "찬성 측이 근거를 찾고 있어요",
  "반대 측이 위험 요인을 찾고 있어요",
  "양쪽 근거를 판정하고 있어요",
  "결과를 정리하고 있어요",
];

export const isRunning = (job: DebateJob) => job.status === "queued" || job.status === "running";

export function formatJobTime(iso: string) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const time = d.toLocaleTimeString("ko-KR", { hour: "numeric", minute: "2-digit" });
  const today = new Date().toDateString() === d.toDateString();
  return today ? `오늘 ${time}` : `${d.getMonth() + 1}월 ${d.getDate()}일 ${time}`;
}

export function formatDay(iso: string) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : `${d.getMonth() + 1}월 ${d.getDate()}일`;
}

/** 범위 밖 질문(추천, 매매 시점, 단기 예측)을 서버로 보내기 전에 거른다. */
const outOfScope = /(살까|팔까|사도\s*돼|팔아도\s*돼|매수|매도|추천|얼마.*(투자|넣)|(내일|다음\s*주|이번\s*주).*(오를|내릴|떨어|주가)|단타)/;
export const isOutOfScope = (text: string) => outOfScope.test(text);
