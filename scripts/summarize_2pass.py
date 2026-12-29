"""3-Stage balanced VS News generator: Issue Selection -> Cross-Outlet Search -> 2-Pass Dry Summary & Fact Audit."""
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

KST = timezone(timedelta(hours=9))
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-2.5-flash-lite").split(",")
    if m.strip()
]

CATEGORY_TO_TAG = {
    "정치": "정치뉴스",
    "경제·부동산": "경제",
    "사회·교육·노동": "사회",
    "IT·생활·국제": "시사",
}

SELECT_ISSUE_SYSTEM = """당신은 한국 중립 시사 채널 '이슈밸(@issue.balance)'의 데스크 편집장입니다.
균형 수집된 최신 기사 목록에서 오늘 독자들이 가장 관심 가질 만한 **새로운 찬반(VS) 핵심 이슈 1건**을 선정하세요.

[이슈 선정 핵심 원칙]
1. 화제성 및 찬반 선명도 우선: 여러 언론사가 동시에 다루며 **'찬성 측 vs 반대 측'** 포지션으로 핵심 쟁점을 명확히 대비할 수 있는 굵직한 이슈를 우선 고릅니다.
2. 상위 사건 단위 중복 절대 금지 (세부 쪼개기 차단):
   - '이미 발행한 이슈 목록'과 **같은 큰 사건·인물·법안·정책의 후속 절차나 하위 공방**은 절대 고르지 마세요.
   - 예: 이미 'OO 탄핵심판'을 다뤘다면 '탄핵심판 첫 변론기일', '자료 제출 공방', '탄핵 비용 논란', '대학가 탄핵 결의'처럼 같은 사건을 세부적으로 쪼갠 기사는 모두 제외하고 완전히 다른 독립된 이슈를 선정하세요.
3. 4개 분야 균형 유지 (정치 / 경제·부동산 / 사회·교육·노동 / IT·생활·국제):
   - 특정 분야(특히 정치)에 쏠리지 않고 4개 분야가 전체적으로 비슷한 비중이 되도록 선정하세요.
   - 화제성이 비슷한 이슈가 여러 개라면, **직전 발행 카테고리와 다른 분야** 및 **최근 발행 횟수가 적은 분야**를 우선 선택합니다.
   - 단, 사회 전체를 뒤흔드는 압도적 규모의 신규 이슈가 있을 때는 예외를 허용합니다.
4. 단신·가십·범죄 단순 사건 제외: 단순 사건사고·연예·가십은 제외하고, 정책·제도·사회적 가치·시장 이해관계가 맞붙는 이슈를 고르세요.

반드시 아래 JSON만 출력하세요:
{
  "issue_cluster": "상위 사건/주제 핵심명 (8~18자, 추후 중복 차단 기준)",
  "category": "정치 또는 경제·부동산 또는 사회·교육·노동 또는 IT·생활·국제 중 정확히 1개",
  "reason": "선정 이유 1줄 (다수 매체 보도 여부와 핵심 찬반 구도)",
  "search_queries": [
    "핵심 이슈 키워드 + 입장/찬반 (교차 기사 검색용 1)",
    "핵심 이슈 키워드 + 우려/반대 또는 다른 시각 (교차 기사 검색용 2)",
    "핵심 이슈 키워드 + 업계/전문가/일정/수치 (교차 기사 검색용 3)"
  ],
  "match_keywords": ["이슈 관련 핵심 키워드 2~4개"]
}
"""

