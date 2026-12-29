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

HARD_COOLDOWN_HOURS = 48
BREAKING_MILESTONE_HINTS = (
    "선고", "인용", "기각", "가결", "부결", "통과", "철회", "폐기",
    "타결", "합의", "확정", "파업", "휴진", "구속", "기소", "사퇴", "파면",
)

STOPWORDS = {
    "정부", "국회", "추진", "개편", "논란", "공방", "이슈", "발표", "검토",
    "방침", "관련", "대한", "위해", "두고", "대해", "오늘", "최근", "한국",
    "국내", "문제", "우려", "반대", "찬성", "입장", "주장", "지적", "제기",
    "필요", "가능", "수준", "기준", "상황", "계획", "예정", "방안", "대응",
    "측은", "에서는", "한다는", "이라는", "된다는", "있다는", "없다는", "것으로",
    "위해서", "따르면", "가운데", "향후", "추가", "보완", "개선", "유지", "확대",
    "축소", "강화", "완화", "도입", "시행", "적용", "논의", "평가", "효과",
}

PARTICLE_SUFFIX_RE = re.compile(
    r"(에서는|으로는|에서도|부터는|까지는|이라고|이라는|에서|으로|에게|까지|부터|보다|처럼|으로|은|는|이|가|을|를|의|에|로|와|과|도|만|측)$"
)
NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:조|억|천만|백만|만|천|%|명|개|건|년|개월|일|원|배)?")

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
4. 단신·가십·단순 사건사고 제외: 정책·제도·사회적 가치·시장 이해관계가 맞붙는 이슈를 고르세요.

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

반드시 아래 JSON 스키마만 출력하세요:
{
  "s1Badge": "VS 뉴스 · 한눈에 보기",
  "s1Title": "20~30자 핵심 제목",
  "s1Fact": "제목에 없는 1차 팩트 요약 1~2줄 (50~80자)",
  "s1LeftLabel": "찬성 측",
  "s1LeftQuote": "“찬성 측 핵심 주장 한 줄 (22~30자)”",
  "s1LeftSub": "찬성 핵심 방향 1 (18~26자, 구체 수치는 2장으로)\\n찬성 핵심 방향 2 (18~26자)",
  "s1RightLabel": "반대 측",
  "s1RightQuote": "“반대 측 핵심 주장 한 줄 (22~30자)”",
  "s1RightSub": "반대 핵심 방향 1 (18~26자, 구체 수치는 2장으로)\\n반대 핵심 방향 2 (18~26자)",
  "s2Topic1": "01. 첫 번째 큰 쟁점 차원 (10~18자)",
  "s2T1LeftTag": "찬성 측",
  "s2T1LeftText": "1장에 없는 구체 근거·수치 기반 찬성 논리 (22~32자)",
  "s2T1RightTag": "반대 측",
  "s2T1RightText": "1장에 없는 구체 근거·수치 기반 반대 논리 (22~32자)",
  "s2Topic2": "02. 두 번째 다른 차원의 쟁점 (10~18자)",
  "s2T2LeftTag": "찬성 측",
  "s2T2LeftText": "쟁점1·1장과 겹치지 않는 찬성 논리 (22~32자)",
  "s2T2RightTag": "반대 측",
  "s2T2RightText": "쟁점1·1장과 겹치지 않는 반대 논리 (22~32자)",
  "s3ThirdLabel": "제3주체 또는 전문가·기관",
  "s3ThirdPoints": "주체1: 1·2장과 다른 새로운 시선 (25~38자)\\n주체2: 1·2장과 다른 새로운 시선 (25~38자)",
  "s3Dissent": "s3ThirdPoints와 겹치지 않는 내부 이견·추가 변수 1줄 (20~35자)",
  "s3Schedule": "향후 지켜볼 구체적 일정·변수 1줄 (20~35자)",
  "footer": "판단은 독자의 몫",
  "threadsTopicTag": "정치뉴스 또는 경제 또는 사회 또는 시사 중 1개",
  "sourceUrls": ["서로 다른 언론사 기사 URL 2~4개"]
}
"""

PASS2_SYSTEM = """당신은 '이슈밸'의 팩트체크·중립성·중복 제거 감사관입니다.
1차 초안 JSON과 교차 수집된 원문 기사 목록, 그리고 자동 감지된 내부 중복 경고를 대조해 다음 7가지를 엄격히 검증하고 수정된 최종 JSON만 출력하세요.
1. 환각 검증: 원문 기사에 없는 숫자·날짜·발언·단체명이 있으면 즉시 제거하거나 원문 확인 내용으로 수정.
2. 기준시점 검증: 실시간 변동 수치(집회 인원, 대학 수, 여론조사, 시세 등)에 기준 날짜/시점이 빠졌으면 보완.
3. 편향/감정어 제거: 감정적 형용사나 한쪽 언론사 프레이밍에 치우친 표현을 완전히 건조한 표현으로 교정.
4. 분량 대칭: s1LeftQuote↔s1RightQuote, s1LeftSub↔s1RightSub, s2T1/T2 좌우 텍스트 길이가 비슷하게 조정.
5. 슬라이드 간 중복 제거 (최우선):
   - 자동 감지된 중복 경고 목록이 있다면 반드시 모든 지적 항목을 해소하세요.
   - 1장에서 쓴 구체 수치·표현을 2장에서 반복하지 말고, 1장은 큰 방향/프레임으로 추상화하고 2장에 구체 수치·근거를 배치하세요.
   - 3장의 s3ThirdPoints와 s3Dissent가 1·2장 논리를 되풀이하거나 서로 겹치면 완전히 새로운 제3자 관점·추가 변수로 교체하세요.
