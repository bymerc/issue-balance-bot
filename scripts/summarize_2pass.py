"""3-Stage balanced VS News generator with smart external & internal duplicate gates."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from collect_news import CATEGORIES, collect_issue_context
from issue_selector import (
    HARD_COOLDOWN_HOURS,
    detect_internal_duplications,
    find_similar_record as _selector_find_similar,
    has_milestone_hint as _selector_has_milestone,
    parse_kst_date as _parse_kst_date,
    pick_next_caption_style,
    route_active_topic_tag,
    validate_card_field_lengths,
    validate_category_fit,
    validate_threads_caption,
)

KST = timezone(timedelta(hours=9))
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-2.5-flash-lite").split(",")
    if m.strip()
]

CATEGORY_TO_TAG = {
    "정치": "시사이슈",
    "경제·부동산": "경제",
    "사회·교육·노동": "사회",
    "IT·생활·국제": "시사",
}

POLITICAL_PENALTY_TAGS = {"정치뉴스", "정치", "정당", "국회뉴스"}

SELECT_ISSUE_SYSTEM = """당신은 한국 중립 시사 채널 '이슈밸(@issue.balance)'의 데스크 편집장입니다.
균형 수집된 최신 기사 목록에서 오늘 독자들이 가장 관심 가질 만한 **새로운 찬반(VS) 핵심 이슈 1건**을 선정하세요.

[이슈 선정 핵심 원칙]
1. 화제성 및 찬반 선명도 우선: 여러 언론사가 동시에 다루며 **'찬성 측 vs 반대 측'** 포지션으로 핵심 쟁점을 명확히 대비할 수 있는 굵직한 이슈를 우선 고릅니다.
2. 상위 사건 단위 중복 차단 (세부 쪼개기 절대 금지):
   - '이미 발행한 이슈 목록' 또는 '최근 5일 이내 생성·미발행 초안 목록'과 **같은 큰 사건·인물·법안·정책의 단순 후속 절차나 하위 공방**은 절대 고르지 마세요.
   - 예: 이미 'OO 탄핵심판'을 다뤘다면 '첫 변론기일', '자료 제출 공방', '탄핵 비용 논란'처럼 같은 사건을 세부적으로 쪼갠 기사는 제외하세요.
   - 단, 발행 후 48시간 이상 지난 이슈에 **공식 결정(통과·부결·선고·전면 철회·합의 타결·파업 돌입 등)** 수준의 중대 전환점이 생겼을 때만 예외적으로 후속 업데이트로 고를 수 있습니다.
3. 4개 분야 균형 유지 (정치 / 경제·부동산 / 사회·교육·노동 / IT·생활·국제):
   - 특정 분야(특히 정치)에 쏠리지 않고 4개 분야가 전체적으로 비슷한 비중이 되도록 선정하세요.
   - 화제성이 비슷한 이슈가 여러 개라면, **직전 발행 카테고리와 다른 분야** 및 **최근 발행 횟수가 적은 분야**를 우선 선택합니다.
4. 80:20 이슈 믹스: 의미 있는 핵심 정책·경제·사회·국제 이슈(`track="core"`) 약 80%를 기본으로 유지하되, 최근 10건 내 `buzz` 비중이 낮을 때는 `[화제·생활 추천 후보]`의 생활·소비·직장·문화·트렌드 갑론을박 이슈(`track="buzz"`) 약 20%를 섞어 팔로워 유입을 넓히세요. (단순 사건사고·종결된 합의 뉴스·일방적 가십은 제외)
5. 추천 후보 우선 검토 및 카테고리 정직 분류: 입력으로 제공되는 `[정량 평가 추천 후보 이슈]`(중복 사전 차단 + 화제성·찬반적합도·신선도·근거풍부도·균형·대중 관심도 가중치 반영)를 우선 검토하되, 카테고리 균형을 맞추려고 경제 이슈를 사회로 억지 분류하는 등 카테고리를 왜곡하지 마세요.
6. 해외 원문 기사 포함 시: 영문 기사(BBC, CNBC, Reuters, TechCrunch 등)가 포함돼 있더라도 한국 독자가 이해하기 쉬운 자연스럽고 건조한 한국어로 정리하세요.

반드시 아래 JSON만 출력하세요:
{
  "issue_cluster": "상위 사건/주제 핵심명 (8~18자, 추후 중복 차단 기준)",
  "category": "정치 또는 경제·부동산 또는 사회·교육·노동 또는 IT·생활·국제 중 정확히 1개",
  "track": "core 또는 buzz 중 정확히 1개",
  "reason": "선정 이유 1줄 (다수 매체 보도 여부와 핵심 찬반 구도)",
  "search_queries": [
    "핵심 이슈 키워드 + 입장/찬반 (교차 기사 검색용 1)",
    "핵심 이슈 키워드 + 우려/반대 또는 다른 시각 (교차 기사 검색용 2)",
    "핵심 이슈 키워드 + 업계/전문가/일정/수치 (교차 기사 검색용 3)"
  ],
  "match_keywords": ["이슈 관련 핵심 키워드 2~4개"]
}
"""

MATERIAL_UPDATE_SYSTEM = """당신은 '이슈밸'의 중복·업데이트 심사관입니다.
새로 선정된 이슈가 과거 발행된 이슈와 같은 상위 주제에 해당하는지, 그리고 **새로 발행할 가치가 있는 중대한 상황 변화(업데이트)**가 발생했는지 엄격히 판정하세요.

