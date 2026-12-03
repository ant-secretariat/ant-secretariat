# 오류 코드, 추적, FE 화면 규칙

| 항목 | 값 |
| --- | --- |
| 상태 | 제안 (팀 리뷰 중) |
| 담당 | 태은 |
| 관련 | 계약 [`openapi.yaml`](openapi.yaml) `ReasonCode`·`NextAction`·`Job`, [오케스트레이터 기획서](../orchestrator/orchestrator-spec.md) 4.1 `REASON_POLICY`·6장 job, #153 리뷰 |

오류를 새로 만들거나 FE 오류 화면을 설계할 때 이 문서를 먼저 봅니다. 코드 하나하나의 HTTP 상태와 payload는 오케스트레이터 기획서 4.1 `REASON_POLICY` 표가 원본이고, 여기서는 다시 적지 않습니다.

## 1. 원칙: 코드는 잘게, 화면은 크게

**FE 화면은 "사용자가 다음에 할 일"이 다를 때만 나눕니다.** 원인이 달라도 사용자가 할 일이 같으면 같은 화면에 `reason.message` 문구만 다르게 보여 줍니다.

- 사용자에게 보이는 단위는 `next_action.type`입니다. FE는 사유 코드(`reason.code`)가 아니라 `next_action.type`으로 화면을 고릅니다.
- 원인을 구분하는 일은 추적(로그·`error_code`·Langfuse)이 맡습니다. 모델·데이터 개선에 쓰는 정보이고, 화면 분기는 늘리지 않습니다.
- 예: 토론 job이 Solar 장애(`LLMUnavailableError`)로 실패하든 형식 오류(`LLMOutputInvalidError`)로 실패하든 사용자가 할 일은 "다시 시도"입니다. 그래서 화면은 하나이고, 원인은 워커 로그의 예외 종류로 구분합니다(#153 리뷰).

### 1.1 새 오류를 추가할 때 확인할 것

1. **실제로 일어났나요?** MVP에서는 일어나지 않은 실패에 코드·payload·화면을 미리 만들지 않습니다. 먼저 로그로 남기고 실측합니다.
2. **사용자가 할 일이 기존과 다른가요?**
   - 같다 → 기존 `next_action`을 씁니다. 원인은 로그나 job `error_code`에만 남기고, 계약의 `ReasonCode`를 늘리지 않습니다.
   - 다르다 → 계약 `ReasonCode`·`NextAction`과 `REASON_POLICY`에 같은 PR로 추가하고, 아래 2장 표에 화면을 적습니다.
3. **실패와 "데이터 없음"을 섞지 않았나요?** 조회 실패는 `upstream_unavailable`(503)이지, `no_data`나 빈 결과가 아닙니다(코드 컨벤션 "모르는 값은 null").
4. **추적할 수 있나요?** 3장의 어디에 남는지 PR 본문에 적습니다.

## 2. FE 화면 (`next_action.type` 기준)

| `next_action.type` | 화면 | 쓰는 사유 코드 | payload |
| --- | --- | --- | --- |
| `choose_alternative_company` | 거절 안내 + 대안 종목 3개 | `uncovered_company`, `no_data` | `alternatives` |
| `rephrase_company` | 종목 다시 입력 | `company_not_found` | 없음 |
| `select_companies` | 후보 중 2개 고르기 | `too_many_companies` | `candidates`, `max_select` |
| `run_single_analysis` | 커버되는 한 종목으로 단일 분석 | `partial_coverage` | `company` |
| `choose_supported_topic` | 지원 주제 칩 | `out_of_scope_topic` | `topics` |
| `check_back_later` | 안내 문구만 | `data_collecting` | `ready_at`(선택) |
| `retry_failed_parts` | 받은 결과 + 실패한 칸만 "다시 시도" | `partial_result` | `failed_parts` |
| `view_existing_job` | 진행 중(또는 해당) 분석으로 이동 | `concurrent_job_limit`, `invalid_job_state` | `job_id` |
| `retry`, `retry_later`, `fix_input`, `login` | **공통 오류 화면** (`reason.message` + 버튼) | `upstream_unavailable`, `internal_error`, `rate_limited`, `invalid_request`, `job_not_found`, `unauthenticated` | `retry_later`만 `retry_after_seconds` (그동안 버튼 비활성) |

- 공통 오류 화면은 하나입니다. 버튼만 `next_action.type`에 따라 "다시 시도"(retry), "N분 뒤 다시"(retry_later), "처음으로"(fix_input), "로그인"(login)으로 바뀝니다.
- 사유 코드별 문구는 서버가 `reason.message`로 보냅니다. FE는 코드별 문구 표를 따로 두지 않습니다.

### 2.1 job 실패 (비동기)

토론·시뮬레이션 job이 `failed`로 끝나면 FE는 `error_code`와 상관없이 **"분석을 끝내지 못했어요 + 다시 시도"** 한 화면을 보입니다. 예외는 다시 시도해도 결과가 같은 경우 하나뿐입니다.

| job | `error_code` | 화면 |
| --- | --- | --- |
| 시뮬레이션 | `insufficient_history` | 다시 시도 버튼 없이 "이 종목은 시뮬레이션에 필요한 이력이 부족해요" (다시 시도해도 같음) |
| 그 외 모두 | 아래 3.2 표 | 공통 job 실패 화면 (다시 시도) |

## 3. 추적

### 3.1 한 요청을 끝까지 잇는 값: `trace_id`

| 위치 | 값 |
| --- | --- |
| 응답 | 봉투 `meta.trace_id`, Problem 본문 `trace_id`, 헤더 `X-Trace-Id` (모두 같은 값) |
| 로그 | 모든 로그 줄의 `trace_id` (`core/logging_setup.py`) |
| job | `agent_jobs.trace_id`. 워커가 이 값을 이어 써서 job 로그도 같은 `trace_id`예요 |
| Langfuse | 같은 `trace_id`로 만든 trace에 도구 span·job span·LLM generation이 모여요(키가 있을 때) |

사용자 문의나 FE 오류 보고에는 `trace_id`만 받으면 됩니다.

### 3.2 job `error_code`·`failed_stage` (계약 `Job.error_code`는 자유 문자열)

| `error_code` | 언제 | `failed_stage` | 원인을 더 보려면 |
| --- | --- | --- | --- |
| `timeout` | 실행 함수가 제한 시간(토론·시뮬레이션 300초)을 넘김 | `null` | Langfuse job span 길이, LLM generation 수 |
| `worker_lost` | 하트비트가 2분 끊김(워커 종료·배포). 다시 실행하지 않아요 | `null` | 워커 로그 |
| `agent_error` | 실행 함수의 예상하지 못한 예외. **LLM 장애·형식 오류도 여기예요** | `null` | 워커 로그 `job 실패: <job_id> agent_error(<예외 종류>)` |
| `evidence_unavailable` | 토론 첫 근거 조회(`get_agent_context`)가 결과 없이 실패 | `data_collected` | 도구 로그 `도구 실패: get_agent_context` |
| `compare_not_supported` | 비교 모드 연결(#127) 전 임시 | `precheck` | (#127에서 없어짐) |
| `insufficient_history` | 시뮬레이션 수익률 이력 부족 | `simulation_started` | 시뮬레이션 로그 |
| `internal_error` | 시뮬레이션이 그 밖의 오류 결과를 돌려줌. #169 이후에는 시뮬레이션 안의 데이터 조회 실패도 여기예요(계약 `SimulationFailure.error_code`에 `upstream_unavailable`이 없어서, Q3) | `simulation_started` | 시뮬레이션 로그 (조회 실패는 `message` 문구로 구분) |
| `no_handler` | 워커에 등록되지 않은 `job_type` (배포 실수) | `null` | 워커 로그 |

원인별 집계를 SQL로 해야 할 때가 오면 `agent_error`를 예외의 `AppError.code`로 나누는 것을 검토합니다(#153 리뷰). 그전에는 로그의 예외 종류로 봅니다.

### 3.3 오류가 남는 곳

| 오류 | 남는 곳 |
| --- | --- |
| Problem 4xx | 로그 info (`core/errors.py`) |
| Problem 5xx, 처리하지 못한 예외 | 로그 error. 처리하지 못한 예외는 내부 메시지를 응답에 숨기고 스택은 로그에만 |
| 관문1 거절 | `uncovered_query_log` (gate=1, 사유 코드, 가린 질문, 사용자 해시) |
| precheck 거절 | `uncovered_query_log` (주제 gate=2, 데이터 gate=3) |
| job 실패 | `agent_jobs.error_code`·`failed_stage`, `job_events`의 `failed`, 워커 로그 |
| 도구(데이터 함수) 실패 | 도구 로그(`도구 실패`·`error=`), Langfuse 도구 span(WARNING) |
| 토론 보완 검색 실패 | 로그 warning `debate gap fill failed` (job은 계속, #159) |
| 토론 검증에서 뺀 주장 | 로그 `검증 실패로 뺀 주장` (사용자 고지 없음, #78) |
| 인사이트보드 코멘트 생성·검증 실패 | 로그 (코멘트만 빈 값, 요청은 성공) |

## 4. 토론 경로의 응답 모음

토론은 거쳐 가는 관문이 많아 응답 종류가 가장 많습니다. FE는 2장 표대로 `next_action.type`만 보고 처리하면 됩니다.

### 4.1 `POST /orchestrate/debate` (확인 순서대로)

| 순서 | 단계 | 응답 | `next_action.type` |
| --- | --- | --- | --- |
| 1 | 관문1: 종목 조회 실패 | 503 `upstream_unavailable` | `retry` |
| 2 | 관문1: 3종목 이상 | 200 rejected `too_many_companies` | `select_companies` |
| 3 | 관문1: 못 찾음·모호 | 200 rejected `company_not_found` | `rephrase_company` |
| 4 | 관문1: 비교 중 한쪽만 커버 | 200 rejected `partial_coverage` | `run_single_analysis` |
| 5 | 관문1: 커버 밖·데이터 없음 | 200 rejected `uncovered_company`·`no_data` | `choose_alternative_company` |
| 6 | precheck: 지원하지 않는 주제 | 200 rejected `out_of_scope_topic` | `choose_supported_topic` |
| 7 | precheck: 데이터 상태 조회 실패 (관문1 결과에 그 종목 현황이 빠졌을 때만) | 503 `upstream_unavailable` | `retry` |
| 8 | precheck: 수집 중 | 200 rejected `data_collecting` | `check_back_later` |
| 9 | precheck: 남는 아젠다에 데이터 없음 | 200 rejected `no_data` | `choose_alternative_company` |
| 10 | 같은 요청이 진행 중 | 200 `job_started` (`reused=true`) | — |
| 11 | 하루 10회 초과 | 429 `rate_limited` | `retry_later` |
| 12 | 다른 job 진행 중 | 409 `concurrent_job_limit` | `view_existing_job` |
| 13 | 그 외 | 200 `job_started` | — |

- 대안(`alternatives`)을 못 구하면 거절 대신 503 `upstream_unavailable`입니다(4.1).
- 범위 축소(일부 아젠다 제외)는 오류가 아니라 결과 `scope.verdict="reduced"`·`excluded`로 옵니다.

### 4.2 job 진행 중 (SSE `GET /jobs/{job_id}/events`)

- `completed` → 결과 조회
- `failed` (`error_code`, `failed_stage`) → 2.1 공통 job 실패 화면

### 4.3 `POST /orchestrate/debate/{job_id}/simulate`

| 상황 | 응답 | `next_action.type` |
| --- | --- | --- |
| 토론이 비교 모드·미완료, 또는 기간(3일) 지남 | 409 `invalid_job_state` | `view_existing_job` |
| 지금 시뮬레이션할 수 없는 종목 | 200 rejected `no_data` | `choose_alternative_company` |
| 같은 토론의 시뮬레이션이 진행 중·완료 | 200 `job_started` (`reused=true`) | — |
| 다른 job 진행 중 | 409 `concurrent_job_limit` | `view_existing_job` |
| 데이터 상태 조회 실패 | 503 `upstream_unavailable` | `retry` |

## 5. 미결 사항

| # | 내용 | 상대 |
| --- | --- | --- |
| Q1 | 공통 오류 화면의 버튼 문구와 `fix_input`(없는 job) 처리 | FE (PR-11, #130) |
| Q2 | 시뮬레이션 `no_data` 거절에 대안 3개가 필요한지 (계약 정책상 필수라 지금은 채움) | 팀 |
| Q3 | 계약 `SimulationFailure.error_code`에 `upstream_unavailable`을 더할지. 더하면 1.1의 3번과 맞고 3.2 `internal_error` 줄에서 조회 실패를 뺍니다. 화면은 어느 쪽이든 2.1 공통 job 실패(다시 시도) | 팀 (#169) |
