"""Zero-cost YouTube Data API v3 Shorts uploader (OAuth 2.0 Refresh Token).

Requires GitHub Actions Secrets (or local .env):
- YOUTUBE_CLIENT_ID
- YOUTUBE_CLIENT_SECRET
- YOUTUBE_REFRESH_TOKEN

Note on Google OAuth verification:
- Until your Google Cloud OAuth app completes YouTube Data API audit, uploads default
  to `privacyStatus: "private"` so they never fail; publish manually in YouTube Studio
  in 3 seconds until audit approval, then switch `--privacy public`.
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_INIT_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"


def refresh_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    data = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return payload["access_token"]


def upload_video(
    mp4_path: Path,
    script_json_path: Path,
    privacy: str = "private",
    publish_at_iso: str | None = None,
) -> dict[str, Any]:
    client_id = os.environ["YOUTUBE_CLIENT_ID"]
    client_secret = os.environ["YOUTUBE_CLIENT_SECRET"]
    refresh_token = os.environ["YOUTUBE_REFRESH_TOKEN"]
    access_token = refresh_access_token(client_id, client_secret, refresh_token)

    script = json.loads(script_json_path.read_text(encoding="utf-8"))
    yt = script.get("youtube", {})

    status_block: dict[str, Any] = {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": bool(yt.get("made_for_kids", False)),
    }
    if publish_at_iso and privacy == "private":
        status_block["publishAt"] = publish_at_iso

    metadata = {
        "snippet": {
            "title": yt.get("title", "VS 뉴스 #Shorts")[:100],
            "description": yt.get("description", ""),
            "tags": yt.get("tags", ["이슈밸", "VS뉴스", "Shorts"]),
            "categoryId": str(yt.get("category_id", "25")),
            "defaultLanguage": "ko",
        },
        "status": status_block,
    }

    video_bytes = mp4_path.read_bytes()
    init_req = urllib.request.Request(
        UPLOAD_INIT_URL,
        data=json.dumps(metadata).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(len(video_bytes)),
            "X-Upload-Content-Type": "video/mp4",
        },
    )
    with urllib.request.urlopen(init_req, timeout=30) as init_resp:
        upload_url = init_resp.headers["Location"]

    put_req = urllib.request.Request(
        upload_url,
        data=video_bytes,
        method="PUT",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "video/mp4",
            "Content-Length": str(len(video_bytes)),
        },
    )
    with urllib.request.urlopen(put_req, timeout=180) as put_resp:
        result = json.loads(put_resp.read().decode("utf-8"))

    video_id = result.get("id", "")
    return {
        "video_id": video_id,
        "studio_url": f"https://studio.youtube.com/video/{video_id}/edit" if video_id else "",
        "shorts_url": f"https://youtube.com/shorts/{video_id}" if video_id else "",
        "privacy": privacy,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload rendered Shorts MP4 via YouTube Data API v3")
    parser.add_argument("mp4_path", type=Path)
    parser.add_argument("script_json", nargs="?", type=Path, default=None)
    parser.add_argument("--script", dest="script_flag", type=Path, default=None, help="Path to v3 script JSON (alias for positional script_json)")
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    parser.add_argument("--publish-at", default=None, help="Optional RFC3339 timestamp when privacy=private")
    parser.add_argument("--result-out", type=Path, default=None, help="Optional path to write upload result JSON")
    args = parser.parse_args()

    resolved_script = args.script_flag or args.script_json
    if resolved_script is None:
        parser.error("Provide script_json positionally or via --script <path>")

    res = upload_video(args.mp4_path, resolved_script, privacy=args.privacy, publish_at_iso=args.publish_at)
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.result_out:
        args.result_out.parent.mkdir(parents=True, exist_ok=True)
        args.result_out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
