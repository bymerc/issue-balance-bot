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
DILEMMA_BANK_PATH = ROOT.parent / "choice_spinoff" / "dilemma_bank.json"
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


def load_dilemma_bank_candidates(month: int) -> list[dict[str, Any]]:
    if not DILEMMA_BANK_PATH.exists():
        return []
    try:
        items = json.loads(DILEMMA_BANK_PATH.read_text(encoding="utf-8"))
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


def select_shorts_candidates(top_n: int = 5, include_dilemma_bank: bool = True, offline_only: bool = False) -> dict[str, Any]:
    now = datetime.now(KST)
    posted_shorts = _load_posted_shorts()
    used_titles = {str(x.get("topic", "")).strip() for x in posted_shorts}

    news_ranked: list[dict[str, Any]] = []
    if not offline_only:
        from collect_news import TRUSTED_OUTLETS, collect_general_news  # noqa: E402
        from issue_selector import evaluate_and_rank_clusters  # noqa: E402

        bundle = collect_general_news()
        articles = bundle.get("all_articles") or bundle.get("articles") or []
        evaluated = evaluate_and_rank_clusters(
            articles=articles,
            posted_history=posted_shorts,
            topic_mode="general",
            trusted_outlets=TRUSTED_OUTLETS,
            top_n=20,
            buzz_top_n=8,
            now_dt=now,
        )
        pool = (evaluated.get("recommended_issues") or []) + (evaluated.get("recommended_buzz_issues") or [])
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
    parser.add_argument("-o", "--output", type=Path, default=None)
    args = parser.parse_args()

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
