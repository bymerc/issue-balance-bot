"""Publish the latest saved draft in drafts/latest/meta.json to Threads manually."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram_bot import send_error_alert, send_text
from threads_api import publish_carousel

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    try:
        meta_path = ROOT / "drafts" / "latest" / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError("No saved draft found in drafts/latest/meta.json")

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        pub_res = publish_carousel(
            image_urls=meta["image_urls"],
            caption=meta["caption"],
            topic_tag=meta.get("topic_tag", "정치뉴스"),
        )

        hist_path = ROOT / "data" / "posted_history.json"
        hist = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.exists() else {"posted": []}
        entry = {
            "date": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "title": meta["vs_json"]["s1Title"],
            "threads_post_id": pub_res.get("id", ""),
        }
        if meta.get("draft_id"):
            entry["draft_id"] = meta["draft_id"]
        if meta.get("category"):
            entry["category"] = meta["category"]
        if meta.get("issue_cluster"):
            entry["issue_cluster"] = meta["issue_cluster"]
        hist["posted"].append(entry)
        hist_path.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
        send_text(
            f"✅ 보관된 초안 스레드 발행 완료!\n"
            f"제목: {meta['vs_json']['s1Title']}\n"
            "https://www.threads.com/@issue.balance"
        )
    except Exception as exc:
        send_error_alert("publish_latest", exc)
        raise


if __name__ == "__main__":
    main()
