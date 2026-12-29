# 이슈밸 (`@issue.balance`) · VS 뉴스 클라우드 자동화 패키지

로컬 PC 없이 GitHub Actions에서 **뉴스 수집 → Gemini 2-Pass 건조체 요약·팩트검증 → 확정 4:5 프레임 3장 PNG 렌더링 → 텔레그램 미리보기 & 1탭 승인 → Meta Threads API 캐러셀 발행**까지 자동 처리합니다.

## 기본 스케줄 (KST 기준)
- **평일 오전 07:40** 텔레그램 미리보기 도착 → 승인 시 출근길 피크(07:50~08:10) 발행
- **평일 오후 18:10** 텔레그램 미리보기 도착 → 승인 시 퇴근길 피크(18:20~19:00) 발행
- **주말 오전 10:00** 1회 실행
- **매월 1일 오전 09:00** Threads 60일 장기 토큰 자동 갱신

---

## 5분 설치 가이드

### 1) GitHub 저장소 생성 및 파일 업로드
1. GitHub에서 새 저장소 생성 (예: `issue-balance-bot`, **Public** 권장 — GitHub Pages 무료 이미지 호스팅용)
2. 이 ZIP 압축을 푼 모든 파일(`.github/` 포함)을 저장소에 업로드(Push)
3. 저장소 **`Settings` → `Pages`** → Source를 **`Deploy from a branch`**, Branch를 **`main` / `/docs`**로 설정 후 Save
   - 생성된 주소(`https://<내아이디>.github.io/issue-balance-bot`) 복사

### 2) 텔레그램 승인 봇 1분 생성
1. 텔레그램에서 `@BotFather` 검색 → `/newbot` 입력 → 봇 이름·아이디 설정 → 발급된 **Bot Token** 복사
2. 방금 만든 내 봇에게 `/start` 메시지 1번 전송
3. 브라우저에서 `https://api.telegram.org/bot<내봇토큰>/getUpdates` 열어 `"chat":{"id": 123456789}` 숫자(**Chat ID**) 복사

### 3) GitHub Secrets & Variables 등록
저장소 **`Settings` → `Secrets and variables` → `Actions`**에서 아래 항목 등록:

- **Secrets (`New repository secret`):**
  - `THREADS_ACCESS_TOKEN` : Step 1에서 발급받은 60일 장기 토큰
  - `GEMINI_API_KEY` : [Google AI Studio](https://aistudio.google.com/apikey)에서 발급받은 API 키
  - `TELEGRAM_BOT_TOKEN` : `@BotFather`에서 받은 봇 토큰
  - `TELEGRAM_CHAT_ID` : 내 텔레그램 Chat ID 숫자
  - `ALLOWED_USER_ID` : 봇 사용을 허용할 내 텔레그램 User ID 숫자 (화이트리스트 필터용)
  - `GH_PAT` *(선택 — 매월 토큰 자동 갱신용)* : GitHub `Settings → Developer settings → Personal access tokens`에서 `repo` 권한 토큰 1개 발급
- **Variables (`Variables` 탭 → `New repository variable`):**
  - `PAGES_BASE_URL` : `https://<내아이디>.github.io/issue-balance-bot` (끝에 `/` 제외)

### 4) 첫 테스트 실행
저장소 상단 **`Actions` → `Daily VS News (Preview & Approve)` → `Run workflow`** 클릭!
약 1~2분 뒤 텔레그램으로 완성된 3장 이미지와 본문이 날아오며, **`✅ 지금 스레드 발행`** 버튼을 누르면 5초 만에 `@issue.balance`에 올라갑니다.
