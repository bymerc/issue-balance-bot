"""Meta Threads API client: 3-slide CAROUSEL publishing & 60-day token refresh."""
from __future__ import annotations

import os
import time
from typing import Any

import requests

GRAPH_BASE = "https://graph.threads.net/v1.0"
REFRESH_URL = "https://graph.threads.net/refresh_access_token"


def _raise_with_detail(resp: requests.Response, context: str) -> None:
    if not resp.ok:
        raise RuntimeError(f"Threads API {context} failed ({resp.status_code}): {resp.text[:500]}")


def get_user_id(access_token: str) -> str:
    r = requests.get(
        f"{GRAPH_BASE}/me",
        params={"fields": "id,username", "access_token": access_token},
        timeout=30,
    )
    _raise_with_detail(r, "GET /me")
    return r.json()["id"]


def _wait_container_ready(container_id: str, access_token: str, timeout_sec: int = 90) -> None:
    deadline = time.time() + timeout_sec
    last_info: dict[str, Any] = {}
    while time.time() < deadline:
        r = requests.get(
            f"{GRAPH_BASE}/{container_id}",
            params={"fields": "status,error_message", "access_token": access_token},
            timeout=20,
        )
        _raise_with_detail(r, f"GET /{container_id}")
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
        r = requests.post(
            f"{GRAPH_BASE}/{user_id}/threads",
            data={
                "media_type": "IMAGE",
                "image_url": url,
                "is_carousel_item": "true",
                "access_token": token,
            },
            timeout=30,
        )
        _raise_with_detail(r, f"create child #{idx}")
        cid = r.json()["id"]
        _wait_container_ready(cid, token)
        child_ids.append(cid)

    carousel_payload = {
        "media_type": "CAROUSEL",
        "children": ",".join(child_ids),
        "text": caption[:500],
        "access_token": token,
    }
    if topic_tag:
        carousel_payload["topic_tag"] = topic_tag

    r = requests.post(f"{GRAPH_BASE}/{user_id}/threads", data=carousel_payload, timeout=30)
    _raise_with_detail(r, "create carousel")
    carousel_id = r.json()["id"]
    _wait_container_ready(carousel_id, token)
    time.sleep(2)

    pub = requests.post(
        f"{GRAPH_BASE}/{user_id}/threads_publish",
        data={"creation_id": carousel_id, "access_token": token},
        timeout=30,
    )
    _raise_with_detail(pub, "threads_publish")
    return pub.json()


def refresh_long_lived_token(access_token: str) -> dict[str, Any]:
    r = requests.get(
        REFRESH_URL,
        params={
            "grant_type": "th_refresh_token",
            "access_token": access_token,
        },
        timeout=30,
    )
    _raise_with_detail(r, "refresh_access_token")
    return r.json()
