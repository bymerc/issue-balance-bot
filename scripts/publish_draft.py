"""Publish a specific archived draft (by DRAFT_ID) or the latest draft to Threads."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from telegram_bot import send_error_alert, send_text
from threads_api import build_slide_alt_texts, publish_carousel, publish_poll_reply

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
DRAFT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")


def _wait_for_pages_urls(urls: list[str], timeout_sec: int = 120) -> None:
    """Poll GitHub Pages until all slide image URLs return HTTP 200."""
    deadline = time.time() + timeout_sec
    pending = list(urls)
    while pending and time.time() < deadline:
        still_pending: list[str] = []
        for url in pending:
            try:
                r = requests.head(url, allow_redirects=True, timeout=10)
                if r.status_code != 200:
                    still_pending.append(url)
            except requests.RequestException:
                still_pending.append(url)
        pending = still_pending
        if pending:
            time.sleep(5)
    if pending:
        raise TimeoutError(f"GitHub Pages image URLs not reachable after {timeout_sec}s: {pending}")


def _load_meta(draft_id: str) -> dict[str, Any]:
    if draft_id:
        if not DRAFT_ID_RE.match(draft_id):
            raise ValueError(f"Invalid draft_id format: {draft_id!r}")
        archived = ROOT / "drafts" / "archive" / f"{draft_id}.json"
        if archived.exists():
            return json.loads(archived.read_text(encoding="utf-8"))
        latest = ROOT / "drafts" / "latest" / "meta.json"
        if latest.exists():
            latest_meta = json.loads(latest.read_text(encoding="utf-8"))
            if latest_meta.get("draft_id") == draft_id:
                return latest_meta
        raise FileNotFoundError(f"Draft metadata not found for draft_id={draft_id}")

    latest = ROOT / "drafts" / "latest" / "meta.json"
    if not latest.exists():
        raise FileNotFoundError("No saved draft found in drafts/latest/meta.json")
    return json.loads(latest.read_text(encoding="utf-8"))


def main() -> None:
    draft_id = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("DRAFT_ID", "")).strip()
    try:
        meta = _load_meta(draft_id)
        resolved_id = meta.get("draft_id", draft_id)
        title = meta["vs_json"]["s1Title"]

        hist_path = ROOT / "data" / "posted_history.json"
        hist = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.exists() else {"posted": []}

        # Prevent accidental duplicate publishing of the same draft_id
        if resolved_id and any(item.get("draft_id") == resolved_id for item in hist.get("posted", [])):
            send_text(f"ℹ️ 이미 발행된 초안입니다.\n제목: {title}\nID: {resolved_id}")
            return

        vs_json = meta.get("vs_json") or {}
        base_caption = str(meta.get("caption") or "").strip()
        user_note = os.getenv("USER_NOTE", "").strip()
        final_caption = f"{user_note}\n\n{base_caption}".strip()[:490] if user_note else base_caption
        _wait_for_pages_urls(meta["image_urls"], timeout_sec=120)
        pub_res = publish_carousel(
            image_urls=meta["image_urls"],
            caption=final_caption,
            topic_tag=meta.get("topic_tag", "시사이슈"),
            alt_texts=build_slide_alt_texts(vs_json),
        )
        post_id = pub_res.get("id", "")

        poll_reply_id = ""
        if post_id:
            try:
                poll_q = str(vs_json.get("pollQuestion") or f"{title}, 어느 쪽에 더 가까우신가요?").strip()
                opt_a = str(vs_json.get("pollOptionA") or "찬성 측 입장에 공감").strip()[:25]
                opt_b = str(vs_json.get("pollOptionB") or "반대 측 입장에 공감").strip()[:25]
                poll_res = publish_poll_reply(post_id, poll_q, opt_a, opt_b)
                poll_reply_id = str(poll_res.get("id") or "")
            except Exception as poll_exc:
                print(f"[Warn] Poll reply skipped for {post_id}: {poll_exc}")

        now_kst = datetime.now(KST)
        entry = {
            "date": now_kst.strftime("%Y-%m-%d %H:%M"),
            "title": title,
            "threads_post_id": post_id,
            "slot_hour": now_kst.strftime("%H"),
        }
        if poll_reply_id:
            entry["poll_reply_id"] = poll_reply_id
        if resolved_id:
            entry["draft_id"] = resolved_id
        category = meta.get("category") or meta.get("vs_json", {}).get("category", "")
        issue_cluster = meta.get("issue_cluster") or meta.get("vs_json", {}).get("issueCluster", "")
        if category:
            entry["category"] = category
        if issue_cluster:
            entry["issue_cluster"] = issue_cluster
        topic_tag = meta.get("topic_tag") or meta.get("vs_json", {}).get("threadsTopicTag", "")
        if topic_tag:
            entry["topic_tag"] = topic_tag
        raw_tier = str(meta.get("tier") or meta.get("vs_json", {}).get("tier") or "").strip().lower()
        track = meta.get("track") or meta.get("vs_json", {}).get("track", "core")
        resolved_tier = raw_tier if raw_tier in ("major", "mid", "buzz") else ("buzz" if track == "buzz" else "major")
        entry["tier"] = resolved_tier
        entry["track"] = "buzz" if resolved_tier == "buzz" else "core"
        if meta.get("priority_score") is not None:
            entry["priority_score"] = round(float(meta["priority_score"]), 1)
        caption_style = meta.get("caption_style") or meta.get("vs_json", {}).get("captionStyle", "")
        if caption_style:
            entry["caption_style"] = caption_style
        if final_caption:
            entry["caption"] = final_caption[:360]
        hist["posted"].append(entry)
        hist_path.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")

        send_text(
            f"✅ 스레드 발행 완료!\n"
            f"제목: {title}\n"
            f"확인: https://www.threads.com/@issue.balance"
        )
    except Exception as exc:
        send_error_alert("publish_draft", exc)
        raise


if __name__ == "__main__":
    main()
