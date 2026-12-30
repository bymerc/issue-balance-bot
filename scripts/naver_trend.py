"""NAVER API HUB Data Lab Search Trend client for quantitative issue buzz & surge scoring.

Compliance note:
- Calls ONLY Data Lab Search Trend (`POST /search-trend/v1/search`), which returns
  purely numeric search-volume ratios (0..100) for local Python candidate ranking.
- Does NOT call NAVER Search API (news/blog/web text) and does NOT feed any NAVER
  article content into LLMs.
"""
from __future__ import annotations

import math
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
TREND_ENDPOINT = "https://naverapihub.apigw.ntruss.com/search-trend/v1/search"

# Broad actors/terms that have huge evergreen search volume if queried solo;
# keep them only inside 2-word issue phrases (e.g. "트럼프 대만", "구글 제미나이")
BROAD_SOLO_TERMS = {
    "미국", "중국", "한국", "북한", "일본", "러시아", "유럽", "서울",
    "트럼프", "이재명", "대통령", "정부", "국회", "여야", "민주당", "국민의힘",
    "구글", "네이버", "삼성", "애플", "메타", "테슬라", "ai", "인공지능",
    "금리", "주가", "증시", "환율", "부동산", "세금", "노조", "법원", "검찰",
    "논란", "반발", "우려", "비판", "유감", "통과", "불허", "개편", "추진",
    "하락", "상승", "발언", "결정", "사건", "의혹", "공방", "합의", "처리",
}

CLEAN_TERM_RE = re.compile(r"[^0-9A-Za-z가-힣\s]")
QUERY_PARTICLE_RE = re.compile(
    r"(에서는|으로는|에서도|부터는|까지는|이라고|이라는|에서|으로|에게|까지|부터|보다|처럼|은|는|이|가|을|를|의|에|로|와|과|도|만)$"
)
PROTECTED_PROPER_NOUNS = {"김정은", "제미나이", "카스트로", "오픈ai", "이스라엘", "우크라이나"}


def _load_dotenv() -> dict[str, str]:
    env_path = ROOT / ".env"
    env: dict[str, str] = {}
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _get_credentials() -> tuple[str, str]:
    key_id = os.getenv("NAVER_API_HUB_KEY_ID", "").strip()
    key = os.getenv("NAVER_API_HUB_KEY", "").strip()
    if key_id and key:
        return key_id, key
    env = _load_dotenv()
    return (
        key_id or env.get("NAVER_API_HUB_KEY_ID", "").strip(),
        key or env.get("NAVER_API_HUB_KEY", "").strip(),
    )


def is_trend_api_configured() -> bool:
    key_id, key = _get_credentials()
    return bool(key_id and key)


