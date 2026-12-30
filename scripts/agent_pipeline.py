"""Lightweight local CLI for Antigravity Ultra agent (zero Playwright/feedparser/genai deps).

Subcommands:
  status            : Query Cloudflare Worker KV queue status & compute refill needs
  collect           : Fetch compact balanced RSS headlines + blocked history + category balance
  search            : Run Stage-2 cross-outlet search (max 2 per outlet) for chosen issue
  validate-and-push : Run external/internal duplicate gates, enforce schema, write drafts/incoming & push
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from collect_news import (  # noqa: E402
    CATEGORIES,
    collect_articles_with_pool,
    collect_issue_context,
    load_posted_history,
    load_recent_archive_drafts,
)
from issue_selector import (  # noqa: E402
    detect_internal_duplications,
    find_similar_record,
    validate_category_fit,
)

KST = timezone(timedelta(hours=9))
DEFAULT_WORKER_URL = "https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev"
TARGET_GENERAL = 3
TARGET_GLOBAL = 2

CATEGORY_TO_TAG = {
    "정치": "정치뉴스",
    "경제·부동산": "경제",
    "사회·교육·노동": "사회",
    "IT·생활·국제": "시사",
}

REQUIRED_FIELDS = (
    "s1Title", "s1Fact", "s1LeftQuote", "s1LeftSub", "s1RightQuote", "s1RightSub",
    "s2Topic1", "s2T1LeftText", "s2T1RightText",
    "s2Topic2", "s2T2LeftText", "s2T2RightText",
    "s3ThirdLabel", "s3ThirdPoints", "s3Dissent", "s3Schedule",
)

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


def _worker_url(env: dict[str, str]) -> str:
    return (os.getenv("WEBHOOK_BASE_URL") or env.get("WEBHOOK_BASE_URL") or DEFAULT_WORKER_URL).rstrip("/")


def _admin_secret(env: dict[str, str]) -> str:
    return os.getenv("TELEGRAM_WEBHOOK_SECRET") or env.get("TELEGRAM_WEBHOOK_SECRET", "")


def fetch_queue_status() -> dict[str, Any]:
    env = _load_dotenv()
    url = f"{_worker_url(env)}/queue/status"
    secret = _admin_secret(env)
    r = requests.get(url, headers={"X-Admin-Secret": secret}, timeout=15)
    r.raise_for_status()
    data = r.json()
    gen_cnt = int(data.get("general_count", 0))
    glob_cnt = int(data.get("global_count", 0))
    # Also count any unprocessed drafts/incoming/*.json already waiting for GitHub Actions render
    inc_dir = ROOT / "drafts" / "incoming"
    inc_gen = 0
    inc_glob = 0
    if inc_dir.exists():
        for p in inc_dir.glob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                if d.get("queueType") == "global":
                    inc_glob += 1
                else:
                    inc_gen += 1
            except Exception:
                pass
    eff_gen = gen_cnt + inc_gen
    eff_glob = glob_cnt + inc_glob
    manual_reqs = data.get("manual_requests") or []
    data["manual_count"] = len(manual_reqs)
    data["effective_general_count"] = eff_gen
    data["effective_global_count"] = eff_glob
    data["need_general"] = max(0, TARGET_GENERAL - eff_gen)
    data["need_global"] = max(0, TARGET_GLOBAL - eff_glob)
    # Quota-efficient batch trigger: immediate for manual topics, or batch-fill when general <= 1 or global == 0
    data["should_refill"] = (len(manual_reqs) > 0) or ((not data.get("paused", False)) and (eff_gen <= 1 or eff_glob == 0))
    return data


def cmd_status(_args: argparse.Namespace) -> None:
    print(json.dumps(fetch_queue_status(), ensure_ascii=False, indent=2))


def cmd_ack_manual(args: argparse.Namespace) -> None:
    env = _load_dotenv()
    url = f"{_worker_url(env)}/queue/ack-manual"
    secret = _admin_secret(env)
    r = requests.post(
        url,
        headers={"X-Admin-Secret": secret, "Content-Type": "application/json"},
        json={"ids": args.ids},
        timeout=15,
    )
    r.raise_for_status()
    print(r.text)


def cmd_collect(args: argparse.Namespace) -> None:
    subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", "main"], cwd=ROOT, capture_output=True, check=False)

    posted = load_posted_history(ROOT / "data" / "posted_history.json", limit=25)
    recent_drafts = load_recent_archive_drafts(ROOT / "drafts" / "archive", days=5)
    try:
        q_status = fetch_queue_status()
    except Exception:
        q_status = {"general": [], "global": [], "general_count": 0, "global_count": 0}

    queued_items = list(q_status.get("general", [])) + list(q_status.get("global", []))
    collected = collect_articles_with_pool(
        max_per_feed=6,
        lookback_hours=30,
        max_total=52,
        topic_mode=args.mode,
        posted_history=posted,
        recent_drafts=recent_drafts,
        queued_items=queued_items,
    )
    articles = collected["articles"]
    full_pool = collected["full_pool"]
    recommended_issues = collected["recommended_issues"]
    filtered_blocked = collected["filtered_blocked"]
    collection_stats = collected["stats"]

    # Category counts over last 8 posted + queued items
    counts = {c: 0 for c in CATEGORIES}
    for row in (posted[-8:] + queued_items):
        c = row.get("category", "")
        if c in counts:
            counts[c] += 1

    # Ultra-compact 1-line headline list to minimize Ultra quota tokens
    compact_lines = [
        f"[{a['category']}|{a['group']}|{a['outlet']}] {a['title']}" + (f" — {a['summary'][:90]}" if a.get("summary") else "")
        for a in articles
    ]
    blocked_summary = []
    seen_b: set[str] = set()
    for row in (posted[-15:] + recent_drafts + queued_items):
        label = (row.get("issue_cluster") or row.get("title") or "").strip()
        if label and label not in seen_b:
            seen_b.add(label)
            blocked_summary.append(f"{row.get('date', '')} | {row.get('category', '')} | {label}")

    bundle = {
        "mode": args.mode,
        "collected_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "collection_stats": collection_stats,
        "category_counts_recent": counts,
        "recommended_issues": recommended_issues,
        "filtered_blocked": filtered_blocked,
        "blocked_issues": blocked_summary,
        "headlines": compact_lines,
        "raw_articles": articles,
        "full_pool": full_pool,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")

    # Print compact prompt-friendly digest to stdout (no full_pool/raw_articles bloat!)
    digest = {
        "mode": args.mode,
        "collected_kst": bundle["collected_kst"],
        "bundle_path": str(out_path),
        "collection_stats": collection_stats,
        "category_counts_recent": counts,
        "recommended_issues": recommended_issues,
        "filtered_blocked": filtered_blocked,
        "blocked_issues": blocked_summary,
        "headlines": compact_lines,
    }
    print(json.dumps(digest, ensure_ascii=False, indent=2))


def cmd_search(args: argparse.Namespace) -> None:
    base_articles: list[dict[str, Any]] = []
    if args.bundle and Path(args.bundle).exists():
        bundle_data = json.loads(Path(args.bundle).read_text(encoding="utf-8"))
        base_articles = bundle_data.get("full_pool") or bundle_data.get("raw_articles") or []

    dossier = collect_issue_context(
        search_queries=args.queries,
        match_keywords=args.keywords or [],
        base_articles=base_articles,
        max_articles=12,
        max_per_outlet=2,
        fetch_snippets=True,
    )
    compact = [
        {
            "outlet": a.get("outlet", a.get("source", "")),
            "group": a.get("group", ""),
            "title": a.get("title", ""),
            "summary": a.get("summary", "")[:450],
            "url": a.get("link", ""),
            "published_kst": a.get("published_kst", ""),
        }
        for a in dossier
    ]
    if args.out:
        Path(args.out).write_text(json.dumps(compact, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(compact, ensure_ascii=False, indent=2))


def cmd_validate_and_push(args: argparse.Namespace) -> None:
    data = json.loads(Path(args.json).read_text(encoding="utf-8"))

    # 1. Required fields check
    missing = [f for f in REQUIRED_FIELDS if not str(data.get(f, "")).strip()]
    if missing:
        print(f"VALIDATION_ERROR: Missing required fields: {missing}", file=sys.stderr)
        raise SystemExit(2)

    # 2. Enforce fixed editorial fields (Pro/Con standardized + domain category guard)
    category = data.get("category", "")
    if category not in CATEGORIES:
        category = "IT·생활·국제" if args.queue == "global" else "사회·교육·노동"
    issue_cluster = str(data.get("issueCluster") or data.get("s1Title", "")).strip()
    if args.queue != "global":
        category = validate_category_fit(
            category,
            title=str(data.get("s1Title", "")),
            issue_cluster=issue_cluster,
            summary_text=str(data.get("s1Fact", "")),
        )

    data["s1Badge"] = "VS 뉴스 · 한눈에 보기"
    data["footer"] = "판단은 독자의 몫"
    data["s1LeftLabel"] = "찬성 측"
    data["s1RightLabel"] = "반대 측"
    data["s2T1LeftTag"] = "찬성 측"
    data["s2T1RightTag"] = "반대 측"
    data["s2T2LeftTag"] = "찬성 측"
    data["s2T2RightTag"] = "반대 측"
    data["category"] = category
    data["issueCluster"] = issue_cluster
    data["queueType"] = "global" if args.queue == "global" else "general"
    if not data.get("threadsTopicTag"):
        data["threadsTopicTag"] = CATEGORY_TO_TAG.get(category, "시사")

    # 3. Unified compound/concept-aware external duplicate check (posted, 5d archive, live KV queue)
    if not args.allow_update:
        posted = load_posted_history(ROOT / "data" / "posted_history.json", limit=30)
        recent_drafts = load_recent_archive_drafts(ROOT / "drafts" / "archive", days=5)
        try:
            qs = fetch_queue_status()
            queued = list(qs.get("general", [])) + list(qs.get("global", []))
        except Exception:
            queued = []
        dup, dup_score, dup_shared = find_similar_record(
            issue_cluster,
            data["s1Title"],
            posted + recent_drafts + queued,
        )
        if dup:
            print(
                f"DUPLICATE_BLOCKED: '{issue_cluster}' overlaps with '{dup.get('issue_cluster') or dup.get('title')}' "
                f"({dup.get('date', '')}, score={dup_score:.2f}, shared={sorted(dup_shared)}). "
                f"Pick a different topic or pass --allow-update only for a major material update.",
                file=sys.stderr,
            )
            raise SystemExit(3)

    # 4. Internal cross-slide duplication check
    warnings = detect_internal_duplications(data)
    if warnings and not args.skip_internal_check:
        print("INTERNAL_DUPLICATION_DETECTED:", file=sys.stderr)
        for w in warnings:
            print(f"  - {w}", file=sys.stderr)
        raise SystemExit(4)

    # 5. Write drafts/incoming/<draft_id>.json & push to origin/main
    now_str = datetime.now(KST).strftime("%Y%m%d_%H%M")
    short_hash = hashlib.sha1(f"{now_str}:{data['s1Title']}".encode("utf-8")).hexdigest()[:6]
    draft_id = f"vsnews_{now_str}_{short_hash}"
    data["draftId"] = draft_id

    inc_dir = ROOT / "drafts" / "incoming"
    inc_dir.mkdir(parents=True, exist_ok=True)
    inc_path = inc_dir / f"{draft_id}.json"
    inc_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.no_push:
        subprocess.run(["git", "add", str(inc_path.relative_to(ROOT))], cwd=ROOT, check=True)
        subprocess.run(["git", "commit", "-m", f"incoming: {draft_id} ({data['queueType']})"], cwd=ROOT, check=True)
        subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", "main"], cwd=ROOT, check=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=ROOT, check=True)

    print(json.dumps({"ok": True, "draft_id": draft_id, "queue_type": data["queueType"], "title": data["s1Title"]}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity Ultra local pipeline CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")

    p_ack = sub.add_parser("ack-manual")
    p_ack.add_argument("--ids", nargs="+", required=True)

    p_col = sub.add_parser("collect")
    p_col.add_argument("--mode", choices=["general", "global"], default="general")
    p_col.add_argument("--out", default="/tmp/issue_balance_bundle.json")

    p_srch = sub.add_parser("search")
    p_srch.add_argument("--queries", nargs="+", required=True)
    p_srch.add_argument("--keywords", nargs="*", default=[])
    p_srch.add_argument("--bundle", default="/tmp/issue_balance_bundle.json")
    p_srch.add_argument("--out", default="")

    p_val = sub.add_parser("validate-and-push")
    p_val.add_argument("--json", required=True)
    p_val.add_argument("--queue", choices=["general", "global"], default="general")
    p_val.add_argument("--allow-update", action="store_true")
    p_val.add_argument("--skip-internal-check", action="store_true")
    p_val.add_argument("--no-push", action="store_true")

    args = parser.parse_args()
    if args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "ack-manual":
        cmd_ack_manual(args)
    elif args.cmd == "collect":
        cmd_collect(args)
    elif args.cmd == "search":
        cmd_search(args)
    elif args.cmd == "validate-and-push":
        cmd_validate_and_push(args)


if __name__ == "__main__":
    main()