6. 쟁점 2축 분리: s2Topic1과 s2Topic2가 같은 논리를 말만 바꿔 반복하고 있다면 서로 다른 차원의 쟁점으로 명확히 구분.
7. 고정값 유지: s1Badge는 반드시 "VS 뉴스 · 한눈에 보기", footer는 반드시 "판단은 독자의 몫", 1·2장 좌우 라벨/태그는 반드시 왼쪽 "찬성 측", 오른쪽 "반대 측"으로 고정.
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


def _extract_keywords(text: str) -> set[str]:
    """Extract normalized meaningful Korean/alphanumeric keywords for duplicate checks."""
    cleaned = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", text or "")
    tokens: set[str] = set()
    for raw in cleaned.split():
        tok = PARTICLE_SUFFIX_RE.sub("", raw.lower().strip())
        if len(tok) < 2 or tok in STOPWORDS or tok.isdigit():
            continue
        tokens.add(tok)
    return tokens


def _char_bigrams(text: str) -> set[str]:
    compact = re.sub(r"[^0-9A-Za-z가-힣]", "", (text or "").lower())
    if len(compact) < 2:
        return set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _extract_number_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for m in NUMBER_TOKEN_RE.findall(text or ""):
        norm = re.sub(r"\s+", "", m).lower()
        # Ignore trivial single-digit ordering markers like "1", "2", "01", "02"
        if re.fullmatch(r"0?[1-3]", norm):
            continue
        # Ignore standalone calendar years like "2026"
        if re.fullmatch(r"20\d{2}년?", norm):
            continue
        out.add(norm)
    return out