def build_trend_keywords(keywords: list[str], topic: str = "") -> list[str]:
    """Build 2..4 issue-specific search phrases suitable for NAVER Data Lab Search Trend."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        tok = CLEAN_TERM_RE.sub(" ", raw or "").strip()
        tok = re.sub(r"\s+", " ", tok)
        if tok.lower() not in PROTECTED_PROPER_NOUNS and len(tok) >= 3:
            stripped = QUERY_PARTICLE_RE.sub("", tok)
            if len(stripped) >= 2:
                tok = stripped
        if len(tok) < 2 or tok.isdigit():
            continue
        low = tok.lower()
        if low in seen:
            continue
        seen.add(low)
        cleaned.append(tok)

    if not cleaned and topic:
        for raw in CLEAN_TERM_RE.sub(" ", topic).split():
            if len(raw) >= 2 and not raw.isdigit():
                cleaned.append(raw)
            if len(cleaned) >= 4:
                break

    if not cleaned:
        return []

    phrases: list[str] = []
    seen_p: set[str] = set()

    def _add(p: str) -> None:
        p = p.strip()
        if len(p) < 2 or len(p) > 28:
            return
        low = p.lower()
        if low not in seen_p:
            seen_p.add(low)
            phrases.append(p)

    # 1) Prefer 2-word issue combinations first (captures exact news event surge!)
    if len(cleaned) >= 2:
        _add(f"{cleaned[0]} {cleaned[1]}")
    if len(cleaned) >= 3:
        _add(f"{cleaned[0]} {cleaned[2]}")
        _add(f"{cleaned[1]} {cleaned[2]}")

    # 2) Add up to 2 specific (non-broad) single keywords
    for tok in cleaned:
        if len(phrases) >= 5:
            break
        if tok.lower() not in BROAD_SOLO_TERMS and len(tok) >= 2:
            _add(tok)

    # Fallback if all tokens were broad: keep combined pair or first token
    if not phrases:
        _add(" ".join(cleaned[:2]))
    return phrases[:5]


def _post_trend_batch(
    key_id: str,
    key: str,
    start_date: str,
    end_date: str,
    keyword_groups: list[dict[str, Any]],
    timeout: float = 8.0,
) -> dict[str, list[dict[str, Any]]]:
    """Call POST /search-trend/v1/search for up to 5 keywordGroups."""
    if not keyword_groups:
        return {}
    try:
        resp = requests.post(
            TREND_ENDPOINT,
            headers={
                "X-NCP-APIGW-API-KEY-ID": key_id,
                "X-NCP-APIGW-API-KEY": key,
                "Content-Type": "application/json",
            },
            json={
                "startDate": start_date,
                "endDate": end_date,
                "timeUnit": "date",
                "keywordGroups": keyword_groups[:5],
            },
            timeout=timeout,
        )
        if not resp.ok:
            return {}
        payload = resp.json()
    except Exception:
        return {}

    out: dict[str, list[dict[str, Any]]] = {}
    for row in payload.get("results") or []:
        title = str(row.get("title") or "")
        data = row.get("data") or []
        if title and isinstance(data, list):
            out[title] = data
    return out


def _compute_series_metrics(
    series: list[dict[str, Any]],
    scale_factor: float = 1.0,
) -> dict[str, float]:
    """Compute recent peak (latest 2 dates), prior baseline avg, and surge ratio."""
    if not series:
        return {"recent_peak": 0.0, "baseline_avg": 0.0, "surge_ratio": 1.0}

    ordered = sorted(series, key=lambda d: str(d.get("period", "")))
    vals = [max(0.0, float(d.get("ratio") or 0.0)) * scale_factor for d in ordered]
    if not vals:
        return {"recent_peak": 0.0, "baseline_avg": 0.0, "surge_ratio": 1.0}

    # Latest 2 available days (handles D-1 update lag & overnight surge)
    if len(vals) >= 3:
        recent_peak = max(vals[-2:])
        prior = vals[:-2]
        baseline_avg = sum(prior) / len(prior)
    elif len(vals) == 2:
        recent_peak = vals[-1]
        baseline_avg = vals[0]
    else:
        recent_peak = vals[0]
        baseline_avg = vals[0]

    # Floor baseline slightly relative to scale to avoid 0.001 -> 0.05 false 50x spikes
    floor_base = max(0.35 * scale_factor, 0.35)
    surge_ratio = recent_peak / max(baseline_avg, floor_base)
    return {
        "recent_peak": recent_peak,
        "baseline_avg": baseline_avg,
        "surge_ratio": surge_ratio,
    }


def fetch_naver_search_trends(
    candidates: list[dict[str, Any]],
    days: int = 7,
    max_candidates: int = 12,
) -> dict[str, dict[str, Any]]:
    """Fetch 7-day search volume trends & surge scores (0..12 pts) for candidate issue clusters.

    Uses cross-batch anchor normalization so up to 12 candidates share a single relative scale
    with only 2..3 fast POST requests.
    Returns {candidate_topic: {"trend_score", "surge_ratio", "norm_volume", "label", "keywords"}}.
    """
    key_id, key = _get_credentials()
    if not key_id or not key or not candidates:
        return {}

    now_kst = datetime.now(KST).date()
    start_date = (now_kst - timedelta(days=max(days, 3))).strftime("%Y-%m-%d")
    end_date = now_kst.strftime("%Y-%m-%d")

    # Prepare valid keyword groups (skip pure-ASCII candidates with zero Korean search keywords?
    # Keep them too — Korean users search 'Google Gemini', 'AI', 'Fed' on Naver as well!)
    prepared: list[tuple[str, list[str]]] = []
    seen_topics: set[str] = set()
    for c in candidates[:max_candidates]:
        topic = str(c.get("topic") or "").strip()
        if not topic or topic in seen_topics:
            continue
        kws = build_trend_keywords(c.get("keywords") or [], topic=topic)
        if not kws:
            continue
        seen_topics.add(topic)
        prepared.append((topic, kws))

    if not prepared:
        return {}

    # Use short ASCII groupName IDs ("g0", "g1", ...) so long/quoted headlines never cause HTTP 400
    indexed: list[tuple[str, str, list[str]]] = [
        (f"g{idx}", topic, kws) for idx, (topic, kws) in enumerate(prepared)
    ]

    # Batch 1: first up to 5 candidates -> pick highest-peak item as cross-batch anchor
    batch1 = indexed[:5]
    b1_groups = [{"groupName": gid, "keywords": kws} for gid, _t, kws in batch1]
    b1_raw = _post_trend_batch(key_id, key, start_date, end_date, b1_groups)
    if not b1_raw:
        return {}

    raw_metrics: dict[str, dict[str, Any]] = {}
    anchor_kws: list[str] = []
    anchor_b1_peak = 0.0
    for gid, topic, kws in batch1:
        series = b1_raw.get(gid, [])
        m = _compute_series_metrics(series, scale_factor=1.0)
        raw_metrics[topic] = {**m, "keywords": kws}
        max_v = max((float(d.get("ratio") or 0.0) for d in series), default=0.0)
        if max_v >= anchor_b1_peak:
            anchor_b1_peak = max_v
            anchor_kws = kws

    # Subsequent batches: 4 candidates + 1 shared anchor -> normalize to batch-1 scale in parallel
    rest = indexed[5:]
    if rest:
        batches: list[list[tuple[str, str, list[str]]]] = [rest[i : i + 4] for i in range(0, len(rest), 4)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {}
            for chunk in batches:
                groups = [{"groupName": gid, "keywords": kws} for gid, _t, kws in chunk]
                if anchor_kws and anchor_b1_peak > 0:
                    groups.append({"groupName": "anchor", "keywords": anchor_kws})
                futs[pool.submit(_post_trend_batch, key_id, key, start_date, end_date, groups)] = chunk

            for fut in as_completed(futs):
                chunk = futs[fut]
                try:
                    res = fut.result()
                except Exception:
                    continue
                if not res:
                    continue
                anchor_series = res.get("anchor", [])
                anchor_bn_peak = max((float(d.get("ratio") or 0.0) for d in anchor_series), default=0.0)
                scale = (anchor_b1_peak / anchor_bn_peak) if (anchor_b1_peak > 0 and anchor_bn_peak > 0) else 1.0
                for gid, topic, kws in chunk:
                    series = res.get(gid, [])
                    m = _compute_series_metrics(series, scale_factor=scale)
                    raw_metrics[topic] = {**m, "keywords": kws}

    # Global re-normalization of recent_peak onto 0..100 across all evaluated candidates
    max_recent = max((m["recent_peak"] for m in raw_metrics.values()), default=0.0)
    results: dict[str, dict[str, Any]] = {}

    for topic, m in raw_metrics.items():
        norm_vol = (100.0 * m["recent_peak"] / max_recent) if max_recent > 0 else 0.0
        surge = m["surge_ratio"]

        # Surge points (0..7.0): rewards breaking multi-fold search spikes
        if surge <= 1.1:
            surge_pts = 0.0
        else:
            surge_pts = min(7.0, 2.55 * math.log1p(surge - 1.0))
            # Prevent negligible micro-volume noise from earning full surge points
            if norm_vol < 1.5:
                surge_pts = min(surge_pts, 2.5)
            elif norm_vol < 5.0:
                surge_pts = min(surge_pts, 4.5)

        # Relative search volume points (0..5.0): log-scaled so mega-topics don't crush normal policy issues
        vol_pts = 5.0 * (math.log1p(norm_vol) / math.log1p(100.0)) if norm_vol > 0 else 0.0
        trend_score = round(min(12.0, surge_pts + vol_pts), 1)

        if surge >= 3.0 and norm_vol >= 2.0:
            label = f"검색 급등({surge:.1f}배)"
        elif surge >= 1.6 and norm_vol >= 1.5:
            label = f"검색 상승({surge:.1f}배)"
        elif norm_vol >= 20.0:
            label = "검색 관심 높음"
        else:
            label = ""

        results[topic] = {
            "trend_score": trend_score,
            "surge_ratio": round(surge, 2),
            "norm_volume": round(norm_vol, 1),
            "label": label,
            "keywords": m["keywords"],
        }

    return results