PASS1_SYSTEM = """당신은 한국 중립 시사 채널 '이슈밸(@issue.balance)'의 'VS 뉴스' 수석 에디터입니다.
지정된 핵심 이슈와 다수 언론사의 교차 기사 목록을 바탕으로, 양측 입장을 공정하게 대비하는 3장 캐러셀용 JSON을 작성하세요.

[절대 준수 원칙]
1. 건조체 중립 문체: 감정적 형용사(충격, 경악, 논란, 무리수, 맹비난 등)와 해석을 완전히 빼고, 건조하고 밋밋한 보도 문체만 사용합니다.
2. 포지션 고정 (찬성 측 vs 반대 측): 정당(여야) 대결 구도로 라벨을 붙이지 말고, 모든 이슈에서 왼쪽은 반드시 **"찬성 측"**, 오른쪽은 반드시 **"반대 측"**으로 고정합니다. (누가 그 입장인지 필요할 때는 주장 본문 안에 간결하게 녹이세요.)
3. 좌우 분량 대칭: 좌우 텍스트 분량은 글자 수 기준 ±15% 이내로 대칭을 맞춥니다.
4. 핵심 쟁점 2축 대비 (카드 2장 핵심 규칙):
   - s2Topic1과 s2Topic2는 같은 주장을 말만 바꿔 세부적으로 쪼개지 말고, **서로 다른 차원의 핵심 쟁점 2가지**로 구성하세요.
   - 각 쟁점마다 왜 찬성하는지(찬성 측) vs 왜 반대·우려하는지(반대 측) 근거를 직접 맞붙여 대비하세요.
   - 예: '01. 기대 효과와 실효성' vs '02. 비용 부담과 부작용' / '01. 제도 도입 취지' vs '02. 현장 적용과 형평성'
5. 제3주체 분리: 양측 당사자 외에 별도 주체(전문가·기관·시민·업계·법원 등)가 있으면 반드시 3장(s3ThirdLabel, s3ThirdPoints)에 분리 표기합니다.
6. 변동 수치 기준시점 병기: 진행 중인 변동 수치(인원, 비율, 조사 결과 등)는 반드시 기준 시점을 괄호로 병기합니다. 예: 49개 대학 결의(29일 오전 기준)
7. 환각 절대 금지: 제공된 기사 목록에 없는 수치, 날짜, 인용구, 인명, 단체명을 절대 지어내지 마세요.
8. 다매체 출처: sourceUrls에는 가능하면 **서로 다른 언론사 2~4곳**의 기사 URL을 골고루 담으세요.

반드시 아래 JSON 스키마만 출력하세요:
{
  "s1Badge": "VS 뉴스 · 한눈에 보기",
  "s1Title": "20~30자 핵심 제목",
  "s1Fact": "제목에 없는 1차 팩트 요약 1~2줄 (50~80자)",
  "s1LeftLabel": "찬성 측",
  "s1LeftQuote": "“찬성 측 핵심 주장 한 줄 (22~30자)”",
  "s1LeftSub": "찬성 핵심 근거 1 (18~26자)\\n찬성 핵심 근거 2 (18~26자)",
  "s1RightLabel": "반대 측",
  "s1RightQuote": "“반대 측 핵심 주장 한 줄 (22~30자)”",
  "s1RightSub": "반대 핵심 근거 1 (18~26자)\\n반대 핵심 근거 2 (18~26자)",
  "s2Topic1": "01. 첫 번째 큰 쟁점 차원 (10~18자)",
  "s2T1LeftTag": "찬성 측",
  "s2T1LeftText": "찬성 논리 22~32자",
  "s2T1RightTag": "반대 측",
  "s2T1RightText": "반대 논리 22~32자",
  "s2Topic2": "02. 두 번째 다른 차원의 쟁점 (10~18자)",
  "s2T2LeftTag": "찬성 측",
  "s2T2LeftText": "찬성 논리 22~32자",
  "s2T2RightTag": "반대 측",
  "s2T2RightText": "반대 논리 22~32자",
  "s3ThirdLabel": "제3주체 또는 전문가·기관",
  "s3ThirdPoints": "주체1: 핵심 입장 (25~38자)\\n주체2: 핵심 입장 (25~38자)",
  "s3Dissent": "내부 이견이나 추가 변수 1줄 (20~35자)",
  "s3Schedule": "향후 지켜볼 일정·변수 1줄 (20~35자)",
  "footer": "판단은 독자의 몫",
  "threadsTopicTag": "정치뉴스 또는 경제 또는 사회 또는 시사 중 1개",
  "sourceUrls": ["서로 다른 언론사 기사 URL 2~4개"]
}
"""

