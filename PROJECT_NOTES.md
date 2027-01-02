# 이슈밸 (`@issue.balance`) · 작업 이력 및 편집·운영 회의록

> 최종 업데이트: 2026-12-31  
> 저장소: `bymerc/issue-balance-bot` (Public)  
> 배포 호스팅: GitHub Pages (`https://bymerc.github.io/issue-balance-bot`)  
> 텔레그램 Webhook & 8슬롯 스케줄러: Cloudflare Worker (`https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev`)

---

## 1. 전체 자동화 아키텍처 (v2 최종)

```
[A. 정기 완전자동 생산: 로컬 맥 Antigravity Ultra (/automation) + scripts/agent_pipeline.py]
   │  매 1시간 쿼터 0 Pre-gate로 Cloudflare KV 큐 잔량 확인
   │  (일반 큐 <= 1 또는 글로벌 큐 == 0 또는 /주제 요청 시에만 상위 모델 배치 호출)
   ▼
1) 다매체 균형 RSS 수집 + 6축 이슈 선정 엔진 (scripts/collect_news.py + scripts/issue_selector.py + scripts/naver_trend.py)
   - 일반 52개 한국 RSS (정치 11 · 경제/부동산 14 · 사회/교육/노동 12 · IT/생활/국제 15, 전체 풀 ~1,660건)
   - 글로벌 32개 RSS (한국어 글로벌/AI 16 + 영문 1차 원문 16: BBC·Guardian·NPR·CNBC·TechCrunch·TheVerge·ArsTechnica·France24·AlJazeera·Reuters)
   - 2단계 계층 클러스터링 + 6축 정량 채점(화제성·찬반적합도·신선도·근거·균형 + NAVER Data Lab 7일 검색량·급등도) + 복합어/동의어 사전 중복 차단
   ▼
2) 2단계 다매체 교차수집 + 본문 리드 스니펫 보강
   - 1차 전체 RSS 풀 재활용(네트워크 비용 0) + 구글뉴스 교차검색 + 신뢰 매체 우선 정렬(언론사당 최대 2건)
   - 직접 원문 URL(최대 8건) 본문 리드 문단(최대 700자) 병렬 추출
   ▼
3) 초안 작성 & 통합 게이트 검증 (`validate-and-push`)
   - 외부 중복 차단(기발행·5일 초안·KV 대기큐) + 카테고리 왜곡 교정(`validate_category_fit`)
   - 내부 슬라이드 중복 + 좌우 분량 대칭성 감사 → `drafts/incoming/<draft_id>.json` GitHub Push
   ▼
[GitHub Actions: Render Incoming Draft (`render_incoming.yml` + scripts/render_incoming.py)]
   - Playwright 4:5 PNG 3장 렌더링 → GitHub Pages 반영 → Cloudflare KV 큐 등록
   - 텔레그램 Opt-out 미리보기 전송 (`[🗑 큐에서 빼기]` / `[⚡ 지금 즉시 발행]`)
   ▼
[Cloudflare Worker Webhook & Cron (`cloudflare_worker/src/index.js`, 0,30 * * * *)]
   - 일과 6슬롯(일반): `08:00 · 10:00 · 12:30 · 15:00 · 18:00 · 21:00 KST`
   - 새벽 2슬롯(글로벌): `01:00 · 04:30 KST`
   - 정시 도래 시 GitHub `repository_dispatch (approve_draft)` 자동 트리거
   ▼
[GitHub Actions: Publish Approved VS News Draft (`publish_draft.yml`)]
   - GitHub Pages 200 OK 확인 → Meta Threads API 3장 캐러셀 발행
   - `data/posted_history.json` 기록 (`category`, `issue_cluster`, `draft_id`, `threads_post_id`)

[B. 수동/백업 경로: GitHub Actions `Daily VS News` (`daily_vs_news.yml` + run_pipeline.py + summarize_2pass.py)]
   - 수동 키워드(`manual_topic`) 실행 시 동일한 52개 RSS + 5축 선정 + Gemini 2-Pass로 미리보기 생성
```

---

## 2. 외부 연동 및 보안 구성

- **텔레그램 봇**: `@issue_balance_bot` (`이슈밸 알림봇`)
  - **비공개 화이트리스트 필터**: 모든 수신 이벤트(`message`, `callback_query`, `edited_message`, `inline_query` 등)에서 발신자 `from.id`를 `ALLOWED_USER_ID`와 최우선 대조. 미일치 시 어떠한 응답도 없이 즉시 무시(fail-closed).
  - 로컬 `.env` 및 `.gitignore`로 토큰·ID·시크릿을 Git 추적에서 완전 제외.
