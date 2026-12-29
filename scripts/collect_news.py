"""Collect balanced Korean news across outlets & categories, plus Stage-2 cross-outlet search."""
from __future__ import annotations

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

try:
    import feedparser
except ImportError:  # Allow local execution without pip-installing feedparser
    feedparser = None  # type: ignore[assignment]
import requests

KST = timezone(timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; IssueBalanceBot/1.0)"}

CATEGORIES = ("정치", "경제·부동산", "사회·교육·노동", "IT·생활·국제")

# Verified live Korean RSS feeds balanced across 4 categories & editorial leanings:
# (source_name, outlet_group, category, url)
RSS_FEEDS: list[tuple[str, str, str, str]] = [
    # 1) 정치 (종합/통신/보수/진보 균형)
    ("구글뉴스-정치", "종합", "정치", "https://news.google.com/rss/headlines/section/topic/POLITICS?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-정치", "통신/방송", "정치", "https://www.yna.co.kr/rss/politics.xml"),
    ("동아일보-정치", "보수", "정치", "https://rss.donga.com/politics.xml"),
    ("조선일보-정치", "보수", "정치", "https://www.chosun.com/arc/outboundfeeds/rss/category/politics/?outputType=xml"),
    ("한겨레-정치", "진보", "정치", "https://www.hani.co.kr/rss/politics/"),
    ("경향신문-정치", "진보", "정치", "https://www.khan.co.kr/rss/rssdata/politic_news.xml"),
    # 2) 경제·부동산 (종합/통신/방송/경제지/보수/진보 균형)
    ("구글뉴스-경제", "종합", "경제·부동산", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-경제", "통신/방송", "경제·부동산", "https://www.yna.co.kr/rss/economy.xml"),
    ("SBS-경제", "통신/방송", "경제·부동산", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02&plink=RSSREADER"),
    ("매일경제-경제", "경제/IT", "경제·부동산", "https://www.mk.co.kr/rss/30100041/"),
    ("한국경제-경제", "경제/IT", "경제·부동산", "https://www.hankyung.com/feed/economy"),
    ("동아일보-경제", "보수", "경제·부동산", "https://rss.donga.com/economy.xml"),
    ("한겨레-경제", "진보", "경제·부동산", "https://www.hani.co.kr/rss/economy/"),
    # 3) 사회·교육·노동 (종합/통신/방송/보수/진보/경제지 균형)
    ("구글뉴스-주요", "종합", "사회·교육·노동", "https://news.google.com/rss/headlines/section/topic/NATION?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-사회", "통신/방송", "사회·교육·노동", "https://www.yna.co.kr/rss/society.xml"),
    ("SBS-뉴스", "통신/방송", "사회·교육·노동", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01&plink=RSSREADER"),
    ("동아일보-사회", "보수", "사회·교육·노동", "https://rss.donga.com/national.xml"),
    ("한겨레-사회", "진보", "사회·교육·노동", "https://www.hani.co.kr/rss/society/"),
    ("경향신문-사회", "진보", "사회·교육·노동", "https://www.khan.co.kr/rss/rssdata/society_news.xml"),
    ("한국경제-사회", "경제/IT", "사회·교육·노동", "https://www.hankyung.com/feed/society"),
    # 4) IT·생활·국제 (기술/국제/산업/생활 균형)
    ("구글뉴스-기술", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=ko&gl=KR&ceid=KR:ko"),
    ("구글뉴스-국제", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-국제", "통신/방송", "IT·생활·국제", "https://www.yna.co.kr/rss/international.xml"),
    ("한국경제-IT", "경제/IT", "IT·생활·국제", "https://www.hankyung.com/feed/it"),
    ("한겨레-전체", "진보", "IT·생활·국제", "https://www.hani.co.kr/rss/"),
    ("조선일보-전체", "보수", "IT·생활·국제", "https://www.chosun.com/arc/outboundfeeds/rss/?outputType=xml"),
]

# Dedicated global / US-Europe / Big-Tech / international economy feeds for overnight slots
GLOBAL_RSS_FEEDS: list[tuple[str, str, str, str]] = [
    ("구글뉴스-국제", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko"),
    ("구글뉴스-기술", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-국제", "통신/방송", "IT·생활·국제", "https://www.yna.co.kr/rss/international.xml"),
    ("연합뉴스-IT", "통신/방송", "IT·생활·국제", "https://www.yna.co.kr/rss/industry.xml"),
    ("한국경제-IT", "경제/IT", "IT·생활·국제", "https://www.hankyung.com/feed/it"),
    ("한겨레-국제", "진보", "IT·생활·국제", "https://www.hani.co.kr/rss/international/"),
    ("동아일보-국제", "보수", "IT·생활·국제", "https://rss.donga.com/international.xml"),
    ("조선일보-국제", "보수", "IT·생활·국제", "https://www.chosun.com/arc/outboundfeeds/rss/category/international/?outputType=xml"),
    ("구글검색-미국빅테크", "글로벌검색", "IT·생활·국제", "https://news.google.com/rss/search?q=" + urllib.parse.quote("미국 OR 트럼프 OR AI OR 빅테크 논란 when:2d") + "&hl=ko&gl=KR&ceid=KR:ko"),
    ("구글검색-글로벌경제", "글로벌검색", "IT·생활·국제", "https://news.google.com/rss/search?q=" + urllib.parse.quote("미국 연준 OR 관세 OR 유럽 OR 중국 경제 찬반 when:2d") + "&hl=ko&gl=KR&ceid=KR:ko"),
]

NOISE_TITLE_RE = re.compile(
    r"(\[(사진|포토|부고|인사|만평|그림마당|알림|동정|게시판|영상|카드뉴스)\]|"
    r"오늘의\s*운세|다시보기|클로징|\[날씨\]|날씨\s*예보)",
    re.IGNORECASE,
)


def _clean_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _normalize_title(title: str) -> str:
    # Strip trailing " - 언론사명" from Google News titles for deduplication
    base = re.sub(r"\s+-\s+[^-]+$", "", title).strip()
    return re.sub(r"[^0-9A-Za-z가-힣]", "", base).lower()


def _extract_outlet(source_name: str, title: str) -> str:
    if source_name.startswith("구글뉴스") or source_name == "구글검색":
        m = re.search(r"\s+-\s+([^-]{2,25})$", title)
        if m:
            return m.group(1).strip()
    return source_name.split("-", 1)[0].strip()


def _parse_rss_entries(xml_bytes: bytes) -> list[dict[str, str]]:
    if feedparser is not None:
        feed = feedparser.parse(xml_bytes)
        return [
            {
                "title": e.get("title", ""),
                "summary": e.get("summary", ""),
                "link": e.get("link", ""),
                "published": e.get("published") or e.get("updated") or "",
            }
            for e in feed.entries
        ]
    # Pure-stdlib XML fallback (RSS 2.0 & Atom)
    entries: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return entries
    for item in root.findall(".//item"):
        entries.append({
            "title": item.findtext("title") or "",
            "summary": item.findtext("description") or "",
            "link": item.findtext("link") or "",
            "published": item.findtext("pubDate") or "",
        })
    if not entries:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            link_el = entry.find("atom:link", ns)
            entries.append({
                "title": entry.findtext("atom:title", default="", namespaces=ns),
                "summary": entry.findtext("atom:summary", default="", namespaces=ns),
                "link": link_el.attrib.get("href", "") if link_el is not None else "",
                "published": entry.findtext("atom:updated", default="", namespaces=ns),
            })
    return entries


def _fetch_single_feed(
    source_name: str,
    outlet_group: str,
    category: str,
    url: str,
    max_per_feed: int,
    cutoff: datetime,
) -> list[dict[str, Any]]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if not resp.ok:
            return []
        raw_entries = _parse_rss_entries(resp.content)
    except Exception:
        return []

    rows: list[dict[str, Any]] = []
    for entry in raw_entries[: max_per_feed * 2]:
        title = _clean_html(entry.get("title", ""))
        if not title or NOISE_TITLE_RE.search(title):
            continue

        pub_str = entry.get("published") or ""
        pub_dt = None
        if pub_str:
            try:
                pub_dt = parsedate_to_datetime(pub_str).astimezone(KST)
            except Exception:
                pub_dt = None
        if pub_dt and pub_dt < cutoff:
            continue

        summary = _clean_html(entry.get("summary", ""))
        # Google News RSS summary just repeats titles/links; avoid redundant noise
        if source_name.startswith("구글뉴스") or source_name.startswith("구글검색"):
            summary = ""

        rows.append({
            "source": source_name,
            "outlet": _extract_outlet(source_name, title),
            "group": outlet_group,
            "category": category,
            "title": title,
            "summary": summary[:300],
            "link": entry.get("link", ""),
            "published_kst": pub_dt.strftime("%Y-%m-%d %H:%M") if pub_dt else "",
        })
        if len(rows) >= max_per_feed:
            break

    return rows


def _round_robin(buckets: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    max_len = max((len(b) for b in buckets), default=0)
    for idx in range(max_len):
        for b in buckets:
            if idx < len(b):
                result.append(b[idx])
    return result


def collect_articles(
    max_per_feed: int = 8,
    lookback_hours: int = 30,
    max_total: int = 80,
    topic_mode: str = "general",
) -> list[dict[str, Any]]:
    """Collect balanced articles via 2-level round-robin ('general' 4 categories or 'global' international/tech)."""
    feeds = GLOBAL_RSS_FEEDS if topic_mode == "global" else RSS_FEEDS
    cutoff = datetime.now(KST) - timedelta(hours=lookback_hours)
    per_feed_results: dict[tuple[str, str], list[dict[str, Any]]] = {}

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            pool.submit(_fetch_single_feed, name, group, cat, url, max_per_feed, cutoff): (cat, name)
            for name, group, cat, url in feeds
        }
        for fut in as_completed(futures):
            key = futures[fut]
            try:
                per_feed_results[key] = fut.result()
            except Exception:
                per_feed_results[key] = []

    if topic_mode == "global":
        feed_lists = [per_feed_results.get((cat, name), []) for name, _g, cat, _u in feeds]
        interleaved = _round_robin(feed_lists)
        seen_norm: set[str] = set()
        result: list[dict[str, Any]] = []
        for item in interleaved:
            norm = _normalize_title(item["title"])
            if not norm or norm in seen_norm:
                continue
            seen_norm.add(norm)
            result.append(item)
            if len(result) >= max_total:
                break
        return result

    # Level 1: within each category, interleave feeds in original balanced order
    category_buckets: list[list[dict[str, Any]]] = []
    seen_norm = set()
    for cat in CATEGORIES:
        feed_lists = [
            per_feed_results.get((cat, name), [])
            for name, _group, c, _url in feeds
            if c == cat
        ]
        interleaved = _round_robin(feed_lists)
        deduped_cat: list[dict[str, Any]] = []
        for item in interleaved:
            norm = _normalize_title(item["title"])
            if not norm or norm in seen_norm:
                continue
            seen_norm.add(norm)
            deduped_cat.append(item)
        category_buckets.append(deduped_cat)

    # Level 2: interleave across all 4 categories so each category gets ~25% of the pool
    balanced = _round_robin(category_buckets)
    return balanced[:max_total]


def collect_issue_context(
    search_queries: list[str],
    match_keywords: list[str],
    base_articles: list[dict[str, Any]],
    max_articles: int = 20,
    max_per_outlet: int = 2,
) -> list[dict[str, Any]]:
    """Stage-2 deep cross-outlet collection for the chosen issue (max 2 articles per outlet)."""
    cutoff = datetime.now(KST) - timedelta(days=4)
    candidates: list[dict[str, Any]] = []

    # 1) Match relevant articles already fetched from balanced Korean outlets (with rich summaries)
    clean_kws = [kw.strip().lower() for kw in match_keywords if kw and len(kw.strip()) >= 2]
    if clean_kws:
        scored: list[tuple[int, dict[str, Any]]] = []
        for art in base_articles:
            haystack = f"{art.get('title', '')} {art.get('summary', '')}".lower()
            hits = sum(1 for kw in clean_kws if kw in haystack)
            if hits >= 2 or (len(clean_kws) == 1 and hits == 1):
                scored.append((hits, art))
        scored.sort(key=lambda x: x[0], reverse=True)
        candidates.extend(art for _h, art in scored[:12])

    # 2) Query Google News Korean Search RSS for each cross-perspective query
    query_urls: list[tuple[str, str]] = []
    for q in search_queries[:3]:
        q_clean = q.strip()
        if not q_clean:
            continue
        encoded = urllib.parse.quote(f"{q_clean} when:3d")
        url = f"https://news.google.com/rss/search?q={encoded}&hl=ko&gl=KR&ceid=KR:ko"
        query_urls.append((q_clean, url))

    search_buckets: list[list[dict[str, Any]]] = []
    if query_urls:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [
                pool.submit(_fetch_single_feed, "구글검색", "교차검색", "이슈", url, 10, cutoff)
                for _q, url in query_urls
            ]
            for fut in futs:
                try:
                    search_buckets.append(fut.result())
                except Exception:
                    pass

    candidates.extend(_round_robin(search_buckets))

    # 3) Deduplicate by title & cap per-outlet count so no single agency dominates
    selected: list[dict[str, Any]] = []
    seen_norm: set[str] = set()
    outlet_counts: dict[str, int] = {}

    for item in candidates:
        norm = _normalize_title(item.get("title", ""))
        if not norm or norm in seen_norm:
            continue
        outlet = item.get("outlet") or _extract_outlet(item.get("source", ""), item.get("title", ""))
        if outlet_counts.get(outlet, 0) >= max_per_outlet:
            continue
        seen_norm.add(norm)
        outlet_counts[outlet] = outlet_counts.get(outlet, 0) + 1
        selected.append(item)
        if len(selected) >= max_articles:
            break

    return selected


def load_posted_history(history_path: Path, limit: int = 30) -> list[dict[str, Any]]:
    if not history_path.exists():
        return []
    data = json.loads(history_path.read_text(encoding="utf-8"))
    return list(data.get("posted", [])[-limit:])


def load_recent_archive_drafts(archive_dir: Path, days: int = 5) -> list[dict[str, Any]]:
    """Load archived draft metadata created within the last N days (including pending/rejected previews)."""
    if not archive_dir.exists():
        return []
    cutoff = datetime.now(KST) - timedelta(days=days)
    recent: list[tuple[datetime, dict[str, Any]]] = []
    for path in sorted(archive_dir.glob("*.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        created_str = (meta.get("created_kst") or "").strip()
        created_dt = None
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                created_dt = datetime.strptime(created_str, fmt).replace(tzinfo=KST)
                break
            except ValueError:
                continue
        if created_dt is None:
            created_dt = datetime.fromtimestamp(path.stat().st_mtime, tz=KST)
        if created_dt < cutoff:
            continue
        vs = meta.get("vs_json") or {}
        recent.append(
            (
                created_dt,
                {
                    "draft_id": meta.get("draft_id", path.stem),
                    "date": created_dt.strftime("%Y-%m-%d %H:%M"),
                    "title": vs.get("s1Title", ""),
                    "category": meta.get("category") or vs.get("category", ""),
                    "issue_cluster": meta.get("issue_cluster") or vs.get("issueCluster", ""),
                },
            )
        )
    recent.sort(key=lambda pair: pair[0])
    return [row for _dt, row in recent]


def load_posted_titles(history_path: Path) -> list[str]:
    return [row.get("title", "") for row in load_posted_history(history_path)]
