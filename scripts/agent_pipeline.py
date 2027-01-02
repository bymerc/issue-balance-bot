"""Lightweight local CLI for Antigravity Ultra agent (zero Playwright/feedparser/genai deps).

Subcommands:
  status            : Query Cloudflare Worker KV queue status & compute refill needs
  collect           : Fetch compact balanced RSS headlines + blocked history + category/track balance
  search            : Run Stage-2 cross-outlet search (max 2 per outlet) for chosen issue
  validate-and-push : Run external/internal duplicate gates, enforce schema, write drafts/incoming & push
  list-published-media  : List published docs/media/* folders ready for Google Drive archival (protects KV queue)
  prune-backed-up-media : Delete Drive-backed-up published docs/media/* folders from GitHub (keeps archive JSON)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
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
from git_sync import git_commit_and_push  # noqa: E402
from insights_learner import check_and_notify_new_replies, update_performance_weights  # noqa: E402
from issue_selector import (  # noqa: E402
    detect_internal_duplications,
    find_similar_record,
    pick_next_caption_style,
    route_active_topic_tag,
    validate_card_field_lengths,
    validate_category_fit,
    validate_poll_fields,
    validate_threads_caption,
    validate_title_variety,
)

KST = timezone(timedelta(hours=9))
DEFAULT_WORKER_URL = "https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev"
DEFAULT_TARGET_GENERAL = 3
DEFAULT_TARGET_GLOBAL = 0
DEFAULT_REFILL_THRESHOLD = 1
DEFAULT_MIN_PUBLISH_SCORE = 60.0

CATEGORY_TO_TAG = {
    "정치": "시사이슈",
    "경제·부동산": "경제",
    "사회·교육·노동": "사회",
    "IT·생활·국제": "시사",
}

POLITICAL_PENALTY_TAGS = {"정치뉴스", "정치", "정당", "국회뉴스"}

REQUIRED_FIELDS = (
    "s1Title", "s1Fact", "s1LeftQuote", "s1LeftSub", "s1RightQuote", "s1RightSub",
    "s2Topic1", "s2T1LeftText", "s2T1RightText",
    "s2Topic2", "s2T2LeftText", "s2T2RightText",
    "s3ThirdLabel", "s3ThirdPoints", "s3Dissent", "s3Schedule",
    "threadsCaption", "pollQuestion", "pollOptionA", "pollOptionB",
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
    inc_cats = {c: 0 for c in CATEGORIES}
    if inc_dir.exists():
        for p in inc_dir.glob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                if d.get("queueType") == "global":
                    inc_glob += 1
                else:
                    inc_gen += 1
                ic = str(d.get("category") or "").strip()
                if ic in inc_cats:
                    inc_cats[ic] += 1
            except Exception:
                pass
    eff_gen = gen_cnt + inc_gen
    eff_glob = glob_cnt + inc_glob
    manual_reqs = data.get("manual_requests") or []
    eff_policy = data.get("effective_policy") or {}
    min_publish_score = float(eff_policy.get("min_score", DEFAULT_MIN_PUBLISH_SCORE))
    overnight_cap = int(eff_policy.get("overnight_cap", 0))
    daily_cap = int(eff_policy.get("daily_cap", 2))
    target_general = int(eff_policy.get("target_general", DEFAULT_TARGET_GENERAL))
    target_global = int(eff_policy.get("target_global", DEFAULT_TARGET_GLOBAL))
    refill_threshold = int(eff_policy.get("refill_threshold", DEFAULT_REFILL_THRESHOLD))
    cadence_tier = str(eff_policy.get("tier") or (data.get("cadence") or {}).get("tier") or "cold")

    raw_today_cats = eff_policy.get("today_category_counts") or {}
    today_category_counts = {c: int(raw_today_cats.get(c, 0) or 0) for c in CATEGORIES}
    queued_category_counts = {c: inc_cats[c] for c in CATEGORIES}
    for row in (list(data.get("general") or []) + list(data.get("global") or [])):
        rc = str(row.get("category") or "").strip()
        if rc in queued_category_counts:
            queued_category_counts[rc] += 1
    combined_category_counts = {
        c: today_category_counts[c] + queued_category_counts[c] for c in CATEGORIES
    }
    missing_categories = sorted(
        CATEGORIES,
        key=lambda c: (combined_category_counts[c], today_category_counts[c], CATEGORIES.index(c)),
    )

    data["manual_count"] = len(manual_reqs)
    data["effective_general_count"] = eff_gen
    data["effective_global_count"] = eff_glob
    data["cadence_tier"] = cadence_tier
    data["min_publish_score"] = min_publish_score
    data["overnight_cap"] = overnight_cap
    data["daily_cap"] = daily_cap
    data["target_general"] = target_general
    data["target_global"] = target_global
    data["refill_threshold"] = refill_threshold
    data["today_category_counts"] = today_category_counts
    data["queued_category_counts"] = queued_category_counts
    data["combined_category_counts"] = combined_category_counts
    data["missing_categories"] = missing_categories
    data["distribution_phase"] = str(eff_policy.get("distribution_phase") or "growth")
    data["priority_categories"] = list(eff_policy.get("priority_categories") or list(CATEGORIES))
    data["top_priority_categories"] = list(eff_policy.get("top_priority_categories") or data["priority_categories"][:2])
    data["need_general"] = max(0, target_general - eff_gen)
    data["need_global"] = max(0, target_global - eff_glob)
    # Performance-first refill: only wake Pro agent when tier buffer drops below threshold
    auto_need = (eff_gen <= refill_threshold) or (target_global > 0 and eff_glob == 0)
    data["should_refill"] = (len(manual_reqs) > 0) or ((not data.get("paused", False)) and auto_need)
    return data


def _sync_daily_supply_to_worker(
    mode: str,
    publishable_count: int,
    per_category: dict[str, int],
) -> dict[str, Any] | None:
    """Push today's publishable issue count to Cloudflare Worker /queue/supply (best-effort)."""
    env = _load_dotenv()
    secret = _admin_secret(env)
    if not secret:
        return None
    now_kst = datetime.now(KST)
    try:
        r = requests.post(
            f"{_worker_url(env)}/queue/supply",
            headers={"X-Admin-Secret": secret, "Content-Type": "application/json"},
            json={
                "queue_type": "global" if mode == "global" else "general",
                "publishable_count": int(max(0, publishable_count)),
                "per_category": {c: int(max(0, per_category.get(c, 0))) for c in CATEGORIES},
                "kst_date": now_kst.strftime("%Y-%m-%d"),
                "updated_kst": now_kst.strftime("%Y-%m-%d %H:%M"),
            },
            timeout=10,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        print(f"[SupplySync] skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
        return None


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

    posted = load_posted_history(ROOT / "data" / "posted_history.json", limit=60)
    recent_drafts = load_recent_archive_drafts(ROOT / "drafts" / "archive", days=5)
    try:
        q_status = fetch_queue_status()
    except Exception:
        q_status = {"general": [], "global": [], "general_count": 0, "global_count": 0}

    queued_items = list(q_status.get("general", [])) + list(q_status.get("global", []))
    collected = collect_articles_with_pool(
        max_per_feed=6,
        lookback_hours=30,
        max_total=72,
        topic_mode=args.mode,
        posted_history=posted,
        recent_drafts=recent_drafts,
        queued_items=queued_items,
    )
    articles = collected["articles"]
    full_pool = collected["full_pool"]
    recommended_issues = collected["recommended_issues"]
    recommended_buzz_issues = collected.get("recommended_buzz_issues", [])
    filtered_blocked = collected["filtered_blocked"]
    collection_stats = collected["stats"]

    # Category counts over last 12 posted + queued items
    counts = {c: 0 for c in CATEGORIES}
    for row in (posted[-12:] + queued_items):
        c = row.get("category", "")
        if c in counts:
            counts[c] += 1

    # Track counts & 3-tier counts over recent posted + queued items
    track_counts = {"core": 0, "buzz": 0}
    for row in (posted[-10:] + queued_items):
        t = "buzz" if row.get("track") == "buzz" else "core"
        track_counts[t] += 1

    tier_counts_recent = collected.get("tier_counts_recent") or {"major": 0, "mid": 0, "buzz": 0}

    # Gather recent captions & styles for 5-style rotation and anti-repetition checking
    recent_captions: list[str] = []
    recent_styles: list[str] = []
    arch_dir = ROOT / "drafts" / "archive"
    if arch_dir.exists():
        arch_files = sorted(arch_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for p in arch_files[-8:]:
            try:
                meta = json.loads(p.read_text(encoding="utf-8"))
                cap = str(meta.get("caption") or (meta.get("vs_json") or {}).get("threadsCaption") or "").strip()
                if cap:
                    recent_captions.append(cap)
                st = str(meta.get("caption_style") or (meta.get("vs_json") or {}).get("captionStyle") or "").strip()
                if st:
                    recent_styles.append(st)
            except Exception:
                continue
    for row in posted[-5:]:
        cap = str(row.get("caption") or "").strip()
        if cap and cap not in recent_captions:
            recent_captions.append(cap)
    next_caption_style = pick_next_caption_style(recent_captions, recent_styles)

    # Ultra-compact 1-line headline list to minimize Ultra quota tokens
    compact_lines = [
        f"[{a['category']}|{a['group']}|{a['outlet']}] {a['title']}" + (f" — {a['summary'][:90]}" if a.get("summary") else "")
        for a in articles
    ]
    blocked_summary = []
    seen_b: set[str] = set()
    for row in (posted[-30:] + recent_drafts + queued_items):
        label = (row.get("issue_cluster") or row.get("title") or "").strip()
        if label and label not in seen_b:
            seen_b.add(label)
            blocked_summary.append(f"{row.get('date', '')} | {row.get('category', '')} | {label}")

    min_publish_score = float(q_status.get("min_publish_score", DEFAULT_MIN_PUBLISH_SCORE))
    below_floor_note = (
        f"품질 컷오프 {min_publish_score:g}점 미달 이슈는 억지로 생성하지 말고 건너뛰세요."
    )

    # Count unique fresh candidates meeting min_publish_score and sync supply to Worker
    seen_topics: set[str] = set()
    publishable_per_category = {c: 0 for c in CATEGORIES}
    publishable_count = 0
    for item in (list(recommended_issues) + list(recommended_buzz_issues)):
        topic_key = str(item.get("topic") or "").strip()
        if not topic_key or topic_key in seen_topics:
            continue
        seen_topics.add(topic_key)
        if item.get("dedup_status") != "fresh":
            continue
        try:
            sc = float(item.get("score") or 0.0)
        except (TypeError, ValueError):
            sc = 0.0
        if sc >= min_publish_score:
            publishable_count += 1
            ic = str(item.get("category") or "").strip()
            if ic in publishable_per_category:
                publishable_per_category[ic] += 1

    worker_supply_sync = _sync_daily_supply_to_worker(args.mode, publishable_count, publishable_per_category)
    today_category_counts = q_status.get("today_category_counts") or {c: 0 for c in CATEGORIES}
    missing_categories = q_status.get("missing_categories") or list(CATEGORIES)

    bundle = {
        "mode": args.mode,
        "collected_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "min_publish_score": min_publish_score,
        "below_floor_note": below_floor_note,
        "publishable_count_above_floor": publishable_count,
        "publishable_per_category": publishable_per_category,
        "today_category_counts": today_category_counts,
        "missing_categories": missing_categories,
        "worker_supply_sync": worker_supply_sync,
        "collection_stats": collection_stats,
        "category_counts_recent": counts,
        "track_counts_recent": track_counts,
        "tier_counts_recent": tier_counts_recent,
        "tier_target_ratio": "major 3 : mid 4 : buzz 2",
        "recommended_caption_style": next_caption_style,
        "recent_captions_sample": recent_captions[-5:],
        "recommended_issues": recommended_issues,
        "recommended_buzz_issues": recommended_buzz_issues,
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
        "min_publish_score": min_publish_score,
        "below_floor_note": below_floor_note,
        "publishable_count_above_floor": publishable_count,
        "publishable_per_category": publishable_per_category,
        "today_category_counts": today_category_counts,
        "missing_categories": missing_categories,
        "worker_supply_sync": worker_supply_sync,
        "collection_stats": collection_stats,
        "category_counts_recent": counts,
        "track_counts_recent": track_counts,
        "tier_counts_recent": tier_counts_recent,
        "tier_target_ratio": "major 3 : mid 4 : buzz 2",
        "recommended_caption_style": next_caption_style,
        "recent_captions_sample": recent_captions[-5:],
        "recommended_issues": recommended_issues,
        "recommended_buzz_issues": recommended_buzz_issues,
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
    raw_tier = str(data.get("tier") or "").strip().lower()
    if raw_tier not in ("major", "mid", "buzz"):
        raw_tier = "buzz" if str(data.get("track", "")).strip().lower() == "buzz" else "major"
    data["tier"] = raw_tier
    data["track"] = "buzz" if raw_tier == "buzz" else "core"
    try:
        data["priorityScore"] = round(float(data.get("priorityScore") or 50.0), 1)
    except (TypeError, ValueError):
        data["priorityScore"] = 50.0
    if data.get("captionStyle"):
        data["captionStyle"] = str(data["captionStyle"]).strip()[:32]

    routed_tag, _angle = route_active_topic_tag(
        title=str(data.get("s1Title", "")),
        summary=f"{data.get('s1Fact', '')} {data.get('threadsCaption', '')}",
        category=category,
        raw_tag=str(data.get("threadsTopicTag") or ""),
    )
    data["threadsTopicTag"] = routed_tag
    custom_caption = str(data.get("threadsCaption") or "").strip()
    if custom_caption:
        custom_caption = re.sub(r"^\[VS\s*뉴스\]\s*", "", custom_caption).strip()
        data["threadsCaption"] = custom_caption[:490]
    if data.get("pollQuestion"):
        data["pollQuestion"] = str(data["pollQuestion"]).strip()[:100]
    if data.get("pollOptionA"):
        data["pollOptionA"] = str(data["pollOptionA"]).strip()[:25]
    if data.get("pollOptionB"):
        data["pollOptionB"] = str(data["pollOptionB"]).strip()[:25]

    # 2b. Hard caption policy, anti-repetition & title variety validators
    recent_captions: list[str] = []
    recent_titles: list[str] = []
    arch_dir = ROOT / "drafts" / "archive"
    if arch_dir.exists():
        for p in sorted(arch_dir.glob("*.json"), key=lambda x: x.stat().st_mtime)[-8:]:
            try:
                m = json.loads(p.read_text(encoding="utf-8"))
                c = str(m.get("caption") or (m.get("vs_json") or {}).get("threadsCaption") or "").strip()
                if c:
                    recent_captions.append(c)
                t = str((m.get("vs_json") or {}).get("s1Title") or "").strip()
                if t:
                    recent_titles.append(t)
            except Exception:
                continue
    hist_path = ROOT / "data" / "posted_history.json"
    if hist_path.exists():
        try:
            for row in (json.loads(hist_path.read_text(encoding="utf-8")).get("posted") or [])[-5:]:
                c = str(row.get("caption") or "").strip()
                if c and c not in recent_captions:
                    recent_captions.append(c)
                t = str(row.get("title") or "").strip()
                if t and t not in recent_titles:
                    recent_titles.append(t)
        except Exception:
            pass
    if not args.skip_caption_check:
        cap_issues = validate_threads_caption(data.get("threadsCaption", ""), recent_captions=recent_captions)
        cap_issues.extend(validate_title_variety(data.get("s1Title", ""), recent_titles=recent_titles))
        cap_issues.extend(
            validate_poll_fields(
                data.get("pollQuestion", ""),
                data.get("pollOptionA", ""),
                data.get("pollOptionB", ""),
            )
        )
        if cap_issues:
            print("CAPTION_POLICY_REJECTED:", file=sys.stderr)
            for ci in cap_issues:
                print(f"  - {ci}", file=sys.stderr)
            raise SystemExit(5)

    # 2c. Quality floor gate (skip low-score filler unless manual/update override)
    q_status_cache: dict[str, Any] = {}
    try:
        q_status_cache = fetch_queue_status()
    except Exception:
        q_status_cache = {}
    min_publish_score = float(q_status_cache.get("min_publish_score", DEFAULT_MIN_PUBLISH_SCORE))
    if not args.allow_update and not args.force_score and float(data["priorityScore"]) < min_publish_score:
        print(
            f"BELOW_QUALITY_FLOOR: score={data['priorityScore']:.1f} < min_publish_score={min_publish_score:.1f} "
            f"for '{data['s1Title']}'. Skip publishing weak issues or pass --force-score for manual /주제.",
            file=sys.stderr,
        )
        raise SystemExit(6)

    # 3. Unified compound/concept-aware external duplicate check (posted, 5d archive, live KV queue)
    if not args.allow_update:
        posted = load_posted_history(ROOT / "data" / "posted_history.json", limit=60)
        recent_drafts = load_recent_archive_drafts(ROOT / "drafts" / "archive", days=5)
        queued = list(q_status_cache.get("general", [])) + list(q_status_cache.get("global", []))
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

    # 4. Internal cross-slide duplication & per-field length check
    warnings = detect_internal_duplications(data) + validate_card_field_lengths(data)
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
        git_commit_and_push(
            root=ROOT,
            paths=[str(inc_path.relative_to(ROOT))],
            message=f"incoming: {draft_id} ({data['queueType']})",
        )

    print(json.dumps({"ok": True, "draft_id": draft_id, "queue_type": data["queueType"], "title": data["s1Title"]}, ensure_ascii=False))


def _safe_folder_slug(title: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z가-힣\s]", "", title or "issue").strip()
    slug = re.sub(r"\s+", "_", slug)[:28].strip("_")
    return slug or "issue"


def _load_queued_ids() -> set[str]:
    qs = fetch_queue_status()
    return {
        str(item.get("draft_id"))
        for item in (list(qs.get("general", [])) + list(qs.get("global", [])))
        if item.get("draft_id")
    }


def cmd_list_published_media(_args: argparse.Namespace) -> None:
    subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", "main"], cwd=ROOT, capture_output=True, check=False)
    media_root = ROOT / "docs" / "media"
    archive_dir = ROOT / "drafts" / "archive"
    hist_path = ROOT / "data" / "posted_history.json"
    posted = json.loads(hist_path.read_text(encoding="utf-8")).get("posted", []) if hist_path.exists() else []

    by_id = {str(p.get("draft_id")): p for p in posted if p.get("draft_id")}
    by_title = {re.sub(r"\s+", "", str(p.get("title", ""))): p for p in posted if p.get("title")}
    queued_ids = _load_queued_ids()

    ready: list[dict[str, Any]] = []
    queued_protected: list[str] = []
    other_unpublished: list[str] = []

    if media_root.exists():
        for d in sorted(p for p in media_root.iterdir() if p.is_dir()):
            did = d.name
            if did in queued_ids:
                queued_protected.append(did)
                continue
            arch_path = archive_dir / f"{did}.json"
            arch_meta: dict[str, Any] = {}
            if arch_path.exists():
                try:
                    arch_meta = json.loads(arch_path.read_text(encoding="utf-8"))
                except Exception:
                    arch_meta = {}
            arch_title = str((arch_meta.get("vs_json") or {}).get("s1Title") or "")
            arch_title_norm = re.sub(r"\s+", "", arch_title)

            matched_post = by_id.get(did) or (by_title.get(arch_title_norm) if arch_title_norm else None)
            if not matched_post:
                other_unpublished.append(did)
                continue

            date_str = str(matched_post.get("date") or arch_meta.get("created_kst") or "")
            date_compact = re.sub(r"[^0-9]", "", date_str)[:8] or did[7:15]
            month_str = f"{date_compact[:4]}-{date_compact[4:6]}" if len(date_compact) >= 6 else "unknown"
            title = str(matched_post.get("title") or arch_title or did)
            png_files = sorted(str(p) for p in d.glob("*.png"))
            ready.append({
                "draft_id": did,
                "title": title,
                "date": date_str,
                "month": month_str,
                "folder_name": f"{date_compact}_{_safe_folder_slug(title)}",
                "media_dir": str(d),
                "png_files": png_files,
                "archive_json": str(arch_path) if arch_path.exists() else "",
            })

    print(
        json.dumps(
            {
                "published_ready_for_drive": ready,
                "queued_protected": queued_protected,
                "other_unpublished": other_unpublished,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_prune_backed_up_media(args: argparse.Namespace) -> None:
    queued_ids = _load_queued_ids()
    protected_hits = [did for did in args.ids if did in queued_ids]
    if protected_hits:
        print(f"REFUSED: Draft IDs still in live KV queue: {protected_hits}", file=sys.stderr)
        raise SystemExit(5)

    media_root = ROOT / "docs" / "media"
    removed: list[str] = []
    for did in args.ids:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", did):
            continue
        target = media_root / did
        if target.exists() and target.is_dir():
            shutil.rmtree(target)
            removed.append(did)

    if removed and not args.no_push:
        git_commit_and_push(
            root=ROOT,
            paths=["docs/media"],
            message=f"chore: prune Drive-archived media ({len(removed)} drafts)",
        )

    print(json.dumps({"ok": True, "removed_count": len(removed), "removed": removed}, ensure_ascii=False))


def cmd_insights(args: argparse.Namespace) -> None:
    from threads_api import get_recent_posts_with_insights

    env = _load_dotenv()
    token = os.getenv("THREADS_ACCESS_TOKEN") or env.get("THREADS_ACCESS_TOKEN", "")
    data = get_recent_posts_with_insights(limit=args.limit, access_token=token)
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_delete_post(args: argparse.Namespace) -> None:
    from threads_api import delete_post

    env = _load_dotenv()
    token = os.getenv("THREADS_ACCESS_TOKEN") or env.get("THREADS_ACCESS_TOKEN", "")
    res = delete_post(args.id, access_token=token)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_learn_weights(args: argparse.Namespace) -> None:
    res = update_performance_weights(force_refresh=bool(getattr(args, "force_refresh", False)))
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_check_replies(args: argparse.Namespace) -> None:
    res = check_and_notify_new_replies(limit=int(getattr(args, "limit", 15)))
    print(json.dumps(res, ensure_ascii=False, indent=2))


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
    p_val.add_argument("--force-score", action="store_true")
    p_val.add_argument("--skip-internal-check", action="store_true")
    p_val.add_argument("--skip-caption-check", action="store_true")
    p_val.add_argument("--no-push", action="store_true")

    sub.add_parser("list-published-media")

    p_prn = sub.add_parser("prune-backed-up-media")
    p_prn.add_argument("--ids", nargs="+", required=True)
    p_prn.add_argument("--no-push", action="store_true")

    p_ins = sub.add_parser("insights")
    p_ins.add_argument("--limit", type=int, default=12)

    p_del = sub.add_parser("delete-post")
    p_del.add_argument("--id", required=True)

    p_lw = sub.add_parser("learn-weights")
    p_lw.add_argument("--force-refresh", action="store_true")

    p_cr = sub.add_parser("check-replies")
    p_cr.add_argument("--limit", type=int, default=15)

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
    elif args.cmd == "list-published-media":
        cmd_list_published_media(args)
    elif args.cmd == "prune-backed-up-media":
        cmd_prune_backed_up_media(args)
    elif args.cmd == "insights":
        cmd_insights(args)
    elif args.cmd == "delete-post":
        cmd_delete_post(args)
    elif args.cmd == "learn-weights":
        cmd_learn_weights(args)
    elif args.cmd == "check-replies":
        cmd_check_replies(args)


if __name__ == "__main__":
    main()