- **Google AI Studio (Gemini API)**: `gemini-2.5-flash` 기본 사용 + 일시적 `503/429` 과부하 시 자동 재시도(3회) 및 `gemini-2.5-flash-lite` 폴백.
- **Meta Threads API**: 60일 장기 액세스 토큰 발급 및 `@issue.balance` `/me` 검증 완료. 매월 1일 09:00 KST `refresh_threads_token.yml`로 자동 갱신.
- **GitHub Actions Secrets & Variables**:
  - Secrets: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ALLOWED_USER_ID`, `TELEGRAM_WEBHOOK_SECRET`, `GEMINI_API_KEY`, `THREADS_ACCESS_TOKEN`, `GH_PAT`, `NAVER_API_HUB_KEY_ID`, `NAVER_API_HUB_KEY`
  - Variable: `PAGES_BASE_URL`
- **외부 검색 API 정책 준수**:
  - 네이버 **검색 API**(`search/v1/news`)는 2026년 10월 7일 시행 개정 약관상 AI 입력·가공 금지 조항에 저촉되어 미사용.
  - 대신 네이버 **Data Lab 검색어트렌드 API**(`POST https://naverapihub.apigw.ntruss.com/search-trend/v1/search`)의 0~100 검색 지수 숫자만 로컬 Python 스코어링 로직(대중 관심도 가중치, 0~12점)에 내부 반영하며, **해당 API 데이터나 수치는 AI/LLM 프롬프트로 일절 전달하지 않음**.

---

## 3. 아이디어 회의 및 의사결정 로그

### 결정 ① 텔레그램 승인 대기 시간 제한 해결
- **논의 배경**: 기존 15분 폴링 제한을 없애고 싶으나, GitHub Actions 단일 잡은 최대 6시간 강제 종료 한계가 있고 중복 실행 시 텔레그램 `getUpdates` 409 충돌 위험이 있음.
- **검토 대안**:
  - 1시간(60분) 연장 + `concurrency` 중복 방지 *(1차 임시 적용)*
  - Cloudflare Worker 무료 Webhook + `repository_dispatch` 전환 *(진짜 무제한 대기)*
- **최종 결정**: **Cloudflare Worker Webhook 방식 채택 및 배포 완료**.
  - 미리보기 전송 후 Actions 러너가 약 1분 25초 만에 종료되며, 승인 버튼은 시간 제한 없이 언제든 유효.
  - `drafts/archive/<draft_id>.json` 보관으로 과거 초안도 개별 발행 가능 + 중복 발행 방지.

### 결정 ② 기사 편협성 · 정치 쏠림 · 같은 사건 세부 쪼개기 개선
- **문제 진단**:
  - 기존 RSS 6개(구글뉴스 3 + 연합뉴스 3)를 순차 수집 후 `articles[:45]`로 앞부분만 잘라 `연합뉴스-정치` 단일 통신사 위주로 편향됨.
  - 동일 사건(`탄핵심판` → `탄핵심판 첫 변론준비기일`)이 세부 절차 단위로 반복 발행되는 문제 발생.
- **적용 방안**:
  - **26개 한국 주요 RSS 균형 수집**: 4개 분야(`정치`, `경제·부동산`, `사회·교육·노동`, `IT·생활·국제`) × 성향·매체군(통신/방송·보수·진보·경제/IT·구글뉴스) 2단계 라운드로빈(분야당 ~25%).
  - **상위 사건 단위 중복 차단**: `posted_history.json`에 `category`와 `issue_cluster`를 기록해 동일 사건의 후속·세부 공방 재선정 금지.
  - **2단계 다매체 교차검색**: 선정 이슈 키워드로 기존 균형 RSS + 구글뉴스 교차검색을 수행하되 언론사당 최대 2건으로 제한(실측 10개 언론사 12건 교차 수집 확인).
  - **카드 2장 쟁점 중복 금지**: 같은 주장을 말만 바꿔 쪼개지 않고 서로 다른 차원의 핵심 쟁점 2축으로 대비.

### 결정 ③ '여야' 구도 탈피 → '찬성 측 vs 반대 측' 포지션 중심 전환
- **논의 배경**: 정치·비정치 전 분야를 아우르는 중립 채널에서 '여당 vs 야당' 라벨은 진영 피로도를 높이고 경제·사회·IT 이슈에 부자연스러움.
- **추가 발견**: `renderer/card_renderer.html` 3장에 `'여야 밖의 움직임과 남은 변수'`, `'당내 변수 · 이견'` 문구가 하드코딩되어 있었음.
- **최종 결정 (1차 실험안)**:
  - 모든 카드의 1장 좌우 라벨과 2장 좌우 태그를 **`찬성 측` vs `반대 측`**으로 고정 (프롬프트 + 코드 양쪽에서 강제).
  - 3장 하드코딩 문구를 **`쟁점 밖의 시선과 남은 변수`**, **`추가 변수 · 내부 이견`**으로 중립화.
  - 추후 실제 발행 결과를 보며, 보완·신중론 위주 정책 이슈에 대해 **`추진·찬성` vs `신중·우려`** 유연 라벨을 도입할지 피드백 기반으로 재조정 예정.

