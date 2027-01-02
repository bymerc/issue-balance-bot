"""Multichannel adapter layer built on the single `vs_json` hub (Phase 1: Threads + YouTube Shorts)."""
from .base import ChannelAdapter, ChannelPublishResult, DraftContext, record_channel_result

__all__ = [
    "ChannelAdapter",
    "ChannelPublishResult",
    "DraftContext",
    "record_channel_result",
]
