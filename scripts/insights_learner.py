"""Closed-loop Threads Insights performance weight learner for Issue Balance v4.

Fetches real engagement metrics (views, likes, replies, reposts, quotes) for
published posts older than `min_age_hours` and computes Bayesian-shrunk adjustment
deltas stored in `data/performance_weights.json`.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
GRAPH_BASE = "https://graph.threads.net/v1.0"
DEFAULT_WEIGHTS_PATH = ROOT / "data" / "performance_weights.json"
DEFAULT_HISTORY_PATH = ROOT / "data" / "posted_history.json"
DEFAULT_NOTIFIED_REPLIES_PATH = ROOT / "data" / "notified_replies.json"
DEFAULT_WORKER_URL = "https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev"
SPINOFF_TAG_EXCLUDES = {"이슈밸번외", "선택c", "선택C"}
SPINOFF_PREFIX_RE = re.compile(r"^\[(?:이슈밸\s*)?번외")
CATEGORIES = ("정치", "경제·부동산", "사회·교육·노동", "IT·생활·국제")
DEFAULT_GROWTH_PRIORITY = ["IT·생활·국제", "경제·부동산", "사회·교육·노동", "정치"]
PRIORITY_WINDOW_DAYS = 7
GROWTH_PRIORITY_WINDOW_DAYS = 3
MATURE_MIN_POSTS = 20
MATURE_MIN_MEDIAN_VIEWS = 100.0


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


def _empty_weights() -> dict[str, Any]:
    return {
        "updated_kst": "",
        "sample_size": 0,
        "total_sample_size": 0,
        "median_views": 0.0,
        "views_sample_size": 0,
        "recent_reactions_total": 0,
        "recent_avg_reactions": 0.0,
        "baseline_engagement": 0.0,
        "priority_window_days": PRIORITY_WINDOW_DAYS,
        "priority_categories": list(DEFAULT_GROWTH_PRIORITY),
        "top_priority_categories": list(DEFAULT_GROWTH_PRIORITY[:2]),
        "category_weights": {},
        "category_stats": {},
        "tier_weights": {},
        "topic_tag_weights": {},
        "slot_hour_weights": {},
        "tag_stats": {},
    }


def compute_median_views(eligible: list[dict[str, Any]], window: int = 7) -> tuple[float, int]:
    """Compute median views across the most recent `window` eligible posts (12h+ old)."""
    if not eligible:
        return 0.0, 0
    ordered = sorted(eligible, key=lambda e: float(e.get("age_hours", 999999.0)))
    recent = ordered[:window]
    vals = sorted(float(e.get("views", 0.0) or 0.0) for e in recent)
    n = len(vals)
    if n % 2 == 1:
        med = vals[n // 2]
    else:
        med = (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    return round(med, 1), n


def compute_recent_external_reactions(eligible: list[dict[str, Any]], window: int = 7) -> tuple[int, float]:
    """Sum external reactions (likes + real_replies + reposts + quotes) over the latest `window` posts."""
    if not eligible:
        return 0, 0.0
    ordered = sorted(eligible, key=lambda e: float(e.get("age_hours", 999999.0)))
    recent = ordered[:window]
    total = sum(
        int(float(e.get("likes", 0) or 0))
        + int(float(e.get("replies", 0) or 0))
        + int(float(e.get("reposts", 0) or 0))
        + int(float(e.get("quotes", 0) or 0))
        for e in recent
    )
    return int(total), round(total / len(recent), 2)


def _fetch_external_replies(pid: str, own_username: str, token: str) -> tuple[bool, list[dict[str, Any]]]:
    """Fetch replies for a post via Threads Graph API and filter out our own replies (polls etc.)."""
    try:
        resp = requests.get(
            f"{GRAPH_BASE}/{pid}/replies",
            params={"fields": "id,username,text,timestamp,hide_status", "access_token": token},
            timeout=15,
        )
        if not resp.ok:
            return False, []
        rows = resp.json().get("data") or []
        own_low = (own_username or "").strip().lower()
        external = [
            r for r in rows
            if str(r.get("username") or "").strip().lower() != own_low
        ]
        return True, external
    except Exception:
        return False, []


def compute_priority_categories(
    eligible: list[dict[str, Any]],
    window_days: int = PRIORITY_WINDOW_DAYS,
) -> tuple[list[str], dict[str, float], dict[str, dict[str, Any]], int, float]:
    """Rank categories using views + reactions (excluding self-replies) over a rolling window."""
    chosen_window = window_days
    window_posts = [e for e in eligible if float(e.get("age_hours", 999999.0)) <= window_days * 24.0]
    if len(window_posts) < 6:
        w14 = [e for e in eligible if float(e.get("age_hours", 999999.0)) <= 14 * 24.0]
        if len(w14) > len(window_posts):
            window_posts = w14
            chosen_window = 14
    if len(window_posts) < 6 and len(eligible) > len(window_posts):
        window_posts = list(eligible)
        chosen_window = 30

    n_win = len(window_posts)
    window_baseline = round(sum(e["engagement"] for e in window_posts) / n_win, 2) if n_win else 0.0
    cat_buckets: dict[str, list[float]] = {}
    cat_views: dict[str, list[float]] = {}
    for e in window_posts:
        cat = str(e.get("category") or "").strip()
        if cat in CATEGORIES:
            cat_buckets.setdefault(cat, []).append(float(e["engagement"]))
            cat_views.setdefault(cat, []).append(float(e["views"]))

    cat_w, cat_raw_stats = _compute_shrunk_weights(cat_buckets, window_baseline, n_win)
    category_stats: dict[str, dict[str, Any]] = {}
    for cat in CATEGORIES:
        v_list = cat_views.get(cat) or []
        s_info = cat_raw_stats.get(cat) or {}
        category_stats[cat] = {
            "count": int(s_info.get("count", 0)),
            "avg_views": round(sum(v_list) / len(v_list), 1) if v_list else 0.0,
            "avg_engagement": float(s_info.get("avg_engagement", 0.0)),
            "weight": float(cat_w.get(cat, 0.0)),
        }

    cats_with_samples = sum(1 for c in CATEGORIES if category_stats[c]["count"] > 0)
    if n_win >= 4 and cats_with_samples >= 2:
        priority_cats = sorted(
            CATEGORIES,
            key=lambda c: (
                -category_stats[c]["weight"],
                -category_stats[c]["avg_engagement"],
                -category_stats[c]["avg_views"],
                DEFAULT_GROWTH_PRIORITY.index(c),
            ),
        )
    else:
        priority_cats = list(DEFAULT_GROWTH_PRIORITY)

    return priority_cats, cat_w, category_stats, chosen_window, window_baseline


def sync_cadence_to_worker(
    median_views: float,
    sample_size: int,
    updated_kst: str,
    total_sample_size: int | None = None,
    priority_categories: list[str] | None = None,
    category_weights: dict[str, float] | None = None,
    period_days: int = GROWTH_PRIORITY_WINDOW_DAYS,
    force_refresh: bool = False,
    recent_reactions_total: int = 0,
    recent_avg_reactions: float = 0.0,
) -> dict[str, Any] | None:
    """Push latest median_views, external reactions & priority ranking to Cloudflare Worker /queue/metrics."""
    env = _load_dotenv()
    secret = (os.getenv("TELEGRAM_WEBHOOK_SECRET") or env.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not secret:
        print("[Insights] TELEGRAM_WEBHOOK_SECRET missing; skipping Worker cadence sync.")
        return None
    base_url = (os.getenv("WEBHOOK_BASE_URL") or env.get("WEBHOOK_BASE_URL") or DEFAULT_WORKER_URL).rstrip("/")
    payload: dict[str, Any] = {
        "median_views": float(median_views),
        "sample_size": int(sample_size),
        "total_sample_size": int(sample_size if total_sample_size is None else total_sample_size),
        "recent_reactions_total": int(max(0, recent_reactions_total)),
        "recent_avg_reactions": float(max(0.0, recent_avg_reactions)),
        "updated_kst": updated_kst,
        "period_days": int(period_days),
        "force_refresh": bool(force_refresh),
    }
    if priority_categories:
        payload["priority_categories"] = list(priority_categories)
    if category_weights is not None:
        payload["category_weights"] = dict(category_weights)
    try:
        resp = requests.post(
            f"{base_url}/queue/metrics",
            headers={"X-Admin-Secret": secret, "Content-Type": "application/json"},
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        print(f"[Insights] Worker cadence sync skipped ({type(exc).__name__}: {exc})")
        return None


def check_and_notify_new_replies(
    limit: int = 15,
    access_token: str | None = None,
    state_path: Path = DEFAULT_NOTIFIED_REPLIES_PATH,
) -> dict[str, Any]:
    """Poll recent posts for new external replies and alert via Telegram for fast human engagement."""
    env = _load_dotenv()
    token = (access_token or os.getenv("THREADS_ACCESS_TOKEN") or env.get("THREADS_ACCESS_TOKEN") or "").strip()
    if not token:
        return {"ok": False, "error": "THREADS_ACCESS_TOKEN missing", "checked_posts": 0, "new_external_replies": 0, "notified": []}

    me_resp = requests.get(
        f"{GRAPH_BASE}/me",
        params={"fields": "id,username", "access_token": token},
        timeout=20,
    )
    if not me_resp.ok:
        return {"ok": False, "error": f"GET /me HTTP {me_resp.status_code}", "checked_posts": 0, "new_external_replies": 0, "notified": []}
    me_data = me_resp.json()
    uid = str(me_data["id"])
    own_username = str(me_data.get("username") or "issue.balance").strip()

    posts_resp = requests.get(
        f"{GRAPH_BASE}/{uid}/threads",
        params={"fields": "id,text,permalink,media_type", "limit": max(1, min(30, int(limit))), "access_token": token},
        timeout=20,
    )
    if not posts_resp.ok:
        return {"ok": False, "error": f"GET /threads HTTP {posts_resp.status_code}", "checked_posts": 0, "new_external_replies": 0, "notified": []}
    posts = posts_resp.json().get("data") or []

    notified_ids: list[str] = []
    if state_path.exists():
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("notified_ids"), list):
                notified_ids = [str(x) for x in raw["notified_ids"] if x]
        except Exception:
            notified_ids = []
    seen = set(notified_ids)

    checked_posts = 0
    new_items: list[dict[str, str]] = []
    send_fn = None
    try:
        from telegram_bot import send_text as _send_text
        send_fn = _send_text
    except Exception:
        send_fn = None

    for p in posts:
        if p.get("media_type") == "TEXT_POST":
            continue
        pid = str(p.get("id") or "")
        if not pid:
            continue
        checked_posts += 1
        ok_rep, ext_replies = _fetch_external_replies(pid, own_username, token)
        if not ok_rep:
            continue
        title_line = ((p.get("text") or "").splitlines()[0].strip()[:60]) if p.get("text") else pid
        permalink = str(p.get("permalink") or f"https://www.threads.com/@{own_username}")
        for rep in ext_replies:
            rid = str(rep.get("id") or "")
            if not rid or rid in seen:
                continue
            ruser = str(rep.get("username") or "unknown").strip()
            rtext = str(rep.get("text") or "").strip()[:200]
            msg = (
                f"💬 스레드 새 댓글 도착!\n"
                f"• 글: {title_line}\n"
                f"• 작성자: @{ruser}\n"
                f"• 내용: {rtext}\n"
                f"• 바로 답글 달기: {permalink}\n"
                f"(초기 15~30분 내 대댓글이 노출 확대에 가장 효과적입니다)"
            )
            if send_fn is not None:
                try:
                    send_fn(msg)
                except Exception:
                    pass
            seen.add(rid)
            notified_ids.append(rid)
            new_items.append({"reply_id": rid, "post_id": pid, "username": ruser, "text": rtext})

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(
            {
                "updated_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
                "notified_ids": notified_ids[-500:],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    tmp_path.replace(state_path)
    return {
        "ok": True,
        "checked_posts": checked_posts,
        "new_external_replies": len(new_items),
        "notified": new_items,
    }


def load_performance_weights(path: Path = DEFAULT_WEIGHTS_PATH) -> dict[str, Any]:
    """Safely load learned performance weights; returns empty dicts if missing or invalid."""
    if not path.exists():
        return _empty_weights()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _empty_weights()
        base = _empty_weights()
        for k in base:
            if k in raw and type(raw[k]) is type(base[k]):
                base[k] = raw[k]
        return base
    except Exception:
        return _empty_weights()


def _parse_iso_utc(ts: str) -> datetime | None:
    s = (ts or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _norm_title(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", (s or "").lower())


def _compute_shrunk_weights(
    buckets: dict[str, list[float]],
    baseline: float,
    total_samples: int,
    prior_strength: float = 3.0,
) -> tuple[dict[str, float], dict[str, dict[str, Any]]]:
    weights: dict[str, float] = {}
    stats: dict[str, dict[str, Any]] = {}
    cap_lo, cap_hi = (-2.0, 2.0) if total_samples < 3 else (-6.0, 8.0)
    safe_base = max(baseline, 1.0)
    for key, vals in sorted(buckets.items()):
        if not key or not vals:
            continue
        n = len(vals)
        sum_eng = sum(vals)
        raw_avg = sum_eng / n
        shrunk = (sum_eng + prior_strength * safe_base) / (n + prior_strength)
        delta = (shrunk / safe_base - 1.0) * 6.0
        delta = round(max(cap_lo, min(cap_hi, delta)), 2)
        weights[key] = delta
        stats[key] = {
            "count": n,
            "avg_engagement": round(raw_avg, 2),
            "weight": delta,
        }
    return weights, stats


def update_performance_weights(
    min_age_hours: float = 12.0,
    max_age_days: int = 30,
    access_token: str | None = None,
    out_path: Path = DEFAULT_WEIGHTS_PATH,
    history_path: Path = DEFAULT_HISTORY_PATH,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Pull live Threads Insights and update `data/performance_weights.json` atomically."""
    env = _load_dotenv()
    token = (access_token or os.getenv("THREADS_ACCESS_TOKEN") or env.get("THREADS_ACCESS_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("THREADS_ACCESS_TOKEN is not configured.")

    me_resp = requests.get(
        f"{GRAPH_BASE}/me",
        params={"fields": "id,username", "access_token": token},
        timeout=20,
    )
    if not me_resp.ok:
        raise RuntimeError(f"Threads GET /me failed ({me_resp.status_code})")
    me_json = me_resp.json()
    uid = str(me_json["id"])
    own_username = str(me_json.get("username") or "issue.balance").strip()

    posts_resp = requests.get(
        f"{GRAPH_BASE}/{uid}/threads",
        params={"fields": "id,timestamp,topic_tag,text,media_type", "limit": 50, "access_token": token},
        timeout=20,
    )
    if not posts_resp.ok:
        raise RuntimeError(f"Threads GET /{uid}/threads failed ({posts_resp.status_code})")
    posts = posts_resp.json().get("data") or []

    # Load posted_history join index
    hist_by_id: dict[str, dict[str, Any]] = {}
    hist_by_title: dict[str, dict[str, Any]] = {}
    if history_path.exists():
        try:
            hist_rows = json.loads(history_path.read_text(encoding="utf-8")).get("posted") or []
            for row in hist_rows:
                if row.get("threads_post_id"):
                    hist_by_id[str(row["threads_post_id"])] = row
                if row.get("title"):
                    hist_by_title[_norm_title(row["title"])] = row
        except Exception:
            pass

    now_utc = datetime.now(timezone.utc)
    max_age_hours = max_age_days * 24.0

    eligible: list[dict[str, Any]] = []
    for p in posts:
        pid = str(p.get("id") or "")
        if not pid:
            continue
        if p.get("media_type") == "TEXT_POST":
            # Skip static intro / bio text posts so they don't skew news weights
            continue
        ts_dt = _parse_iso_utc(p.get("timestamp", ""))
        if not ts_dt:
            continue
        age_hours = (now_utc - ts_dt).total_seconds() / 3600.0
        if age_hours < min_age_hours or age_hours > max_age_hours:
            continue

        raw_first_line = (p.get("text") or "").splitlines()[0].strip() if p.get("text") else ""
        live_tag = str(p.get("topic_tag") or "").strip()
        if live_tag in SPINOFF_TAG_EXCLUDES or SPINOFF_PREFIX_RE.match(raw_first_line):
            continue
        first_line = re.sub(r"^\[VS\s*뉴스\]\s*", "", raw_first_line).strip()
        hist_row = hist_by_id.get(pid) or hist_by_title.get(_norm_title(first_line)) or {}
        if (hist_by_id or hist_by_title) and not hist_row:
            # Engine-1 isolation guard: ignore untracked manual/spinoff posts so baseline & tier weights stay unpolluted
            continue

        ins_resp = requests.get(
            f"{GRAPH_BASE}/{pid}/insights",
            params={"metric": "views,likes,replies,reposts,quotes", "access_token": token},
            timeout=15,
        )
        if not ins_resp.ok:
            continue
        metrics: dict[str, float] = {}
        for m in ins_resp.json().get("data") or []:
            name = str(m.get("name") or "")
            vals = m.get("values") or []
            raw_val = vals[0].get("value") if vals else (m.get("total_value") or {}).get("value")
            try:
                metrics[name] = float(raw_val or 0.0)
            except Exception:
                metrics[name] = 0.0

        views = metrics.get("views", 0.0)
        likes = metrics.get("likes", 0.0)
        raw_replies = metrics.get("replies", 0.0)
        reposts = metrics.get("reposts", 0.0)
        quotes = metrics.get("quotes", 0.0)
        # Exclude our own poll self-reply from engagement so replies aren't inflated by +12.0
        if raw_replies > 0:
            ok_rep, ext_replies = _fetch_external_replies(pid, own_username, token)
            if ok_rep:
                real_replies = float(len(ext_replies))
            else:
                real_replies = max(0.0, raw_replies - (1.0 if hist_row.get("poll_reply_id") else 0.0))
        else:
            real_replies = 0.0
        eng = round(views * 0.1 + likes * 3.0 + real_replies * 12.0 + reposts * 15.0 + quotes * 20.0, 2)

        category = str(hist_row.get("category") or "").strip()
        tier = str(hist_row.get("tier") or "").strip().lower()
        if tier not in ("major", "mid", "buzz"):
            tier = "buzz" if hist_row.get("track") == "buzz" else "major"
        topic_tag = live_tag or str(hist_row.get("topic_tag") or "").strip()
        slot_hour = str(hist_row.get("slot_hour") or ts_dt.astimezone(KST).strftime("%H")).strip()

        eligible.append({
            "id": pid,
            "age_hours": round(age_hours, 1),
            "views": views,
            "likes": likes,
            "replies": real_replies,
            "raw_replies": raw_replies,
            "reposts": reposts,
            "quotes": quotes,
            "engagement": eng,
            "category": category,
            "tier": tier,
            "topic_tag": topic_tag,
            "slot_hour": slot_hour,
        })

    sample_size = len(eligible)
    median_views, views_sample_size = compute_median_views(eligible, window=7)
    recent_reactions_total, recent_avg_reactions = compute_recent_external_reactions(eligible, window=7)
    baseline = round(sum(e["engagement"] for e in eligible) / sample_size, 2) if sample_size else 0.0

    is_mature = sample_size >= MATURE_MIN_POSTS and median_views >= MATURE_MIN_MEDIAN_VIEWS
    target_lock_days = PRIORITY_WINDOW_DAYS if is_mature else GROWTH_PRIORITY_WINDOW_DAYS
    priority_cats, cat_w, category_stats, priority_window_days, _win_base = compute_priority_categories(
        eligible,
        window_days=PRIORITY_WINDOW_DAYS,
    )
    tier_buckets: dict[str, list[float]] = {}
    tag_buckets: dict[str, list[float]] = {}
    hour_buckets: dict[str, list[float]] = {}

    for e in eligible:
        if e["tier"]:
            tier_buckets.setdefault(e["tier"], []).append(e["engagement"])
        if e["topic_tag"]:
            tag_buckets.setdefault(e["topic_tag"], []).append(e["engagement"])
        if e["slot_hour"]:
            hour_buckets.setdefault(e["slot_hour"], []).append(e["engagement"])

    tier_w, _ = _compute_shrunk_weights(tier_buckets, baseline, sample_size)
    tag_w, tag_stats = _compute_shrunk_weights(tag_buckets, baseline, sample_size)
    hour_w, _ = _compute_shrunk_weights(hour_buckets, baseline, sample_size)

    updated_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    result: dict[str, Any] = {
        "updated_kst": updated_kst,
        "sample_size": sample_size,
        "total_sample_size": sample_size,
        "median_views": median_views,
        "views_sample_size": views_sample_size,
        "recent_reactions_total": recent_reactions_total,
        "recent_avg_reactions": recent_avg_reactions,
        "baseline_engagement": baseline,
        "priority_window_days": priority_window_days,
        "priority_lock_days": target_lock_days,
        "priority_categories": priority_cats,
        "top_priority_categories": priority_cats[:2],
        "category_weights": cat_w,
        "category_stats": category_stats,
        "tier_weights": tier_w,
        "topic_tag_weights": tag_w,
        "slot_hour_weights": hour_w,
        "tag_stats": tag_stats,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(out_path)

    worker_sync = sync_cadence_to_worker(
        median_views,
        views_sample_size,
        updated_kst,
        total_sample_size=sample_size,
        priority_categories=priority_cats,
        category_weights=cat_w,
        period_days=target_lock_days,
        force_refresh=force_refresh,
        recent_reactions_total=recent_reactions_total,
        recent_avg_reactions=recent_avg_reactions,
    )
    if worker_sync is not None:
        result["worker_cadence"] = worker_sync
    return result


if __name__ == "__main__":
    summary = update_performance_weights()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