[판정 기준]
- allow_update = false (차단 — 단순 후속/세부 쪼개기):
  * 같은 사건의 단순 여야/관계자 논평 공방, 준비기일·자료 제출 같은 중간 절차
  * 이미 다룬 주장·수치의 반복 보도, 여론조사 소폭 변동, 유사한 반응 모음
- allow_update = true (허용 — 중대 전환점/업데이트):
  * 공식 결과·결정 도출: 법안 본회의 통과/부결, 헌재·법원 선고(인용/기각), 정부 최종 확정안 발표, 전면 철회·폐기
  * 구도 자체의 급변: 양측 공식 합의 타결, 총파업·집단 휴진 등 실제 행동 돌입, 핵심 당사자 사퇴·기소·구속
  * 기존과 완전히 다른 새 핵심 쟁점이 부상해 찬반 구도가 실질적으로 바뀐 경우
- is_breaking_milestone = true:
  * 위 허용 사유 중에서도 '최종 선고·본회의 가결/부결·전면 철회·공식 합의 타결'처럼 48시간 이내라도 즉시 속보 업데이트가 불가피한 결정적 결론인 경우에만 true (매우 엄격 적용).

반드시 아래 JSON만 출력하세요:
{
  "allow_update": true 또는 false,
  "is_breaking_milestone": true 또는 false,
  "update_summary": "allow_update가 true일 때 이전 발행 대비 새로 달라진 핵심 변화 1줄 (false면 빈 문자열)",
  "reason": "판정 근거 1줄"
}
"""

PASS1_SYSTEM = """당신은 한국 중립 시사 채널 '이슈밸(@issue.balance)'의 'VS 뉴스' 수석 에디터입니다.
지정된 핵심 이슈와 다수 언론사의 교차 기사 목록을 바탕으로, 양측 입장을 공정하게 대비하는 3장 캐러셀용 JSON을 작성하세요.

[절대 준수 원칙]
1. 건조체 중립 문체: 감정적 형용사(충격, 경악, 논란, 무리수, 맹비난 등)와 해석을 완전히 빼고, 건조하고 밋밋한 보도 문체만 사용합니다.
2. 포지션 고정 (찬성 측 vs 반대 측): 정당(여야) 대결 구도로 라벨을 붙이지 말고, 모든 이슈에서 왼쪽은 반드시 **"찬성 측"**, 오른쪽은 반드시 **"반대 측"**으로 고정합니다. (누가 그 입장인지 필요할 때는 주장 본문 안에 간결하게 녹이세요.)
3. 좌우 분량 대칭: 좌우 텍스트 분량은 글자 수 기준 ±15% 이내로 대칭을 맞춥니다.
4. 슬라이드 역할 분리 (1·2·3장 문구·수치 중복 절대 금지):
   - **1장(표지)**: 핵심 한 줄 선언 + 큰 프레임 키워드만 압축합니다. 구체적 금액·비율·세부 사례는 2장으로 넘기세요.
   - **2장(핵심 쟁점 2축)**: 1장에 쓰지 않은 구체적 근거·수치·사례로 **서로 다른 차원의 핵심 쟁점 2가지**(`s2Topic1`, `s2Topic2`)를 찬성 vs 반대로 직접 대비하세요. (1장 문구를 그대로 복붙·재활용 금지!)
   - **3장(관전 포인트)**: 1·2장의 찬반 논리를 다시 요약하지 말고, 완전히 새로운 정보(제3주체 반응, 내부 이견/추가 변수, 구체적 향후 일정)만 배치하세요. `s3ThirdPoints`와 `s3Dissent`도 서로 다른 내용을 써야 합니다.
5. 변동 수치 기준시점 병기: 진행 중인 변동 수치(인원, 비율, 조사 결과 등)는 반드시 기준 시점을 괄호로 병기합니다. 예: 49개 대학 결의(29일 오전 기준)
6. 환각 절대 금지: 제공된 기사 목록에 없는 수치, 날짜, 인용구, 인명, 단체명을 절대 지어내지 마세요.
7. 다매체 출처: sourceUrls에는 가능하면 **서로 다른 언론사 2~4곳**의 기사 URL을 골고루 담으세요.
8. 해외 원문 기사 포함 시: 영문 원문 기사(BBC, CNBC, Reuters, TechCrunch, TheVerge 등)는 핵심 팩트와 수치를 정확히 번역해 자연스러운 건조체 한국어로 작성하세요.