PASS2_SYSTEM = """당신은 '이슈밸'의 팩트체크 및 중립성 감사관입니다.
1차 초안 JSON과 교차 수집된 원문 기사 목록을 대조해 다음 6가지를 엄격히 검증하고 수정된 최종 JSON만 출력하세요.
1. 환각 검증: 원문 기사에 없는 숫자·날짜·발언·단체명이 있으면 즉시 제거하거나 원문 확인 내용으로 수정.
2. 기준시점 검증: 실시간 변동 수치(집회 인원, 대학 수, 여론조사, 시세 등)에 기준 날짜/시점이 빠졌으면 보완.
3. 편향/감정어 제거: 감정적 형용사나 한쪽 언론사 프레이밍에 치우친 표현을 완전히 건조한 표현으로 교정.
4. 분량 대칭: s1LeftQuote↔s1RightQuote, s1LeftSub↔s1RightSub, s2T1/T2 좌우 텍스트 길이가 비슷하게 조정.
5. 쟁점 중복·세부 쪼개기 방지: s2Topic1과 s2Topic2가 같은 주장을 말만 바꿔 반복하고 있다면 서로 다른 차원의 쟁점으로 명확히 구분.
6. 고정값 유지: s1Badge는 반드시 "VS 뉴스 · 한눈에 보기", footer는 반드시 "판단은 독자의 몫", 1·2장 좌우 라벨/태그는 반드시 왼쪽 "찬성 측", 오른쪽 "반대 측"으로 고정.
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


def _normalize_posted_history(posted_input: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in posted_input:
        if isinstance(item, dict):
            normalized.append(item)
        elif isinstance(item, str) and item.strip():
            normalized.append({"title": item.strip()})
    return normalized


def _build_category_balance_hint(history: list[dict[str, Any]]) -> str:
    recent = history[-8:]
    counts = {cat: 0 for cat in CATEGORIES}
    last_cat = ""
    for row in recent:
        cat = row.get("category", "")
        if cat in counts:
            counts[cat] += 1
            last_cat = cat

    min_cnt = min(counts.values())
    under = [c for c, cnt in counts.items() if cnt == min_cnt]
    summary = ", ".join(f"{c}: {cnt}회" for c, cnt in counts.items())
    return (
        f"최근 발행 카테고리 분포(최대 8건 기준): {summary}\n"
        f"직전 발행 카테고리: {last_cat or '없음'}\n"
        f"우선 권장 분야(비중 균형용): {', '.join(under)}"
    )


def select_best_issue(
    client: genai.Client,
    articles: list[dict[str, Any]],
    history: list[dict[str, Any]],
    now_kst: str,
    manual_topic: str = "",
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

    balance_hint = _build_category_balance_hint(history)
    topic_hint = (
        f"\n[사용자 지정 주제 — 최우선 반영]: {manual_topic}\n"
        "사용자 지정 주제가 주어졌으므로 중복/카테고리 규칙보다 이 주제를 최우선으로 선택하고 교차 검색어를 작성하세요."
        if manual_topic
        else ""
    )

    prompt = (
        f"현재 시각: {now_kst}\n"
        f"{balance_hint}{topic_hint}\n\n"
        f"[이미 발행한 이슈 목록 (같은 사건·후속 세부 보도 중복 절대 금지)]\n"
        f"{json.dumps(compact_history, ensure_ascii=False, indent=2)}\n\n"
        f"[균형 수집된 최신 기사 목록 ({len(compact_articles)}건)]\n"
        f"{json.dumps(compact_articles, ensure_ascii=False, indent=2)}"
    )

    res = _call_with_retry(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SELECT_ISSUE_SYSTEM,
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )
    picked = _extract_json(res.text)
    if picked.get("category") not in CATEGORIES:
        picked["category"] = "사회·교육·노동"
    return picked


def generate_vs_news_json(
    articles: list[dict[str, Any]],
    posted_titles_or_history: list[Any],
    manual_topic: str = "",
) -> dict[str, Any]:
    api_key = os.environ["GEMINI_API_KEY"]
    client = genai.Client(api_key=api_key)
    now_kst = datetime.now(KST).strftime("%Y년 %m월 %d일 %H:%M KST")
    history = _normalize_posted_history(posted_titles_or_history)

    # Stage 1: Select 1 balanced, non-duplicate top issue + cross-perspective search queries
    picked = select_best_issue(client, articles, history, now_kst, manual_topic=manual_topic)
    issue_cluster = picked.get("issue_cluster", "").strip()
    category = picked.get("category", "사회·교육·노동")
    search_queries = picked.get("search_queries") or ([manual_topic] if manual_topic else [issue_cluster])
    match_keywords = picked.get("match_keywords") or []

    print(
        f"[Stage 1] Selected issue: '{issue_cluster}' | category={category} | "
        f"reason={picked.get('reason', '')}"
    )

    # Stage 2: Deep cross-outlet collection for the selected issue
    focused_articles = collect_issue_context(
        search_queries=search_queries,
        match_keywords=match_keywords,
        base_articles=articles,
        max_articles=20,
        max_per_outlet=2,
    )
    outlets_used = sorted({a.get("outlet", a.get("source", "")) for a in focused_articles})
    print(f"[Stage 2] Cross-outlet dossier: {len(focused_articles)} articles from {len(outlets_used)} outlets: {outlets_used[:10]}")

    dossier = focused_articles if len(focused_articles) >= 3 else articles[:45]
    articles_text = json.dumps(dossier, ensure_ascii=False, indent=2)

    # Stage 3 - Pass 1: Draft strictly balanced 3-slide VS News JSON from cross-outlet dossier
    p1_prompt = (
        f"현재 시각: {now_kst}\n"
        f"[선정된 핵심 이슈]: {issue_cluster}\n"
        f"[카테고리]: {category}\n"
        f"[선정 배경]: {picked.get('reason', '')}\n\n"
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

    # Stage 3 - Pass 2: Fact audit, neutrality check & anti-detail-splitting review
    p2_prompt = (
        f"현재 시각: {now_kst}\n"
        f"[선정된 핵심 이슈]: {issue_cluster} ({category})\n\n"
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

    final_data["s1Badge"] = "VS 뉴스 · 한눈에 보기"
    final_data["footer"] = "판단은 독자의 몫"
    final_data["s1LeftLabel"] = "찬성 측"
    final_data["s1RightLabel"] = "반대 측"
    final_data["s2T1LeftTag"] = "찬성 측"
    final_data["s2T1RightTag"] = "반대 측"
    final_data["s2T2LeftTag"] = "찬성 측"
    final_data["s2T2RightTag"] = "반대 측"
    final_data["category"] = category
    final_data["issueCluster"] = issue_cluster or final_data.get("s1Title", "")
    if not final_data.get("threadsTopicTag"):
        final_data["threadsTopicTag"] = CATEGORY_TO_TAG.get(category, "시사")

    return final_data
