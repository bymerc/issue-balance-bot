"""Unified issue-judging, 5-axis VS scoring, hierarchical clustering, and smart duplicate gates.

Shared single source of truth for both `agent_pipeline.py` (Antigravity Ultra local)
and `summarize_2pass.py` (GitHub Actions Gemini 2-Pass).
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from insights_learner import load_performance_weights
from naver_trend import fetch_naver_search_trends, is_trend_api_configured

KST = timezone(timedelta(hours=9))
CATEGORIES = ("정치", "경제·부동산", "사회·교육·노동", "IT·생활·국제")
HARD_COOLDOWN_HOURS = 48

BREAKING_MILESTONE_HINTS = (
    "선고", "인용", "기각", "가결", "부결", "통과", "불허", "승인", "철회", "폐기",
    "타결", "합의", "확정", "파업", "휴진", "구속", "기소", "사퇴", "파면", "전면 중단",
)

STOPWORDS = {
    "정부", "국회", "추진", "개편", "논란", "공방", "이슈", "발표", "검토",
    "방침", "관련", "대한", "위해", "두고", "대해", "오늘", "최근", "한국",
    "국내", "문제", "우려", "반대", "찬성", "입장", "주장", "지적", "제기",
    "필요", "가능", "수준", "기준", "상황", "계획", "예정", "방안", "대응",
    "측은", "에서는", "한다는", "이라는", "된다는", "있다는", "없다는", "것으로",
    "위해서", "따르면", "가운데", "향후", "추가", "보완", "개선", "유지", "확대",
    "축소", "강화", "완화", "도입", "시행", "적용", "논의", "평가", "효과",
    "속보", "단독", "종합", "인터뷰", "기자", "올해", "내년", "이번", "이후",
    "한다", "했다", "된다", "있다", "없다", "한다며", "밝혀", "강조", "촉구",
    "뉴스", "보도", "언론", "사설", "칼럼", "영상", "현장", "속으로", "첫",
    "전격", "긴급", "본격", "결국", "다시", "여전히", "무조건", "대상",
    "the", "and", "for", "with", "that", "from", "this", "after", "over",
    "into", "will", "says", "said", "about", "what", "when", "more", "than",
    "amid", "new", "year", "years", "could", "would", "have", "been", "are",
    "its", "their", "his", "her", "out", "now", "just", "why", "how",
}

PARTICLE_SUFFIX_RE = re.compile(
    r"(에서는|으로는|에서도|부터는|까지는|이라고|이라는|에서|으로|에게|까지|부터|보다|처럼|은|는|이|가|을|를|의|에|로|와|과|도|만|측)$"
)
LEADING_BRACKET_RE = re.compile(r"^(?:\[[^\]]{1,24}\]\s*)+")
TRAILING_OUTLET_RE = re.compile(r"\s+-\s+[^-]{1,40}$")
NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:조|억|천만|백만|만|천|%|명|개|건|년|개월|일|원|배)?")

# Canonicalize compound words & policy synonyms so spacing/wording variants don't evade dedup
SYNONYM_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"공공\s*기관\s*(?:2차\s*)?이전"), "공공기관 지방이전"),
    (re.compile(r"지방\s*이전"), "지방이전"),
    (re.compile(r"과세\s*표준|과표\s*구간"), "과표구간"),
    (re.compile(r"탄핵\s*심판|탄핵\s*소추"), "탄핵심판"),
    (re.compile(r"비대면\s*진료"), "비대면진료"),
    (re.compile(r"기업\s*결합|인수\s*합병"), "기업결합"),
    (re.compile(r"군사\s*공격|군사\s*공습|대쿠바\s*공습"), "군사공습"),
    (re.compile(r"단체\s*협상권"), "단체협상권"),
    (re.compile(r"공공\s*기관"), "공공기관"),
    (re.compile(r"변론\s*준비\s*기일|변론\s*기일"), "변론기일"),
    (re.compile(r"한국\s*은행|한은(?=\s|$)"), "한국은행"),
    (re.compile(r"보안\s*정보|개인\s*정보|pc\s*정보", re.IGNORECASE), "정보수집"),
    (re.compile(r"조희대|曺\s*대법원장|曺(?=\s*탄핵)"), "조희대"),
    (re.compile(r"이재명|李\s*대통령"), "이재명"),
    (re.compile(r"美(?=\s|[가-힣])"), "미국 "),
    (re.compile(r"中(?=\s|[가-힣])"), "중국 "),
    (re.compile(r"北(?=\s|[가-힣])"), "북한 "),
    (re.compile(r"日(?=\s|[가-힣])"), "일본 "),
    (re.compile(r"러(?=\s|[가-힣])"), "러시아 "),
]

# Policy/entity equivalence groups for parent-child event linking (e.g. 공공기관 지방이전 <-> 한국은행 지방이전)
CONCEPT_GROUPS: dict[str, set[str]] = {
    "relocation_policy": {"지방이전", "공공기관", "한국은행", "산업은행", "농협중앙회", "수협중앙회"},
    "impeachment_cho": {"조희대", "탄핵심판", "대법원장", "탄핵가점", "탄핵"},
    "us_cuba_strike": {"쿠바", "군사공습", "공습", "카스트로", "마러라고", "서반구", "미사일", "군사", "트럼프", "cuba", "cuban", "havana", "trump", "strikes", "attack"},
    "income_tax_bracket": {"소득세", "과표구간", "과표", "근로소득세", "근소세"},
    "naver_dunamu_deal": {"네이버", "네이버파이낸셜", "두나무", "업비트", "기업결합"},
    "google_gemini_hack": {"구글", "제미나이", "코드", "해킹", "유출", "gemini", "hack", "stolen"},
}

# Positive signals that an issue has clear Pro/Con (VS) policy/value clash
VS_POLICY_SIGNALS = (
    "규제", "완화", "개편", "추진", "불허", "인상", "인하", "폐지", "도입", "허용", "금지",
    "의무화", "법안", "시행", "시행령", "개정", "기업결합", "독과점", "관세", "과세", "세제",
    "최저임금", "정년", "연금", "파업", "휴진", "입법", "감세", "증세", "이전", "지원금",
    "비대면진료", "공천", "가점", "징계", "탄핵", "개인정보", "보안", "AI", "저작권", "소송",
    "tariff", "antitrust", "ban", "regulation", "lawsuit", "privacy", "hack", "strike", "tax", "fed", "rate",
)
VS_CLASH_SIGNALS = (
    "찬반", "논란", "반발", "역풍", "우려", "비판", "유감", "갈등", "충돌", "제동",
    "공방", "이견", "팽팽", "갑론을박", "반대", "촉구", "규탄", "압박", "불복", "후폭풍",
    "backlash", "criticism", "clash", "defends", "warning", "debate", "dispute", "oppose", "protest",
)

# Negative signals: settled/closed news, pure spectacle/quotes, crime/accident, market close wraps
NON_VS_SETTLED_RE = re.compile(
    r"(갈등\s*끝냈다|합의\s*타결로\s*마무리|무혐의|불기소\s*처분|전원\s*합의\s*종결|원만히\s*종료)",
    re.IGNORECASE,
)
NON_VS_CRIME_ACCIDENT_RE = re.compile(
    r"(화재|고립|구조\s*중|선박\s*충돌|폐유\s*유출|교통사고|추락|사망자|실종자|체포|"
    r"살인|폭행|성폭행|낙서하고|불\s*지른|음주운전|절도|사기\s*혐의\s*구속)",
    re.IGNORECASE,
)
BUZZ_LIFESTYLE_SIGNALS = (
    "소비자", "직장인", "자영업", "배달", "팁", "키오스크", "갑질", "유튜브",
    "인플루언서", "연예인", "커뮤니티", "세대", "불매", "표절", "리뷰", "구독",
    "요금", "공연", "팬", "팬덤", "sns", "논란", "갑론을박", "뭇매", "옹호",
    "문화", "생활", "트렌드", "방송", "예능", "영화", "게임", "스포츠",
    "심의", "부적격", "넷플릭스", "웹툰", "블라인드", "더쿠", "에펨코리아", "네이트판",
    "맘카페", "스레드", "아이돌", "신곡", "드라마", "방송심의",
)

PROXIMITY_SIGNALS = (
    "월급", "연봉", "소득세", "과표", "연말정산", "세금", "건강보험", "연금", "실수령",
    "집값", "전세", "월세", "깡통전세", "경매", "청약", "아파트", "부동산", "대출", "금리", "주담대", "그린벨트", "재건축",
    "물가", "요금", "배달", "배달비", "구독", "구독료", "가격", "인상", "할인", "소비자", "환불", "수수료", "팁", "키오스크",
    "직장인", "회사", "출근", "퇴근", "정년", "최저임금", "주4일", "주52", "야근", "채용", "취업", "해고", "노조", "임금", "자영업", "가맹점", "알바",
    "육아", "출산", "어린이집", "돌봄", "수능", "대학", "입시", "의대", "교육", "학교", "교사", "병원", "진료", "약국", "비대면",
    "ai", "챗gpt", "클로드", "제미나이", "카카오", "네이버", "유튜브", "넷플릭스", "아이폰", "갤럭시", "개인정보", "해킹", "보안", "상담", "콜센터",
    "심의", "표절", "불매", "갑질", "세대", "mz", "2030", "직장", "생활", "대중교통", "지하철", "버스", "항공", "여행", "통신비", "전기요금", "가스요금",
    "rent", "salary", "tax", "price", "fee", "subscription", "consumer", "privacy", "ai", "app", "refund", "layoff", "housing", "tariff",
)

PURE_PARTY_POLITICS_SIGNALS = (
    "여야", "민주당", "국민의힘", "조국혁신당", "개혁신당", "원내대표", "최고위", "당대표",
    "공천", "탄핵", "탄핵심판", "필리버스터", "국정조사", "국정감사", "특검", "본회의", "법사위",
    "대법원장", "헌재", "비대위", "계파", "당헌", "당규", "선거구", "재보선", "여론조사",
)

TIER_TARGET_SHARE: dict[str, float] = {
    "major": 3.0 / 9.0,
    "mid": 4.0 / 9.0,
    "buzz": 2.0 / 9.0,
}

# Semantic Active Topic Tag Router: replace dead generic tags (정치뉴스/시사이슈) with life/domain active tags
FORBIDDEN_TOPIC_TAGS = {"정치뉴스", "정치", "정당", "국회뉴스", "여야", "시사이슈", "시사"}

ACTIVE_TAG_DOMAINS: dict[str, dict[str, Any]] = {
    "부동산": {
        "keywords": ("부동산", "집값", "아파트", "주택", "전세", "월세", "깡통전세", "경매", "청약", "그린벨트", "재건축", "재개발", "토지거래", "지방이전", "공공기관이전", "공공기관", "태릉", "공급", "주담대", "분양", "housing", "rent"),
        "angle": "집값·주거·지역 상권에 미치는 실제 영향 관점",
    },
    "재테크": {
        "keywords": ("소득세", "과표", "과표구간", "연말정산", "세금", "증세", "감세", "금투세", "상속세", "증여세", "연금", "국민연금", "퇴직연금", "월급", "실수령", "예금", "적금", "절세", "isa", "환급", "tax"),
        "angle": "내 지갑·세금·노후 자산에 미치는 실질 영향 관점",
    },
    "주식": {
        "keywords": ("코스피", "코스닥", "나스닥", "주식", "증시", "주가", "공매도", "배당", "상장", "유상증자", "ipo", "코인", "비트코인", "가상자산", "업비트", "두나무", "etf", "stock", "crypto"),
        "angle": "개인 투자자·시장 수급·자산가치 관점",
    },
    "경제": {
        "keywords": ("금리", "한국은행", "한은", "연준", "fed", "환율", "물가", "인플레", "수출", "관세", "무역", "경기", "성장률", "재정", "부채", "공정위", "기업결합", "독과점", "대기업", "tariff", "inflation", "economy", "bank"),
        "angle": "가계·시장·물가 체감 영향 관점",
    },
    "직장인": {
        "keywords": ("직장인", "연봉", "임금", "최저임금", "정년", "주4일", "주52", "야근", "근로", "노동", "노조", "파업", "채용", "취업", "해고", "구조조정", "퇴직", "육아휴직", "블라인드", "회사", "출근", "layoff", "worker", "strike"),
        "angle": "직장·일터·근로 조건과 워라밸 체감 관점",
    },
    "자영업": {
        "keywords": ("자영업", "소상공인", "가맹점", "가맹점주", "프랜차이즈", "배달", "배달비", "배달앱", "중개수수료", "키오스크", "팁", "사장님", "폐업", "임대료", "상권", "식당", "카페"),
        "angle": "자영업자 부담과 소비자 가격 전가 관점",
    },
    "AI": {
        "keywords": ("ai", "인공지능", "챗gpt", "chatgpt", "오픈ai", "openai", "클로드", "claude", "앤트로픽", "anthropic", "제미나이", "gemini", "llm", "딥페이크", "ai비서", "로봇", "자율주행", "생성형", "ai기본법", "에이전트"),
        "angle": "일상·업무에서 체감하는 AI 편리함 vs 위험·윤리 관점",
    },
    "IT": {
        "keywords": ("빅테크", "구글", "google", "애플", "apple", "메타", "meta", "마이크로소프트", "엔비디아", "nvidia", "테슬라", "삼성", "반도체", "플랫폼", "앱", "해킹", "보안", "개인정보", "유출", "사이버", "카카오", "네이버", "알고리즘", "sns", "api", "privacy", "hack", "tech"),
        "angle": "디지털 이용자 편의·보안·플랫폼 신뢰 관점",
    },
    "교육": {
        "keywords": ("교육", "수능", "입시", "대학", "의대", "등록금", "교사", "학생", "학부모", "사교육", "학원", "교권", "초등", "중등", "고등", "내신", "장학금", "학교"),
        "angle": "학생·학부모·현장 교사가 체감하는 공정성·부담 관점",
    },
    "육아": {
        "keywords": ("육아", "출산", "저출산", "신생아", "어린이집", "유치원", "돌봄", "늘봄", "보육", "아동", "부모", "맘카페", "다자녀", "양육"),
        "angle": "양육 가정의 돌봄 부담과 지원 실효성 관점",
    },
    "문화": {
        "keywords": ("문화", "심의", "방송심의", "부적격", "넷플릭스", "영화", "드라마", "웹툰", "게임", "공연", "콘서트", "표절", "저작권", "전시", "출판", "예능", "방송", "유튜브"),
        "angle": "창작·표현의 자유와 시청자·이용자 기준 관점",
    },
    "연예": {
        "keywords": ("아이돌", "연예인", "가수", "배우", "컴백", "신곡", "팬덤", "팬", "인플루언서", "유튜버", "소속사", "음원", "시상식", "연예"),
        "angle": "대중·팬덤의 시선과 업계 관행 갑론을박 관점",
    },
    "생활": {
        "keywords": ("소비자", "구독", "구독료", "요금", "가격인상", "환불", "불매", "갑질", "리뷰", "서비스", "통신비", "전기요금", "가스요금", "지하철", "버스", "대중교통", "항공", "여행", "의료", "병원", "비대면진료", "약국", "건강", "식품", "커뮤니티", "세대"),
        "angle": "일상에서 바로 겪는 소비자 권리·불편·선택지 관점",
    },
    "국제": {
        "keywords": ("트럼프", "trump", "미국", "중국", "일본", "유럽", "eu", "러시아", "우크라이나", "쿠바", "대만", "이스라엘", "중동", "유엔", "un", "외교", "군사", "공습", "전쟁", "정상회담", "제재", "난민", "이민"),
        "angle": "글로벌 질서와 한국 경제·안보 파급 관점",
    },
    "사회": {
        "keywords": ("복지", "안전", "범죄", "재판", "판결", "법원", "검찰", "경찰", "환경", "기후", "탄소", "쓰레기", "동물", "인권", "차별", "젠더", "종교", "지역", "인구", "고령화", "다문화"),
        "angle": "우리 사회의 기준·공정성·제도 균형 관점",
    },
    "뉴스": {
        "keywords": ("탄핵", "탄핵심판", "대법원장", "헌재", "국회", "여야", "민주당", "국민의힘", "대통령", "특검", "공천", "본회의", "필리버스터", "선거", "개헌", "정치"),
        "angle": "제도·절차의 핵심 쟁점과 독자가 주목할 관전 포인트 중심",
    },
}

CATEGORY_DEFAULT_ACTIVE_TAG: dict[str, str] = {
    "경제·부동산": "경제",
    "사회·교육·노동": "사회",
    "IT·생활·국제": "IT",
    "정치": "뉴스",
}

CAPTION_STYLES: list[tuple[str, str]] = [
    ("dilemma_choice", "2~3줄 초압축(80~150자): 핵심 숫자·조건 1줄 → 'A를 감수할지 B를 택할지' 딜레마 1줄(닫힌 '정리했습니다/팽팽하다' 금지)"),
    ("stat_contrast", "2~3줄 초압축(80~150자): 숫자·팩트 1줄 → 같은 숫자를 정반대로 읽는 1줄 대비(닫힌 마무리 금지)"),
    ("scene_hook", "2~3줄 초압축(80~150자): 일상·직장·지갑 장면 1줄 → 갈리는 찬반 기준 1줄"),
    ("cutoff_question", "2~3줄 초압축(80~150자): '어디까지 허용되나' 직설 질문 1줄 → 핵심 근거 1~2줄"),
    ("stakeholder_split", "2~3줄 초압축(80~150자): 이해당사자 2곳 이득·부담 대비 2줄(질문 없이 열린 여운)"),
]

CAPTION_FORBIDDEN_RE = re.compile(
    r"(\[VS\s*뉴스\]|옆으로\s*넘겨|어느\s*쪽\s*논리에\s*더\s*공감|좋아요|팔로우|"
    r"댓글\s*(남겨|달아|로\s*알려)|공유해|리포스트|https?://|(?:^|\s)#\S+|"
    r"팽팽히\s*맞서는\s*가운데|양측의\s*입장을\s*정리했습니다|"
    r"저도\s*(?:어제|매번|요즘|항상)|개인적으로\s*저도|솔직히\s*저도)",
    re.IGNORECASE,
)

POLL_CLICHE_RE = re.compile(r"(타당한\s*조치|원칙적\s*집행|신중한\s*검토\s*필요|적극적\s*추진\s*필요|종합적\s*판단)")

MECHANICAL_TITLE_SUFFIXES: tuple[str, ...] = (
    "타당할까?",
    "해야 할까?",
    "어떻게 될까?",
    "맞을까?",
)


def validate_title_variety(title: str, recent_titles: list[str] | None = None) -> list[str]:
    """Reject consecutive repetition of mechanical question-ending title patterns."""
    t = (title or "").strip()
    if not t:
        return []
    matched_suffix = next((s for s in MECHANICAL_TITLE_SUFFIXES if t.endswith(s)), "")
    if not matched_suffix:
        return []
    recents = [str(r or "").strip() for r in (recent_titles or []) if str(r or "").strip()][-2:]
    if any(r.endswith(matched_suffix) for r in recents):
        return [f"최근 2건 제목과 동일한 기계적 어미('{matched_suffix}')가 연속 반복됩니다. 평서형·대비형 제목으로 변경하세요."]
    return []


def route_active_topic_tag(
    title: str,
    summary: str = "",
    category: str = "",
    raw_tag: str = "",
    perf_weights: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Map any issue (including politics/policy) to the closest active non-penalty Korean Threads tag."""
    title_low = (title or "").lower()
    summary_low = (summary or "").lower()
    cleaned_raw = re.sub(r"[#.&]+", "", (raw_tag or "")).strip()
    if cleaned_raw in FORBIDDEN_TOPIC_TAGS:
        cleaned_raw = ""

    tag_weights = (perf_weights or {}).get("topic_tag_weights") or {}
    scores: dict[str, float] = {}
    for tag, cfg in ACTIVE_TAG_DOMAINS.items():
        if tag == "뉴스" and (title_low or summary_low):
            # Keep "뉴스" as low-priority fallback when a life/domain tag matches
            base_weight = 0.7
        else:
            base_weight = 1.0
        sc = 0.0
        for kw in cfg["keywords"]:
            kw_l = kw.lower()
            if kw_l in title_low:
                sc += 2.5 * base_weight
            elif kw_l in summary_low:
                sc += 1.0 * base_weight
        if cleaned_raw and cleaned_raw == tag and sc > 0:
            sc += 1.5
        if sc > 0:
            scores[tag] = sc

    # Prefer semantic non-"뉴스" domain tags whenever any domain keyword matched
    non_news = {t: s for t, s in scores.items() if t != "뉴스" and s >= 2.0}
    candidates = non_news if non_news else {t: s for t, s in scores.items() if s >= 2.0}

    if not candidates and scores:
        non_news_any = {t: s for t, s in scores.items() if t != "뉴스"}
        candidates = non_news_any if non_news_any else scores

    if candidates:
        # Apply bounded learned performance tie-breaker ONLY among semantically matched tags
        best_tag = max(
            candidates.keys(),
            key=lambda t: candidates[t] + float(tag_weights.get(t, 0.0)) * 0.25,
        )
        return best_tag, str(ACTIVE_TAG_DOMAINS[best_tag]["angle"])

    fallback = CATEGORY_DEFAULT_ACTIVE_TAG.get(category, "사회")
    return fallback, str(ACTIVE_TAG_DOMAINS.get(fallback, {}).get("angle", "독자 체감 관점"))


