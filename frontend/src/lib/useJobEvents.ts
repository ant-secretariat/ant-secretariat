import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { JobEvent } from "../types";

const TYPES = [
  "job_started",
  "data_collected",
  "claim_completed",
  "bull_completed",
  "bear_completed",
  "judge_completed",
  "verifying",
  "completed",
  "failed",
];

/** job 진행 이벤트(SSE). 끝나면 onEnd로 job을 다시 읽게 한다. 연결이 끊기면 브라우저가 Last-Event-ID로 다시 붙는다. */
export function useJobEvents(jobId: string, active: boolean, onEnd: () => void) {
  const [events, setEvents] = useState<JobEvent[]>([]);
  useEffect(() => {
    const url = active ? api.jobEventsUrl(jobId) : null;
    if (!url) return;
    const source = new EventSource(url);
    const on = (msg: MessageEvent) => {
      const event = JSON.parse(msg.data) as JobEvent;
      setEvents((prev) => (prev.some((e) => e.seq === event.seq) ? prev : [...prev, event]));
      if (event.type === "completed" || event.type === "failed") {
        source.close();
        onEnd();
      }
    };
    TYPES.forEach((t) => source.addEventListener(t, on));
    return () => source.close();
    // onEnd는 매 렌더 새 함수라 job이 바뀔 때만 다시 연결한다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, active]);
  return events;
}
