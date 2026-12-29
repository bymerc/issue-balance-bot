# 이슈밸 (`@issue.balance`) · 작업 이력 및 편집·운영 회의록

> 최종 업데이트: 2026-12-29  
> 저장소: `bymerc/issue-balance-bot` (Public)  
> 배포 호스팅: GitHub Pages (`https://bymerc.github.io/issue-balance-bot`)  
> 텔레그램 Webhook: Cloudflare Worker (`https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev`)

---

## 1. 전체 자동화 아키텍처

```
[GitHub Actions: Daily VS News (Cron / 수동)]
   │  평일 07:40 / 18:10 KST, 주말 10:00 KST
   ▼
1) 균형 RSS 수집 (scripts/collect_news.py)
   - 4개 카테고리 × 26개 한국 주요 RSS 병렬 수집 + 2단계 라운드로빈
   ▼
2) 3단계 Gemini 생성·검증 (scripts/summarize_2pass.py)
   - Stage 1: 화제성·카테고리 균형·상위 사건 중복 차단 기반 이슈 1건 선정
   - Stage 2: 선정 이슈 키워드로 다매체 교차검색 (언론사당 최대 2건 제한)
   - Stage 3: 1차 건조체 초안 작성 → 2차 환각/편향/대칭성 팩트 감사
   ▼
3) Playwright 4:5 PNG 3장 렌더링 (scripts/render_cards.py + renderer/card_renderer.html)
   ▼
4) GitHub Push (`docs/media/<draft_id>/`, `drafts/archive/<draft_id>.json`)
   ▼
5) 텔레그램 미리보기 + 인라인 버튼 전송 후 Actions 즉시 종료 (~1분 30초)
   │
   │  (시간 제한 없이 대기 — 몇 시간 뒤 / 며칠 뒤 버튼 클릭 가능)
   ▼
[Cloudflare Worker Webhook (cloudflare_worker/src/index.js)]
   - X-Telegram-Bot-Api-Secret-Token 검증 + ALLOWED_USER_ID 화이트리스트 최우선 차단
   - ✅ 승인 → GitHub `repository_dispatch (approve_draft)` 트리거
   - ❌ 패스 → 버튼 제거 및 취소 알림
   ▼
[GitHub Actions: Publish Approved VS News Draft]
   - GitHub Pages 200 OK 확인 → Meta Threads API 3장 캐러셀 발행
   - `data/posted_history.json` 기록 (`category`, `issue_cluster`, `draft_id`, `threads_post_id`)
```

---

## 2. 외부 연동 및 보안 구성

- **텔레그램 봇**: `@issue_balance_bot` (`이슈밸 알림봇`)
  - **비공개 화이트리스트 필터**: 모든 수신 이벤트(`message`, `callback_query`, `edited_message`, `inline_query` 등)에서 발신자 `from.id`를 `ALLOWED_USER_ID`와 최우선 대조. 미일치 시 어떠한 응답도 없이 즉시 무시(fail-closed).
  - 로컬 `.env` 및 `.gitignore`로 토큰·ID·시크릿을 Git 추적에서 완전 제외.
- **Google AI Studio (Gemini API)**: `gemini-2.5-flash` 기본 사용 + 일시적 `503/429` 과부하 시 자동 재시도(3회) 및 `gemini-2.5-flash-lite` 폴백.
- **Meta Threads API**: 60일 장기 액세스 토큰 발급 및 `@issue.balance` `/me` 검증 완료. 매월 1일 09:00 KST `refresh_threads_token.yml`로 자동 갱신.
- **GitHub Actions Secrets & Variables**:
  - Secrets: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ALLOWED_USER_ID`, `GEMINI_API_KEY`, `THREADS_ACCESS_TOKEN`, `GH_PAT`
  - Variable: `PAGES_BASE_URL`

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

---

## 4. 주요 트러블슈팅 이력

| 일시 | 증상 | 원인 | 해결 |
|---|---|---|---|
| 2026-12-29 | 첫 Actions 실행 실패 (`503 UNAVAILABLE`) | `gemini-2.5-flash` 일시 과부하 | 3회 지수 백오프 재시도 + `gemini-2.5-flash-lite` 폴백 추가 |
| 2026-12-29 | `JSONDecodeError: Invalid control character` | 프롬프트 예시 `\n`이 리터럴 개행으로 전달 | 프롬프트 `\\n` 이스케이프 + `json.loads(..., strict=False)` 적용 |
| 2026-12-29 | 비정치 카드 3장에 `여야`/`당내` 문구 출력 | `card_renderer.html` 캔버스 텍스트 하드코딩 | 중립 문구(`쟁점 밖의 시선과 남은 변수`, `추가 변수 · 내부 이견`)로 교체 |
| 2026-12-29 | 신규 Worker `/health` 초기 SSL 핸드셰이크 오류 | 신규 `workers.dev` 서브도메인 인증서 전파 지연 | 약 15~20초 대기 후 정상 `HTTP 200` 및 Webhook 등록 확인 |

---

## 5. 향후 피드백 및 개선 백로그

- [ ] **`찬성 측 / 반대 측` 고정 포지션 실전 평가**: 실제 발행 5~10건 축적 후, 전면 반대가 없는 정책 이슈에서 어색함이 있는지 점검 → 필요 시 `추진·찬성 / 신중·우려` 유연 세트 옵션 검토
- [ ] **카테고리별 독자 반응(조회·댓글·리포스트) 점검**: 4개 분야 비중(현재 균등 25% 목표)을 스레드 반응 데이터에 맞춰 미세 조정
- [ ] **카드 시각·가독성 미세조정**: 4:5 모바일 피드에서 제목 줄바꿈, 2장 쟁점 글자량, 3장 관전 포인트 밀도 지속 모니터링
- [ ] **월간 Threads 토큰 자동 갱신 확인**: 매월 1일 `refresh_threads_token.yml` 첫 자동 실행 정상 완료 여부 확인
