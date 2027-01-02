# 이슈밸 (ISSUEBAL) 유튜브 쇼츠 자동화 v3 (0원 파이프라인)

기존 스레드(`@issue.balance`) 운영 파이프라인(`scripts/issue_selector.py`, `scripts/agent_pipeline.py`, Cloudflare Worker)은 **단 한 줄도 건드리지 않고**, 같은 뉴스 수집·점수 엔진 위에서 쇼츠 전용 `shorts_viral` 프로필과 v3 키네틱 영상 렌더러를 독립 실행합니다.

## 1. v3 핵심 사양 (월 비용 0원)
- **콘텐츠 방향**: 일상·돈·직장 딜레마 + 생활밀착 사회·경제 이슈 결합 (`../choice_spinoff/dilemma_bank.json` + 실시간 뉴스 클러스터)
- **소재 선정 (`shorts_viral` 프로필)**:
  - 기존 `scripts/issue_selector.py`의 84개 RSS·트렌드 엔진을 그대로 래핑
  - **돈·직장·관계·일상 갈등** 가중치 대폭 상향, 단순 정당/정치 뉴스 감점
  - 실시간 뉴스에 자극적인 생활 이슈가 부족할 때 `dilemma_bank.json` 22개 에버그린 딜레마를 자동 폴백 추천
- **대본 & 모델**: 로컬 `Antigravity Ultra (--model=pro)` 프롬프트 생성(`--mode pro-prompt`) 또는 JSON 카드 즉시 변환
- **템포 & 오디오**:
  - 진짜 3인 화자 분리 (`Edge TTS` 한국어 신경망 음성: 진행자 `InJoonNeural` / A측 `SunHiNeural` / B측 `HyunsuMultilingualNeural`, B측 실패 시 `InJoonNeural -8Hz` 자동 폴백)
  - **1.24배속** + 앞뒤 무음 제거(`silenceremove`) + 컷 간격 `0.03s` → 전체 27~30초
  - Impact / Whoosh / Pop 효과음 + 128 BPM 다크 펄스 비트 자동 합성
  - **구걸 없는 엔딩**: 댓글 유도 문구 없이 `"여러분은 어떻게 생각하시나요?"`로 깔끔하게 마무리
- **화면 & 모션 (1080×1920, 30fps)**:
  - 배경 Ken Burns 줌 + 장면 전환 충격 미세 흔들림(micro-shake)
  - 부유/호흡하는 텍스트 박스 + 순차 슬라이드인 포인트 + 중앙 VS 밸런스 게이지 + 하단 실시간 오디오 파형(waveform)
  - **키워드 인서트 이미지**: 장면 중간마다 기울어진 프레임 카드(`--assets-dir` 로컬 이미지, 선택형 무료 `PEXELS_API_KEY`, 또는 오프라인 다크 폴백) 자동 삽입

## 2. 로컬 실행 방법

```bash
cd "/Users/merc/Projects/issue balance/issue_balance_automation"

# 1) 쇼츠 전용 화제성/딜레마 주제 Top 5 선정 (오프라인 테스트는 --offline, 기존 검증 아카이브는 --from-archive 추가)
python3 shorts/select_shorts_topic.py --top 5
python3 shorts/select_shorts_topic.py --from-archive --top 2

# 2) 기존 이슈밸 JSON(또는 선정된 주제) -> v3 쇼츠 대본 JSON 생성
python3 shorts/shorts_script.py drafts/archive/vsnews_20261230_2002_44bc8e.json \
  -o shorts/output/script.json

# (선택) Gemini Pro(Antigravity Ultra --model=pro)용 고화질 대본 프롬프트 출력
python3 shorts/shorts_script.py drafts/archive/vsnews_20261230_2002_44bc8e.json \
  --mode pro-prompt

# 3) v3 쇼츠 MP4 렌더링 (Edge TTS 3화자 1.24배속 + 모션 + 키워드 인서트)
python3 shorts/render_shorts.py shorts/output/script.json \
  -o shorts/output/final_shorts.mp4

# (선택) 직접 준비한 키워드 이미지 폴더 지정
python3 shorts/render_shorts.py shorts/output/script.json \
  --assets-dir shorts/assets \
  -o shorts/output/final_shorts.mp4

# (선택) 유튜브 비공개(private) 자동 업로드 (위치 인자 또는 --script 모두 지원)
python3 shorts/upload_youtube.py shorts/output/final_shorts.mp4 \
  --script shorts/output/script.json \
  --privacy private \
  --result-out shorts/output/upload_meta.json
```

## 3. GitHub Actions 무료 자동화 (`.github/workflows/render_shorts.yml`)
- **수동 실행(`workflow_dispatch`)** 또는 **텔레그램 원탭 버튼/명령어(`/쇼츠 [최신|draft_id]`) → Worker `repository_dispatch (render_shorts)`** 트리거
- `concurrency: render-shorts`로 동시 실행 충돌 방지, `contents: read`로 Git 무쓰기 유지
- 기본값: `upload_youtube: true`, `privacy: private` (비공개 자동 업로드 + 텔레그램으로 YouTube Studio 3초 검수 링크 알림, 일일 2편 상한)
- `draft_id`/`draft_path`를 비워두면 `select_shorts_topic.py --from-archive --top 1`로 최근 48h 검증 아카이브 중 상위 1건을 자동 선정
- Ubuntu 러너에서 무료 `edge-tts` + `ffmpeg` + `Pillow` + `numpy`로 렌더링 후 고유 아티팩트(`shorts-v3-<draft_id>`) 저장
- **선택형 GitHub Secrets**:
  - `PEXELS_API_KEY`: 무료 Pexels API 키 등록 시 키워드 인서트 배경/사진 자동 검색
  - `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`: 등록 시 유튜브 자동 업로드 활성화 (`privacy: private` 기본값, OAuth 앱 검수 전까지 YouTube Studio에서 공개 전환)

## 4. 파일 구성
- `shorts/select_shorts_topic.py`: `shorts_viral` 프로필 기반 쇼츠 전용 주제·딜레마 선정기
- `shorts/shorts_script.py`: v3 5비트 대본 생성기 (3화자·2~4어절 자막 청크·키워드 인서트 슬롯)
- `shorts/render_shorts.py`: v3 키네틱 영상·오디오 통합 렌더러
- `shorts/upload_youtube.py`: YouTube Data API v3 Resumable 업로더 (일일 무료 쿼터 10,000 units = 최대 6회/일)
- `.github/workflows/render_shorts.yml`: GitHub Actions 0원 자동화 워크플로