### 결정 ④ 2단계 스마트 중복 체크 (외부 이슈 게이트 + 내부 슬라이드 중복 제거)
- **논의 배경**: 프롬프트 지시만으로는 같은 이슈의 미세 후속 보도나 미발행/패스 초안 재선정, 1·2·3장 간 동일 수치·문장 반복을 완벽히 막기 어렵고, 반대로 단순 키워드 차단만 걸면 '통과·부결·선고·합의 타결' 같은 중대 상황 변화 업데이트까지 배제되는 문제가 있음.
- **적용 방안 (`scripts/collect_news.py`, `scripts/summarize_2pass.py`, `scripts/run_pipeline.py`)**:
  - **프로세스 A (외부 이슈 중복 게이트)**:
    1. 최근 5일 이내 미발행/패스 초안(`drafts/archive/`)과 중복 시 즉시 차단.
    2. 최근 48시간 이내 발행 건(`posted_history.json`)은 하드 쿨다운 차단 (단, 최종 선고·가결/부결·전면 철회·합의 타결 등 결정적 전환점일 때만 심사 통과 시 예외 허용).
    3. 48시간 경과 ~ 최근 30일 발행 건과 겹칠 때는 중대 상황 변화 심사(`verify_material_update`)를 거쳐 **실질적 국면 전환일 때만 업데이트로 허용** (`s1Fact`에 이전 대비 변화 명시).
    4. 차단 시 제외 목록에 넣고 Stage 1을 최대 3회 자동 재선정. (`manual_topic` 입력 시 중복 게이트 자동 우회)
  - **프로세스 B (슬라이드 내부 중복 제거 게이트)**:
    - 1장(큰 방향/프레임) · 2장(구체 수치·근거 2축) · 3장(제3주체·새 변수·일정) 역할 분리.
    - 코드 레벨 수치·핵심어 겹침 스캔(`detect_internal_duplications`) 후 Pass 2에 경고 주입, 잔여 중복 시 1회 자동 보정 패스 실행.

### 결정 ⑤ Antigravity Ultra 상위 모델 + Cloudflare KV/Cron 하루 8건 Opt-out 완전자동화
- **논의 배경**: 초기 채널 성장·안정화 기간에 하루 8건(일과 6 + 새벽 글로벌 2)을 꾸준히 자동 발행하되, 무료 Gemini API 한도/503 이슈를 피하고 이미 구독 중인 Ultra 요금제의 상위 모델(`--model=pro`)을 쿼터 낭비 없이 활용하고자 함.
- **적용 아키텍처**:
  1. **초안 생산기 (로컬 맥 Antigravity `/automation` + `scripts/agent_pipeline.py`)**:
     - 매 1시간마다 **쿼터 0 소비 Python Pre-gate**가 Cloudflare KV 큐 잔량을 조회.
     - **배치 충전 임계치**: `일과 일반 큐 <= 1` 또는 `새벽 글로벌 큐 == 0`일 때만 상위 모델(`--model=pro`)을 깨워 **한 대화에서 빈 슬롯(일반 3건 · 글로벌 2건 상한)을 일괄 생성** (하루 2~3회만 호출해 Ultra 5시간·주간 쿼터 절감 60~70%).
     - 초경량 1줄 헤드라인 번들(최대 52건) + 2단계 교차검색(최대 12건) + 로컬 Python 외부/내부 중복 게이트 통과 후 `drafts/incoming/<draft_id>.json`만 GitHub에 푸시 (로컬 Playwright/한글폰트 설치 0개).
  2. **렌더링 & 큐 적재 (`render_incoming.yml` + `scripts/render_incoming.py`)**:
     - `drafts/incoming/*.json` 푸시 자동 감지 → GitHub Actions에서 4:5 PNG 3장 렌더링 → GitHub Pages 반영 → Cloudflare KV 대기 큐 등록 → 텔레그램 Opt-out 미리보기 전송(`[🗑 큐에서 빼기]` / `[⚡ 지금 즉시 발행]`).
  3. **정시 자동 발행 & 리모컨 (`cloudflare_worker/src/index.js`, KV `QUEUE_KV`, Cron `0,30 * * * *`)**:
     - 일과 6슬롯(일반): `08:00 · 10:00 · 12:30 · 15:00 · 18:00 · 21:00 KST`
     - 새벽 2슬롯(글로벌): `01:00 · 04:30 KST`
     - 시작 시각 게이트(`start_after_ms`): `2026-12-30 10:00 KST`부터 첫 자동 업로드 시작 설정
     - 텔레그램 리모컨 명령어: `/큐`, `/일시정지`, `/재개`, `/주제 <키워드>` (Antigravity Pro KV 요청 큐 연동), `/도움` (본인 `ALLOWED_USER_ID` 전용)

