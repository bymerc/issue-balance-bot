"""Meta Threads API client: 3-slide CAROUSEL publishing, alt_text, polls, insights & 60-day token refresh."""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import requests

GRAPH_BASE = "https://graph.threads.net/v1.0"
REFRESH_URL = "https://graph.threads.net/refresh_access_token"
RETRY_STATUSES = (429, 500, 502, 503, 504)
POLITICAL_PENALTY_TAGS = {"정치뉴스", "정치", "정당", "국회뉴스"}


def _raise_with_detail(resp: requests.Response, context: str) -> None:
    if not resp.ok:
        raise RuntimeError(f"Threads API {context} failed ({resp.status_code}): {resp.text[:500]}")


def _sanitize_topic_tag(tag: str, title: str = "", summary: str = "", category: str = "") -> str:
    try:
        from issue_selector import route_active_topic_tag

        routed, _angle = route_active_topic_tag(
            title=title or summary[:120],
            summary=summary,
            category=category,
            raw_tag=tag,
        )
        return routed[:50].strip()
    except Exception:
        cleaned = re.sub(r"[#.&]+", "", (tag or "")).strip()
        if cleaned in POLITICAL_PENALTY_TAGS or cleaned in ("시사이슈", "시사"):
            cleaned = "뉴스"
        return cleaned[:50].strip()


def _compact_text(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "")).strip()


def build_slide_alt_texts(vs_json: dict[str, Any]) -> list[str]:
    """Build descriptive Korean alt_text (<=1000 chars) per slide for accessibility & Threads search."""
    title = _compact_text(vs_json.get("s1Title"))
    alt1_parts = [
        title,
        _compact_text(vs_json.get("s1Fact")),
        f"찬성 측: {_compact_text(vs_json.get('s1LeftQuote'))} ({_compact_text(vs_json.get('s1LeftSub'))})",
        f"반대 측: {_compact_text(vs_json.get('s1RightQuote'))} ({_compact_text(vs_json.get('s1RightSub'))})",
    ]
    alt2_parts = [
        f"{title} 핵심 쟁점" if title else "핵심 쟁점",
        f"{_compact_text(vs_json.get('s2Topic1'))} — 찬성: {_compact_text(vs_json.get('s2T1LeftText'))} / 반대: {_compact_text(vs_json.get('s2T1RightText'))}",
        f"{_compact_text(vs_json.get('s2Topic2'))} — 찬성: {_compact_text(vs_json.get('s2T2LeftText'))} / 반대: {_compact_text(vs_json.get('s2T2RightText'))}",
    ]
    alt3_parts = [
        f"{title} 관전 포인트" if title else "관전 포인트",
        f"{_compact_text(vs_json.get('s3ThirdLabel'))}: {_compact_text(vs_json.get('s3ThirdPoints'))}",
        f"추가 변수: {_compact_text(vs_json.get('s3Dissent'))}" if vs_json.get("s3Dissent") else "",
        f"향후 일정: {_compact_text(vs_json.get('s3Schedule'))}" if vs_json.get("s3Schedule") else "",
    ]
    return [
        ". ".join(p for p in parts if p).strip()[:950]
        for parts in (alt1_parts, alt2_parts, alt3_parts)
    ]


def _request_with_retry(
    method: str,
    url: str,
    context: str,
    attempts: int = 4,
    **kwargs: Any,
) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.request(method, url, **kwargs)
            if resp.status_code in RETRY_STATUSES and attempt < attempts:
                wait_sec = 2 * attempt
                print(f"[Threads] {context} HTTP {resp.status_code} (attempt {attempt}/{attempts}), retrying in {wait_sec}s...")
                time.sleep(wait_sec)
                continue
            _raise_with_detail(resp, context)
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < attempts:
                wait_sec = 2 * attempt
                print(f"[Threads] {context} {type(exc).__name__} (attempt {attempt}/{attempts}), retrying in {wait_sec}s...")
                time.sleep(wait_sec)
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError(f"Threads API {context} failed unexpectedly")


def get_user_id(access_token: str) -> str:
    r = _request_with_retry(
        "GET",
        f"{GRAPH_BASE}/me",
        "GET /me",
        params={"fields": "id,username", "access_token": access_token},
        timeout=30,
    )
    return r.json()["id"]


