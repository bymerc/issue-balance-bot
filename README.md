# 이슈밸 (`@issue.balance`) · VS 뉴스 완전자동화 파이프라인

균형 잡힌 국내·글로벌 공식 RSS에서 찬반(VS) 핵심 이슈를 자동 선별하고, **다매체 교차수집 → 건조체 중립 요약·팩트검증 → 4:5 캐러셀 PNG 3장 렌더링 → 텔레그램 Opt-out 미리보기 → Meta Threads 정시 발행**까지 자동 처리하는 시스템입니다.

---

## 핵심 구성 및 스케줄 (KST 기준)

### 1) 일 8회 정시 자동 발행 (Cloudflare Worker KV + Cron)
- **일과 일반 6슬롯**: `08:00 · 10:00 · 12:30 · 15:00 · 18:00 · 21:00`
- **새벽 글로벌 2슬롯**: `01:00 · 04:30`
- **토큰 자동 갱신**: 매월 1일 `09:00` (`refresh_threads_token.yml`)
- **텔레그램 리모컨** (`ALLOWED_USER_ID` 화이트리스트 전용): `/큐`, `/일시정지`, `/재개`, `/주제 <키워드>`, `/도움`

### 2) 뉴스 수집 & 6축 이슈 선정 엔진
- **일반 52개 한국 RSS** (`scripts/collect_news.py`): 4개 분야(`정치 11 · 경제·부동산 14 · 사회·교육·노동 12 · IT·생활·국제 15`) × 성향·매체군(보수·진보·통신/방송·경제/IT·종합) 균형 수집, 전체 풀 약 1,660건(86개 언론사) 확보.
- **글로벌 32개 RSS**: 한국어 글로벌·AI 매체(16) + 영문 1차 원문(16: BBC, The Guardian, NPR, CNBC, TechCrunch, TheVerge, ArsTechnica, France24, Al Jazeera, Reuters)을 `한국어 2 : 해외원문 1` 비율로 배치.
- **통합 이슈 판단 엔진** (`scripts/issue_selector.py` + `scripts/naver_trend.py`):
  - **2단계 계층 클러스터링**: 헤드라인 언론사 꼬리표 제거 + 대형 사건 하위 클러스터 자동 병합.
  - **6축 정량 채점 (112점)**: 다매체·다성향 화제성(30) + 찬반(VS) 논쟁 적합도(30) + 신선도(15) + 근거 풍부도(10) + 카테고리 균형(15) + **NAVER Data Lab 7일 검색량·급등도(12)**.
  - **스마트 중복·품질 게이트**: 복합어·동의어·한영 상위개념 기반 외부 중복 차단(5일 미발행 초안 + 48시간 쿨다운 + 중대 전환점 심사), 카테고리 오분류 교정(`validate_category_fit`), 슬라이드 내부 수치·표현 중복 및 좌우 대칭성 감사.
- **2단계 본문 리드 스니펫 보강**: 1차 전체 RSS 풀 재활용 + 구글뉴스 교차검색 + 직접 원문 URL(최대 8건) 본문 앞 700자 병렬 추출.

---

## 주요 스크립트 구조

| 파일 | 역할 |
|---|---|
| `scripts/collect_news.py` | 일반 52개 + 글로벌 32개 RSS 병렬 수집, 1차 전체 풀 캐시, 2단계 교차검색 및 본문 스니펫 추출 |
| `scripts/issue_selector.py` | 계층 클러스터링, 6축 VS 이슈 채점, 복합어/상위개념 외부 중복 게이트, 카테고리 가드, 내부 중복·대칭성 검사 |
| `scripts/naver_trend.py` | NAVER API HUB Data Lab 검색어트렌드 API 클라이언트 (최근 7일 검색량 추이·급등 비율 산출) |
| `scripts/agent_pipeline.py` | 로컬 Antigravity Ultra 자동화용 경량 CLI (`status`, `collect`, `search`, `validate-and-push`, `ack-manual`) |
| `scripts/render_incoming.py` | `drafts/incoming/*.json` 감지 → Playwright 4:5 PNG 렌더링 → GitHub Pages 반영 → Cloudflare KV 큐 등록 |
| `scripts/summarize_2pass.py` | 수동/백업 클라우드 파이프라인용 3단계 Gemini 2-Pass 생성·감사 엔진 |
| `scripts/run_pipeline.py` | `daily_vs_news.yml` 수동 실행 진입점 (`manual_topic` 지원) |
| `cloudflare_worker/src/index.js` | 텔레그램 Webhook(화이트리스트), KV 큐 관리, 30분 Cron 정시 발행 트리거 |

---

## 설치 및 운영 설정

### 1) GitHub Pages & Actions Secrets / Variables
- **Pages**: 저장소 `Settings → Pages` → `Deploy from a branch` → `main` / `/docs`
- **Secrets**:
  - `THREADS_ACCESS_TOKEN` : Meta Threads 60일 장기 토큰
  - `GEMINI_API_KEY` : Google AI Studio API 키 (`daily_vs_news.yml` 수동 실행용)
  - `TELEGRAM_BOT_TOKEN` : `@BotFather` 발급 봇 토큰
  - `TELEGRAM_CHAT_ID` : 본인 텔레그램 Chat ID
  - `ALLOWED_USER_ID` : 봇 제어 허용 본인 User ID (미일치 시 무응답 차단)
  - `TELEGRAM_WEBHOOK_SECRET` : Cloudflare Worker Webhook 및 관리 API 시크릿
  - `NAVER_API_HUB_KEY_ID` / `NAVER_API_HUB_KEY` : NAVER API HUB Data Lab 검색어트렌드 API 인증 키
  - `GH_PAT` : `repo` 권한 토큰 (월간 Threads 토큰 자동 갱신 및 Worker dispatch용)
- **Variables**:
  - `PAGES_BASE_URL` : `https://<아이디>.github.io/issue-balance-bot` (끝 `/` 제외)

### 2) 수동 주제 즉시 실행
- **텔레그램**: `/주제 서울 토지거래허가구역 연장` (Antigravity Ultra 큐에 즉시 등록)
- **GitHub Actions**: `Actions → Daily VS News (Preview & Approve) → Run workflow → manual_topic` 입력
- **상세 운영 이력 및 의사결정 로그**: `PROJECT_NOTES.md` 참고