def pick_next_caption_style(
    recent_captions: list[str],
    recent_styles: list[str] | None = None,
) -> dict[str, str]:
    """Rotate across 5 distinct caption structures so consecutive posts never look templated."""
    last_two_styles = set((recent_styles or [])[-2:])
    last_two_caps = [c.strip() for c in recent_captions[-2:] if (c or "").strip()]
    ends_q_streak = len(last_two_caps) >= 2 and all(c.endswith("?") for c in last_two_caps)

    start_idx = len(recent_captions) % len(CAPTION_STYLES)
    for offset in range(len(CAPTION_STYLES)):
        sid, guide = CAPTION_STYLES[(start_idx + offset) % len(CAPTION_STYLES)]
        if sid in last_two_styles:
            continue
        if sid == "cutoff_question" and ends_q_streak:
            continue
        return {"id": sid, "guide": guide}

    sid, guide = CAPTION_STYLES[0]
    return {"id": sid, "guide": guide}


def validate_threads_caption(
    caption: str,
    recent_captions: list[str] | None = None,
) -> list[str]:
    """Hard validator against boilerplate, engagement bait, URLs/hashtags, and repetitive structures."""
    text = (caption or "").strip()
    issues: list[str] = []
    if not text:
        return ["캡션이 비어 있습니다."]
    if len(text) < 50:
        issues.append(f"캡션이 너무 짧습니다 ({len(text)}자 < 50자).")
    if len(text) > 240:
        issues.append(f"캡션이 너무 깁니다 ({len(text)}자 > 240자, 모바일 접힘 방지 권장 80~150자).")

    m = CAPTION_FORBIDDEN_RE.search(text)
    if m:
        issues.append(f"금지 표현/요소 포함: '{m.group(0).strip()}'")

    recents = [r.strip() for r in (recent_captions or []) if (r or "").strip()]
    compact_cur = re.sub(r"\s+", "", text)
    bg_cur = char_bigrams(text)

    for prev in recents[-8:]:
        bg_prev = char_bigrams(prev)
        sim = jaccard(bg_cur, bg_prev)
        if sim >= 0.35:
            issues.append(f"최근 발행 캡션과 문구 유사도가 너무 높습니다 (유사도 {sim:.2f} >= 0.35).")
            break
        compact_prev = re.sub(r"\s+", "", prev)
        if len(compact_cur) >= 12 and len(compact_prev) >= 12 and compact_cur[:12] == compact_prev[:12]:
            issues.append(f"최근 캡션과 도입부(앞 12자)가 동일합니다: '{compact_cur[:12]}'")
            break

    for prev in recents[-3:]:
        compact_prev = re.sub(r"\s+", "", prev)
        if len(compact_cur) >= 10 and len(compact_prev) >= 10 and compact_cur[-10:] == compact_prev[-10:]:
            issues.append(f"최근 3건 캡션과 끝맺음(뒤 10자)이 동일합니다: '{compact_cur[-10:]}'")
            break

    last_two = recents[-2:]
    if text.endswith("?") and len(last_two) >= 2 and all(p.endswith("?") for p in last_two):
        issues.append("최근 2건이 모두 질문형('?')으로 끝났습니다. 이번 글은 평서문으로 마무리하세요.")

    return issues