반드시 아래 JSON 스키마만 출력하세요:
{
  "s1Badge": "VS 뉴스 · 한눈에 보기",
  "s1Title": "20~26자 핵심 제목 (최대 28자)",
  "s1Fact": "제목에 없는 1차 팩트 요약 1~2줄 (50~78자, 최대 80자)",
  "s1LeftLabel": "찬성 측",
  "s1LeftQuote": "“찬성 측 핵심 주장 한 줄 (22~28자, 최대 30자)”",
  "s1LeftSub": "찬성 핵심 방향 1 (16~24자, 최대 25자)\\n찬성 핵심 방향 2 (16~24자, 최대 25자)",
  "s1RightLabel": "반대 측",
  "s1RightQuote": "“반대 측 핵심 주장 한 줄 (22~28자, 최대 30자)”",
  "s1RightSub": "반대 핵심 방향 1 (16~24자, 최대 25자)\\n반대 핵심 방향 2 (16~24자, 최대 25자)",
  "s2Topic1": "01. 첫 번째 큰 쟁점 차원 (10~18자)",
  "s2T1LeftTag": "찬성 측",
  "s2T1LeftText": "1장에 없는 구체 근거·수치 기반 찬성 논리 (26~38자, 최대 42자 — 박스에 딱 맞게 압축 요약)",
  "s2T1RightTag": "반대 측",
  "s2T1RightText": "1장에 없는 구체 근거·수치 기반 반대 논리 (26~38자, 최대 42자 — 박스에 딱 맞게 압축 요약)",
  "s2Topic2": "02. 두 번째 다른 차원의 쟁점 (10~18자, 최대 22자)",
  "s2T2LeftTag": "찬성 측",
  "s2T2LeftText": "쟁점1·1장과 겹치지 않는 찬성 논리 (26~38자, 최대 42자 — 박스에 딱 맞게 압축 요약)",
  "s2T2RightTag": "반대 측",
  "s2T2RightText": "쟁점1·1장과 겹치지 않는 반대 논리 (26~38자, 최대 42자 — 박스에 딱 맞게 압축 요약)",
  "s3ThirdLabel": "제3주체 또는 전문가·기관 (최대 20자)",
  "s3ThirdPoints": "주체1: 1·2장과 다른 새로운 시선 (24~42자, 최대 44자)\\n주체2: 1·2장과 다른 새로운 시선 (24~42자, 최대 44자)",
  "s3Dissent": "s3ThirdPoints와 겹치지 않는 내부 이견·추가 변수 1줄 (20~38자, 최대 42자)",
  "s3Schedule": "향후 지켜볼 구체적 일정·변수 1줄 (20~38자, 최대 42자)",
  "footer": "판단은 독자의 몫",
  "threadsCaption": "80~150자 2~3줄 초압축(최대 220자), 지시된 [권장 캡션 스타일]과 [권장 활성 태그 프레이밍 관점]에 맞춰 작성 (주의: '[VS 뉴스]' 말머리, '옆으로 넘겨...' 복붙 안내문, 좋아요/댓글/공유/팔로우 유도 문구, 외부 URL, #해시태그 절대 금지 / 최근 캡션과 도입부·어미·문체 반복 금지)",
  "threadsTopicTag": "제공된 [권장 활성 태그] 우선 사용 (예: 부동산, 재테크, 주식, 경제, 직장인, 자영업, AI, IT, 교육, 육아, 문화, 연예, 생활, 국제, 사회, 뉴스 — '정치뉴스', '시사이슈' 및 #, ., & 절대 금지)",
  "pollQuestion": "첫 답글 네이티브 투표용 중립 질문 1줄 (권장 40자 이내, 최대 55자)",
  "pollOptionA": "생활어 찬성 선택지 (권장 16자 이내, 관료어 금지)",
  "pollOptionB": "생활어 반대 선택지 (권장 16자 이내, 관료어 금지)",
  "tier": "major 또는 mid 또는 buzz",
  "captionStyle": "제공된 권장 캡션 스타일 id",
  "track": "core 또는 buzz",
  "sourceUrls": ["서로 다른 언론사 기사 URL 2~4개"]
}
"""

PASS2_SYSTEM = """당신은 '이슈밸'의 팩트체크·중립성·중복 제거 감사관입니다.
1차 초안 JSON과 교차 수집된 원문 기사 목록, 그리고 자동 감지된 내부 중복·캡션 정책 경고를 대조해 다음 8가지를 엄격히 검증하고 수정된 최종 JSON만 출력하세요.
1. 환각 검증: 원문 기사에 없는 숫자·날짜·발언·단체명이 있으면 즉시 제거하거나 원문 확인 내용으로 수정.
2. 기준시점 검증: 실시간 변동 수치(집회 인원, 대학 수, 여론조사, 시세 등)에 기준 날짜/시점이 빠졌으면 보완.
3. 편향/감정어 제거: 감정적 형용사나 한쪽 언론사 프레이밍에 치우친 표현을 완전히 건조한 표현으로 교정.
4. 분량 대칭 및 박스 요약 상한: 좌우 텍스트 길이를 ±15% 이내로 맞추고, s1Fact 50~78자(최대 80자), s2T1/T2 각 26~38자(최대 42자), s3Dissent·s3Schedule 각 20~38자(최대 42자)로 카드 박스에 딱 맞게 압축 요약하세요.
5. 슬라이드 간 중복 제거 (최우선):
   - 자동 감지된 중복·글자수 초과 경고 목록이 있다면 반드시 모든 지적 항목을 해소하세요.
   - 1장에서 쓴 구체 수치·표현을 2장에서 반복하지 말고, 1장은 큰 방향/프레임으로 추상화하고 2장에 구체 수치·근거를 배치하세요.
   - 3장의 s3ThirdPoints와 s3Dissent가 1·2장 논리를 되풀이하거나 서로 겹치면 완전히 새로운 제3자 관점·추가 변수로 교체하세요.