### 결정 ⑥ 뉴스 수집 파이프라인 전면 고도화 (파싱·글로벌 원문·클러스터링·본문 스니펫)
- **문제 진단 (2026-12-30 실측)**:
  - `조선일보`(`content:encoded` 미읽기), `경향신문`(`dc:date` ISO-8601 미파싱), HTML 엔티티 미디코딩, `구글검색-*` 언론사명 추출 버그, `SBS sectionId=01`(정치 섹션을 사회로 오매핑), `연합뉴스 industry.xml`(국내 농축수산 단신이 글로벌 큐로 유입), `한겨레/조선 전체` 피드 혼입 문제 발견.
  - 2단계 교차검색이 구글뉴스 RSS 위주라 요약 0자(헤드라인만) 기사 비율이 90%에 달했고, 글로벌 큐에 영문 1차 소스가 없어 번역 시차가 발생.
- **적용 방안 (`scripts/collect_news.py`, `scripts/agent_pipeline.py`, `scripts/summarize_2pass.py`, `scripts/run_pipeline.py`)**:
  1. **파싱·매핑 정상화 & 소스 확장**:
     - `content:encoded` 폴백, `dc:date`/ISO-8601/한국식 날짜 파싱, `html.unescape`, RSS `<source>` 기반 언론사 추출 적용.
     - 일반 RSS **52개**(연합뉴스·뉴시스·SBS·JTBC·동아·조선·국민·세계·한겨레·경향·오마이·미디어오늘·매일경제·한국경제·이데일리·머니투데이·블로터·전자신문·AI타임스·아이뉴스24 등 성향·분야 균형 확장), 홍보·날씨·지자체 브리프 노이즈 필터 강화.
  2. **글로벌 영문 1차 피드 연동 (32개 글로벌 피드)**:
     - 한국어 글로벌/AI/경제 매체(16) + 괄호 보정 검색 쿼리 + 영문 1차 피드(16: **BBC, The Guardian, NPR, CNBC, TechCrunch, TheVerge, ArsTechnica, France24, Al Jazeera, Reuters**)를 `한국어 2 : 해외원문 1` 비율로 균형 배치. *(네이버 API는 2026.10 시행 NAVER API HUB 약관상 'AI 입력·가공 금지' 조항에 저촉되어 의도적으로 미연동)*
  3. **1차 전체 풀 재활용 + 2단계 본문 리드 스니펫 추출 + 신뢰 매체 우선 정렬**:
     - 1차에서 받아온 전체 RSS 풀(1,000+건)을 번들에 보존해 2단계에서 추가 네트워크 비용 없이 재검색.
     - 2단계 선정 기사 중 직접 URL(최대 8건)에 대해 본문 리드 문단(최대 700자)을 병렬 추출해 팩트·수치 밀도 강화, 저신뢰 어그리게이터 필터링.
  4. **이슈 판단·선정 엔진 통합 고도화 (`scripts/issue_selector.py`)**:
     - `agent_pipeline.py`와 `summarize_2pass.py`에 흩어져 있던 중복·유사도·내부검증 로직을 단일 모듈로 통합.
     - **2단계 계층 클러스터링**: 헤드라인 언론사 꼬리표(`- 언론사`)와 `[속보]` 태그를 제거한 뒤 동일 대형 사건의 하위 클러스터를 자동 병합(단, 미국·트럼프 등 광범위 주어만으로 오병합 방지).
     - **6축 정량 채점 (총 112점)**: 다매체·다성향 화제성(30) + 찬반(VS) 논쟁 적합도(30, 종결·사건사고·가십·단순시황 감점) + 신선도(15) + 근거 풍부도(10) + 카테고리 균형 보너스(15) + **NAVER Data Lab 최근 7일 검색량·급등도(12, `scripts/naver_trend.py`, 배치 앵커 정규화 적용)**.
     - **복합어·동의어·상위개념 기반 사전 중복 차단**: 띄어쓰기 변형(`지방이전`↔`지방 이전`), 동의어(`과세표준`↔`과표구간`), 하위 사건(`공공기관 2차 이전`·`한국은행 이전`)까지 사전 차단 후 `recommended_issues`(카테고리별 균형 배치)와 `filtered_blocked`로 분리 출력.
     - **카테고리 왜곡 방지 가드 & 폴백 안전망**: `validate_category_fit()`으로 경제 이슈의 사회 오분류를 자동 교정하고, Stage-1 3회 중복 차단 시 차단된 이슈로 통과하던 버그를 제거해 사전 검증된 `fresh` 1순위 이슈로 안전 폴백.
     - **좌우 분량 대칭성 자동 감사**: 1장 핵심 인용 및 2장 쟁점 좌우 글자 수 편차 40% 초과 시 자동 경고.

