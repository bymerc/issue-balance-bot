"""Unified issue-judging, 5-axis VS scoring, hierarchical clustering, and smart duplicate gates.

Shared single source of truth for both `agent_pipeline.py` (Antigravity Ultra local)
and `summarize_2pass.py` (GitHub Actions Gemini 2-Pass).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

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
    "요금", "공연", "팬", "sns", "논란", "갑론을박", "뭇매", "옹호",
    "문화", "생활", "트렌드", "방송", "예능", "영화", "게임", "스포츠",
)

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


def _classify_issue_track(groups: list[str], titles: list[str], summaries: list[str]) -> str:
    joined_all = f"{' '.join(titles)} {' '.join(summaries[:5])}".lower()
    policy_hits = sum(1 for kw in VS_POLICY_SIGNALS if kw.lower() in joined_all)
    buzz_hits = sum(1 for kw in BUZZ_LIFESTYLE_SIGNALS if kw.lower() in joined_all)
    if ("화제/생활" in groups and policy_hits <= 1) or (buzz_hits >= 2 and policy_hits <= 1):
        return "buzz"
    return "core"


def _score_vs_suitability(titles: list[str], summaries: list[str], track: str = "core") -> tuple[float, list[str]]:
    """Score 0..30 for how well a cluster fits a Pro/Con (VS) neutral debate card."""
    joined_titles = " ".join(titles)
    joined_all = f"{joined_titles} {' '.join(summaries[:5])}".lower()
    flags: list[str] = []

    policy_hits = sum(1 for kw in VS_POLICY_SIGNALS if kw.lower() in joined_all)
    clash_hits = sum(1 for kw in VS_CLASH_SIGNALS if kw.lower() in joined_all)
    buzz_hits = sum(1 for kw in BUZZ_LIFESTYLE_SIGNALS if kw.lower() in joined_all)

    score = 8.0 + min(12.0, policy_hits * 2.5) + min(10.0, clash_hits * 2.5)
    if track == "buzz":
        score = max(score, 10.0 + min(10.0, buzz_hits * 2.0) + min(10.0, clash_hits * 2.5))
    if policy_hits >= 2 and clash_hits >= 1:
        flags.append("강한 찬반·정책 쟁점")
    elif track == "buzz" and (clash_hits >= 1 or buzz_hits >= 2):
        flags.append("화제·생활 갑론을박")

    if NON_VS_SETTLED_RE.search(joined_titles):
        score -= 10.0
        flags.append("종결/합의 완료성 감점")
    if NON_VS_CRIME_ACCIDENT_RE.search(joined_titles):
        score -= 11.0
        flags.append("단순 사건사고 감점")
    if NON_VS_SPECTACLE_RE.search(joined_titles):
        score -= 10.0
        flags.append("발언·가십성 감점")
    if NON_VS_MARKET_WRAP_RE.search(joined_titles) and policy_hits < 2:
        score -= 7.0
        flags.append("단순 시황 감점")

    return max(0.0, min(30.0, round(score, 1))), flags


def _score_freshness(articles: list[dict[str, Any]], now_dt: datetime) -> float:
    """Score 0..15 based on the freshest article timestamp in the cluster."""
    newest_hours: float | None = None
    for a in articles:
        dt = parse_kst_date(a.get("published_kst", ""))
        if dt:
            age = max(0.0, (now_dt - dt).total_seconds() / 3600.0)
            if newest_hours is None or age < newest_hours:
                newest_hours = age
    if newest_hours is None:
        return 8.0
    if newest_hours <= 6.0:
        return 15.0
    if newest_hours <= 12.0:
        return 12.5
    if newest_hours <= 20.0:
        return 9.5
    if newest_hours <= 30.0:
        return 6.5
    return 3.5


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
        # Underrepresented categories get up to +15; exact last category gets -5 cooldown
        gap = max_cnt - cnt
        bonus = min(15.0, gap * 5.0)
        if c == last_cat and last_cat:
            bonus -= 5.0
        bonuses[c] = round(bonus, 1)
    return bonuses, counts, last_cat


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
) -> dict[str, Any]:
    """Full issue-judging pipeline over the RSS pool:
    1) Clean-title clustering (strips ' - outlet' so Investing.com etc. never poison clusters)
    2) Pass-2 sibling merge (collapses fragmented sub-angles of the same mega-event)
    3) 6-axis quantitative scoring (Buzz + VS Suitability + Freshness + Evidence + Balance + Naver 7d Trend)
    4) Pre-filtering against posted_history / 5d drafts / live queue with status tagging
    5) Category-balanced candidate slate selection (no single category monopolizes top picks)
    """
    now = now_dt or datetime.now(KST)
    posted = list(posted_history or [])
    drafts = list(recent_drafts or [])
    queued = list(queued_items or [])
    trusted = trusted_outlets or set()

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

    # Step 2: Merge sibling sub-clusters (e.g., 4 Cuba sub-clusters -> 1 mega-event)
    merged_clusters = _merge_sibling_clusters(raw_clusters)

    # Step 3: Score every cluster on 5 axes & tag dedup status
    bal_bonuses, cat_counts, last_cat = _compute_category_balance_bonuses(posted, queued)
    evaluated: list[dict[str, Any]] = []

    for cl in merged_clusters:
        outlets = sorted(o for o in cl["outlets"] if o)
        if len(outlets) < min_outlets:
            continue
        groups = sorted(g for g in cl["groups"] if g)

        # Pick clearest representative article (prefer trusted direct Korean headline with summary)
        reps = sorted(
            cl["articles"],
            key=lambda a: (
                1 if a.get("outlet") in trusted else 0,
                1 if len(a.get("summary", "")) >= 30 else 0,
                0 if a.get("source", "").startswith("구글") else 1,
                0 if NON_VS_SPECTACLE_RE.search(a.get("title", "")) else 1,
            ),
            reverse=True,
        )
        rep = reps[0]
        rep_title = strip_headline_noise(rep.get("title", ""))

        # Readable top keywords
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

        # Axis 1: Cross-outlet buzz (0..30) + cross-leaning bonus (보수+진보 or 해외원문+국내)
        trusted_cnt = sum(1 for o in outlets if o in trusted) if trusted else len(outlets)
        cross_bonus = 0.0
        if "보수" in groups and "진보" in groups:
            cross_bonus += 5.0
        if "해외원문" in groups and any(g != "해외원문" for g in groups):
            cross_bonus += 4.0
        buzz_score = round(min(30.0, trusted_cnt * 2.6 + len(groups) * 2.2 + cross_bonus), 1)

        # Axis 2: Track classification (core 80% vs buzz/lifestyle 20%) & VS Suitability (0..30)
        titles = [strip_headline_noise(a.get("title", "")) for a in cl["articles"][:10]]
        summaries = [a.get("summary", "") for a in cl["articles"][:6] if a.get("summary")]
        track = "core" if topic_mode == "global" else _classify_issue_track(groups, titles, summaries)
        vs_score, vs_flags = _score_vs_suitability(titles, summaries, track=track)

        # Axis 3 & 4: Freshness (0..15) + Evidence (0..10)
        freshness_score = _score_freshness(cl["articles"], now)
        evidence_score = _score_evidence(cl["articles"])

        # Axis 5: Category balance bonus (0..15, general mode only)
        balance_bonus = bal_bonuses.get(category, 0.0) if topic_mode == "general" else 0.0

        total_score = round(buzz_score + vs_score + freshness_score + evidence_score + balance_bonus, 1)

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
                milestone = has_milestone_hint(" ".join(titles[:5]))
                if hours_since < HARD_COOLDOWN_HOURS and not milestone:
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
            "track": track,
            "score": total_score,
            "score_detail": {
                "buzz": buzz_score,
                "vs": vs_score,
                "freshness": freshness_score,
                "evidence": evidence_score,
                "balance": balance_bonus,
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

    # Axis 6: NAVER API HUB Data Lab 7-day Search Trend numeric weight (0..12 pts)
    # Strictly Python-side ranking weight only: NEVER expose raw/derived Naver API fields to LLM prompts.
    trend_api_enabled = bool(use_naver_trend and is_trend_api_configured())
    trend_scored_count = 0
    if trend_api_enabled:
        core_targets = [c for c in (fresh_pool + update_pool) if c.get("track") != "buzz"][:10]
        buzz_targets = [c for c in (fresh_pool + update_pool) if c.get("track") == "buzz"][:4]
        trend_targets = core_targets + buzz_targets
        trend_map = fetch_naver_search_trends(trend_targets, days=7, max_candidates=14)
        for cand in trend_targets:
            tinfo = trend_map.get(cand["topic"])
            if not tinfo:
                continue
            t_score = float(tinfo.get("trend_score") or 0.0)
            cand["score"] = round(cand["score"] + t_score, 1)
            trend_scored_count += 1
        fresh_pool.sort(key=lambda c: c["score"], reverse=True)
        update_pool.sort(key=lambda c: c["score"], reverse=True)

    # Step 5: Build balanced candidate slate (core 80% + separate buzz/lifestyle 20% pool)
    fresh_core = [c for c in fresh_pool if c.get("track") != "buzz"]
    fresh_buzz = [c for c in fresh_pool if c.get("track") == "buzz"]
    recommended_buzz: list[dict[str, Any]] = fresh_buzz[:buzz_top_n]
    recommended: list[dict[str, Any]] = []
    if topic_mode == "general":
        # Guarantee up to 4 top fresh candidates per category so no single field crowds out others
        by_cat: dict[str, list[dict[str, Any]]] = {c: [] for c in CATEGORIES}
        for cand in (fresh_core if len(fresh_core) >= 8 else fresh_pool):
            by_cat[cand["category"]].append(cand)

        used_topics: set[str] = set()
        # Round-robin across categories ordered by balance need (most underrepresented first!)
        cat_order = sorted(CATEGORIES, key=lambda c: bal_bonuses.get(c, 0.0), reverse=True)
        for slot_idx in range(4):
            for cat in cat_order:
                if slot_idx < len(by_cat[cat]):
                    item = by_cat[cat][slot_idx]
                    recommended.append(item)
                    used_topics.add(item["topic"])
                    if len(recommended) >= top_n:
                        break
            if len(recommended) >= top_n:
                break

        # Backfill remaining slots with highest-scoring fresh issues, then update candidates
        for cand in fresh_core + fresh_pool:
            if len(recommended) >= top_n:
                break
            if cand["topic"] not in used_topics:
                recommended.append(cand)
                used_topics.add(cand["topic"])
        for cand in update_pool:
            if len(recommended) >= top_n:
                break
            if cand["topic"] not in used_topics:
                recommended.append(cand)
                used_topics.add(cand["topic"])
    else:
        # Global mode: top fresh issues first, then material update candidates
        recommended = (fresh_pool + update_pool)[:top_n]

    return {
        "recommended_issues": recommended,
        "recommended_buzz_issues": recommended_buzz,
        "filtered_blocked": [
            {
                "topic": b["topic"],
                "category": b["category"],
                "outlets_count": b["outlets_count"],
                "reason": b["dedup_note"],
            }
            for b in blocked_pool[:6]
        ],
        "category_counts_recent": cat_counts,
        "last_category": last_cat,
        "trend_api_enabled": trend_api_enabled,
        "trend_scored_count": trend_scored_count,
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