6. 쟁점 2축 분리: s2Topic1과 s2Topic2가 같은 논리를 말만 바꿔 반복하고 있다면 서로 다른 차원의 쟁점으로 명확히 구분.
7. 캡션 다양화 및 정책 검증: threadsCaption이 지시된 [권장 캡션 스타일]과 [권장 활성 태그] 관점을 따르며, 금지 표현('[VS 뉴스]', '옆으로 넘겨', 좋아요/댓글 유도, URL, #해시태그) 및 최근 캡션과의 문구·도입부·어미 반복이 없도록 다듬으세요.
8. 고정값 유지: s1Badge는 반드시 "VS 뉴스 · 한눈에 보기", footer는 반드시 "판단은 독자의 몫", 1·2장 좌우 라벨/태그는 반드시 왼쪽 "찬성 측", 오른쪽 "반대 측"으로 고정.
"""


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if m:
        cleaned = m.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned, strict=False)


def _call_with_retry(
    client: genai.Client,
    contents: str,
    config: types.GenerateContentConfig,
) -> Any:
    models_to_try = [MODEL_NAME] + [m for m in FALLBACK_MODELS if m != MODEL_NAME]
    last_exc: Exception | None = None
    for model in models_to_try:
        for attempt in range(1, 4):
            try:
                return client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
            except genai_errors.APIError as exc:
                last_exc = exc
                code = getattr(exc, "code", None)
                if code in (429, 500, 502, 503, 504):
                    wait_sec = 5 * attempt
                    print(f"[Gemini] {model} HTTP {code} (attempt {attempt}/3), retrying in {wait_sec}s...")
                    time.sleep(wait_sec)
                    continue
                raise
    if last_exc:
        raise last_exc
    raise RuntimeError("Gemini generation failed with no model available.")


def find_similar_record(
    picked: dict[str, Any],
    records: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float, set[str]]:
    """Find the most similar historical/archived record using unified compound/concept matcher."""
    cand_cluster = (picked.get("issue_cluster") or "").strip()
    cand_kws_str = " ".join(picked.get("match_keywords") or [])
    return _selector_find_similar(cand_cluster, cand_kws_str, records)


def _has_milestone_hint(picked: dict[str, Any], articles: list[dict[str, Any]]) -> bool:
    kws = [k.lower() for k in (picked.get("match_keywords") or []) if len(k.strip()) >= 2]
    text_pool = f"{picked.get('issue_cluster', '')} {picked.get('reason', '')}"
    for art in articles[:80]:
        t = art.get("title", "")
        if kws and any(k in t.lower() for k in kws):
            text_pool += " " + t
    return _selector_has_milestone(text_pool)


def verify_material_update(
    client: genai.Client,
    picked: dict[str, Any],
    matched_record: dict[str, Any],
    articles: list[dict[str, Any]],
    hours_since: float,
    now_kst: str,
) -> dict[str, Any]:
    """Ask Gemini to strictly judge whether a repeated topic represents a genuine material update."""
    kws = [k.lower() for k in (picked.get("match_keywords") or []) if len(k.strip()) >= 2]
    related_headlines = [
        f"[{a.get('outlet', '')}] {a.get('title', '')}"
        for a in articles
        if kws and any(k in f"{a.get('title', '')} {a.get('summary', '')}".lower() for k in kws)
    ][:12]

    prompt = (
        f"현재 시각: {now_kst}\n"
        f"이전 발행 경과 시간: 약 {hours_since:.1f}시간\n\n"
        f"[이전 발행 이슈]\n{json.dumps(matched_record, ensure_ascii=False, indent=2)}\n\n"
        f"[신규 후보 이슈]\n{json.dumps(picked, ensure_ascii=False, indent=2)}\n\n"
        f"[관련 최신 헤드라인]\n{json.dumps(related_headlines, ensure_ascii=False, indent=2)}"
    )
    res = _call_with_retry(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=MATERIAL_UPDATE_SYSTEM,
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    return _extract_json(res.text)


def evaluate_external_duplicate(
    client: genai.Client,
    picked: dict[str, Any],
    posted_history: list[dict[str, Any]],
    recent_drafts: list[dict[str, Any]],
    articles: list[dict[str, Any]],
    now_dt: datetime,
) -> dict[str, Any]:
    """2-tier external duplicate gate: 5d archive block + 48h hard cooldown + material-update check."""
    now_kst = now_dt.strftime("%Y년 %m월 %d일 %H:%M KST")
    posted_ids = {r.get("draft_id") for r in posted_history if r.get("draft_id")}
    unpublished_drafts = [d for d in recent_drafts if d.get("draft_id") not in posted_ids]

    # Tier 1: Unpublished / passed drafts within last 5 days -> hard block
    draft_match, draft_score, draft_shared = find_similar_record(picked, unpublished_drafts)
    if draft_match:
        return {
            "allowed": False,
            "is_update": False,
            "reason": (
                f"최근 미발행/패스 초안('{draft_match.get('issue_cluster') or draft_match.get('title')}', "
                f"{draft_match.get('date')})과 중복 (공통어: {sorted(draft_shared)}, 유사도 {draft_score:.2f})"
            ),
        }

    # Tier 2: Published history (last 30 posts) -> time cooldown + material update review
    hist_match, hist_score, hist_shared = find_similar_record(picked, posted_history)
    if not hist_match:
        return {"allowed": True, "is_update": False, "reason": "신규 독립 이슈"}

    prev_dt = _parse_kst_date(hist_match.get("date", ""))
    hours_since = (now_dt - prev_dt).total_seconds() / 3600.0 if prev_dt else 999.0

    # Within 48h hard cooldown: block immediately unless decisive milestone words exist
    if hours_since < HARD_COOLDOWN_HOURS and not _has_milestone_hint(picked, articles):
        return {
            "allowed": False,
            "is_update": False,
            "reason": (
                f"48시간 이내 기발행 이슈('{hist_match.get('issue_cluster') or hist_match.get('title')}', "
                f"{hours_since:.1f}시간 전)와 중복 — 중대 결론 키워드 없음 (공통어: {sorted(hist_shared)}, 유사도 {hist_score:.2f})"
            ),
        }

    # Run material-update review (for >=48h matches OR <48h potential breaking milestones)
    verdict = verify_material_update(client, picked, hist_match, articles, hours_since, now_kst)
    allow_update = bool(verdict.get("allow_update"))
    is_milestone = bool(verdict.get("is_breaking_milestone"))

    if hours_since < HARD_COOLDOWN_HOURS:
        if allow_update and is_milestone:
            return {
                "allowed": True,
                "is_update": True,
                "update_context": {
                    "previous_date": hist_match.get("date", ""),
                    "previous_title": hist_match.get("title", ""),
                    "update_summary": verdict.get("update_summary", ""),
                },
                "reason": f"48시간 이내 결정적 전환점 허용: {verdict.get('reason', '')}",
            }
        return {
            "allowed": False,
            "is_update": False,
            "reason": f"48시간 쿨다운 차단 (단순 후속): {verdict.get('reason', '')}",
        }

    if allow_update:
        return {
            "allowed": True,
            "is_update": True,
            "update_context": {
                "previous_date": hist_match.get("date", ""),
                "previous_title": hist_match.get("title", ""),
                "update_summary": verdict.get("update_summary", ""),
            },
            "reason": f"48시간 이후 중대 업데이트 허용: {verdict.get('reason', '')}",
        }

    return {
        "allowed": False,
        "is_update": False,
        "reason": f"중대 변화 없는 단순 후속 차단: {verdict.get('reason', '')}",
    }


def _normalize_posted_history(posted_input: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in posted_input:
        if isinstance(item, dict):
            normalized.append(item)
        elif isinstance(item, str) and item.strip():
            normalized.append({"title": item.strip()})
    return normalized


def _build_category_balance_hint(history: list[dict[str, Any]]) -> str:
    recent = history[-12:]
    counts = {cat: 0 for cat in CATEGORIES}
    last_cat = ""
    for row in recent:
        cat = row.get("category", "")
        if cat in counts:
            counts[cat] += 1
            last_cat = cat

    track_counts = {"core": 0, "buzz": 0}
    for row in history[-10:]:
        t = "buzz" if row.get("track") == "buzz" else "core"
        track_counts[t] += 1

    min_cnt = min(counts.values())
    under = [c for c, cnt in counts.items() if cnt == min_cnt]
    summary = ", ".join(f"{c}: {cnt}회" for c, cnt in counts.items())
    return (
        f"최근 발행 카테고리 분포(최대 12건 기준): {summary}\n"
        f"최근 트랙 분포(최대 10건 기준, 목표 core 80% / buzz 20%): core {track_counts['core']}건 / buzz {track_counts['buzz']}건\n"
        f"직전 발행 카테고리: {last_cat or '없음'}\n"
        f"우선 권장 분야(비중 균형용): {', '.join(under)}"
    )


def select_best_issue(
    client: genai.Client,
    articles: list[dict[str, Any]],
    history: list[dict[str, Any]],
    recent_drafts: list[dict[str, Any]],
    now_kst: str,
    manual_topic: str = "",
    excluded_issues: list[dict[str, str]] | None = None,
    trending_clusters: list[dict[str, Any]] | None = None,
    buzz_clusters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Stage 1: Pick 1 fresh, high-buzz, non-duplicate issue balancing the 4 topic categories."""
    compact_articles = [
        {
            "category": a.get("category", ""),
            "group": a.get("group", ""),
            "outlet": a.get("outlet", a.get("source", "")),
            "title": a.get("title", ""),
            "summary": a.get("summary", "")[:140],
            "published_kst": a.get("published_kst", ""),
        }
        for a in articles[:80]
    ]
    compact_history = [
        {
            "date": h.get("date", ""),
            "category": h.get("category", ""),
            "issue_cluster": h.get("issue_cluster", ""),
            "title": h.get("title", ""),
        }
        for h in history[-20:]
    ]
    posted_ids = {h.get("draft_id") for h in history if h.get("draft_id")}
    compact_drafts = [
        {
            "date": d.get("date", ""),
            "category": d.get("category", ""),
            "issue_cluster": d.get("issue_cluster", ""),
            "title": d.get("title", ""),
        }
        for d in recent_drafts
        if d.get("draft_id") not in posted_ids
    ][-10:]

    balance_hint = _build_category_balance_hint(history)
    topic_hint = (
        f"\n[사용자 지정 주제 — 최우선 반영]: {manual_topic}\n"
        "사용자 지정 주제가 주어졌으므로 중복/카테고리 규칙보다 이 주제를 최우선으로 선택하고 교차 검색어를 작성하세요."
        if manual_topic
        else ""
    )
    exclude_block = ""
    if excluded_issues:
        exclude_block = (
            f"\n[중복 게이트 차단 — 아래 주제는 이번 실행에서 절대 재선정 금지]\n"
            f"{json.dumps(excluded_issues, ensure_ascii=False, indent=2)}\n"
        )

    cluster_block = ""
    if trending_clusters:
        cluster_block = (
            f"\n[정량 평가 핵심 추천 후보 이슈 (core 80%용 — 중복 사전 차단 · 화제성/찬반적합도/신선도/근거/균형 반영)]\n"
            f"{json.dumps(trending_clusters[:18], ensure_ascii=False, indent=2)}\n"
        )
    if buzz_clusters:
        cluster_block += (
            f"\n[화제·생활 추천 후보 이슈 (buzz 20%용 — 팔로워 유입용 생활·소비·문화 갑론을박)]\n"
            f"{json.dumps(buzz_clusters[:6], ensure_ascii=False, indent=2)}\n"
        )

    prompt = (
        f"현재 시각: {now_kst}\n"
        f"{balance_hint}{topic_hint}{exclude_block}{cluster_block}\n"
        f"[이미 발행한 이슈 목록 (같은 사건·단순 후속 보도 중복 금지)]\n"
        f"{json.dumps(compact_history, ensure_ascii=False, indent=2)}\n\n"
        f"[최근 5일 이내 생성·미발행/패스 초안 목록 (재선정 금지)]\n"
        f"{json.dumps(compact_drafts, ensure_ascii=False, indent=2)}\n\n"
        f"[균형 수집된 최신 기사 목록 ({len(compact_articles)}건)]\n"
        f"{json.dumps(compact_articles, ensure_ascii=False, indent=2)}"
    )

    res = _call_with_retry(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SELECT_ISSUE_SYSTEM,
            response_mime_type="application/json",
            temperature=0.25 if excluded_issues else 0.2,
        ),
    )
    picked = _extract_json(res.text)
    if picked.get("category") not in CATEGORIES:
        picked["category"] = "사회·교육·노동"
    return picked


