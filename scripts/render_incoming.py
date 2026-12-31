"""Render incoming Antigravity-authored JSONs in drafts/incoming/ -> GitHub Pages -> KV Queue -> Telegram Opt-out preview."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from render_cards import render_three_slides
from telegram_bot import send_error_alert, send_queued_preview

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKER_URL = "https://issue-balance-telegram-webhook.bymerc-issue-balance.workers.dev"


def _enqueue_worker(meta: dict[str, Any], queue_type: str) -> dict[str, Any]:
    base_url = (os.getenv("WEBHOOK_BASE_URL") or DEFAULT_WORKER_URL).rstrip("/")
    secret = os.environ["TELEGRAM_WEBHOOK_SECRET"]
    payload = {
        "draft_id": meta["draft_id"],
        "title": meta["vs_json"]["s1Title"],
        "category": meta.get("category", ""),
        "issue_cluster": meta.get("issue_cluster", ""),
        "track": meta.get("track", "core"),
        "tier": meta.get("tier", "buzz" if meta.get("track") == "buzz" else "major"),
        "priority_score": float(meta.get("priority_score", 50.0) or 50.0),
        "topic_tag": meta.get("topic_tag", ""),
        "created_kst": meta.get("created_kst", ""),
        "queue_type": queue_type,
    }
    for attempt in range(1, 4):
        try:
            r = requests.post(
                f"{base_url}/queue/enqueue",
                headers={"X-Admin-Secret": secret, "Content-Type": "application/json"},
                json=payload,
                timeout=20,
            )
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2 * attempt)
    raise RuntimeError("Failed to enqueue draft")


def _enqueue_worker_batch(items: list[tuple[dict[str, Any], str]]) -> dict[str, Any]:
    base_url = (os.getenv("WEBHOOK_BASE_URL") or DEFAULT_WORKER_URL).rstrip("/")
    secret = os.environ["TELEGRAM_WEBHOOK_SECRET"]
    payload_items = [
        {
            "draft_id": meta["draft_id"],
            "title": meta["vs_json"]["s1Title"],
            "category": meta.get("category", ""),
            "issue_cluster": meta.get("issue_cluster", ""),
            "track": meta.get("track", "core"),
            "tier": meta.get("tier", "buzz" if meta.get("track") == "buzz" else "major"),
            "priority_score": float(meta.get("priority_score", 50.0) or 50.0),
            "topic_tag": meta.get("topic_tag", ""),
            "created_kst": meta.get("created_kst", ""),
            "queue_type": queue_type,
        }
        for meta, queue_type in items
    ]
    for attempt in range(1, 4):
        try:
            r = requests.post(
                f"{base_url}/queue/enqueue-batch",
                headers={"X-Admin-Secret": secret, "Content-Type": "application/json"},
                json={"items": payload_items},
                timeout=20,
            )
            if r.status_code == 404:
                last_res: dict[str, Any] = {}
                for meta, queue_type in items:
                    last_res = _enqueue_worker(meta, queue_type)
                return last_res
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2 * attempt)
    raise RuntimeError("Failed to batch-enqueue drafts")


def _git_commit_and_push(msg: str) -> None:
    subprocess.run(["git", "config", "user.name", "issue-balance-bot"], cwd=ROOT, check=True)
    subprocess.run(["git", "config", "user.email", "bot@issue-balance.local"], cwd=ROOT, check=True)
    subprocess.run(
        ["git", "add", "-A", "docs/media", "drafts/latest", "drafts/archive", "drafts/incoming"],
        cwd=ROOT,
        check=True,
    )
    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT)
    if diff.returncode != 0:
        subprocess.run(["git", "commit", "-m", msg], cwd=ROOT, check=True)
        max_attempts = 4
        for attempt in range(1, max_attempts + 1):
            pull_res = subprocess.run(
                ["git", "pull", "--rebase", "--autostash", "origin", "main"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            if pull_res.returncode != 0:
                subprocess.run(["git", "rebase", "--abort"], cwd=ROOT, capture_output=True)
                print(f"[git pull attempt {attempt}/{max_attempts}] failed:\n{pull_res.stdout}{pull_res.stderr}")
                if attempt == max_attempts:
                    pull_res.check_returncode()
                time.sleep(attempt)
                continue
            push_res = subprocess.run(
                ["git", "push", "origin", "HEAD:main"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            if push_res.returncode == 0:
                if push_res.stdout or push_res.stderr:
                    print(f"{push_res.stdout}{push_res.stderr}", end="")
                return
            err_text = f"{push_res.stdout}{push_res.stderr}"
            print(f"[git push attempt {attempt}/{max_attempts}] failed:\n{err_text}")
            retryable = any(
                tok in err_text.lower()
                for tok in ("cannot lock ref", "non-fast-forward", "fetch first", "[rejected]", "remote rejected")
            )
            if not retryable or attempt == max_attempts:
                push_res.check_returncode()
            time.sleep(attempt)


def run() -> None:
    inc_dir = ROOT / "drafts" / "incoming"
    files = sorted(inc_dir.glob("*.json")) if inc_dir.exists() else []
    if not files:
        print("No incoming JSON drafts to render.")
        return

    pages_base_url = os.environ["PAGES_BASE_URL"].rstrip("/")
    theme = os.getenv("CARD_THEME", "light")
    draft_dir = ROOT / "drafts" / "latest"
    archive_dir = ROOT / "drafts" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    processed_ids: list[str] = []
    pending_notifications: list[tuple[list[Path], dict[str, Any], str, int]] = []

    for inc_path in files:
        vs_json = json.loads(inc_path.read_text(encoding="utf-8"))
        queue_type = "global" if vs_json.get("queueType") == "global" else "general"
        draft_id = vs_json.get("draftId") or inc_path.stem
        if not draft_id:
            now_str = datetime.now(KST).strftime("%Y%m%d_%H%M")
            h = hashlib.sha1(vs_json.get("s1Title", "issue").encode("utf-8")).hexdigest()[:6]
            draft_id = f"vsnews_{now_str}_{h}"

        # Idempotent guard: skip if already rendered in an earlier run
        if (archive_dir / f"{draft_id}.json").exists():
            print(f"Skipping already-rendered incoming draft: {draft_id}")
            inc_path.unlink()
            continue

        for old_png in draft_dir.glob("*.png"):
            old_png.unlink()

        render_res = render_three_slides(
            payload=vs_json,
            renderer_html=ROOT / "renderer" / "card_renderer.html",
            output_dir=draft_dir,
            theme=theme,
            ratio="4:5",
        )

        media_dir = ROOT / "docs" / "media" / draft_id
        media_dir.mkdir(parents=True, exist_ok=True)
        public_urls: list[str] = []
        saved_pngs: list[Path] = []
        for idx, png in enumerate(render_res["png_paths"], start=1):
            safe_name = f"slide_{idx:02d}.png"
            dest = media_dir / safe_name
            shutil.copy2(png, dest)
            saved_pngs.append(dest)
            public_urls.append(f"{pages_base_url}/media/{draft_id}/{safe_name}")

        raw_tier = str(vs_json.get("tier") or "").strip().lower()
        tier = raw_tier if raw_tier in ("major", "mid", "buzz") else ("buzz" if vs_json.get("track") == "buzz" else "major")
        try:
            priority_score = float(vs_json.get("priorityScore") or 50.0)
        except (TypeError, ValueError):
            priority_score = 50.0

        meta = {
            "draft_id": draft_id,
            "display_filename": render_res["base_filename"],
            "created_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "category": vs_json.get("category", ""),
            "issue_cluster": vs_json.get("issueCluster", ""),
            "track": "buzz" if tier == "buzz" else "core",
            "tier": tier,
            "priority_score": priority_score,
            "caption_style": str(vs_json.get("captionStyle") or ""),
            "queue_type": queue_type,
            "is_update": bool(vs_json.get("isUpdate", False)),
            "caption": render_res["caption"],
            "topic_tag": vs_json.get("threadsTopicTag", "사회"),
            "image_urls": public_urls,
            "vs_json": vs_json,
        }
        meta_str = json.dumps(meta, ensure_ascii=False, indent=2)
        (draft_dir / "meta.json").write_text(meta_str, encoding="utf-8")
        (archive_dir / f"{draft_id}.json").write_text(meta_str, encoding="utf-8")
        inc_path.unlink()
        processed_ids.append(draft_id)
        pending_notifications.append((saved_pngs, meta, queue_type, 0))

    # Commit & push rendered PNGs + archives before enqueuing so GitHub Pages starts building immediately
    _git_commit_and_push(f"render: {', '.join(processed_ids)}")

    # Enqueue all rendered drafts atomically in one request, then send Opt-out Telegram previews
    if pending_notifications:
        q_res = _enqueue_worker_batch([(meta, queue_type) for _pngs, meta, queue_type, _ in pending_notifications])
        for saved_pngs, meta, queue_type, _ in pending_notifications:
            q_cnt = q_res.get("global_count", 1) if queue_type == "global" else q_res.get("general_count", 1)
            send_queued_preview(
                png_paths=saved_pngs,
                caption=meta["caption"],
                topic_tag=meta["topic_tag"],
                draft_id=meta["draft_id"],
                queue_type=queue_type,
                queue_count=q_cnt,
            )
            print(f"Enqueued & notified: {meta['draft_id']} ({queue_type}, track={meta.get('track', 'core')}, count={q_cnt})")


def main() -> None:
    try:
        run()
    except Exception as exc:
        send_error_alert("render_incoming", exc)
        raise


if __name__ == "__main__":
    main()