### 결정 ⑦ 조회수 연동 동적 주기 · 품질 컷오프 · 억지 배제 & 대기 큐 정비 (2026-12-31)
- **배경**: 극초기 계정(`median_views 6.5`, 표본 6건)에서 `Cloud Auto-Fallback` 강제 생성 및 `ANTI_STARVATION(+20점)` 보너스로 저관심·정쟁 이슈가 큐에 누적되고, 기계적 제목 어미(`~ 타당할까?`)와 보도자료 상투어가 반복됨.
- **원칙**: 중립 3장 카드뉴스 기조를 유지하되 **팔로워 수 무시 · 최근 7건 중앙값 조회수 연동 동적 주기 + 품질 컷오프 미달 시 SKIP + AI 억지 배제** 적용 (`choice_spinoff` 및 수익화 개발은 보류 유지).
- **적용 사항**:
  1. **억지 발행 제거 (`cloudflare_worker/src/index.js`)**: `ANTI_STARVATION(+20점)` 및 `Cloud Auto-Fallback` 자동 호출 제거. 48시간 무발행 시 주간(`09:00~21:00 KST`)에만 텔레그램 안내 1회 발송.
  2. **조회수 연동 동적 주기 (`insights_learner.py` → `POST /queue/metrics`)**:
     - `Cold (<100뷰)`: 일 `0~2건`, 간격 `5h`, 컷오프 `56점`, 새벽 글로벌 `OFF` (주간 폴백)
     - `Warm (100~499뷰)`: 일 `0~4건`, 간격 `3.5h`, 컷오프 `54점`, 새벽 글로벌 `OFF`
     - `Traction (500~1,999뷰)`: 일 `0~6건`, 간격 `2.5h`, 컷오프 `52점`, 새벽 `1건`
     - `Scale (2,000뷰+)`: 일 `0~8건`, 간격 `2h`, 컷오프 `50점`, 새벽 `2건`
     - 승격은 2회 연속 유지 시, 강등은 표본 5건+ 시 즉시 반영. 텔레그램 `/컷오프 <점수|자동>`으로 수동 조정 가능.
  3. **선택형 운영자 한 줄 코멘트 (`publish_draft.yml`, `publish_draft.py`, Worker)**: 미리보기 메시지에 직접 답장하면 해당 초안 캡션 첫 줄에 본인 코멘트를 추가(`'삭제'`로 제거).
  4. **AI 상투어·가짜 1인칭·제목 반복 차단 (`issue_selector.py`, `agent_pipeline.py`, `run_pipeline.py`)**: `팽팽히 맞서는 가운데`, `양측의 입장을 정리했습니다`, `저도 어제/요즘` 등 차단 + `타당할까?`/`해야 할까?` 연속 반복 금지 + `TARGET_GENERAL=3 / TARGET_GLOBAL=1` + 컷오프 미달 SKIP 게이트 추가.
  5. **라이브 대기 큐 재검토 정리 (7건 → 4건 유지)**:
     - 유지: `c4b1dc`(비 미얀마 공연, 70점), `44bc8e`(반포현대 재초환, 68점), `5ac9d5`(태릉CC 6800가구, 64점), `9dff51`(트럼프 유료 SNS, 62점·주간 폴백).
     - 제외: `876e68`(어항 낚시), `fb97e2`(일몰법 이송 정쟁), `eb328a`(창신메모리).

### 결정 ⑧ 당일 게시가능 공급 기반 일 4~8건 & 4분야 균등 분배 (2026-12-31)
- **배경**: 결정 ⑦의 `Cold` 티어(`dailyCap: 2`, `minGapHours: 5`, `overnightCap: 0`)가 새벽 `03:00`·`05:30` 및 오전 `09:00`·`11:00` 슬롯을 전부 막아 채널 활성도가 지나치게 저하됨.
- **원칙**: 조회수 기반 `minScore` 품질 컷오프(`Cold 56 · Warm 54 · Traction 52 · Scale 50`)는 유지하되, **일일 발행량은 당일 수집된 게시가능 이슈 공급량에 따라 최소 4건 ~ 최대 8건으로 동적 조절**하고 **4개 카테고리(`정치`, `경제·부동산`, `사회·교육·노동`, `IT·생활·국제`)를 균등 배분**.
- **적용 사항 (`cloudflare_worker/src/index.js`, `scripts/agent_pipeline.py`, `gate.py`)**:
  1. **공급량 동기화 (`POST /queue/supply`)**: `agent_pipeline.py collect` 실행 시 컷오프 이상 `fresh` 후보 수·카테고리별 분포를 Worker KV `daily_supply`에 기록. `supplyCount = max(reportedSupply, todayPublished + eligibleQueued)`를 `[4, 8]`로 클램핑.
  2. **동적 간격·새벽 슬롯 (`computeDailyPolicy`)**:
     - `≤4건`: 간격 `3h` · 새벽 `1건`
     - `5건`: 간격 `2.5h` · 새벽 `1건`
     - `6건`: 간격 `2h` · 새벽 `2건`
     - `7~8건`: 간격 `1.5h` · 새벽 `2건`
     - 크론 지터 보정 `MIN_GAP_GRACE_MS = 5분` 적용(`07:30:34` 발행 후 `11:00:00` 정상 진입).
  3. **4분야 균등 선택 (`pickDraftIndexForSlot`)**: 당일 발행 적은 카테고리 → 직전 글과 다른 카테고리 → 슬롯 티어 → 점수 → FIFO 순으로 선정하며, 주간 슬롯에서 `IT·생활·국제`가 비어 있을 때 글로벌 큐 보충 허용. `publish_log`에 `category` 기록.
  4. **버퍼 상향 & 부족 분야 우선 충전**: `TARGET_GENERAL=6 / TARGET_GLOBAL=2`, 충전 기준 `eff_gen <= 3 or eff_glob == 0`, `gate.py` 배치 상한 `gen<=4, glob<=2` 및 `missing_categories` 우선순위 프롬프트 주입.