def _enforce_fixed_fields(
    data: dict[str, Any],
    category: str,
    issue_cluster: str,
    is_update: bool,
    track: str = "core",
    tier: str = "",
    priority_score: float = 50.0,
    caption_style: str = "",
) -> dict[str, Any]:
    data["s1Badge"] = "VS 뉴스 · 한눈에 보기"
    data["footer"] = "판단은 독자의 몫"
    data["s1LeftLabel"] = "찬성 측"
    data["s1RightLabel"] = "반대 측"
    data["s2T1LeftTag"] = "찬성 측"
    data["s2T1RightTag"] = "반대 측"
    data["s2T2LeftTag"] = "찬성 측"
    data["s2T2RightTag"] = "반대 측"
    data["category"] = category
    data["issueCluster"] = issue_cluster or data.get("s1Title", "")
    data["isUpdate"] = is_update
    resolved_tier = str(data.get("tier") or tier or "").strip().lower()
    if resolved_tier not in ("major", "mid", "buzz"):
        resolved_tier = "buzz" if str(data.get("track") or track).strip().lower() == "buzz" else "major"
    data["tier"] = resolved_tier
    data["track"] = "buzz" if resolved_tier == "buzz" else "core"
    try:
        data["priorityScore"] = round(float(data.get("priorityScore") or priority_score or 50.0), 1)
    except (TypeError, ValueError):
        data["priorityScore"] = 50.0
    data["captionStyle"] = str(data.get("captionStyle") or caption_style or "").strip()[:32]
    routed_tag, _angle = route_active_topic_tag(
        title=str(data.get("s1Title") or issue_cluster),
        summary=f"{data.get('s1Fact', '')} {data.get('threadsCaption', '')}",
        category=category,
        raw_tag=str(data.get("threadsTopicTag") or ""),
    )
    data["threadsTopicTag"] = routed_tag
    custom_caption = str(data.get("threadsCaption") or "").strip()
    if custom_caption:
        custom_caption = re.sub(r"^\[VS\s*뉴스\]\s*", "", custom_caption).strip()
        data["threadsCaption"] = custom_caption[:490]
    if data.get("pollQuestion"):
        data["pollQuestion"] = str(data["pollQuestion"]).strip()[:100]
    if data.get("pollOptionA"):
        data["pollOptionA"] = str(data["pollOptionA"]).strip()[:25]
    if data.get("pollOptionB"):
        data["pollOptionB"] = str(data["pollOptionB"]).strip()[:25]
    return data


