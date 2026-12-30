"""Meta Threads API client: 3-slide CAROUSEL publishing & 60-day token refresh."""
from __future__ import annotations

import os
import re
import time
from typing import Any

import requests

GRAPH_BASE = "https://graph.threads.net/v1.0"
REFRESH_URL = "https://graph.threads.net/refresh_access_token"
RETRY_STATUSES = (429, 500, 502, 503, 504)


def _raise_with_detail(resp: requests.Response, context: str) -> None:
    if not resp.ok:
        raise RuntimeError(f"Threads API {context} failed ({resp.status_code}): {resp.text[:500]}")


def _sanitize_topic_tag(tag: str) -> str:
    cleaned = re.sub(r"[#.&]+", "", (tag or "")).strip()
    return cleaned[:50].strip()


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


def _wait_container_ready(container_id: str, access_token: str, timeout_sec: int = 90) -> None:
    deadline = time.time() + timeout_sec
    last_info: dict[str, Any] = {}
    while time.time() < deadline:
        r = _request_with_retry(
            "GET",
            f"{GRAPH_BASE}/{container_id}",
            f"GET /{container_id}",
            params={"fields": "status,error_message", "access_token": access_token},
            timeout=20,
        )
        last_info = r.json()
        status = last_info.get("status")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Threads container {container_id} failed: {last_info}")
        time.sleep(3)
    raise TimeoutError(f"Threads container {container_id} timed out after {timeout_sec}s: {last_info}")


def publish_carousel(
    image_urls: list[str],
    caption: str,
    topic_tag: str = "",
    access_token: str | None = None,
) -> dict[str, Any]:
    token = access_token or os.environ["THREADS_ACCESS_TOKEN"]
    if not (2 <= len(image_urls) <= 20):
        raise ValueError("Threads carousel requires 2 to 20 image URLs.")

    user_id = get_user_id(token)

    child_ids: list[str] = []
    for idx, url in enumerate(image_urls, start=1):
        r = _request_with_retry(
            "POST",
            f"{GRAPH_BASE}/{user_id}/threads",
            f"create child #{idx}",
            data={
                "media_type": "IMAGE",
                "image_url": url,
                "is_carousel_item": "true",
                "access_token": token,
            },
            timeout=30,
        )
        cid = r.json()["id"]
        _wait_container_ready(cid, token)
        child_ids.append(cid)

    carousel_payload = {
        "media_type": "CAROUSEL",
        "children": ",".join(child_ids),
        "text": caption[:500],
        "access_token": token,
    }
    clean_tag = _sanitize_topic_tag(topic_tag)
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