### 결정 ⑨ 조회수+반응 종합 2단계 카테고리 배분 · 7일 자동 갱신 · 댓글 활성화 (2026-12-31)
- **배경**: 초기 `insights_learner.py`가 자체 첫 답글(투표) `replies: 1`을 외부 댓글로 오인해 참여도에 `+12.0` 과대 가산하던 버그가 있었고, 실제 외부 댓글 수는 0건이었음. 또한 초기 계정에서는 균등분배보다 노출이 잘 나오는 분야 집중이 유리함.
- **적용 사항 (`scripts/insights_learner.py`, `cloudflare_worker/src/index.js`, `scripts/issue_selector.py`, `scripts/agent_pipeline.py`, `gate.py`)**:
  1. **자체 댓글(투표) 제외 실댓글 집계**: `GET /{pid}/replies`로 본인(`issue.balance`)을 제외한 외부 댓글만 `real_replies`로 집계해 참여도(`views*0.1 + likes*3 + real_replies*12 + reposts*15 + quotes*20`) 산출.
  2. **7일 주기 우선 카테고리 자동 갱신 (`POST /queue/metrics`)**: 7일 창(표본 부족 시 14/30일 확장)의 조회수+반응 종합 순위를 `locked_until_ms`(7일 잠금) 단위로 Worker KV `distribution`에 반영.
  3. **2단계 배분 모드 자동 졸업 (`growth` → `balanced_boost`)**:
     - `1단계(growth · 초기 노출확대)`: 우선 카테고리(1·2위) 가점 집중(`+12/+8/+2/-4`), 단일 분야 하루 50%(최소 2건) 상한으로 과쏠림 방지.
     - `2단계(balanced_boost · 균등분배+인기부스트 확정)`: 누적 표본 `≥20건` & 중앙값 `≥100뷰`를 2회 연속 충족 시 자동 졸업·확정(텔레그램 1회 알림). 4분야 최소 1건씩 보장 후 추가 슬롯(5~8건째)을 인기 1·2위에 부스트 배정.
  4. **댓글 전환형 카피·투표 & 실시간 새 댓글 알림**: `CAPTION_STYLES`를 열린 딜레마/기준선 중심으로 개편(닫힌 마무리 및 관료·추상 투표 선택지 금지), `check-replies`를 매시간 0-쿼터 체크해 외부 댓글 유입 시 즉시 텔레그램 알림 발송.