def get_publishing_limit(user_id: str, access_token: str) -> dict[str, Any]:
    r = _request_with_retry(
        "GET",
        f"{GRAPH_BASE}/{user_id}/threads_publishing_limit",
        "GET /threads_publishing_limit",
        params={"fields": "quota_usage,config,reply_quota_usage,reply_config", "access_token": access_token},
        timeout=20,
    )
    rows = r.json().get("data") or []
    return rows[0] if rows else {}


def _wait_container_ready(container_id: str, access_token: str, timeout_sec: int = 90) -> None:
    _wait_containers_ready([container_id], access_token, timeout_sec=timeout_sec)


def _wait_containers_ready(container_ids: list[str], access_token: str, timeout_sec: int = 90) -> None:
    deadline = time.time() + timeout_sec
    pending = list(container_ids)
    last_info: dict[str, Any] = {}
    while pending and time.time() < deadline:
        still_pending: list[str] = []
        for cid in pending:
            r = _request_with_retry(
                "GET",
                f"{GRAPH_BASE}/{cid}",
                f"GET /{cid}",
                params={"fields": "status,error_message", "access_token": access_token},
                timeout=20,
            )
            last_info = r.json()
            status = last_info.get("status")
            if status == "FINISHED":
                continue
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Threads container {cid} failed: {last_info}")
            still_pending.append(cid)
        pending = still_pending
        if pending:
            time.sleep(3)
    if pending:
        raise TimeoutError(f"Threads containers {pending} timed out after {timeout_sec}s: {last_info}")


def publish_carousel(
    image_urls: list[str],
    caption: str,
    topic_tag: str = "",
    access_token: str | None = None,
    alt_texts: list[str] | None = None,
    reply_control: str = "everyone",
) -> dict[str, Any]:
    token = access_token or os.environ["THREADS_ACCESS_TOKEN"]
    if not (2 <= len(image_urls) <= 20):
        raise ValueError("Threads carousel requires 2 to 20 image URLs.")

    user_id = get_user_id(token)

    # Best-effort pre-flight publishing quota check
    try:
        lim = get_publishing_limit(user_id, token)
        used = int(lim.get("quota_usage") or 0)
        total = int((lim.get("config") or {}).get("quota_total") or 250)
        if total > 0 and used >= total:
            raise RuntimeError(f"Threads publishing quota exhausted: {used}/{total} in 24h window")
    except RuntimeError as exc:
        if "quota exhausted" in str(exc):
            raise
    except Exception:
        pass

    # Create all child containers first, then batch-poll their status in one loop
    child_ids: list[str] = []
    for idx, url in enumerate(image_urls, start=1):
        child_payload: dict[str, str] = {
            "media_type": "IMAGE",
            "image_url": url,
            "is_carousel_item": "true",
            "access_token": token,
        }
        if alt_texts and idx - 1 < len(alt_texts):
            alt_val = str(alt_texts[idx - 1] or "").strip()[:1000]
            if alt_val:
                child_payload["alt_text"] = alt_val
        r = _request_with_retry(
            "POST",
            f"{GRAPH_BASE}/{user_id}/threads",
            f"create child #{idx}",
            data=child_payload,
            timeout=30,
        )
        child_ids.append(r.json()["id"])

    _wait_containers_ready(child_ids, token)

    carousel_payload = {
        "media_type": "CAROUSEL",
        "children": ",".join(child_ids),
        "text": caption[:500],
        "access_token": token,
    }
    if reply_control:
        carousel_payload["reply_control"] = reply_control
    clean_tag = _sanitize_topic_tag(topic_tag, title=caption[:120], summary=caption)
    if clean_tag:
        carousel_payload["topic_tag"] = clean_tag

    r = _request_with_retry(
        "POST",
        f"{GRAPH_BASE}/{user_id}/threads",
        "create carousel",
        data=carousel_payload,
        timeout=30,
    )
    carousel_id = r.json()["id"]
    _wait_container_ready(carousel_id, token)
    time.sleep(2)

    pub = _request_with_retry(
        "POST",
        f"{GRAPH_BASE}/{user_id}/threads_publish",
        "threads_publish",
        data={"creation_id": carousel_id, "access_token": token},
        timeout=30,
    )
    return pub.json()


