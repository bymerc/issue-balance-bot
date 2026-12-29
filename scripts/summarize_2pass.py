"""2-Pass dry, strictly non-partisan VS News JSON generator & fact auditor using Gemini API."""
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

KST = timezone(timedelta(hours=9))
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-2.5-flash-lite").split(",") if m.strip()]

PASS1_SYSTEM = """당신은 한국 중립 시사 채널 '이슈밸(@issue.balance)'의 'VS 뉴스' 수석 에디터입니다.
아래 기사 목록에서 오늘 양측 입장이 가장 선명하게 맞붙는 핵심 이슈 1건을 선정해 3장 캐러셀용 JSON을 작성하세요.

[절대 준수 원칙]
1. 감정적 형용사(충격, 경악, 논란, 무리수, 맹비난 등)와 해석을 완전히 빼고, 건조하고 밋밋한 보도 문체만 사용합니다.
2. 정당 연상 색상이나 'A / B' 우선순위 표기를 절대 쓰지 않습니다.
3. 좌우 분량은 글자 수 기준 ±15% 이내로 대칭을 맞춥니다.
4. 여야 외에 별도 주체(당사자·기관·시민·학생 단체 등)가 있으면 반드시 3장(s3ThirdLabel, s3ThirdPoints)에 분리 표기합니다.
5. 진행 중인 변동 수치(참가 인원, 참여 대학 수 등)는 반드시 기준 시점을 괄호로 병기합니다. 예: 49개 대학 결의(29일 오전 기준)
6. 기사 원문에 없는 수치, 날짜, 인용구, 인명을 절대 지어내지 마세요.
7. 이미 발행한 이슈 목록과 겹치는 주제는 피하고 새로운 이슈를 선정하세요.

반드시 아래 JSON 스키마만 출력하세요:
{
  "s1Badge": "VS 뉴스 · 한눈에 보기",
  "s1Title": "20~30자 핵심 제목",
  "s1Fact": "제목에 없는 1차 팩트 요약 1~2줄 (50~80자)",
  "s1LeftLabel": "왼쪽 주체 (예: 여당 · 추진 측)",
  "s1LeftQuote": "“왼쪽 핵심 주장 한 줄 (22~30자)”",
  "s1LeftSub": "보조 근거 1 (18~26자)\\n보조 근거 2 (18~26자)",
  "s1RightLabel": "오른쪽 주체 (예: 야당 · 반대 측)",
  "s1RightQuote": "“오른쪽 핵심 주장 한 줄 (22~30자)”",
  "s1RightSub": "보조 근거 1 (18~26자)\\n보조 근거 2 (18~26자)",
  "s2Topic1": "01. 첫 번째 핵심 쟁점 (10~18자)",
  "s2T1LeftTag": "왼쪽 측 (3~6자)",
  "s2T1LeftText": "왼쪽 논리 22~32자",
  "s2T1RightTag": "오른쪽 측 (3~6자)",
  "s2T1RightText": "오른쪽 논리 22~32자",
  "s2Topic2": "02. 두 번째 핵심 쟁점 (10~18자)",
  "s2T2LeftTag": "왼쪽 측 (3~6자)",
  "s2T2LeftText": "왼쪽 논리 22~32자",
  "s2T2RightTag": "오른쪽 측 (3~6자)",
  "s2T2RightText": "오른쪽 논리 22~32자",
  "s3ThirdLabel": "제3주체 또는 기관 (정당과 분리)",
  "s3ThirdPoints": "주체1: 핵심 입장 (25~38자)\\n주체2: 핵심 입장 (25~38자)",
  "s3Dissent": "내부 이견이나 추가 변수 1줄 (20~35자)",
  "s3Schedule": "향후 지켜볼 일정·변수 1줄 (20~35자)",
  "footer": "판단은 독자의 몫",
  "threadsTopicTag": "정치뉴스 또는 경제 또는 시사 중 1개",
  "sourceUrls": ["참고한 기사 URL 2~4개"]
}
"""

PASS2_SYSTEM = """당신은 '이슈밸'의 팩트체크 및 중립성 감사관입니다.
1차 초안 JSON과 원문 기사 목록을 대조해 다음 5가지를 엄격히 검증하고 수정된 최종 JSON만 출력하세요.
1. 환각 검증: 원문 기사에 없는 숫자·날짜·발언·단체명이 있으면 즉시 제거하거나 원문 확인 내용으로 수정.
2. 기준시점 검증: 실시간 변동 수치(집회 인원, 대학 수, 여론조사 등)에 기준 날짜/시점이 빠졌으면 보완.
3. 편향/감정어 제거: 감정적 형용사나 한쪽에 유리한 표현을 완전히 건조한 표현으로 교정.
4. 분량 대칭: s1LeftQuote↔s1RightQuote, s1LeftSub↔s1RightSub, s2T1/T2 좌우 텍스트 길이가 비슷하게 조정.
5. 고정값 유지: s1Badge는 반드시 "VS 뉴스 · 한눈에 보기", footer는 반드시 "판단은 독자의 몫".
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


def generate_vs_news_json(
    articles: list[dict[str, Any]],
    posted_titles: list[str],
    manual_topic: str = "",
) -> dict[str, Any]:
    api_key = os.environ["GEMINI_API_KEY"]
    client = genai.Client(api_key=api_key)
    now_kst = datetime.now(KST).strftime("%Y년 %m월 %d일 %H:%M KST")

    articles_text = json.dumps(articles[:45], ensure_ascii=False, indent=2)
    posted_text = json.dumps(posted_titles, ensure_ascii=False)
    topic_hint = f"\n[사용자 지정 주제 우선]: {manual_topic}" if manual_topic else ""

    p1_prompt = (
        f"현재 시각: {now_kst}\n"
        f"이미 발행한 이슈(중복 금지): {posted_text}{topic_hint}\n\n"
        f"수집된 최신 기사 목록:\n{articles_text}"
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

    p2_prompt = (
        f"현재 시각: {now_kst}\n\n"
        f"[1차 초안 JSON]\n{json.dumps(draft1, ensure_ascii=False, indent=2)}\n\n"
        f"[원문 기사 목록]\n{articles_text}"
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
    if not final_data.get("threadsTopicTag"):
        final_data["threadsTopicTag"] = "정치뉴스"

    return final_data
