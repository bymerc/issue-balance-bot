"""Base contract for Issue Balance multichannel publishing adapters.

Every channel (Threads, YouTube Shorts, and future Instagram / X) consumes a
`DraftContext` derived from the single `vs_json` hub and returns a normalized
`ChannelPublishResult` recorded under `posted_history.json -> channels.<name>`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

KST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class DraftContext:
    """Immutable view of an archived VS News draft shared across all channels."""

    draft_id: str
    title: str
    category: str
    issue_cluster: str
    topic_tag: str
    tier: str
    track: str
    caption: str
    image_urls: list[str]
    vs_json: dict[str, Any]
    user_note: str = ""
    priority_score: float | None = None
    caption_style: str = ""

    @classmethod
    def from_meta(cls, meta: dict[str, Any], user_note: str = "") -> "DraftContext":
        vs_json = dict(meta.get("vs_json") or {})
        title = str(vs_json.get("s1Title") or meta.get("title") or "").strip()
        raw_tier = str(meta.get("tier") or vs_json.get("tier") or "").strip().lower()
        track = str(meta.get("track") or vs_json.get("track") or "core").strip().lower()
        resolved_tier = raw_tier if raw_tier in ("major", "mid", "buzz") else ("buzz" if track == "buzz" else "major")
        resolved_track = "buzz" if resolved_tier == "buzz" else "core"
        raw_score = meta.get("priority_score")
        score = round(float(raw_score), 1) if raw_score is not None else None
        base_caption = str(meta.get("caption") or vs_json.get("threadsCaption") or "").strip()
        return cls(
            draft_id=str(meta.get("draft_id") or vs_json.get("draftId") or "").strip(),
            title=title,
            category=str(meta.get("category") or vs_json.get("category") or "").strip(),
            issue_cluster=str(meta.get("issue_cluster") or vs_json.get("issueCluster") or "").strip(),
            topic_tag=str(meta.get("topic_tag") or vs_json.get("threadsTopicTag") or "사회").strip(),
            tier=resolved_tier,
            track=resolved_track,
            caption=base_caption,
            image_urls=[str(u) for u in (meta.get("image_urls") or [])],
            vs_json=vs_json,
            user_note=str(user_note or "").strip(),
            priority_score=score,
            caption_style=str(meta.get("caption_style") or vs_json.get("captionStyle") or "").strip(),
        )


@dataclass
class ChannelPublishResult:
    """Normalized publishing result across Threads, YouTube Shorts, Instagram, and X."""

    channel: str
    status: str  # "published" | "uploaded_private" | "skipped" | "failed"
    external_id: str = ""
    url: str = ""
    reply_id: str = ""
    published_kst: str = field(default_factory=lambda: datetime.now(KST).strftime("%Y-%m-%d %H:%M"))
    extra: dict[str, Any] = field(default_factory=dict)

    def to_history_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "published_kst": self.published_kst,
        }
        if self.external_id:
            payload["external_id"] = self.external_id
        if self.url:
            payload["url"] = self.url
        if self.reply_id:
            payload["reply_id"] = self.reply_id
        if self.extra:
            payload.update(self.extra)
        return payload


def record_channel_result(history_entry: dict[str, Any], result: ChannelPublishResult) -> dict[str, Any]:
    """Attach channel-specific outcome under `entry['channels'][channel]` without breaking legacy keys."""
    channels = history_entry.setdefault("channels", {})
    if isinstance(channels, dict):
        channels[result.channel] = result.to_history_dict()
    return history_entry


class ChannelAdapter(ABC):
    """Abstract adapter interface so future Instagram / X channels plug in cleanly."""

    channel_name: str

    @abstractmethod
    def publish(self, ctx: DraftContext, **kwargs: Any) -> ChannelPublishResult:
        """Render/upload `ctx` to this channel and return a normalized result."""
