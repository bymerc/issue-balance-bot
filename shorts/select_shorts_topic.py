"""Select high-engagement daily/money/work/social dilemma topics for YouTube Shorts.

Reuses the exact same RSS collection & issue_selector engine as Threads (@issue.balance),
applying a separate `shorts_viral` weighting profile without modifying live Threads scoring:
- Boosts NAVER Data Lab / Google Trends mass attention (1.8x)
- Boosts wallet/work/daily-life proximity (1.6x) & debate heat (1.5x)
- Penalizes dry party-politics (1.5x penalty)
- Optionally blends evergreen/seasonal dilemmas from ../choice_spinoff/dilemma_bank.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

KST = timezone(timedelta(hours=9))
ARCHIVE_DIR = ROOT / "drafts" / "archive"
DILEMMA_BANK_CANDIDATES = (
    ROOT / "shorts" / "dilemma_bank.json",
    ROOT.parent / "choice_spinoff" / "dilemma_bank.json",
)
POSTED_SHORTS_PATH = ROOT / "shorts" / "posted_shorts.json"

SHORTS_VIRAL_TRIGGERS = (
    "월급", "연봉", "축의금", "식대", "결혼", "세금", "연말정산", "물가", "배달", "구독",
    "집값", "전세", "월세", "대출", "금리", "재건축", "직장인", "회사", "야근", "퇴사",
    "주4일", "최저임금", "정년", "알바", "자영업", "팁", "키오스크", "갑질", "육아",
    "출산", "노키즈", "반려동물", "층간소음", "주차", "카톡", "인간관계", "세대", "mz",
    "ai", "해킹", "개인정보", "불매", "논란", "갑론을박", "민폐",
)


def _load_posted_shorts() -> list[dict[str, Any]]:
    if POSTED_SHORTS_PATH.exists():
        try:
            return json.loads(POSTED_SHORTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def score_shorts_viral(cand: dict[str, Any]) -> dict[str, Any]:
    """Re-score an issue_selector candidate using the `shorts_viral` profile."""
    d = cand.get("score_detail") or {}
    att = float(d.get("attention", 0.0))
    prox = float(d.get("proximity", 0.0))
    heat = float(d.get("heat", 0.0))
    pol_pen = float(d.get("political_penalty", 0.0))

    text = f"{cand.get('topic', '')} {' '.join(cand.get('keywords') or [])}".lower()
    viral_hits = sum(1 for kw in SHORTS_VIRAL_TRIGGERS if kw in text)
    tier = cand.get("tier", "mid")

    tier_bonus = 12.0 if tier == "buzz" else (8.0 if tier == "mid" else 0.0)
    viral_kw_bonus = min(18.0, viral_hits * 4.5)

    viral_score = round(
        att * 1.8
        + prox * 1.6
        + heat * 1.5
        + tier_bonus
        + viral_kw_bonus
        + pol_pen * 1.5,
        1,
    )
    out = dict(cand)
    out["shorts_viral_score"] = viral_score
    out["shorts_viral_hits"] = viral_hits
    out["source_track"] = "news_viral"
    return out


def _resolve_dilemma_bank_path() -> Path | None:
    for cand in DILEMMA_BANK_CANDIDATES:
        if cand.exists():
            return cand
    return None


def load_dilemma_bank_candidates(month: int) -> list[dict[str, Any]]:
    bank_path = _resolve_dilemma_bank_path()
    if not bank_path:
        return []
    try:
        items = json.loads(bank_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for it in items:
        months = it.get("months") or []
        if months and month not in months:
            continue
        seasonal_bonus = 12.0 if month in months else 0.0
        out.append({
            "topic": it.get("title", ""),
            "summary": it.get("summary", ""),
            "category": it.get("category", "일상·돈"),
            "keywords": it.get("keywords") or [],
            "dilemma_id": it.get("id", ""),
            "shorts_viral_score": round(72.0 + seasonal_bonus, 1),
            "source_track": "dilemma_bank",
        })
    return out


def _parse_created_kst(value: str) -> datetime | None:
    s = (value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            continue
    return None


def select_from_archive(top_n: int = 2, lookback_hours: int = 48) -> dict[str, Any]:
    """Rank already-verified `drafts/archive/*.json` entries by shorts_viral score (0 extra LLM cost)."""
    now = datetime.now(KST)
    posted_shorts = _load_posted_shorts()
    used_ids = {str(x.get("draft_id") or "").strip() for x in posted_shorts if x.get("draft_id")}
    cutoff = now - timedelta(hours=max(1, int(lookback_hours)))

    ranked: list[dict[str, Any]] = []
    if ARCHIVE_DIR.exists():
        for path in sorted(ARCHIVE_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            draft_id = str(meta.get("draft_id") or path.stem).strip()
            if not draft_id or draft_id in used_ids:
                continue
            created_dt = _parse_created_kst(str(meta.get("created_kst") or ""))
            if created_dt and created_dt < cutoff:
                continue
            vs = meta.get("vs_json") or {}
            title = str(vs.get("s1Title") or meta.get("title") or "").strip()
            if not title:
                continue
            category = str(meta.get("category") or vs.get("category") or "").strip()
            base_score = float(meta.get("priority_score") or 50.0)
            tier = str(meta.get("tier") or vs.get("tier") or "mid").strip().lower()
            text = f"{title} {vs.get('s1Fact', '')} {meta.get('issue_cluster', '')}".lower()
            viral_hits = sum(1 for kw in SHORTS_VIRAL_TRIGGERS if kw in text)
            tier_bonus = 10.0 if tier == "buzz" else (6.0 if tier == "mid" else 2.0)
            pol_penalty = -12.0 if category == "정치" and viral_hits == 0 else 0.0
            viral_score = round(base_score + min(18.0, viral_hits * 4.0) + tier_bonus + pol_penalty, 1)
            ranked.append({
                "draft_id": draft_id,
                "draft_path": str(path.relative_to(ROOT)),
                "title": title,
                "category": category,
                "tier": tier,
                "created_kst": str(meta.get("created_kst") or ""),
                "priority_score": round(base_score, 1),
                "shorts_viral_hits": viral_hits,
                "shorts_viral_score": viral_score,
                "source_track": "archive_verified",
            })
    ranked.sort(key=lambda x: x["shorts_viral_score"], reverse=True)
    return {
        "profile": "shorts_viral_archive",
        "generated_kst": now.strftime("%Y-%m-%d %H:%M"),
        "lookback_hours": int(lookback_hours),
        "candidates": ranked[: max(1, int(top_n))],
    }


def select_shorts_candidates(top_n: int = 5, include_dilemma_bank: bool = True, offline_only: bool = False) -> dict[str, Any]:
    now = datetime.now(KST)
    posted_shorts = _load_posted_shorts()
    used_titles = {str(x.get("topic", "")).strip() for x in posted_shorts}

    news_ranked: list[dict[str, Any]] = []
    if not offline_only:
        from collect_news import collect_articles_with_pool  # noqa: E402

        bundle = collect_articles_with_pool(
            topic_mode="general",
            posted_history=posted_shorts,
        )
        pool = (bundle.get("recommended_issues") or []) + (bundle.get("recommended_buzz_issues") or [])
        seen: set[str] = set()
        for c in pool:
            t = c.get("topic", "")
            if not t or t in seen or t in used_titles:
                continue
            seen.add(t)
            news_ranked.append(score_shorts_viral(c))
        news_ranked.sort(key=lambda x: x["shorts_viral_score"], reverse=True)

    bank_ranked: list[dict[str, Any]] = []
    if include_dilemma_bank:
        bank_ranked = [b for b in load_dilemma_bank_candidates(now.month) if b["topic"] not in used_titles]
        bank_ranked.sort(key=lambda x: x["shorts_viral_score"], reverse=True)

    return {
        "profile": "shorts_viral",
        "generated_kst": now.strftime("%Y-%m-%d %H:%M"),
        "top_news_viral": news_ranked[:top_n],
        "top_dilemma_bank": bank_ranked[:top_n],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Pick viral daily/money/work Shorts topics using shared engine")
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--no-bank", action="store_true", help="Exclude choice_spinoff dilemma_bank.json")
    parser.add_argument("--offline", action="store_true", help="Use dilemma_bank.json only (no RSS network)")
    parser.add_argument("--from-archive", action="store_true", help="Rank verified drafts/archive/*.json (0 LLM cost)")
    parser.add_argument("--lookback-hours", type=int, default=48, help="Archive lookback window in hours")
    parser.add_argument("-o", "--output", type=Path, default=None)
    args = parser.parse_args()

    if args.from_archive:
        res = select_from_archive(top_n=args.top, lookback_hours=args.lookback_hours)
    else:
        res = select_shorts_candidates(
            top_n=args.top,
            include_dilemma_bank=not args.no_bank,
            offline_only=args.offline,
        )
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(f"Saved viral Shorts candidates -> {args.output}")
    else:
        print(text)


if __name__ == "__main__":
    main()