def validate_poll_fields(question: str, option_a: str, option_b: str) -> list[str]:
    """Validate low-friction Threads poll copy (concise question & 1-second tappable choices)."""
    q = (question or "").strip()
    a = (option_a or "").strip()
    b = (option_b or "").strip()
    issues: list[str] = []
    if not q or not a or not b:
        return ["투표 질문 또는 선택지가 비어 있습니다."]
    if len(q) > 55:
        issues.append(f"투표 질문이 깁니다 ({len(q)}자 > 최대 55자, 권장 40자 이내).")
    for lbl, opt in (("A", a), ("B", b)):
        if len(opt) > 18:
            issues.append(f"투표 선택지 {lbl}가 깁니다 ({len(opt)}자 > 최대 18자, 권장 16자 이내).")
        m = POLL_CLICHE_RE.search(opt)
        if m:
            issues.append(f"투표 선택지 {lbl}에 관료·추상 표현 포함: '{m.group(0)}'")
    if a == b:
        issues.append("투표 선택지 A와 B가 동일합니다.")
    return issues

NON_VS_SPECTACLE_RE = re.compile(
    r"(죽여달라|군복\s*입고|빌어먹을|생포되느니|지하벙커|정신\s*나간|깜짝\s*고백|"
    r"life\s+goes\s+on|picture\s+show|in\s+pictures|best\s+of\s+202)",
    re.IGNORECASE,
)
NON_VS_MARKET_WRAP_RE = re.compile(
    r"(뉴욕증시\s*(하락|상승|혼조|마감)|코스피\s*(마감|상승|하락)|원달러\s*환율\s*마감|stock\s+futures\s+flat)",
    re.IGNORECASE,
)