def _parse_kst_date(date_str: str) -> datetime | None:
    s = (date_str or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            continue
    return None


def find_similar_record(
    picked: dict[str, Any],
    records: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float, set[str]]:
    """Find the most similar historical/archived record to a Stage-1 candidate issue."""
    cand_cluster = (picked.get("issue_cluster") or "").strip()
    cand_kws = _extract_keywords(
        f"{cand_cluster} {' '.join(picked.get('match_keywords') or [])}"
    )
    cand_bg = _char_bigrams(cand_cluster)

    best_rec: dict[str, Any] | None = None
    best_score = 0.0
    best_shared: set[str] = set()

    for rec in records:
        rec_cluster = (rec.get("issue_cluster") or "").strip()
        rec_title = (rec.get("title") or "").strip()
        rec_kws = _extract_keywords(f"{rec_cluster} {rec_title}")
        rec_bg = _char_bigrams(rec_cluster or rec_title)

        shared = cand_kws & rec_kws
        kw_jac = _jaccard(cand_kws, rec_kws)
        bg_jac = _jaccard(cand_bg, rec_bg)
        title_bg_jac = _jaccard(cand_bg, _char_bigrams(rec_title))
        max_bg = max(bg_jac, title_bg_jac)

        is_hit = len(shared) >= 2 or kw_jac >= 0.35 or max_bg >= 0.42
        score = max(kw_jac, max_bg, min(1.0, len(shared) * 0.3))
        if is_hit and score > best_score:
            best_rec = rec
            best_score = score
            best_shared = shared

    return best_rec, best_score, best_shared


def _has_milestone_hint(picked: dict[str, Any], articles: list[dict[str, Any]]) -> bool:
    kws = [k.lower() for k in (picked.get("match_keywords") or []) if len(k.strip()) >= 2]
    text_pool = f"{picked.get('issue_cluster', '')} {picked.get('reason', '')}"
    for art in articles[:80]:
        t = art.get("title", "")
        if kws and any(k in t.lower() for k in kws):
            text_pool += " " + t
    return any(hint in text_pool for hint in BREAKING_MILESTONE_HINTS)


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


def detect_internal_duplications(data: dict[str, Any]) -> list[str]:
    """Scan Slide 1/2/3 fields for repeated stats, numbers, or overlapping phrases."""
    warnings: list[str] = []

    s1_left = f"{data.get('s1LeftQuote', '')} {data.get('s1LeftSub', '')}"
    s1_right = f"{data.get('s1RightQuote', '')} {data.get('s1RightSub', '')}"
    s1_all = f"{data.get('s1Fact', '')} {s1_left} {s1_right}"

    s2_t1_left = data.get("s2T1LeftText", "")
    s2_t1_right = data.get("s2T1RightText", "")
    s2_t2_left = data.get("s2T2LeftText", "")
    s2_t2_right = data.get("s2T2RightText", "")
    s2_t1 = f"{data.get('s2Topic1', '')} {s2_t1_left} {s2_t1_right}"
    s2_t2 = f"{data.get('s2Topic2', '')} {s2_t2_left} {s2_t2_right}"
    s2_all = f"{s2_t1} {s2_t2}"

    s3_third = data.get("s3ThirdPoints", "")
    s3_dissent = data.get("s3Dissent", "")

    def _check_pair(label_a: str, text_a: str, label_b: str, text_b: str, min_shared: int = 3, min_jac: float = 0.30) -> None:
        shared_nums = _extract_number_tokens(text_a) & _extract_number_tokens(text_b)
        if shared_nums:
            warnings.append(
                f"{label_a}과(와) {label_b}에 동일한 구체 수치({', '.join(sorted(shared_nums))})가 반복됨 — 한 곳(주로 2장)에만 배치하세요."
            )
        kws_a = _extract_keywords(text_a)
        kws_b = _extract_keywords(text_b)
        shared_kws = kws_a & kws_b
        jac = _jaccard(kws_a, kws_b)
        if len(shared_kws) >= min_shared or (len(shared_kws) >= 2 and jac >= min_jac):
            warnings.append(
                f"{label_a}과(와) {label_b}의 핵심 표현이 중복됨({', '.join(sorted(shared_kws))}) — 1장은 큰 방향, 2장은 구체 근거, 3장은 새 관점으로 역할을 분리하세요."
            )

    # 1) Slide 1 <-> Slide 2 (same side recycling)
    _check_pair("1장 찬성(s1Left)", s1_left, "2장 쟁점1 찬성(s2T1LeftText)", s2_t1_left, min_shared=3, min_jac=0.28)
    _check_pair("1장 찬성(s1Left)", s1_left, "2장 쟁점2 찬성(s2T2LeftText)", s2_t2_left, min_shared=3, min_jac=0.28)
    _check_pair("1장 반대(s1Right)", s1_right, "2장 쟁점1 반대(s2T1RightText)", s2_t1_right, min_shared=3, min_jac=0.28)
    _check_pair("1장 반대(s1Right)", s1_right, "2장 쟁점2 반대(s2T2RightText)", s2_t2_right, min_shared=3, min_jac=0.28)

    # 2) Slide 2 Topic 1 <-> Slide 2 Topic 2 (sub-splitting the same argument)
    _check_pair("2장 쟁점1(s2Topic1)", s2_t1, "2장 쟁점2(s2Topic2)", s2_t2, min_shared=4, min_jac=0.32)

    # 3) Slide 3 internal overlap & Slide 1/2 -> Slide 3 recycling
    _check_pair("3장 제3주체(s3ThirdPoints)", s3_third, "3장 추가변수(s3Dissent)", s3_dissent, min_shared=3, min_jac=0.28)
    _check_pair("1장(s1)", s1_all, "3장 추가변수(s3Dissent)", s3_dissent, min_shared=4, min_jac=0.30)
    _check_pair("2장(s2)", s2_all, "3장 제3주체(s3ThirdPoints)", s3_third, min_shared=4, min_jac=0.30)

    return warnings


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
    recent_drafts: list[dict[str, Any]],
    now_kst: str,
    manual_topic: str = "",
    excluded_issues: list[dict[str, str]] | None = None,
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

    prompt = (
        f"현재 시각: {now_kst}\n"
        f"{balance_hint}{topic_hint}{exclude_block}\n"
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
    if not data.get("threadsTopicTag"):
        data["threadsTopicTag"] = CATEGORY_TO_TAG.get(category, "시사")
    return data


def generate_vs_news_json(
    articles: list[dict[str, Any]],
    posted_titles_or_history: list[Any],
    manual_topic: str = "",
    recent_drafts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    api_key = os.environ["GEMINI_API_KEY"]
    client = genai.Client(api_key=api_key)
    now_dt = datetime.now(KST)
    now_kst = now_dt.strftime("%Y년 %m월 %d일 %H:%M KST")
    history = _normalize_posted_history(posted_titles_or_history)
    drafts = list(recent_drafts or [])

    # Stage 1 + Process A: Select 1 balanced, non-duplicate issue (up to 3 attempts)
    excluded_issues: list[dict[str, str]] = []
    picked: dict[str, Any] = {}
    update_context: dict[str, str] | None = None
    is_update = False

    for attempt in range(1, 4):
        picked = select_best_issue(
            client,
            articles,
            history,
            drafts,
            now_kst,
            manual_topic=manual_topic,
            excluded_issues=excluded_issues,
        )
        if manual_topic:
            print(f"[DupGate-External] Manual topic override: '{manual_topic}'")
            break

        gate = evaluate_external_duplicate(client, picked, history, drafts, articles, now_dt)
        print(
            f"[DupGate-External] attempt {attempt}/3 | issue='{picked.get('issue_cluster')}' | "
            f"allowed={gate['allowed']} | is_update={gate.get('is_update')} | {gate['reason']}"
        )
        if gate["allowed"]:
            is_update = bool(gate.get("is_update"))
            update_context = gate.get("update_context")
            break

        excluded_issues.append({
            "issue_cluster": picked.get("issue_cluster", ""),
            "reason": gate["reason"],
        })

    issue_cluster = picked.get("issue_cluster", "").strip()
    category = picked.get("category", "사회·교육·노동")
    search_queries = picked.get("search_queries") or ([manual_topic] if manual_topic else [issue_cluster])
    match_keywords = picked.get("match_keywords") or []

    print(
        f"[Stage 1] Selected issue: '{issue_cluster}' | category={category} | "
        f"is_update={is_update} | reason={picked.get('reason', '')}"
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

    update_hint = ""
    if update_context:
        update_hint = (
            f"\n[중대 상황 변화 업데이트 지침]\n"
            f"- 이전 발행({update_context.get('previous_date')}): {update_context.get('previous_title')}\n"
            f"- 새로 바뀐 핵심 변화: {update_context.get('update_summary')}\n"
            f"- 1장 s1Fact에 이전 상황 대비 무엇이 새로 달라졌는지 명확히 반영하세요.\n"
        )

    # Stage 3 - Pass 1: Draft strictly balanced 3-slide VS News JSON
    p1_prompt = (
        f"현재 시각: {now_kst}\n"
        f"[선정된 핵심 이슈]: {issue_cluster}\n"
        f"[카테고리]: {category}\n"
        f"[선정 배경]: {picked.get('reason', '')}{update_hint}\n\n"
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

    # Process B (check #1): Scan Pass 1 draft for internal cross-slide repetition
    dup_warnings_1 = detect_internal_duplications(draft1)
    print(f"[DupGate-Internal] Pass 1 warnings: {len(dup_warnings_1)} -> {dup_warnings_1}")
    dup_block = (
        f"\n[자동 감지된 슬라이드 내부 중복 경고 — 반드시 모두 해소]\n"
        + "\n".join(f"- {w}" for w in dup_warnings_1)
        + "\n"
        if dup_warnings_1
        else "\n[자동 감지된 슬라이드 내부 중복 경고]: 없음 (그래도 1·2·3장 역할 분리 재확인)\n"
    )

    # Stage 3 - Pass 2: Fact audit, neutrality check & internal duplication removal
    p2_prompt = (
        f"현재 시각: {now_kst}\n"
        f"[선정된 핵심 이슈]: {issue_cluster} ({category}){dup_block}\n"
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

    # Process B (check #2): If overlaps still remain after Pass 2, run 1 targeted dedup revision
    dup_warnings_2 = detect_internal_duplications(final_data)
    print(f"[DupGate-Internal] Pass 2 warnings: {len(dup_warnings_2)} -> {dup_warnings_2}")
    if dup_warnings_2:
        p3_prompt = (
            f"현재 시각: {now_kst}\n"
            f"[아래 슬라이드 내부 중복 경고가 아직 남아 있습니다. 해당 필드의 중복 표현·수치를 반드시 제거해 1·2·3장 역할을 완전히 분리하세요.]\n"
            + "\n".join(f"- {w}" for w in dup_warnings_2)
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
        print(f"[DupGate-Internal] Post-revision warnings: {len(dup_warnings_3)} -> {dup_warnings_3}")

    return _enforce_fixed_fields(final_data, category, issue_cluster, is_update)