### 결정 ⑩ 유입 성과 우선 동적 발행 복원 · Threads 마찰 축소 · Shorts v3 실전 연동 · 멀티채널 어댑터 1단계 (2027-01-02)
- **배경**: 결정 ⑧(`computeDailyPolicy` 공급 기반 4~8건)이 결정 ⑦(`CADENCE_TIERS` Cold 일 2건·새벽 OFF)을 덮어쓰면서 중앙값 18뷰 콜드 구간에서도 일 8건(새벽 2건 포함) 과다 발행됨. 또한 `render_shorts.yml` 미연동·`select_shorts_topic.py` 깨진 import·워크플로 git push 경합이 확인됨.
- **적용 사항**:
  1. **성과 우선 절대 상한 복원 (`cloudflare_worker/src/index.js`, `insights_learner.py`, `agent_pipeline.py`, `gate.py`)**:
     - 공급량이 티어 상한을 절대 초과하지 못하도록 덮어쓰기 제거 (`dailyCap = cadencePolicy.dailyCap`).
     - 티어 기준 (조회수 + 외부반응 결합 승격, 2회 연속 유지 / 표본 5건+ 시 즉시 강등):
       - `Cold (<100뷰)`: 일 `2건` · 간격 `5h` · 컷오프 `60점` · 새벽 `OFF` · 버퍼 `일반 3 / 글로벌 0`
       - `Warm (100뷰+)`: 일 `4건` · 간격 `3.5h` · 컷오프 `57점` · 새벽 `OFF` · 버퍼 `일반 4 / 글로벌 0`
       - `Traction (500뷰+ & 최근 7건 외부반응 1+)`: 일 `6건` · 간격 `2.5h` · 컷오프 `54점` · 새벽 `1` · 버퍼 `일반 5 / 글로벌 1`
       - `Scale (2,000뷰+ & 평균 외부반응 1+)`: 일 `8건` · 간격 `2h` · 컷오프 `52점` · 새벽 `2` · 버퍼 `일반 6 / 글로벌 2`
     - `growth` 단계 우선 카테고리 락 `7일 → 3일` 단축(성숙기 7일 유지), `POST /queue/supply` 글로벌 빈 `per_category` 덮어쓰기 버그 수정.
  2. **Threads 본문·투표 마찰 최소화 (`issue_selector.py`, `summarize_2pass.py`, `agent_pipeline.py`, `gate.py`)**:
     - `pick_next_caption_style` 데드 분기(`question_hook` → `cutoff_question`) 수정.
     - 캡션 목표 `80~150자(2~3줄 초압축, 최대 240자)` · 투표 질문 `≤40자(최대 55자)` · 선택지 `≤16자(최대 18자)` 생활어 직관 대비 검증(`validate_poll_fields`) 추가.
  3. **YouTube Shorts v3 실전 연동 (`shorts/`, `.github/workflows/render_shorts.yml`, Worker)**:
     - `select_shorts_topic.py`: `collect_articles_with_pool` 복구 + `--from-archive`(48h 검증 아카이브 상위 선별, 추가 LLM 0원) + `dilemma_bank.json` 폴백.
     - `shorts_script.py` / `render_shorts.py`: 어절 단위 한글 줄바꿈 + 진짜 3화자 분리(`InJoonNeural` / `SunHiNeural` / `HyunsuMultilingualNeural`, B측 실패 시 자동 폴백) + `"여러분은 어떻게 생각하시나요?"` 엔딩 유지.
     - `upload_youtube.py`: 위치 인자·`--script` 양쪽 호환 + `--result-out`.
     - `render_shorts.yml`: `concurrency: render-shorts`, `contents: read`, 고유 아티팩트명, 기본 `upload_youtube: true / privacy: private`, 텔레그램 Studio 검수 링크 알림.
     - Worker & `publish_draft.py`: 발행 완료 알림에 `[🎬 쇼츠 제작 (비공개 업로드)]` 버튼(`shorts:<draft_id>`) + `/쇼츠 [최신|draft_id|강제 <id>]` 명령 + 일 2편 상한/중복 차단(`shorts_dispatched`, `shorts_log`).
  4. **멀티채널 확장 1단계 경계 정비 (`scripts/git_sync.py`, `scripts/channels/`)**:
     - 공용 재시도 push 유틸 `git_sync.py`를 `render_incoming.py`, `run_pipeline.py`, `agent_pipeline.py`, `publish_draft.yml`, `publish_latest.yml`에 통일.
     - 단일 `vs_json` 허브 기반 어댑터(`base.py`, `threads_adapter.py`, `shorts_adapter.py`) 신설 및 `posted_history.json` 하위 호환 `channels.<name>` 필드 기록.
     - **2단계 로드맵 (Instagram Reels · X 확장 시)**: 0원 Cloudflare R2(10GB 무료·자동 만료) 또는 별도 미디어 저장소로 PNG/MP4 분리 후 `issue-balance-bot` Private 전환 권장.
- **배경**: 초기 `insights_learner.py`가 자체 첫 답글(투표) `replies: 1`을 외부 댓글로 오인해 참여도에 `+12.0` 과대 가산하던 버그가 있었고, 실제 외부 댓글 수는 0건이었음. 또한 초기 계정에서는 균등분배보다 노출이 잘 나오는 분야 집중이 유리함.
- **적용 사항 (`scripts/insights_learner.py`, `cloudflare_worker/src/index.js`, `scripts/issue_selector.py`, `scripts/agent_pipeline.py`, `gate.py`)**:
  1. **자체 댓글(투표) 제외 실댓글 집계**: `GET /{pid}/replies`로 본인(`issue.balance`)을 제외한 외부 댓글만 `real_replies`로 집계해 참여도(`views*0.1 + likes*3 + real_replies*12 + reposts*15 + quotes*20`) 산출.
  2. **7일 주기 우선 카테고리 자동 갱신 (`POST /queue/metrics`)**: 7일 창(표본 부족 시 14/30일 확장)의 조회수+반응 종합 순위를 `locked_until_ms`(7일 잠금) 단위로 Worker KV `distribution`에 반영.
  3. **2단계 배분 모드 자동 졸업 (`growth` → `balanced_boost`)**:
     - `1단계(growth · 초기 노출확대)`: 우선 카테고리(1·2위) 가점 집중(`+12/+8/+2/-4`), 단일 분야 하루 50%(최소 2건) 상한으로 과쏠림 방지.
     - `2단계(balanced_boost · 균등분배+인기부스트 확정)`: 누적 표본 `≥20건` & 중앙값 `≥100뷰`를 2회 연속 충족 시 자동 졸업·확정(텔레그램 1회 알림). 4분야 최소 1건씩 보장 후 추가 슬롯(5~8건째)을 인기 1·2위에 부스트 배정.
  4. **댓글 전환형 카피·투표 & 실시간 새 댓글 알림**: `CAPTION_STYLES`를 열린 딜레마/기준선 중심으로 개편(닫힌 마무리 및 관료·추상 투표 선택지 금지), `check-replies`를 매시간 0-쿼터 체크해 외부 댓글 유입 시 즉시 텔레그램 알림 발송.