# Domain signals for category consistency validation (prevents reward-hacking mislabeling)
CATEGORY_DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "정치": ("국회", "여야", "민주당", "국민의힘", "대통령", "탄핵", "총선", "공천", "최고위", "필리버스터", "헌재", "대법원장", "청와대", "정당", "의원", "공소청"),
    "경제·부동산": ("금리", "한국은행", "연준", "소득세", "과표", "세제", "증세", "감세", "부동산", "아파트", "주택", "전세", "공정위", "기업결합", "독과점", "관세", "환율", "물가", "가계부채", "예대금리", "증시", "코스피", "수출", "재정"),
    "사회·교육·노동": ("노조", "파업", "최저임금", "정년", "노동", "근로", "의료", "의협", "약사회", "비대면진료", "건강보험", "연금", "대학", "수능", "교육", "학생", "가맹점주", "복지", "출산", "돌봄", "임금", "채용"),
    "IT·생활·국제": ("AI", "인공지능", "빅테크", "구글", "오픈AI", "앤트로픽", "클로드", "제미나이", "애플", "메타", "엔비디아", "테슬라", "해킹", "보안", "개인정보", "플랫폼", "트럼프", "미국", "중국", "유럽", "러시아", "우크라", "쿠바", "대만", "중동", "유엔", "외교", "코드", "도난", "사이버", "반도체"),
}

# Broad actors that appear in many unrelated stories — should NOT alone trigger sibling cluster merges
BROAD_MERGE_TOKENS = {
    "미국", "트럼프", "중국", "한국", "북한", "일본", "러시아", "유럽",
    "대통령", "이재명", "정부", "국회", "여야", "민주당", "국민의힘", "ai",
}


def strip_headline_noise(text: str) -> str:
    """Remove trailing ' - 언론사' and leading '[속보]/[단독]' tags before tokenization."""
    s = (text or "").strip()
    s = TRAILING_OUTLET_RE.sub("", s).strip()
    s = LEADING_BRACKET_RE.sub("", s).strip()
    return s


def canonicalize_text(text: str) -> str:
    s = strip_headline_noise(text)
    for pat, repl in SYNONYM_REPLACEMENTS:
        s = pat.sub(repl, s)
    return s


def extract_keywords(text: str) -> set[str]:
    """Extract normalized meaningful Korean/English keywords (compound & synonym aware)."""
    canon = canonicalize_text(text)
    cleaned = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", canon)
    tokens: set[str] = set()
    for raw in cleaned.split():
        tok = PARTICLE_SUFFIX_RE.sub("", raw.lower().strip())
        if len(tok) < 2 or tok in STOPWORDS or tok.isdigit():
            continue
        if tok.isascii() and len(tok) < 3 and tok not in ("ai", "us", "eu", "un", "uk", "it", "pc"):
            continue
        tokens.add(tok)
    return tokens


def extract_keywords_with_surface(text: str) -> dict[str, str]:
    """Return {normalized_stem: clean_surface_token} for accurate matching + readable labels."""
    clean_orig = strip_headline_noise(text)
    canon = canonicalize_text(clean_orig)
    cleaned = re.sub(r"[^0-9A-Za-z가-힣\s]", " ", canon)
    out: dict[str, str] = {}
    for raw in cleaned.split():
        surface = raw.strip()
        tok = PARTICLE_SUFFIX_RE.sub("", surface.lower())
        if len(tok) < 2 or tok in STOPWORDS or tok.isdigit():
            continue
        if tok.isascii() and len(tok) < 3 and tok not in ("ai", "us", "eu", "un", "uk", "it", "pc"):
            continue
        out.setdefault(tok, surface)
    return out


