"""YouTube Shorts v3 adapter wrapping shorts/ scripts without coupling Threads to Shorts runtime deps."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from channels.base import ChannelAdapter, ChannelPublishResult, DraftContext

ROOT = Path(__file__).resolve().parent.parent.parent
SHORTS_DIR = ROOT / "shorts"


class ShortsAdapter(ChannelAdapter):
    channel_name = "youtube_shorts"

    def publish(self, ctx: DraftContext, **kwargs: Any) -> ChannelPublishResult:
        """Build v3 script, render 9:16 MP4, and optionally upload to YouTube (private by default)."""
        if str(SHORTS_DIR) not in sys.path:
            sys.path.insert(0, str(SHORTS_DIR))

        from render_shorts import render_v3_mp4  # noqa: E402
        from shorts_script import build_v3_script  # noqa: E402
        from upload_youtube import upload_video  # noqa: E402

        output_dir = Path(kwargs.get("output_dir") or (SHORTS_DIR / "output"))
        output_dir.mkdir(parents=True, exist_ok=True)
        script_path = output_dir / f"{ctx.draft_id}_v3_script.json"
        mp4_path = output_dir / f"{ctx.draft_id}_v3_final.mp4"

        script_payload = build_v3_script(
            {
                "draft_id": ctx.draft_id,
                "category": ctx.category,
                "vs_json": ctx.vs_json,
            }
        )
        script_path.write_text(json.dumps(script_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        render_info = render_v3_mp4(
            script_path=script_path,
            output_mp4=mp4_path,
            tts_engine=str(kwargs.get("tts_engine") or "edge"),
            assets_dir=kwargs.get("assets_dir"),
            tempo=float(kwargs.get("tempo") or 1.24),
        )

        if not kwargs.get("upload_youtube", True):
            return ChannelPublishResult(
                channel=self.channel_name,
                status="rendered_only",
                extra={"render": render_info, "script_path": str(script_path)},
            )

        privacy = str(kwargs.get("privacy") or "private")
        upload_info = upload_video(mp4_path=mp4_path, script_json_path=script_path, privacy=privacy)
        video_id = str(upload_info.get("video_id") or "")
        return ChannelPublishResult(
            channel=self.channel_name,
            status="published" if privacy == "public" else "uploaded_private",
            external_id=video_id,
            url=str(upload_info.get("shorts_url") or upload_info.get("studio_url") or ""),
            extra={
                "privacy": privacy,
                "studio_url": upload_info.get("studio_url", ""),
                "render": render_info,
            },
        )
