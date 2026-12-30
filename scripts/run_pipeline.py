"""Main pipeline: Collect -> Gemini 2-Pass -> Playwright Render -> GitHub Pages Push -> Telegram Approval -> Threads Publish."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from collect_news import collect_articles_with_pool, load_posted_history, load_recent_archive_drafts
from render_cards import render_three_slides
from summarize_2pass import generate_vs_news_json
from telegram_bot import (
    send_error_alert,
    send_preview_and_wait_approval,
    send_preview_only,
    send_text,
)
from threads_api import publish_carousel

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent


def _build_ascii_draft_id(title: str) -> str:
    now_str = datetime.now(KST).strftime("%Y%m%d_%H%M")
    short_hash = hashlib.sha1(f"{now_str}:{title}".encode("utf-8")).hexdigest()[:6]
    return f"vsnews_{now_str}_{short_hash}"


def _git_push_media(commit_msg: str) -> None:
    subprocess.run(["git", "config", "user.name", "issue-balance-bot"], cwd=ROOT, check=True)
    subprocess.run(["git", "config", "user.email", "bot@issue-balance.local"], cwd=ROOT, check=True)
    subprocess.run(
        ["git", "add", "docs/media", "drafts/latest", "drafts/archive", "data/posted_history.json"],
        cwd=ROOT,
        check=True,
    )
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
    if diff.returncode != 0:
        subprocess.run(["git", "commit", "-m", commit_msg], cwd=ROOT, check=True)
        subprocess.run(["git", "pull", "--rebase", "--autostash"], cwd=ROOT, check=False)
        subprocess.run(["git", "push"], cwd=ROOT, check=True)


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


def _record_posted(
    title: str,
    post_id: str,
    draft_id: str = "",
    category: str = "",
    issue_cluster: str = "",
) -> None:
    hist_path = ROOT / "data" / "posted_history.json"
    data = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.exists() else {"posted": []}
    entry = {
        "date": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "title": title,
        "threads_post_id": post_id,
    }
    if draft_id:
        entry["draft_id"] = draft_id
    if category:
        entry["category"] = category
    if issue_cluster:
        entry["issue_cluster"] = issue_cluster
    data["posted"].append(entry)
    hist_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run() -> None:
    manual_topic = os.getenv("MANUAL_TOPIC", "").strip()
    auto_publish = os.getenv("AUTO_PUBLISH", "false").lower() == "true"
    theme = os.getenv("CARD_THEME", "light")
    pages_base_url = os.environ["PAGES_BASE_URL"].rstrip("/")

    history_path = ROOT / "data" / "posted_history.json"
    posted_history = load_posted_history(history_path)
    recent_drafts = load_recent_archive_drafts(ROOT / "drafts" / "archive", days=5)

    collected = collect_articles_with_pool(
        posted_history=posted_history,
        recent_drafts=recent_drafts,
    )
    articles = collected["articles"]
    full_pool = collected["full_pool"]
    trending_clusters = collected["recommended_issues"]
    print(f"[Collect] stats={json.dumps(collected['stats'], ensure_ascii=False)}")
    if not articles:
        raise RuntimeError("No recent news articles collected from RSS feeds.")

    vs_json = generate_vs_news_json(
        articles,
        posted_history,
        manual_topic=manual_topic,
        recent_drafts=recent_drafts,
        full_pool=full_pool,
        trending_clusters=trending_clusters,
    )

    draft_dir = ROOT / "drafts" / "latest"
    for old_png in draft_dir.glob("*.png"):
        old_png.unlink()

    render_res = render_three_slides(
        payload=vs_json,
        renderer_html=ROOT / "renderer" / "card_renderer.html",
        output_dir=draft_dir,
        theme=theme,
        ratio="4:5",
    )

    # Use ASCII-only draft_id & filenames for safe GitHub Pages URLs and Telegram callback_data
    draft_id = _build_ascii_draft_id(vs_json.get("s1Title", "issue"))
    media_dir = ROOT / "docs" / "media" / draft_id
    media_dir.mkdir(parents=True, exist_ok=True)
    public_urls: list[str] = []
    for idx, png in enumerate(render_res["png_paths"], start=1):
        safe_name = f"slide_{idx:02d}.png"
        dest = media_dir / safe_name
        shutil.copy2(png, dest)
        public_urls.append(f"{pages_base_url}/media/{draft_id}/{safe_name}")

    meta = {
        "draft_id": draft_id,
        "display_filename": render_res["base_filename"],
        "created_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "category": vs_json.get("category", ""),
        "issue_cluster": vs_json.get("issueCluster", ""),
        "is_update": bool(vs_json.get("isUpdate", False)),
        "caption": render_res["caption"],
        "topic_tag": vs_json.get("threadsTopicTag", "시사"),
        "image_urls": public_urls,
        "vs_json": vs_json,
    }
    meta_json = json.dumps(meta, ensure_ascii=False, indent=2)
    (draft_dir / "meta.json").write_text(meta_json, encoding="utf-8")
    archive_dir = ROOT / "drafts" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / f"{draft_id}.json").write_text(meta_json, encoding="utf-8")

    _git_push_media(f"draft: {draft_id}")

    approval_mode = os.getenv("APPROVAL_MODE", "webhook").strip().lower()

    if auto_publish:
        decision = "approved"
    elif approval_mode == "polling":
        decision = send_preview_and_wait_approval(
            png_paths=render_res["png_paths"],
            caption=meta["caption"],
            topic_tag=meta["topic_tag"],
            draft_id=draft_id,
            wait_minutes=int(os.getenv("APPROVAL_WAIT_MINUTES", "60")),
        )
    else:
        send_preview_only(
            png_paths=render_res["png_paths"],
            caption=meta["caption"],
            topic_tag=meta["topic_tag"],
            draft_id=draft_id,
        )
        return

    if decision != "approved":
        if decision == "rejected":
            send_text(f"🗑 초안({draft_id}) 발행을 취소했습니다.")
        return

    send_text("🚀 승인 확인! 이미지 호스팅 반영 확인 후 스레드(@issue.balance)에 발행 중...")
    _wait_for_pages_urls(public_urls, timeout_sec=120)
    pub_res = publish_carousel(
        image_urls=public_urls,
        caption=meta["caption"],
        topic_tag=meta["topic_tag"],
    )
    post_id = pub_res.get("id", "")
    _record_posted(
        vs_json["s1Title"],
        post_id,
        draft_id=draft_id,
        category=meta.get("category", ""),
        issue_cluster=meta.get("issue_cluster", ""),
    )
    _git_push_media(f"published: {draft_id}")
    send_text(f"✅ 스레드 발행 완료!\n제목: {vs_json['s1Title']}\n확인: https://www.threads.com/@issue.balance")


def main() -> None:
    try:
        run()
    except Exception as exc:
        send_error_alert("run_pipeline", exc)
        raise


if __name__ == "__main__":
    main()