def char_bigrams(text: str) -> set[str]:
    compact = re.sub(r"[^0-9A-Za-z가-힣]", "", canonicalize_text(text).lower())
    if len(compact) < 2:
        return set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def overlap_coeff(a: set[str], b: set[str]) -> float:
    """Szymkiewicz-Simpson overlap coefficient: catches short cluster name inside long title."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def extract_number_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for m in NUMBER_TOKEN_RE.findall(text or ""):
        norm = re.sub(r"\s+", "", m).lower()
        if re.fullmatch(r"0?[1-3]", norm) or re.fullmatch(r"20\d{2}년?", norm):
            continue
        out.add(norm)
    return out


def parse_kst_date(date_str: str) -> datetime | None:
    s = (date_str or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            continue
    return None


def _matched_concept_groups(kws: set[str], compact_text: str) -> set[str]:
    hit_groups: set[str] = set()
    for gname, terms in CONCEPT_GROUPS.items():
        hits = sum(1 for t in terms if t in kws or (len(t) >= 2 and t in compact_text))
        if hits >= 2:
            hit_groups.add(gname)
    return hit_groups


def find_similar_record(
    candidate_cluster: str,
    candidate_title_or_kws: str,
    records: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float, set[str]]:
    """Compound- & concept-aware duplicate matcher against history/drafts/queue records."""
    cand_text = f"{candidate_cluster} {candidate_title_or_kws}".strip()
    cand_kws = extract_keywords(cand_text)
    cand_bg = char_bigrams(candidate_cluster or candidate_title_or_kws)
    cand_compact = re.sub(r"[^0-9A-Za-z가-힣]", "", canonicalize_text(cand_text).lower())
    cand_concepts = _matched_concept_groups(cand_kws, cand_compact)

    best_rec: dict[str, Any] | None = None
    best_score = 0.0
    best_shared: set[str] = set()

    for rec in records:
        rec_cluster = (rec.get("issue_cluster") or "").strip()
        rec_title = (rec.get("title") or "").strip()
        rec_text = f"{rec_cluster} {rec_title}".strip()
        if not rec_text:
            continue

        rec_kws = extract_keywords(rec_text)
        rec_bg = char_bigrams(rec_cluster or rec_title)
        rec_title_bg = char_bigrams(rec_title)
        rec_compact = re.sub(r"[^0-9A-Za-z가-힣]", "", canonicalize_text(rec_text).lower())
        rec_concepts = _matched_concept_groups(rec_kws, rec_compact)

        shared = cand_kws & rec_kws
        kw_jac = jaccard(cand_kws, rec_kws)
        kw_ovl = overlap_coeff(cand_kws, rec_kws)
        bg_jac = max(jaccard(cand_bg, rec_bg), jaccard(cand_bg, rec_title_bg))
        bg_ovl = max(overlap_coeff(cand_bg, rec_bg), overlap_coeff(cand_bg, rec_title_bg))
        shared_concepts = cand_concepts & rec_concepts

        # Catch exact keyword overlap, compound-space variants (지방이전 vs 지방 이전),
        # synonym pairs (과세표준 vs 과표구간), and parent-child policy concepts
        is_hit = (
            len(shared) >= 2
            or kw_jac >= 0.34
            or (len(shared) >= 1 and kw_ovl >= 0.50 and bg_ovl >= 0.45)
            or bg_jac >= 0.40
            or (bg_ovl >= 0.62 and len(cand_bg) >= 5 and len(rec_bg) >= 5)
            or bool(shared_concepts)
        )
        score = max(
            kw_jac,
            bg_jac,
            0.85 if shared_concepts else 0.0,
            min(1.0, len(shared) * 0.32),
            bg_ovl * 0.8 if bg_ovl >= 0.62 else 0.0,
        )
        if is_hit and score > best_score:
            best_rec = rec
            best_score = score
            best_shared = shared or {f"concept:{c}" for c in sorted(shared_concepts)}

    return best_rec, best_score, best_shared


def has_milestone_hint(text_pool: str) -> bool:
    return any(hint in (text_pool or "") for hint in BREAKING_MILESTONE_HINTS)


def infer_dominant_category(articles: list[dict[str, Any]], topic_text: str) -> str:
    """Determine accurate category using both feed-section votes and domain keyword signals."""
    votes: dict[str, float] = {c: 0.0 for c in CATEGORIES}
    for art in articles:
        cat = art.get("category", "")
        if cat in votes:
            # Give lower weight to broad Google News feeds than dedicated section feeds
            w = 0.6 if art.get("source", "").startswith("구글") else 1.0
            votes[cat] += w

    # Domain keyword confirmation (stronger weight so AI/tech stories covered by business papers stay IT·생활·국제)
    combined = f"{topic_text} " + " ".join(a.get("title", "") for a in articles[:5])
    combined_lower = combined.lower()
    for cat, hints in CATEGORY_DOMAIN_HINTS.items():
        hits = sum(1 for h in hints if h.lower() in combined_lower)
        votes[cat] += hits * 1.5

    best_cat = max(CATEGORIES, key=lambda c: votes[c])
    return best_cat


def validate_category_fit(category: str, title: str, issue_cluster: str, summary_text: str = "") -> str:
    """Prevent category reward-hacking (e.g. labeling 한국은행 이전 as 사회·교육·노동)."""
    if category not in CATEGORIES:
        category = "사회·교육·노동"
    text = f"{title} {issue_cluster} {summary_text}".lower()
    scores = {
        cat: sum(1 for h in hints if h.lower() in text)
        for cat, hints in CATEGORY_DOMAIN_HINTS.items()
    }
    chosen_score = scores.get(category, 0)
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    best_cat, best_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0
    # Override when chosen category has 0 domain hits and another category clearly owns the topic
    if chosen_score == 0 and (best_score >= 2 or (best_score == 1 and second_score == 0)):
        return best_cat
    return category


def _classify_issue_tier(
    groups: list[str],
    titles: list[str],
    summaries: list[str],
    outlets_count: int,
    proximity_hits: int,
    trend_traffic: int = 0,
    topic_mode: str = "general",
) -> str:
    """Classify issue size into 3 tiers: major (3) : mid (4) : buzz (2)."""
    if topic_mode == "global":
        return "major" if outlets_count >= 5 else "mid"
    joined_all = f"{' '.join(titles)} {' '.join(summaries[:5])}".lower()
    policy_hits = sum(1 for kw in VS_POLICY_SIGNALS if kw.lower() in joined_all)
    buzz_hits = sum(1 for kw in BUZZ_LIFESTYLE_SIGNALS if kw.lower() in joined_all)
    has_buzz_group = ("화제/생활" in groups) or ("실시간트렌드" in groups)

    if (has_buzz_group and policy_hits <= 1) or (buzz_hits >= 2 and policy_hits <= 1):
        return "buzz"
    if (proximity_hits >= 2 and (outlets_count <= 9 or buzz_hits >= 1)) or (
        trend_traffic >= 500 and policy_hits <= 2 and outlets_count <= 6
    ):
        return "mid"
    if outlets_count >= 5 or policy_hits >= 3:
        return "major"
    return "mid" if proximity_hits >= 1 else "buzz" if buzz_hits >= 1 else "major"


def _classify_issue_track(groups: list[str], titles: list[str], summaries: list[str]) -> str:
    tier = _classify_issue_tier(groups, titles, summaries, outlets_count=3, proximity_hits=0)
    return "buzz" if tier == "buzz" else "core"


def _match_trend_signal(
    rep_title: str,
    kw_set: set[str],
    articles: list[dict[str, Any]],
    trend_signals: list[dict[str, Any]] | None,
) -> tuple[int, int, int, bool]:
    """Return (max_google_traffic, max_hn_score, max_hn_comments, matched_bool)."""
    max_traffic = max((int(a.get("trend_traffic") or 0) for a in articles), default=0)
    max_hn_score = max((int(a.get("hn_score") or 0) for a in articles), default=0)
    max_hn_comments = max((int(a.get("hn_comments") or 0) for a in articles), default=0)
    matched = max_traffic > 0 or max_hn_score > 0 or max_hn_comments > 0

    if not trend_signals:
        return max_traffic, max_hn_score, max_hn_comments, matched

    rep_compact = re.sub(r"\s+", "", rep_title.lower())
    for sig in trend_signals:
        q = str(sig.get("query") or "").strip()
        if not q:
            continue
        q_low = q.lower()
        q_compact = re.sub(r"\s+", "", q_low)
        q_kws = extract_keywords(q)
        news_titles = " ".join(sig.get("news_titles") or [])
        nt_kws = extract_keywords(news_titles) if news_titles else set()
        hit = (
            (len(q_compact) >= 2 and q_compact in rep_compact)
            or (len(q_kws) >= 1 and len(q_kws & kw_set) >= min(2, len(q_kws)) and (len(q_kws) >= 2 or len(q_compact) >= 3))
            or (len(nt_kws & kw_set) >= 2 and jaccard(nt_kws, kw_set) >= 0.22)
        )
        if hit:
            matched = True
            sig_traffic = int(sig.get("traffic") or 0)
            sig_hn_s = int(sig.get("hn_score") or 0)
            sig_hn_c = int(sig.get("hn_comments") or 0)
            if sig_traffic > max_traffic:
                max_traffic = sig_traffic
            if sig_hn_s > max_hn_score:
                max_hn_score = sig_hn_s
            if sig_hn_c > max_hn_comments:
                max_hn_comments = sig_hn_c

    return max_traffic, max_hn_score, max_hn_comments, matched


def _score_vs_suitability(titles: list[str], summaries: list[str], track: str = "core") -> tuple[float, list[str]]:
    """Score 0..25 Debate Heat (clash + policy/buzz stakes minus non-VS penalties)."""
    joined_titles = " ".join(titles)
    joined_all = f"{joined_titles} {' '.join(summaries[:5])}".lower()
    flags: list[str] = []

    policy_hits = sum(1 for kw in VS_POLICY_SIGNALS if kw.lower() in joined_all)
    clash_hits = sum(1 for kw in VS_CLASH_SIGNALS if kw.lower() in joined_all)
    buzz_hits = sum(1 for kw in BUZZ_LIFESTYLE_SIGNALS if kw.lower() in joined_all)

    score = 6.0 + clash_hits * 3.5 + (policy_hits + buzz_hits) * 1.8
    if policy_hits >= 2 and clash_hits >= 1:
        flags.append("강한 찬반·정책 쟁점")
    elif track == "buzz" and (clash_hits >= 1 or buzz_hits >= 2):
        flags.append("화제·생활 갑론을박")

    if NON_VS_SETTLED_RE.search(joined_titles):
        score -= 10.0
        flags.append("종결/합의 완료성 감점")
    if NON_VS_CRIME_ACCIDENT_RE.search(joined_titles):
        score -= 12.0
        flags.append("단순 사건사고 감점")
    if NON_VS_SPECTACLE_RE.search(joined_titles):
        score -= 10.0
        flags.append("발언·가십성 감점")
    if NON_VS_MARKET_WRAP_RE.search(joined_titles) and policy_hits < 2:
        score -= 7.0
        flags.append("단순 시황 감점")

    return max(0.0, min(25.0, round(score, 1))), flags


def _score_proximity(titles: list[str], summaries: list[str]) -> tuple[float, int]:
    """Score 0..25 personal/wallet/daily-life proximity ('can I comment on this?')."""
    joined_all = f"{' '.join(titles[:8])} {' '.join(summaries[:5])}".lower()
    hits = sum(1 for kw in PROXIMITY_SIGNALS if kw.lower() in joined_all)
    has_nums = bool(extract_number_tokens(" ".join(titles[:5])))
    score = 4.0 + hits * 4.0 + (3.0 if has_nums else 0.0)
    return max(0.0, min(25.0, round(score, 1))), hits


def _score_freshness(articles: list[dict[str, Any]], now_dt: datetime) -> float:
    """Score 0..7 based on the freshest article timestamp in the cluster."""
    newest_hours: float | None = None
    for a in articles:
        dt = parse_kst_date(a.get("published_kst", ""))
        if dt:
            age = max(0.0, (now_dt - dt).total_seconds() / 3600.0)
            if newest_hours is None or age < newest_hours:
                newest_hours = age
    if newest_hours is None:
        return 4.0
    if newest_hours <= 4.0:
        return 7.0
    if newest_hours <= 8.0:
        return 5.8
    if newest_hours <= 16.0:
        return 4.2
    if newest_hours <= 24.0:
        return 2.5
    return 1.0


def _score_evidence(articles: list[dict[str, Any]]) -> float:
    """Score 0..10 based on absolute available direct URLs, rich summaries, and numbers.
    (Using counts instead of raw ratios avoids penalizing mega-events that also have many Google News hits.)
    """
    if not articles:
        return 0.0
    direct_cnt = sum(1 for a in articles if "news.google.com/rss/articles" not in a.get("link", ""))
    rich_cnt = sum(1 for a in articles if len(a.get("summary", "")) >= 40)
    num_cnt = sum(1 for a in articles if extract_number_tokens(f"{a.get('title', '')} {a.get('summary', '')}"))
    return round(
        min(4.0, direct_cnt * 0.8)
        + min(4.0, rich_cnt * 0.8)
        + min(2.0, num_cnt * 0.5),
        1,
    )


def _compute_category_balance_bonuses(
    posted_history: list[dict[str, Any]],
    queued_items: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, int], str]:
    recent = list(posted_history[-12:]) + list(queued_items)
    counts = {c: 0 for c in CATEGORIES}
    last_cat = ""
    for row in recent:
        c = row.get("category", "")
        if c in counts:
            counts[c] += 1
            last_cat = c
    max_cnt = max(counts.values()) if counts else 0
    bonuses: dict[str, float] = {}
    for c, cnt in counts.items():
        # Category balance bonus 0..5.0; exact last category gets -3.0 cooldown
        gap = max_cnt - cnt
        bonus = min(5.0, gap * 2.0)
        if c == last_cat and last_cat:
            bonus -= 3.0
        bonuses[c] = round(bonus, 1)
    return bonuses, counts, last_cat


def _compute_tier_balance_bonuses(
    posted_history: list[dict[str, Any]],
    queued_items: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, int]]:
    recent = list(posted_history[-9:]) + list(queued_items)
    counts = {"major": 0, "mid": 0, "buzz": 0}
    for row in recent:
        t = str(row.get("tier") or "").strip().lower()
        if t not in counts:
            t = "buzz" if row.get("track") == "buzz" else "major"
        counts[t] += 1
    total = max(1, sum(counts.values()))
    bonuses: dict[str, float] = {}
    for t, target_share in TIER_TARGET_SHARE.items():
        actual_share = counts[t] / total
        deficit = target_share - actual_share
        bonuses[t] = round(max(-1.0, min(5.0, deficit * 14.0)), 1)
    return bonuses, counts


def _merge_sibling_clusters(clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pass-2 hierarchical merge: collapse sub-clusters belonging to the same mega-event."""
    merged: list[dict[str, Any]] = []
    for cl in sorted(clusters, key=lambda c: len(c["outlets"]), reverse=True):
        cl_kws = set(cl["core_kws"])
        cl_compact = re.sub(r"[^0-9A-Za-z가-힣]", "", canonicalize_text(" ".join(cl["core_kws"])).lower())
        cl_concepts = _matched_concept_groups(cl_kws, cl_compact)

        target_idx = -1
        for idx, m in enumerate(merged):
            m_kws = set(m["core_kws"])
            m_compact = re.sub(r"[^0-9A-Za-z가-힣]", "", canonicalize_text(" ".join(m["core_kws"])).lower())
            m_concepts = _matched_concept_groups(m_kws, m_compact)
            shared = cl_kws & m_kws
            specific_shared = shared - BROAD_MERGE_TOKENS
            if (
                (cl_concepts & m_concepts)
                or len(specific_shared) >= 2
                or (len(specific_shared) >= 1 and len(shared) >= 2 and jaccard(cl_kws, m_kws) >= 0.25)
            ):
                target_idx = idx
                break

        if target_idx >= 0:
            m = merged[target_idx]
            m["articles"].extend(cl["articles"])
            m["outlets"].update(cl["outlets"])
            m["groups"].update(cl["groups"])
            m["categories"].update(cl["categories"])
            for k, cnt in cl["kw_counts"].items():
                m["kw_counts"][k] = m["kw_counts"].get(k, 0) + cnt
            for k, sf_map in cl["kw_surfaces"].items():
                dst = m["kw_surfaces"].setdefault(k, {})
                for s, sc in sf_map.items():
                    dst[s] = dst.get(s, 0) + sc
            m["core_kws"] = {
                k for k, _c in sorted(m["kw_counts"].items(), key=lambda x: x[1], reverse=True)[:10]
            }
        else:
            merged.append(cl)
    return merged


