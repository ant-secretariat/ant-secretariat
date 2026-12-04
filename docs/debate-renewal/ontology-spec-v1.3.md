# 개미비서단 온톨로지 프로덕트 기획서

에이전트가 지식을 검색하는 것이 아니라, 지도를 따라 추론하게 만드는 의미 계층 설계. 투자 도메인 특화 지식 그래프.

| 항목 | 내용 |
| --- | --- |
| 담당자 | 이유민 |
| 버전 | v1.3 |
| 작성일 | 2026-10-21 (v1.3 2026-12-03) |
| 상태 | ✅ 1차 기획 확정 + 멀티에이전트 설계 반영 |
| 연계 | Agent F 기획서 v3.0 · 멀티에이전트 설계 최종본(10/14) |
| 구현 담당 | 태은 (저장소·탐색) |

> **v1.2 → v1.3 변경** — 경쟁사 표현 방식 확정(#142, Q3 종결). 별도 `COMPETITOR` 노드를 없애고 종목 노드끼리 `COMPETES_WITH`로 잇는다. 종목 노드에 KRX KIND 업종·주요제품을 더하고, 경쟁 관계에는 겹침 정도(3단계)·겹치는 제품·근거·출처·검수 여부·자동 점수를 두고, 기각한 쌍은 `status: rejected`로 남긴다. 해외 경쟁사는 MVP에서 넣지 않는다.

> **v1.1 → v1.2 변경** — ① 저장소를 Phase A부터 Supabase `ontology_nodes`·`ontology_edges` 원본 + 서버 시작 시 메모리 로드로 변경 · ② 레지스트리 도구로 노출, 기능 플래그 이름·단계 정리 · ③ `SENSITIVE_TO` weight에 `source`·추정 기간·기준일 기록, 실제 계수 전까지 placeholder로 두고 플래그 꺼둠 · ④ ISSUE 노드에 근거 청크 ID·유효 기간 필수, 자동화 역할 분담 확정 · ⑤ `get_reasoning_path`의 `stance` 인자 제거 · ⑥ Judge의 성향별 채점 가중 삭제 — 성향은 `points_to_check`·`caution`에만 · ⑦ Neo4j 전환 조건을 팀 합의안으로 정렬 · ⑧ 로드맵 날짜 제거(팀 협의 후 재확정)

## 목차

1. [온톨로지 포지셔닝](#01-온톨로지-포지셔닝)
2. [전체 아키텍처](#02-전체-아키텍처)
3. [노드 설계](#03-노드-설계)
4. [엣지 설계](#04-엣지-설계)
5. [실행 계층 설계](#05-실행-계층-설계)
6. [아젠다 연동 설계](#06-아젠다-연동-설계)
7. [온톨로지 평가 체계](#07-온톨로지-평가-체계)
8. [구현 로드맵](#08-구현-로드맵)
9. [미결 사항](#09-미결-사항)

## 01. 온톨로지 포지셔닝

*왜 온톨로지인가 — RAG의 한계를 넘어 관계 기반 추론으로*

> **"온톨로지는 검색이 아니라 실행이어야 합니다"** — 에이전트가 지식 그래프를 탐색해 인과 체인을 구성하고, 그 경로 자체가 논거가 된다. 하네스(프롬프트 골격 + 도메인 컨텍스트 + 골든셋)는 도메인의 자산이 아니라 플랫폼의 자산이다.

### 핵심 원칙

- **기존 방식**: RAG 검색 → 관련 청크 반환 → LLM이 알아서 추론. "기준금리가 삼성전자에 미치는 영향"을 직접 언급한 청크가 없으면 답 못 함.
- **온톨로지 방식**: 사전 정의된 노드·엣지를 따라 **기준금리 → 반도체 섹터 멀티플 압축 → 삼성전자 밸류에이션 하락** 경로를 구성. 청크가 없어도 관계에서 논거의 뼈대를 만든다.
- **핵심 차이**: RAG는 **"이미 쓰여진 것"**을 찾는다. 온톨로지는 **"관계에서 새로운 논거"**를 만든다.

### 설계 방향

| 구분 | 내용 | 이유 |
| --- | --- | --- |
| 채택 | 온톨로지 = 실행 — 에이전트가 지도를 따라 논거 구성 | RAG 단독으로는 관계 기반 추론 불가 |
| 채택 | 골든셋 자가 검증 + 켬/끔 비교 | 쓰는 양이 아니라 효과로 평가 |
| 채택 | 하네스 구조 (프롬프트 골격 + 도메인 컨텍스트) | precheck 아젠다 사전과 같은 `AgendaId` 체계 공유 |
| 제외 | Text-to-SQL (정형 DW 쿼리) | 수치는 시맨틱 레이어 `get_metric`이 단일 정의로 계산 |
| 제외 | 별도 그래프 DB 상시 운영 | T1 100종목·깊이 2 규모에서 이득이 작고 동기화 비용이 큼 (08) |
| 차별점 | 투자 도메인 관계 추론 | 금리·환율 → 섹터 밸류에이션 경로. 금융 인과 체인 특화 |
| 차별점 | 아젠다 연동 온톨로지 | 탐색 경로가 아젠다별로 정의되어 Bull/Bear 논거 구성에 직결 |
| 차별점 | 사실 층 / 판단 층 분리 | 탐색 결과는 성향과 무관하게 동일. 성향은 Judge의 `points_to_check`·`caution` 강조에만 반영 |

## 02. 전체 아키텍처

*온톨로지는 도구 레지스트리 뒤의 "관계 사전"으로 연결됨. 에이전트는 직접 import하지 않음.*

| 단계 | 하는 일 | 설명 |
| --- | --- | --- |
| 입력 | 사용자 질의 → EntityResolution → PrecheckResult | precheck 키워드 사전과 온톨로지 아젠다 경로가 같은 `AgendaId`를 씀 |
| FLAG | 기능 플래그 확인 | 관계 종류 × 에이전트 단위. 꺼져 있으면 호출하지 않음(기본값) |
| ONTO-A | 컨텍스트 주입 (Phase A) | `get_ontology_context(ticker, agenda_id)` — 토론 job에서 아젠다별 1회 호출, 그래프 상태에 캐시 |
| BULL·BEAR | 같은 컨텍스트를 공유 | 입장별 필터링 없음. Bull은 강세 쪽, Bear는 약세 쪽 해석을 하도록 프롬프트로 역할만 구분 |
| ONTO-B | 추론 경로 생성 (Phase B) | `get_reasoning_path(ticker, agenda_id)` — 방향(positive/negative)이 붙은 경로 전체를 반환하고, 어떤 경로를 논거로 쓸지는 Bull·Bear가 선택 |
| JUDGE | 경로 일치 확인 | Claim이 인용한 경로가 실제 엣지와 맞는지, 근거 앵커가 있는지 확인. 성향으로 채점을 바꾸지 않음 |
| 검증 | 관계 정확도·추론 체인 평가 + 켬/끔 비교 | 07 참고 |

### 레이어 구조

| 레이어 | 역할 | 구현체 | 담당 |
| --- | --- | --- | --- |
| **스키마** | 노드·엣지 타입과 관계 규칙 | 이 기획서 | 유민 설계 |
| **저장** | 노드·엣지 원본 | Supabase `ontology_nodes`·`ontology_edges` (Phase A부터) | 태은 구현 · 수경 데이터 연동 |
| **탐색** | 컨텍스트·경로 계산 | 서버 시작 시 메모리 로드 → Phase A dict 순회, Phase B networkx | 태은 구현 |
| **노출** | 에이전트 호출 창구 | 도구 레지스트리 `ToolSpec` (인자 검증·권한·Langfuse span) | 태은 |
| **주입** | 탐색 결과 → 프롬프트 형식 | `OntologyContext` 타입 | 유민 정의 |

## 03. 노드 설계

*4가지 노드 타입(v1.3에서 COMPETITOR를 없애고 종목 간 관계로 바꿈). 노드에는 잘 바뀌지 않는 속성만 저장함.*

| 노드 | 이름 | 속성 |
| --- | --- | --- |
| COMPANY | 종목 노드 | `ticker` · `name` · `sector_id` · `tier` · `kind_industry` · `main_products` |
| SECTOR | 섹터 노드 | `sector_id` · `name` · `cycle_type` · `rate_sensitivity` · `fx_sensitivity` |
| MACRO | 매크로 지표 노드 | `indicator_id` · `name` · `category` · `unit` · `source` |
| ISSUE | 이슈 노드 | `issue_id` · `name` · `polarity` · `agenda_ids` · `evidence_chunk_ids` · `valid_from` · `valid_to` · `origin` |

### 노드 속성 상세

| 노드 | 속성 | 값 예시 | 출처 |
| --- | --- | --- | --- |
| COMPANY | `tier` | T1 / T0 / T2 | 데이터 에이전트 (`resolve_company`) |
| COMPANY | `kind_industry` · `main_products` | 반도체 제조업 / 메모리 반도체 … | KRX KIND 상장법인목록 (전 종목). 경쟁 관계 후보를 뽑는 재료(v1.3) |
| COMPANY | — | PER·PBR·ROE·부채비율처럼 매일 바뀌는 지표는 저장하지 않음 → 주입 시점에 `get_metric(ticker, metric_id, as_of)`로 조회하고 기준일을 함께 표기 | |
| SECTOR | `rate_sensitivity` · `fx_sensitivity` | high / medium / low | 섹터 회귀 계수 기반 등급 (계수 확정 전 placeholder) |
| SECTOR | `cycle_type` | cyclical / defensive / growth | 도메인 분류 (유민) |
| MACRO | `category` | rate / fx / commodity / market | ECOS · KIS · pykrx |
| ISSUE | `polarity` · `agenda_ids` | positive·negative·neutral / `[AgendaId.growth, AgendaId.risk]` | 유민 라벨링 |
| ISSUE | `evidence_chunk_ids` · `valid_from`/`valid_to` | 근거 뉴스 청크 ID, 유효 기간 | 필수. 근거·기간 없는 이슈는 적재하지 않음 |
| ISSUE | `origin` | manual / tagged | Phase A는 manual, 자동화 후 tagged |

## 04. 엣지 설계

*관계 유형 7종 — 방향성 있는 경로의 기반*

| From | 관계 | To | 속성 | 쓰임 |
| --- | --- | --- | --- | --- |
| COMPANY | `BELONGS_TO` | SECTOR | 단방향 | 종목이 속한 섹터. 섹터 특성을 종목에 상속. |
| SECTOR / COMPANY | `SENSITIVE_TO` | MACRO | weight −1.0 – +1.0 · source · window · as_of | 상관 기반 민감도(일별 수익률과 코스피·환율·국채금리의 단순회귀 표준화 계수). 인과로 표현하지 않음. 실제 계수 전까지 `source="placeholder"`. |
| ISSUE | `BENEFITS` | COMPANY / SECTOR | strength low·mid·high | 이슈 발생 시 수혜 종목·섹터. |
| ISSUE | `HURTS` | COMPANY / SECTOR | strength low·mid·high | 이슈 발생 시 타격 종목·섹터. |
| COMPANY | `COMPETES_WITH` | COMPANY | 양방향 · overlap 높음·중간·낮음 | 경쟁 관계(v1.3). 아래 설명 |
| MACRO | `IMPACTS` | MACRO | direction | 매크로 지표 간 관계. 예: 기준금리 → 원/달러 환율. |
| COMPANY | `EXPOSED_TO` | ISSUE | exposure 0–1 | 종목이 특정 이슈에 노출된 정도. |

**`COMPETES_WITH` (v1.3)** — 종목코드가 작은 쪽 → 큰 쪽 한 방향으로 저장하고 조회할 때 양쪽으로 본다.

- 속성: `overlap`(3단계), `overlap_products`, `evidence_ids`(시드 엣지 공통 근거 필드), `source`(human·data), `reviewed`, `product_similarity`(자동 후보 점수, 0–1. 사람·자동 판정 모두 싣고 노출·판정에는 쓰지 않음), `status`
- 검수에서 `reject`로 판정한 쌍은 지우지 않고 `status: rejected`로 남긴다(SENSITIVE_TO 기각과 같은 방식).
- 지금은 T1끼리만 잇고, 노출은 사람이 확인한 관계만(노출 기준 ADR 전, ADR 0008).

### 엣지 데이터 예시 (삼성전자, 수치는 형식 예시)

| From | 관계 | To | 속성 |
| --- | --- | --- | --- |
| `005930` | BELONGS_TO | `semiconductor` | — |
| `semiconductor` | SENSITIVE_TO | `ktb_rate` | weight −0.6 · source placeholder |
| `005930` | SENSITIVE_TO | `usd_krw` | weight +0.42 · source regression · window·as_of 기록 |
| `hbm_growth` | BENEFITS | `005930` | strength high |
| `china_regulation` | HURTS | `005930` | strength mid |
| `005930` | COMPETES_WITH | `000660` | overlap 높음 · overlap_products D램·낸드·HBM · reviewed |
| `bok_rate` | IMPACTS | `usd_krw` | direction positive |

## 05. 실행 계층 설계

*A: 컨텍스트 주입 → B: 추론 경로. 두 함수 모두 레지스트리 도구로 노출되고 성향·입장 인자가 없음.*

```python
# Phase A — 컨텍스트 주입
def get_ontology_context(
    ticker: str,
    agenda_id: AgendaId,     # 공용 열거형 import, 문자열 하드코딩 금지
    depth: int = 2,
) -> OntologyContext

class OntologyContext(BaseModel):
    ticker: str
    agenda_id: AgendaId
    key_relations: list[Relation]          # 엣지 + source(placeholder/regression/manual)
    macro_exposures: list[MacroExposure]   # 상관 기반 민감도 + window·as_of
    related_issues: list[IssueRef]         # 유효 기간 안의 이슈만, evidence_chunk_ids 포함
    competitors: list[CompetitorRef]       # COMPETES_WITH로 이어진 종목(양방향 조회, active·reviewed만). v1.3
    path_summary: str                      # 프롬프트 앞단 한 줄 요약
    graph_version: str                     # 평가 재현성

# Phase B — 추론 경로
def get_reasoning_path(ticker: str, agenda_id: AgendaId) -> list[ReasoningPath]

class ReasoningPath(BaseModel):
    steps: list[PathStep]
    direction: Literal["positive", "negative", "mixed"]   # Bull·Bear가 이걸 보고 선택
    chain_summary: str                     # "금리 상승 → 멀티플 압축 → PER 하락"
    evidence_anchors: list[str]            # 단계별 근거 chunk_id
    evidence_coverage: float               # 근거 있는 단계 ÷ 전체 단계

class CompetitorRef(BaseModel):            # v1.3: 별도 노드가 아니라 COMPANY 노드 + COMPETES_WITH 엣지 속성
    ticker: str; name: str
    overlap: str                           # 높음·중간·낮음 3단계 (#142)
    overlap_products: list[str]
    evidence_ids: list[str]

class PathStep(BaseModel):
    from_node: str; relation: str; to_node: str
    weight: float | None                    # 상관 기반 민감도
    direction: Literal["positive", "negative", "neutral"]
```

> **v1.2 변경:** `get_reasoning_path`에서 `stance` 인자를 뺌. 입장별로 다른 경로를 계산하면 Bull과 Bear가 서로 다른 사실 위에서 토론하게 되어 "탐색 결과 공유·입장별 필터링 없음" 원칙과 충돌함. 방향 라벨이 붙은 경로 전체를 같이 받고 선택만 각자 함.

### risk_profile 적용 범위

| 레이어 | 성향 영향 | 설명 |
| --- | --- | --- |
| 사실 층<br>`get_ontology_context` · `get_reasoning_path` | 없음 | 같은 결과를 Bull·Bear·Judge가 공유. 경로 억제·입장 필터링 없음 |
| 판정<br>Judge `verdict` · `stance` · `score` | 없음 | 성향으로 채점 가중을 주면 사실 불변성 지표(≥95%)와 충돌하므로 v1.1의 "성향별 경로 가중"은 삭제 |
| 판단 층<br>Judge `points_to_check` · `caution` | 강조 순서·표현 | 예: 안정추구형은 경로상의 하방 요인을 먼저 짚음. 적합/부적합 label은 노출하지 않음 |

## 06. 아젠다 연동 설계

*`AgendaId`별로 탐색할 노드·엣지가 다름. 같은 결과를 Bull·Bear가 함께 사용.*

| 아젠다 | 이름 | 탐색 경로 | 쓰임 |
| --- | --- | --- | --- |
| `valuation` | 실적 및 밸류에이션 | COMPANY → SECTOR → MACRO(금리) [SENSITIVE_TO] | 현재 지표는 `get_metric`, 금리 민감도는 그래프. 저평가 근거와 멀티플 압축 위험을 같은 사실에서 각자 해석. |
| `macro` | 산업 및 매크로 환경 | MACRO → [IMPACTS] → MACRO → [SENSITIVE_TO] → SECTOR → COMPANY | 금리 → 환율 → 수출 기업 수익 경로. 시뮬레이션은 토론 결과의 `macro` 아젠다를 `job_id`로 조회함. |
| `risk` | 리스크 요인 | COMPANY → [EXPOSED_TO] → ISSUE(polarity=negative) + COMPETES_WITH | 노출된 부정 이슈와 경쟁 위협. |
| `growth` | 성장 동력 | ISSUE(polarity=positive, agenda_ids∋growth) → [BENEFITS] → COMPANY | 수혜 이슈와 종목의 연결 강도. |
| `shareholder_return` | 주주환원 | COMPANY + MACRO(금리) | 부채비율·ROE는 `get_metric`으로 조회하고 금리 환경과 묶어 배당 여력 판단. |
| `flow` | 수급·투자자 동향 | 재확인 중 | `investor_flow_daily` 확보 여부에 따라 활성화. 활성화되면 수급은 시점 데이터라 노드가 아니라 `get_metric`으로 조회. |

## 07. 온톨로지 평가 체계

*많이 넣고 많이 쓰는지가 아니라, 켰을 때 토론이 실제로 나아지는지로 평가.*

### 기능 플래그

| 단계 | 동작 | 넘어가는 조건 |
| --- | --- | --- |
| **off** 기본값 | 호출하지 않음 | 해당 관계의 데이터 준비 완료(placeholder 아님) |
| **shadow** | 호출·로그만, 프롬프트에 주입하지 않음 | 관계 정확도셋 통과, 지연·비용 증가 허용 범위 |
| **on** | 프롬프트에 주입 | 토론 루브릭셋 관계 질문 하위셋에서 켬/끔 블라인드 비교로 개선 확인 |

단위는 관계 종류 × 에이전트 (예: 토론 에이전트의 `SENSITIVE_TO`만 on). 설정은 코드의 플래그 테이블 한 곳에서 관리.

### 평가셋

| 평가셋 | 내용 | 지표 | 목표 |
| --- | --- | --- | --- |
| 관계 정확도셋 | 정답 엣지 vs 탐색된 엣지. 예: 삼성전자–금리 관계 방향 | 엣지 방향 정확도 | ≥ 90% |
| 추론 체인셋 | 정답 인과 체인 vs 생성된 체인 (Phase B) | 체인 단계 일치율 | ≥ 70% |
| 켬/끔 비교 | 토론 루브릭셋의 관계 질문 하위셋, 같은 질문·근거로 블라인드 채점 | 루브릭 점수 차이 · 비용·지연 증가 | 개선 확인 시에만 on |

### 품질 지표

| 지표 | 정의 | 목표 |
| --- | --- | --- |
| 노드 커버리지 | T1 종목 중 COMPANY 노드가 있는 비율 | Phase A 시작 시 100% |
| placeholder 비율 | `SENSITIVE_TO` 중 `source="placeholder"` 비율 | 0%가 되어야 플래그 검토 시작 |
| evidence_coverage | 경로 단계 중 근거 앵커가 붙은 비율 (Phase B) | 측정 후 기준값 설정 |

> **삭제 유지:** 경로 포함률·context 활용률·노드당 엣지 수는 많이 쓸수록 점수가 오르는 지표라 사용하지 않음.

## 08. 구현 로드맵

*단계만 확정, 날짜는 팀 협의 후 재확정.*

| 단계 | 내용 | 담당 |
| --- | --- | --- |
| **Phase 1** 기획 | **스키마·인터페이스 확정 ✅** — 노드·엣지 타입, `OntologyContext`·`ReasoningPath` 계약, 저장 구조, 플래그 단계 확정. 대상은 T1 전체. | 유민: 설계 · 태은: 구현 계획 |
| **Phase A** MVP | **컨텍스트 주입 — 플래그 off 상태로 구축** — Supabase `ontology_nodes`·`ontology_edges` 생성 → 서버 시작 시 메모리 로드 → dict 순회로 `get_ontology_context` 구현 → 레지스트리 등록. weight는 placeholder로 적재 후 수경 회귀 계수로 교체. ISSUE 시드 20–30개 수동 정의(근거 청크 ID·유효 기간 필수). | 태은: 저장·탐색 · 수경: 계수·데이터 · 유민: ISSUE 시드·주입 형식 |
| **Phase B** 고도화 | **추론 경로 + 효과 검증** — networkx로 `get_reasoning_path` 구현, `ReasoningPath` → Claim `evidence_anchors` 연결, 추론 체인셋 평가, shadow → 켬/끔 비교 → on 판단.<br>Neo4j는 탐색 깊이 4 이상·그래프 알고리즘 필요 / 노드 수십만 개 / 관계 탐색 1초 초과 중 하나를 만족할 때만 재검토. | 태은: 경로 탐색 · 유민: 평가셋·판단 |
| **Phase C** 확장 | **T0 확장 + ISSUE 자동화** — ISSUE 분류 체계는 유민, 기사 태깅은 데이터 파이프라인이 종목별 뉴스 수집 직후 `issue_id` 메타데이터 부착(검색 필터에도 재사용), 그래프 반영은 온톨로지. 데이터 갱신 주기와 그래프 동기화 자동화. | 유민: 분류 체계 · 수경: 태깅 · 태은: 그래프 반영 |

## 09. 미결 사항

| # | 항목 | 내용 · 담당 |
| --- | --- | --- |
| Q1 | weight 추정 기간 확정 → placeholder 교체 | 일별 3변수(코스피·환율·국채금리) 단순회귀 표준화 계수로 확정, 추정 기간 미정. 교체 시 window·as_of를 엣지에 기록 · 수경 |
| Q2 | 플래그 on 판단 기준값 | 켬/끔 비교에서 루브릭 점수 몇 점 이상 개선, 지연·토큰 증가 몇 % 이내면 켤지 · 유민 |
| Q4 | 레지스트리 `ToolSpec`에 플래그 상태를 포함할지 | 꺼진 도구를 레지스트리가 거절할지, 호출 측이 확인할지 · 태은 |

### 종결

| 항목 | 결론 |
| --- | --- |
| 대상 종목 | T1 전체 (시총 상위 100) |
| 호출 시점 | 토론 job에서 아젠다별 1회, 캐시 공유, 입장별 필터링 없음 |
| 구현체 | Supabase 원본 + 메모리 로드, Phase B networkx, Neo4j 조건부 |
| Q3 경쟁사 표현 (v1.3) | COMPETITOR 노드 없이 종목 노드 + `COMPETES_WITH`. 자동 후보(KIND 업종·주요제품 유사도) → T1만 사람 검수(`ontology/seed/competitor_review.csv`) → 시드 반영. 해외 경쟁사는 MVP 제외, 필요해지면 종목 노드에 외부 표시(이름·국가만). T1 밖 노드는 전 종목 확장 때 (#142) |
| ISSUE 시드·자동화 | Phase A 수동 20–30개(근거 청크·유효 기간 필수), 자동화 역할 분담 확정 (08) |

---

개미비서단 온톨로지 프로덕트 기획서 · v1.3 · 2026-12-03 (v1.2 2026-10-21) · 이유민 · 멀티에이전트 설계 최종본(10/14) 반영
