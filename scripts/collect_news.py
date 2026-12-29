"""Collect recent Korean political/current-affairs/economy news from public RSS feeds."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import feedparser

KST = timezone(timedelta(hours=9))

RSS_FEEDS = [
    ("구글뉴스-정치", "https://news.google.com/rss/headlines/section/topic/POLITICS?hl=ko&gl=KR&ceid=KR:ko"),
    ("구글뉴스-주요", "https://news.google.com/rss/headlines/section/topic/NATION?hl=ko&gl=KR&ceid=KR:ko"),
    ("구글뉴스-경제", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-정치", "https://www.yna.co.kr/rss/politics.xml"),
    ("연합뉴스-경제", "https://www.yna.co.kr/rss/economy.xml"),
    ("연합뉴스-사회", "https://www.yna.co.kr/rss/society.xml"),
]


def _clean_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


def collect_articles(max_per_feed: int = 12, lookback_hours: int = 24) -> list[dict[str, Any]]:
    cutoff = datetime.now(KST) - timedelta(hours=lookback_hours)
    seen_titles: set[str] = set()
    items: list[dict[str, Any]] = []

    for source_name, url in RSS_FEEDS:
        feed = feedparser.parse(url)
        for entry in feed.entries[:max_per_feed]:
            title = _clean_html(entry.get("title", ""))
            if not title or title in seen_titles:
                continue

            pub_str = entry.get("published") or entry.get("updated") or ""
            pub_dt = None
            if pub_str:
                try:
                    pub_dt = parsedate_to_datetime(pub_str).astimezone(KST)
                except Exception:
                    pub_dt = None
            if pub_dt and pub_dt < cutoff:
                continue

            seen_titles.add(title)
            items.append({
                "source": source_name,
                "title": title,
                "summary": _clean_html(entry.get("summary", ""))[:350],
                "link": entry.get("link", ""),
                "published_kst": pub_dt.strftime("%Y-%m-%d %H:%M") if pub_dt else "",
            })

    return items


def load_posted_titles(history_path: Path) -> list[str]:
    if not history_path.exists():
        return []
    data = json.loads(history_path.read_text(encoding="utf-8"))
    return [row.get("title", "") for row in data.get("posted", [])[-30:]]