def evaluate_and_rank_clusters(
    articles: list[dict[str, Any]],
    posted_history: list[dict[str, Any]] | None = None,
    recent_drafts: list[dict[str, Any]] | None = None,
    queued_items: list[dict[str, Any]] | None = None,
    topic_mode: str = "general",
    trusted_outlets: set[str] | None = None,
    min_outlets: int = 2,
    top_n: int = 18,
    buzz_top_n: int = 6,
    now_dt: datetime | None = None,
    use_naver_trend: bool = True,
    trend_signals: list[dict[str, Any]] | None = None,
    perf_weights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Issue Balance v4 issue-judging pipeline:
    1) Clean-title clustering + Pass-2 sibling merge
    2) Real-time attention matching (Google Trends KR/US + Hacker News + Naver Data Lab 7d)
    3) 100-pt v4 scoring: Attention(25) + Proximity(25) + Heat(25) + Log-Spread/Fresh(15) + Balance(10) - Politics + Learned Perf
    4) 3-tier classification (major 3 : mid 4 : buzz 2) + Semantic Active Topic Tag routing
    5) Duplicate pre-gate & 3-tier/4-category balanced candidate slate
    """
    now = now_dt or datetime.now(KST)
    posted = list(posted_history or [])
    drafts = list(recent_drafts or [])
    queued = list(queued_items or [])
    trusted = trusted_outlets or set()
    weights = perf_weights if perf_weights is not None else load_performance_weights()

    posted_ids = {r.get("draft_id") for r in posted if r.get("draft_id")}
    unpublished_drafts = [d for d in drafts if d.get("draft_id") not in posted_ids]
    hard_block_pool = unpublished_drafts + queued

    # Step 1: Fine clustering on clean titles
    raw_clusters: list[dict[str, Any]] = []
    for art in articles:
        kw_map = extract_keywords_with_surface(art.get("title", ""))
        kws = set(kw_map.keys())
        if len(kws) < 2:
            continue

        best_idx = -1
        best_overlap = 0.0
        for idx, cl in enumerate(raw_clusters):
            shared = kws & cl["core_kws"]
            jac = jaccard(kws, cl["core_kws"])
            if len(shared) >= 2 and (jac >= 0.22 or len(shared) >= 3):
                score = len(shared) + jac
                if score > best_overlap:
                    best_overlap = score
                    best_idx = idx

        if best_idx >= 0:
            cl = raw_clusters[best_idx]
            cl["articles"].append(art)
            cl["outlets"].add(art.get("outlet", ""))
            cl["groups"].add(art.get("group", ""))
            cl["categories"].add(art.get("category", ""))
            for k, surf in kw_map.items():
                cl["kw_counts"][k] = cl["kw_counts"].get(k, 0) + 1
                sf_map = cl["kw_surfaces"].setdefault(k, {})
                sf_map[surf] = sf_map.get(surf, 0) + 1
            cl["core_kws"] = {
                k for k, _c in sorted(cl["kw_counts"].items(), key=lambda x: x[1], reverse=True)[:8]
            }
        else:
            raw_clusters.append({
                "articles": [art],
                "outlets": {art.get("outlet", "")},
                "groups": {art.get("group", "")},
                "categories": {art.get("category", "")},
                "kw_counts": {k: 1 for k in kws},
                "kw_surfaces": {k: {surf: 1} for k, surf in kw_map.items()},
                "core_kws": set(kws),
            })

    # Step 2: Merge sibling sub-clusters
    merged_clusters = _merge_sibling_clusters(raw_clusters)

    # Step 3: Score every cluster using v4 formula & tag dedup status
    bal_bonuses, cat_counts, last_cat = _compute_category_balance_bonuses(posted, queued)
    tier_bonuses, tier_counts = _compute_tier_balance_bonuses(posted, queued)
    cat_perf_w = weights.get("category_weights") or {}
    tier_perf_w = weights.get("tier_weights") or {}
    tag_perf_w = weights.get("topic_tag_weights") or {}
    evaluated: list[dict[str, Any]] = []

    for cl in merged_clusters:
        outlets = sorted(o for o in cl["outlets"] if o)
        groups = sorted(g for g in cl["groups"] if g)

        reps = sorted(
            cl["articles"],
            key=lambda a: (
                1 if a.get("outlet") in trusted else 0,
                1 if int(a.get("trend_traffic") or 0) > 0 or int(a.get("hn_score") or 0) > 0 else 0,
                1 if len(a.get("summary", "")) >= 30 else 0,
                0 if a.get("source", "").startswith("구글") else 1,
                0 if NON_VS_SPECTACLE_RE.search(a.get("title", "")) else 1,
            ),
            reverse=True,
        )
        rep = reps[0]
        rep_title = strip_headline_noise(rep.get("title", ""))
        titles = [strip_headline_noise(a.get("title", "")) for a in cl["articles"][:10]]
        summaries = [a.get("summary", "") for a in cl["articles"][:6] if a.get("summary")]
        joined_titles = " ".join(titles)
        joined_all = f"{joined_titles} {' '.join(summaries[:5])}".lower()

        # Match live external attention signals (Google Trends KR/US & Hacker News)
        gt_traffic, hn_score, hn_comments, trend_matched = _match_trend_signal(
            rep_title, cl["core_kws"], cl["articles"], trend_signals
        )
        has_strong_signal = (gt_traffic >= 500) or (hn_score >= 120) or (hn_comments >= 70)
        is_noise_story = bool(NON_VS_CRIME_ACCIDENT_RE.search(rep_title) or NON_VS_SPECTACLE_RE.search(rep_title))
        if len(outlets) < min_outlets and not (has_strong_signal and not is_noise_story):
            continue

        top_kws: list[str] = []
        for k, _c in sorted(cl["kw_counts"].items(), key=lambda x: x[1], reverse=True)[:5]:
            sf_map = cl["kw_surfaces"].get(k) or {k: 1}
            best_surf = max(sf_map.items(), key=lambda x: (x[1], -len(x[0])))[0]
            top_kws.append(best_surf)

        category = (
            "IT·생활·국제"
            if topic_mode == "global"
            else infer_dominant_category(cl["articles"], rep_title)
        )

        # Component 2: Personal/Daily-life Proximity (0..25)
        proximity_score, proximity_hits = _score_proximity(titles, summaries)

        # 3-tier classification (major 3 : mid 4 : buzz 2)
        tier = _classify_issue_tier(
            groups,
            titles,
            summaries,
            outlets_count=len(outlets),
            proximity_hits=proximity_hits,
            trend_traffic=gt_traffic,
            topic_mode=topic_mode,
        )
        track = "buzz" if tier == "buzz" else "core"

        # Component 1: Real-time mass attention base (Google Trends + HN; Naver added below in Python)
        gt_pts = 0.0
        if gt_traffic >= 20000:
            gt_pts = 16.0
        elif gt_traffic >= 5000:
            gt_pts = 13.0
        elif gt_traffic >= 1000:
            gt_pts = 10.0
        elif gt_traffic >= 200:
            gt_pts = 7.0
        hn_pts = 0.0
        if topic_mode == "global" and (hn_score >= 300 or hn_comments >= 150):
            hn_pts = 12.0
        elif topic_mode == "global" and (hn_score >= 120 or hn_comments >= 70):
            hn_pts = 8.0
        attention_base = min(25.0, gt_pts + hn_pts)

        # Component 3: Debate Heat (0..25)
        heat_score, vs_flags = _score_vs_suitability(titles, summaries, track=track)

        # Component 4: Log-compressed media spread (0..8) + freshness (0..7) = 0..15 (NO political bonus!)
        spread_pts = min(8.0, math.log2(len(outlets) + 1) * 2.3 + (1.2 if len(groups) >= 2 else 0.0))
        fresh_pts = _score_freshness(cl["articles"], now)
        spread_fresh_score = round(min(15.0, spread_pts + fresh_pts), 1)

        # Component 5: Portfolio balance (category 0..5 + tier 0..5 = 0..10)
        balance_bonus = round(
            max(-2.0, min(10.0, bal_bonuses.get(category, 0.0) + tier_bonuses.get(tier, 0.0))),
            1,
        ) if topic_mode == "general" else 0.0

        # Component 6: Pure party-politics penalty (-12..0)
        pure_party_hits = sum(1 for kw in PURE_PARTY_POLITICS_SIGNALS if kw.lower() in joined_all)
        milestone_flag = has_milestone_hint(" ".join(titles[:5]))
        political_penalty = 0.0
        if proximity_hits < 2:
            if pure_party_hits >= 2 and proximity_hits == 0:
                political_penalty = -4.0 if milestone_flag else -12.0
                vs_flags.append("순수정쟁 감점(전환점 완화)" if milestone_flag else "순수정쟁 감점")
            elif category == "정치" and proximity_hits == 0:
                political_penalty = -7.0
                vs_flags.append("정치 노출억제 감점")

        # Semantic active topic tag routing (never dead 정치뉴스/시사이슈)
        rec_tag, tag_angle = route_active_topic_tag(
            rep_title,
            summary=" ".join(summaries[:2]),
            category=category,
            perf_weights=weights,
        )

        # Component 7: Closed-loop Insights performance adjustment (-6..+8)
        perf_adj = round(
            max(
                -6.0,
                min(
                    8.0,
                    float(cat_perf_w.get(category, 0.0)) * 0.4
                    + float(tier_perf_w.get(tier, 0.0)) * 0.3
                    + float(tag_perf_w.get(rec_tag, 0.0)) * 0.3,
                ),
            ),
            2,
        )

        total_score = round(
            attention_base
            + proximity_score
            + heat_score
            + spread_fresh_score
            + balance_bonus
            + political_penalty
            + perf_adj,
            1,
        )

        # External duplicate pre-gate check
        kw_str = " ".join(top_kws)
        dedup_status = "fresh"
        dedup_note = ""

        hb_match, hb_score, _hb_sh = find_similar_record(rep_title, kw_str, hard_block_pool)
        if hb_match:
            dedup_status = "blocked"
            dedup_note = f"대기큐/최근초안 중복: '{hb_match.get('issue_cluster') or hb_match.get('title')}' (유사도 {hb_score:.2f})"
        else:
            hist_match, hist_score, _hist_sh = find_similar_record(rep_title, kw_str, posted)
            if hist_match:
                prev_dt = parse_kst_date(hist_match.get("date", ""))
                hours_since = (now - prev_dt).total_seconds() / 3600.0 if prev_dt else 999.0
                if hours_since < HARD_COOLDOWN_HOURS and not milestone_flag:
                    dedup_status = "blocked"
                    dedup_note = (
                        f"48h 기발행 중복({hours_since:.0f}h전): "
                        f"'{hist_match.get('issue_cluster') or hist_match.get('title')}'"
                    )
                else:
                    dedup_status = "update_candidate"
                    dedup_note = (
                        f"후속 전환점 후보({hours_since:.0f}h전 기발행: "
                        f"'{hist_match.get('issue_cluster') or hist_match.get('title')}')"
                    )

        evaluated.append({
            "topic": rep_title,
            "category": category,
            "tier": tier,
            "track": track,
            "recommended_topic_tag": rec_tag,
            "tag_angle_hint": tag_angle,
            "google_trend_matched": bool(gt_traffic > 0 or (trend_matched and hn_score == 0)),
            "score": total_score,
            "score_detail": {
                "attention": round(attention_base, 1),
                "proximity": proximity_score,
                "heat": heat_score,
                "spread_fresh": spread_fresh_score,
                "balance": balance_bonus,
                "political_penalty": political_penalty,
                "perf_adj": perf_adj,
            },
            "vs_flags": vs_flags,
            "dedup_status": dedup_status,
            "dedup_note": dedup_note,
            "outlets_count": len(outlets),
            "groups": groups,
            "outlets": outlets[:8],
            "keywords": top_kws,
            "article_count": len(cl["articles"]),
        })

    # Step 4: Separate fresh/update candidates vs blocked duplicates
    fresh_pool = [c for c in evaluated if c["dedup_status"] == "fresh"]
    update_pool = [c for c in evaluated if c["dedup_status"] == "update_candidate"]
    blocked_pool = [c for c in evaluated if c["dedup_status"] == "blocked"]

    fresh_pool.sort(key=lambda c: c["score"], reverse=True)
    update_pool.sort(key=lambda c: c["score"], reverse=True)
    blocked_pool.sort(key=lambda c: c["outlets_count"], reverse=True)

    # NAVER API HUB Data Lab 7-day Search Trend numeric weight (0..12 pts)
    # Strictly Python-side opaque addition to `attention`: NEVER expose raw/derived Naver API fields to LLMs.
    trend_api_enabled = bool(use_naver_trend and is_trend_api_configured())
    trend_scored_count = 0
    if trend_api_enabled:
        active_pool = fresh_pool + update_pool
        major_t = [c for c in active_pool if c.get("tier") == "major"][:8]
        mid_t = [c for c in active_pool if c.get("tier") == "mid"][:7]
        buzz_t = [c for c in active_pool if c.get("tier") == "buzz"][:5]
        trend_targets = major_t + mid_t + buzz_t
        trend_map = fetch_naver_search_trends(trend_targets, days=7, max_candidates=20)
        for cand in trend_targets:
            tinfo = trend_map.get(cand["topic"])
            if not tinfo:
                continue
            t_score = float(tinfo.get("trend_score") or 0.0)
            old_att = float(cand["score_detail"]["attention"])
            new_att = round(min(25.0, old_att + t_score), 1)
            delta = round(new_att - old_att, 1)
            cand["score_detail"]["attention"] = new_att
            cand["score"] = round(cand["score"] + delta, 1)
            trend_scored_count += 1
        fresh_pool.sort(key=lambda c: c["score"], reverse=True)
        update_pool.sort(key=lambda c: c["score"], reverse=True)

    # Step 5: Build 3-tier & 4-category balanced candidate slate (major 3 : mid 4 : buzz 2)
    fresh_major = [c for c in fresh_pool if c.get("tier") == "major"]
    fresh_mid = [c for c in fresh_pool if c.get("tier") == "mid"]
    fresh_buzz = [c for c in fresh_pool if c.get("tier") == "buzz"]
    recommended_buzz: list[dict[str, Any]] = fresh_buzz[:buzz_top_n]
    recommended: list[dict[str, Any]] = []
    if topic_mode == "general":
        used_topics: set[str] = set()
        # Interleave across tiers matching 3:4:2 ratio (mid, major, buzz, mid, major, mid, buzz, major, mid...)
        tier_order = ["mid", "major", "buzz", "mid", "major", "mid", "buzz", "major", "mid"]
        tier_buckets = {"major": list(fresh_major), "mid": list(fresh_mid), "buzz": list(fresh_buzz)}
        cat_seen: dict[str, int] = {c: 0 for c in CATEGORIES}
        # First pass: target tier order with gentle category spread
        for target_tier in tier_order:
            bucket = [x for x in tier_buckets[target_tier] if x["topic"] not in used_topics]
            if not bucket:
                continue
            pick = min(bucket[:5], key=lambda x: (cat_seen.get(x["category"], 0), -x["score"]))
            recommended.append(pick)
            used_topics.add(pick["topic"])
            cat_seen[pick["category"]] = cat_seen.get(pick["category"], 0) + 1
            if len(recommended) >= top_n:
                break
        # Second pass: backfill remaining slots up to top_n with highest-scoring fresh then update issues
        for cand in fresh_pool + update_pool:
            if len(recommended) >= top_n:
                break
            if cand["topic"] not in used_topics:
                recommended.append(cand)
                used_topics.add(cand["topic"])
    else:
        recommended = (fresh_pool + update_pool)[:top_n]

    return {
        "recommended_issues": recommended,
        "recommended_buzz_issues": recommended_buzz,
        "filtered_blocked": [
            {
                "topic": b["topic"],
                "category": b["category"],
                "tier": b["tier"],
                "outlets_count": b["outlets_count"],
                "reason": b["dedup_note"],
            }
            for b in blocked_pool[:6]
        ],
        "category_counts_recent": cat_counts,
        "tier_counts_recent": tier_counts,
        "last_category": last_cat,
        "trend_api_enabled": trend_api_enabled,
        "trend_scored_count": trend_scored_count,
        "perf_weights_sample_size": int(weights.get("sample_size") or 0),
    }


def detect_internal_duplications(data: dict[str, Any]) -> list[str]:
    """Unified Slide 1/2/3 internal duplication + left/right symmetry check."""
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

    def _check_pair(
        label_a: str,
        text_a: str,
        label_b: str,
        text_b: str,
        min_shared: int = 3,
        min_jac: float = 0.28,
    ) -> None:
        shared_nums = extract_number_tokens(text_a) & extract_number_tokens(text_b)
        if shared_nums:
            warnings.append(
                f"{label_a}과(와) {label_b}에 동일한 구체 수치({', '.join(sorted(shared_nums))})가 반복됨 — 한 곳(주로 2장)에만 배치하세요."
            )
        kws_a = extract_keywords(text_a)
        kws_b = extract_keywords(text_b)
        shared_kws = kws_a & kws_b
        jac = jaccard(kws_a, kws_b)
        if len(shared_kws) >= min_shared or (len(shared_kws) >= 2 and jac >= min_jac):
            warnings.append(
                f"{label_a}과(와) {label_b}의 핵심 표현이 중복됨({', '.join(sorted(shared_kws))}) — 1장은 큰 방향, 2장은 구체 근거, 3장은 새 관점으로 역할을 분리하세요."
            )

    _check_pair("1장 찬성(s1Left)", s1_left, "2장 쟁점1 찬성(s2T1LeftText)", s2_t1_left)
    _check_pair("1장 찬성(s1Left)", s1_left, "2장 쟁점2 찬성(s2T2LeftText)", s2_t2_left)
    _check_pair("1장 반대(s1Right)", s1_right, "2장 쟁점1 반대(s2T1RightText)", s2_t1_right)
    _check_pair("1장 반대(s1Right)", s1_right, "2장 쟁점2 반대(s2T2RightText)", s2_t2_right)
    _check_pair("2장 쟁점1(s2Topic1)", s2_t1, "2장 쟁점2(s2Topic2)", s2_t2, min_shared=4, min_jac=0.32)
    _check_pair("3장 제3주체(s3ThirdPoints)", s3_third, "3장 추가변수(s3Dissent)", s3_dissent)
    _check_pair("1장(s1)", s1_all, "3장 추가변수(s3Dissent)", s3_dissent, min_shared=4, min_jac=0.30)
    _check_pair("2장(s2)", s2_all, "3장 제3주체(s3ThirdPoints)", s3_third, min_shared=4, min_jac=0.30)

    # Symmetry audit: catch severe left/right character imbalance (> 40% skew)
    for label, left_txt, right_txt in (
        ("1장 핵심 인용", data.get("s1LeftQuote", ""), data.get("s1RightQuote", "")),
        ("2장 쟁점1", s2_t1_left, s2_t1_right),
        ("2장 쟁점2", s2_t2_left, s2_t2_right),
    ):
        la, lb = len(left_txt.strip()), len(right_txt.strip())
        if max(la, lb) >= 12 and min(la, lb) >= 1:
            ratio = abs(la - lb) / max(la, lb)
            if ratio > 0.40:
                warnings.append(
                    f"{label} 좌우 분량 비대칭이 큼 (찬성 {la}자 vs 반대 {lb}자) — ±15% 수준으로 균형을 맞추세요."
                )

    return warnings


CARD_FIELD_MAX_CHARS: dict[str, int] = {
    "s1Title": 28,
    "s1Fact": 80,
    "s1LeftQuote": 30,
    "s1RightQuote": 30,
    "s2Topic1": 22,
    "s2Topic2": 22,
    "s2T1LeftText": 42,
    "s2T1RightText": 42,
    "s2T2LeftText": 42,
    "s2T2RightText": 42,
    "s3ThirdLabel": 20,
    "s3Dissent": 42,
    "s3Schedule": 42,
}


def validate_card_field_lengths(data: dict[str, Any]) -> list[str]:
    """Validate card text field lengths so sentences never truncate or shrink excessively on 1080x1350."""
    warnings: list[str] = []
    for field, max_len in CARD_FIELD_MAX_CHARS.items():
        val = str(data.get(field) or "").strip()
        if len(val) > max_len:
            warnings.append(f"{field} 글자 수 초과 ({len(val)}자 > 최대 {max_len}자) — 문장 잘림 방지를 위해 핵심만 압축하세요.")

    for field, max_lines, max_line_len in (
        ("s1LeftSub", 2, 25),
        ("s1RightSub", 2, 25),
        ("s3ThirdPoints", 2, 44),
    ):
        lines = [ln.strip() for ln in str(data.get(field) or "").split("\n") if ln.strip()]
        if len(lines) > max_lines:
            warnings.append(f"{field} 줄 수 초과 ({len(lines)}줄 > 최대 {max_lines}줄) — {max_lines}줄 이내로 줄이세요.")
        for idx, ln in enumerate(lines[:max_lines], start=1):
            if len(ln) > max_line_len:
                warnings.append(f"{field} {idx}번째 줄 글자 수 초과 ({len(ln)}자 > 최대 {max_line_len}자) — 핵심만 압축하세요.")

    return warnings