def publish_poll_reply(
    reply_to_id: str,
    question: str,
    option_a: str,
    option_b: str,
    access_token: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Attach a native 2-option Threads poll as the first self-reply (official API spec: 1-25 chars/option)."""
    token = access_token or os.environ["THREADS_ACCESS_TOKEN"]
    uid = user_id or get_user_id(token)
    opt_a = _compact_text(option_a)[:25]
    opt_b = _compact_text(option_b)[:25]
    if not opt_a or not opt_b:
        raise ValueError("Poll reply requires two non-empty options.")

    payload = {
        "media_type": "TEXT",
        "reply_to_id": str(reply_to_id),
        "text": (question or "").strip()[:480] or "어느 쪽에 더 가까우신가요?",
        "poll_attachment": json.dumps({"option_a": opt_a, "option_b": opt_b}, ensure_ascii=False),
        "access_token": token,
    }
    r = _request_with_retry(
        "POST",
        f"{GRAPH_BASE}/{uid}/threads",
        "create poll reply",
        data=payload,
        timeout=30,
    )
    reply_cid = r.json()["id"]
    _wait_container_ready(reply_cid, token)
    time.sleep(2)
    pub = _request_with_retry(
        "POST",
        f"{GRAPH_BASE}/{uid}/threads_publish",
        "publish poll reply",
        data={"creation_id": reply_cid, "access_token": token},
        timeout=30,
    )
    return pub.json()


def get_recent_posts_with_insights(limit: int = 12, access_token: str | None = None) -> dict[str, Any]:
    token = access_token or os.environ["THREADS_ACCESS_TOKEN"]
    me_res = _request_with_retry(
        "GET",
        f"{GRAPH_BASE}/me",
        "GET /me",
        params={"fields": "id,username,threads_biography", "access_token": token},
        timeout=20,
    ).json()
    uid = me_res["id"]
    limit_info = get_publishing_limit(uid, token)

    posts_res = _request_with_retry(
        "GET",
        f"{GRAPH_BASE}/{uid}/threads",
        "GET /threads",
        params={
            "fields": "id,text,timestamp,topic_tag,media_type,permalink",
            "limit": max(1, min(50, int(limit))),
            "access_token": token,
        },
        timeout=20,
    ).json()

    posts_out: list[dict[str, Any]] = []
    for p in posts_res.get("data") or []:
        pid = p["id"]
        metrics: dict[str, Any] = {}
        try:
            ins = _request_with_retry(
                "GET",
                f"{GRAPH_BASE}/{pid}/insights",
                f"GET /{pid}/insights",
                params={"metric": "views,likes,replies,reposts,quotes", "access_token": token},
                timeout=15,
            ).json()
            for m in ins.get("data") or []:
                vals = m.get("values") or []
                metrics[m["name"]] = vals[0].get("value") if vals else m.get("total_value", {}).get("value")
        except Exception as exc:
            metrics = {"error": str(exc)[:120]}
        posts_out.append({
            "id": pid,
            "timestamp": p.get("timestamp", ""),
            "media_type": p.get("media_type", ""),
            "topic_tag": p.get("topic_tag"),
            "title_line": (p.get("text") or "").splitlines()[0][:60] if p.get("text") else "",
            "permalink": p.get("permalink", ""),
            "insights": metrics,
        })

    user_insights: dict[str, Any] = {}
    try:
        uins = _request_with_retry(
            "GET",
            f"{GRAPH_BASE}/{uid}/threads_insights",
            "GET /threads_insights",
            params={"metric": "views,likes,replies,reposts,quotes,followers_count", "access_token": token},
            timeout=15,
        ).json()
        for m in uins.get("data") or []:
            if "total_value" in m:
                user_insights[m["name"]] = m["total_value"].get("value")
            elif m.get("values"):
                user_insights[m["name"]] = m["values"]
    except Exception as exc:
        user_insights = {"error": str(exc)[:120]}

    return {
        "profile": me_res,
        "publishing_limit": limit_info,
        "user_insights": user_insights,
        "posts": posts_out,
    }


def delete_post(post_id: str, access_token: str | None = None) -> dict[str, Any]:
    """Delete a published Threads post by media ID (requires threads_delete scope)."""
    token = access_token or os.environ["THREADS_ACCESS_TOKEN"]
    pid = str(post_id or "").strip()
    if not pid or not pid.isdigit():
        raise ValueError(f"Invalid Threads post_id: {post_id!r}")
    r = _request_with_retry(
        "DELETE",
        f"{GRAPH_BASE}/{pid}",
        f"DELETE /{pid}",
        params={"access_token": token},
        timeout=30,
    )
    return r.json()


def refresh_long_lived_token(access_token: str) -> dict[str, Any]:
    r = _request_with_retry(
        "GET",
        REFRESH_URL,
        "refresh_access_token",
        params={
            "grant_type": "th_refresh_token",
            "access_token": access_token,
        },
        timeout=30,
    )
    return r.json()