def generate_vs_news_json(
    articles: list[dict[str, Any]],
    posted_titles_or_history: list[Any],
    manual_topic: str = "",
    recent_drafts: list[dict[str, Any]] | None = None,
    full_pool: list[dict[str, Any]] | None = None,
    trending_clusters: list[dict[str, Any]] | None = None,
    buzz_clusters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    api_key = os.environ["GEMINI_API_KEY"]
    client = genai.Client(api_key=api_key)
    now_dt = datetime.now(KST)
    now_kst = now_dt.strftime("%Y년 %m월 %d일 %H:%M KST")
    history = _normalize_posted_history(posted_titles_or_history)
    drafts = list(recent_drafts or [])

    # Stage 1 + Process A: Select 1 balanced, non-duplicate issue (up to 3 attempts, NO silent blocked fallthrough)
    excluded_issues: list[dict[str, str]] = []
    picked: dict[str, Any] = {}
    update_context: dict[str, str] | None = None
    is_update = False
    gate_passed = False

    for attempt in range(1, 4):
        picked = select_best_issue(
            client,
            articles,
            history,
            drafts,
            now_kst,
            manual_topic=manual_topic,
            excluded_issues=excluded_issues,
            trending_clusters=trending_clusters,
            buzz_clusters=buzz_clusters,
        )
        if manual_topic:
            print(f"[DupGate-External] Manual topic override: '{manual_topic}'")
            gate_passed = True
            break

        gate = evaluate_external_duplicate(client, picked, history, drafts, articles, now_dt)
        print(
            f"[DupGate-External] attempt {attempt}/3 | issue='{picked.get('issue_cluster')}' | "
            f"allowed={gate['allowed']} | is_update={gate.get('is_update')} | {gate['reason']}"
        )
        if gate["allowed"]:
            is_update = bool(gate.get("is_update"))
            update_context = gate.get("update_context")
            gate_passed = True
            break

        excluded_issues.append({
            "issue_cluster": picked.get("issue_cluster", ""),
            "reason": gate["reason"],
        })

    if not gate_passed:
        # Deterministic safety fallback: pick #1 pre-verified 'fresh' cluster instead of publishing a blocked duplicate
        fresh_fallback = next(
            (c for c in (trending_clusters or []) if c.get("dedup_status") == "fresh"),
            None,
        )
        if fresh_fallback:
            kws = fresh_fallback.get("keywords") or []
            picked = {
                "issue_cluster": fresh_fallback.get("topic", "")[:18].strip(),
                "category": fresh_fallback.get("category", "사회·교육·노동"),
                "reason": f"3회 중복 차단 후 5축 평가 최상위 신규 이슈 자동 폴백 (score={fresh_fallback.get('score')})",
                "search_queries": [
                    f"{' '.join(kws[:3])} 입장 찬반".strip(),
                    f"{' '.join(kws[:3])} 우려 반대".strip(),
                    " ".join(kws[:4]).strip(),
                ],
                "match_keywords": kws[:4],
            }
            is_update = False
            update_context = None
            print(f"[DupGate-External] Fallback to pre-verified fresh cluster: '{picked['issue_cluster']}'")
        else:
            raise RuntimeError("External duplicate gate blocked all 3 Stage-1 attempts and no fresh fallback cluster was available.")

    issue_cluster = picked.get("issue_cluster", "").strip()
    raw_category = picked.get("category", "사회·교육·노동")
    category = validate_category_fit(
        raw_category,
        title=issue_cluster,
        issue_cluster=issue_cluster,
        summary_text=picked.get("reason", ""),
    )
    if category != raw_category:
        print(f"[CategoryGuard] Corrected '{raw_category}' -> '{category}' for issue='{issue_cluster}'")
    search_queries = picked.get("search_queries") or ([manual_topic] if manual_topic else [issue_cluster])
    match_keywords = picked.get("match_keywords") or []

    print(
        f"[Stage 1] Selected issue: '{issue_cluster}' | category={category} | "
        f"is_update={is_update} | reason={picked.get('reason', '')}"
    )

    # Stage 2: Deep cross-outlet collection (full RSS pool + Google News + direct snippets)
    focused_articles = collect_issue_context(
        search_queries=search_queries,
        match_keywords=match_keywords,
        base_articles=full_pool or articles,
        max_articles=20,
        max_per_outlet=2,
        fetch_snippets=True,
    )
    outlets_used = sorted({a.get("outlet", a.get("source", "")) for a in focused_articles})
    rich_count = sum(1 for a in focused_articles if len(a.get("summary", "")) >= 30)
    print(
        f"[Stage 2] Cross-outlet dossier: {len(focused_articles)} articles "
        f"(with_summary={rich_count}/{len(focused_articles)}) from {len(outlets_used)} outlets: {outlets_used[:10]}"
    )

    dossier = focused_articles if len(focused_articles) >= 3 else articles[:45]
    articles_text = json.dumps(dossier, ensure_ascii=False, indent=2)

    update_hint = ""
    if update_context:
        update_hint = (
            f"\n[중대 상황 변화 업데이트 지침]\n"
            f"- 이전 발행({update_context.get('previous_date')}): {update_context.get('previous_title')}\n"
            f"- 새로 바뀐 핵심 변화: {update_context.get('update_summary')}\n"
            f"- 1장 s1Fact에 이전 상황 대비 무엇이 새로 달라졌는지 명확히 반영하세요.\n"
        )

    # Build framing, active tag & rotating caption style guidance from recent drafts/history
    recent_captions = [
        str(d.get("caption") or "").strip()
        for d in drafts[-8:]
        if str(d.get("caption") or "").strip()
    ]
    for h in history[-5:]:
        hc = str(h.get("caption") or "").strip()
        if hc and hc not in recent_captions:
            recent_captions.append(hc)
    recent_styles = [
        str(d.get("caption_style") or "").strip()
        for d in drafts[-4:]
        if str(d.get("caption_style") or "").strip()
    ]
    next_style = pick_next_caption_style(recent_captions, recent_styles)
    rec_tag, angle_hint = route_active_topic_tag(
        title=issue_cluster,
        summary=picked.get("reason", "") + " " + " ".join(a.get("title", "") for a in dossier[:3]),
        category=category,
    )
    matched_cluster = next(
        (c for c in (list(trending_clusters or []) + list(buzz_clusters or [])) if c.get("topic") and (c.get("topic") in issue_cluster or issue_cluster in c.get("topic"))),
        None,
    )
    picked_tier = str(
        (matched_cluster or {}).get("tier")
        or ("buzz" if str(picked.get("track", "")).strip().lower() == "buzz" else "mid")
    ).strip().lower()
    if picked_tier not in ("major", "mid", "buzz"):
        picked_tier = "major"
    picked_score = float((matched_cluster or {}).get("score") or 50.0)
    recent_caps_block = (
        "\n[최근 5건 캡션 — 도입부·어미·문장 구조 반복 절대 금지]\n"
        + "\n".join(f"- {c[:120]}" for c in recent_captions[-5:])
        + "\n"
        if recent_captions
        else ""
    )

    # Stage 3 - Pass 1: Draft strictly balanced 3-slide VS News JSON
    p1_prompt = (
        f"현재 시각: {now_kst}\n"
        f"[선정된 핵심 이슈]: {issue_cluster}\n"
        f"[카테고리]: {category} | [티어]: {picked_tier}\n"
        f"[권장 활성 태그]: {rec_tag} (threadsTopicTag에 그대로 사용)\n"
        f"[권장 프레이밍 관점]: {angle_hint} (캡션 첫 문장 훅을 이 관점으로 정렬)\n"
        f"[권장 캡션 스타일]: id={next_style['id']} — {next_style['guide']}\n"
        f"[선정 배경]: {picked.get('reason', '')}{update_hint}{recent_caps_block}\n\n"
        f"[교차 수집된 다매체 원문 기사 목록 ({len(dossier)}건)]\n{articles_text}"
    )
    res1 = _call_with_retry(
        client,
        contents=p1_prompt,
        config=types.GenerateContentConfig(
            system_instruction=PASS1_SYSTEM,
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )
    draft1 = _extract_json(res1.text)

    # Process B (check #1): Scan Pass 1 draft for internal cross-slide repetition + length + caption/poll policy
    dup_warnings_1 = detect_internal_duplications(draft1)
    len_warnings_1 = [f"[글자수 초과] {w}" for w in validate_card_field_lengths(draft1)]
    cap_warnings_1 = validate_threads_caption(draft1.get("threadsCaption", ""), recent_captions)
    poll_warnings_1 = validate_poll_fields(
        draft1.get("pollQuestion", ""), draft1.get("pollOptionA", ""), draft1.get("pollOptionB", "")
    )
    all_warnings_1 = (
        dup_warnings_1
        + len_warnings_1
        + [f"[캡션] {w}" for w in cap_warnings_1]
        + [f"[투표] {w}" for w in poll_warnings_1]
    )
    print(f"[DupGate-Internal] Pass 1 warnings: {len(all_warnings_1)} -> {all_warnings_1}")
    dup_block = (
        f"\n[자동 감지된 슬라이드 내부 중복 및 캡션 정책 경고 — 반드시 모두 해소]\n"
        + "\n".join(f"- {w}" for w in all_warnings_1)
        + "\n"
        if all_warnings_1
        else "\n[자동 감지된 슬라이드 내부 중복 경고]: 없음 (그래도 1·2·3장 역할 분리 재확인)\n"
    )

    # Stage 3 - Pass 2: Fact audit, neutrality check & internal duplication removal
    p2_prompt = (
        f"현재 시각: {now_kst}\n"
        f"[선정된 핵심 이슈]: {issue_cluster} ({category}, tier={picked_tier})\n"
        f"[권장 활성 태그]: {rec_tag} | [프레이밍 관점]: {angle_hint}\n"
        f"[권장 캡션 스타일]: id={next_style['id']} — {next_style['guide']}{recent_caps_block}{dup_block}\n"
        f"[1차 초안 JSON]\n{json.dumps(draft1, ensure_ascii=False, indent=2)}\n\n"
        f"[교차 수집된 원문 기사 목록]\n{articles_text}"
    )
    res2 = _call_with_retry(
        client,
        contents=p2_prompt,
        config=types.GenerateContentConfig(
            system_instruction=PASS2_SYSTEM,
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    final_data = _extract_json(res2.text)

    # Process B (check #2): If overlaps, overlong fields, or caption/poll violations remain after Pass 2, run 1 revision
    dup_warnings_2 = detect_internal_duplications(final_data)
    len_warnings_2 = [f"[글자수 초과] {w}" for w in validate_card_field_lengths(final_data)]
    cap_warnings_2 = validate_threads_caption(final_data.get("threadsCaption", ""), recent_captions)
    poll_warnings_2 = validate_poll_fields(
        final_data.get("pollQuestion", ""), final_data.get("pollOptionA", ""), final_data.get("pollOptionB", "")
    )
    all_warnings_2 = (
        dup_warnings_2
        + len_warnings_2
        + [f"[캡션] {w}" for w in cap_warnings_2]
        + [f"[투표] {w}" for w in poll_warnings_2]
    )
    print(f"[DupGate-Internal] Pass 2 warnings: {len(all_warnings_2)} -> {all_warnings_2}")
    if all_warnings_2:
        p3_prompt = (
            f"현재 시각: {now_kst}\n"
            f"[아래 슬라이드 내부 중복 및 캡션 경고가 아직 남아 있습니다. 해당 필드의 중복·금지 표현을 반드시 제거하세요.]\n"
            + "\n".join(f"- {w}" for w in all_warnings_2)
            + f"\n\n[현재 JSON]\n{json.dumps(final_data, ensure_ascii=False, indent=2)}\n\n"
            f"[교차 수집된 원문 기사 목록]\n{articles_text}"
        )
        res3 = _call_with_retry(
            client,
            contents=p3_prompt,
            config=types.GenerateContentConfig(
                system_instruction=PASS2_SYSTEM,
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        final_data = _extract_json(res3.text)
        dup_warnings_3 = detect_internal_duplications(final_data)
        len_warnings_3 = validate_card_field_lengths(final_data)
        cap_warnings_3 = validate_threads_caption(final_data.get("threadsCaption", ""), recent_captions)
        print(f"[DupGate-Internal] Post-revision warnings: {len(dup_warnings_3) + len(len_warnings_3) + len(cap_warnings_3)} -> {dup_warnings_3 + len_warnings_3 + cap_warnings_3}")

    picked_track = "buzz" if picked_tier == "buzz" else "core"
    return _enforce_fixed_fields(
        final_data,
        category,
        issue_cluster,
        is_update,
        track=picked_track,
        tier=picked_tier,
        priority_score=picked_score,
        caption_style=next_style["id"],
    )