---

## 4. `manual_topic` 수동 주제 지정 사용법

- **GitHub 웹 (PC/모바일)**: `Actions` → `Daily VS News (Preview & Approve)` → `Run workflow` → `특정 이슈 키워드` 칸에 원하는 주제 입력(예: `서울 토지거래허가구역 연장`) 후 실행.
- **터미널 (`gh` CLI)**:
  ```bash
  gh workflow run daily_vs_news.yml -R bymerc/issue-balance-bot -f manual_topic="서울 토지거래허가구역 연장"
  ```
- `manual_topic`을 입력하면 외부 중복 게이트·카테고리 로테이션보다 지정 주제를 최우선으로 삼아 다매체 교차검색 → 3장 카드 생성 → 텔레그램 미리보기를 즉시 전송합니다.

---

## 5. 주요 트러블슈팅 이력

| 일시 | 증상 | 원인 | 해결 |
|---|---|---|---|
| 2026-12-29 | 첫 Actions 실행 실패 (`503 UNAVAILABLE`) | `gemini-2.5-flash` 일시 과부하 | 3회 지수 백오프 재시도 + `gemini-2.5-flash-lite` 폴백 추가 |
| 2026-12-29 | `JSONDecodeError: Invalid control character` | 프롬프트 예시 `\n`이 리터럴 개행으로 전달 | 프롬프트 `\\n` 이스케이프 + `json.loads(..., strict=False)` 적용 |
| 2026-12-29 | 비정치 카드 3장에 `여야`/`당내` 문구 출력 | `card_renderer.html` 캔버스 텍스트 하드코딩 | 중립 문구(`쟁점 밖의 시선과 남은 변수`, `추가 변수 · 내부 이견`)로 교체 |
| 2026-12-29 | 신규 Worker `/health` 초기 SSL 핸드셰이크 오류 | 신규 `workers.dev` 서브도메인 인증서 전파 지연 | 약 15~20초 대기 후 정상 `HTTP 200` 및 Webhook 등록 확인 |
| 2026-12-30 | `한국경제` RSS 403 및 `한겨레` 본문 추출 0자 | Chrome UA 차단 + `requests` 스트림 응답에서 `apparent_encoding` 오동작 | 봇 UA(`IssueBalanceBot/1.0`) 통일 + 헤더/메타 charset 직접 디코딩으로 `52/52`·한겨레 700자 정상화 |
| 2026-12-30 | `조선일보` 요약 0자, `경향신문` 날짜 0/8, `SBS` 섹션 오매핑 | `content:encoded`·`dc:date`(ISO-8601) 미파싱, `SBS sectionId=01`(정치)을 사회로 연결 | 파서 보강 + `SBS 01(정치)/03(사회)/07(국제)` 정확 매핑 및 `연합뉴스 industry.xml`·전체 피드 제거 |
| 2026-12-30 | `한국은행 이전` 중복 탈출 및 `사회·교육·노동` 오분류 | `지방이전`↔`지방 이전` 띄어쓰기 불일치 + 빈 카테고리 채우기 편향 | `issue_selector.py` 복합어·동의어·상위개념 매칭 + `validate_category_fit()` 가드 적용 |
| 2026-12-30 | 글로벌 큐 `쿠바 공습` 4중 분할 + 구글뉴스 꼬리표 클러스터 오염 | 하위 클러스터 미병합 + 제목 끝 `- Investing.com 한국어` 미제거 | 꼬리표 사전 제거 + 2단계 계층 병합 + 한·영 상위개념 차단으로 글로벌 중복 0건 달성 |

---

## 6. 향후 피드백 및 개선 백로그

- [ ] **`찬성 측 / 반대 측` 고정 포지션 실전 평가**: 실제 발행 5~10건 축적 후, 전면 반대가 없는 정책 이슈에서 어색함이 있는지 점검 → 필요 시 `추진·찬성 / 신중·우려` 유연 세트 옵션 검토
- [ ] **카테고리별 독자 반응(조회·댓글·리포스트) 점검**: 4개 분야 비중(현재 균등 25% 목표)을 스레드 반응 데이터에 맞춰 미세 조정
- [ ] **카드 시각·가독성 미세조정**: 4:5 모바일 피드에서 제목 줄바꿈, 2장 쟁점 글자량, 3장 관전 포인트 밀도 지속 모니터링
- [ ] **월간 Threads 토큰 자동 갱신 확인**: 매월 1일 `refresh_threads_token.yml` 첫 자동 실행 정상 완료 여부 확인
