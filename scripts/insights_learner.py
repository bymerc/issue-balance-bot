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
DEFAULT_WORKER_URL = "https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev"
SPINOFF_TAG_EXCLUDES = {"이슈밸번외", "선택c", "선택C"}
SPINOFF_PREFIX_RE = re.compile(r"^\[(?:이슈밸\s*)?번외")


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
        "median_views": 0.0,
        "views_sample_size": 0,
        "baseline_engagement": 0.0,
        "category_weights": {},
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


def sync_cadence_to_worker(
    median_views: float,
    sample_size: int,
    updated_kst: str,
) -> dict[str, Any] | None:
    """Push latest median_views metric to Cloudflare Worker /queue/metrics (best-effort)."""
    env = _load_dotenv()
    secret = (os.getenv("TELEGRAM_WEBHOOK_SECRET") or env.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not secret:
        print("[Insights] TELEGRAM_WEBHOOK_SECRET missing; skipping Worker cadence sync.")
        return None
    base_url = (os.getenv("WEBHOOK_BASE_URL") or env.get("WEBHOOK_BASE_URL") or DEFAULT_WORKER_URL).rstrip("/")
    try:
        resp = requests.post(
            f"{base_url}/queue/metrics",
            headers={"X-Admin-Secret": secret, "Content-Type": "application/json"},
            json={
                "median_views": float(median_views),
                "sample_size": int(sample_size),
                "updated_kst": updated_kst,
            },
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        print(f"[Insights] Worker cadence sync skipped ({type(exc).__name__}: {exc})")
        return None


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
    uid = str(me_resp.json()["id"])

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
        replies = metrics.get("replies", 0.0)
        reposts = metrics.get("reposts", 0.0)
        quotes = metrics.get("quotes", 0.0)
        eng = round(views * 0.1 + likes * 3.0 + replies * 12.0 + reposts * 15.0 + quotes * 20.0, 2)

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
            "replies": replies,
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
    baseline = round(sum(e["engagement"] for e in eligible) / sample_size, 2) if sample_size else 0.0

    cat_buckets: dict[str, list[float]] = {}
    tier_buckets: dict[str, list[float]] = {}
    tag_buckets: dict[str, list[float]] = {}
    hour_buckets: dict[str, list[float]] = {}

    for e in eligible:
        if e["category"]:
            cat_buckets.setdefault(e["category"], []).append(e["engagement"])
        if e["tier"]:
            tier_buckets.setdefault(e["tier"], []).append(e["engagement"])
        if e["topic_tag"]:
            tag_buckets.setdefault(e["topic_tag"], []).append(e["engagement"])
        if e["slot_hour"]:
            hour_buckets.setdefault(e["slot_hour"], []).append(e["engagement"])

    cat_w, _ = _compute_shrunk_weights(cat_buckets, baseline, sample_size)
    tier_w, _ = _compute_shrunk_weights(tier_buckets, baseline, sample_size)
    tag_w, tag_stats = _compute_shrunk_weights(tag_buckets, baseline, sample_size)
    hour_w, _ = _compute_shrunk_weights(hour_buckets, baseline, sample_size)

    updated_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    result: dict[str, Any] = {
        "updated_kst": updated_kst,
        "sample_size": sample_size,
        "median_views": median_views,
        "views_sample_size": views_sample_size,
        "baseline_engagement": baseline,
        "category_weights": cat_w,
        "tier_weights": tier_w,
        "topic_tag_weights": tag_w,
        "slot_hour_weights": hour_w,
        "tag_stats": tag_stats,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(out_path)

    worker_sync = sync_cadence_to_worker(median_views, views_sample_size, updated_kst)
    if worker_sync is not None:
        result["worker_cadence"] = worker_sync
    return result


if __name__ == "__main__":
    summary = update_performance_weights()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
