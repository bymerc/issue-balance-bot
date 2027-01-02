"""Threads (@issue.balance) adapter wrapping threads_api carousel + poll reply publishing."""
from __future__ import annotations

from typing import Any

from channels.base import ChannelAdapter, ChannelPublishResult, DraftContext
from threads_api import build_slide_alt_texts, publish_carousel, publish_poll_reply


class ThreadsAdapter(ChannelAdapter):
    channel_name = "threads"

    def publish(self, ctx: DraftContext, **kwargs: Any) -> ChannelPublishResult:
        final_caption = (
            f"{ctx.user_note}\n\n{ctx.caption}".strip()[:490]
            if ctx.user_note
            else ctx.caption[:490]
        )
        pub_res = publish_carousel(
            image_urls=ctx.image_urls,
            caption=final_caption,
            topic_tag=ctx.topic_tag or "뉴스",
            alt_texts=build_slide_alt_texts(ctx.vs_json),
        )
        post_id = str(pub_res.get("id") or "")

        poll_reply_id = ""
        if post_id and kwargs.get("attach_poll", True):
            try:
                poll_q = str(ctx.vs_json.get("pollQuestion") or f"{ctx.title}, 어느 쪽에 더 가까우신가요?").strip()
                opt_a = str(ctx.vs_json.get("pollOptionA") or "찬성 측에 공감").strip()[:25]
                opt_b = str(ctx.vs_json.get("pollOptionB") or "반대 측에 공감").strip()[:25]
                poll_res = publish_poll_reply(post_id, poll_q, opt_a, opt_b)
                poll_reply_id = str(poll_res.get("id") or "")
            except Exception as poll_exc:
                print(f"[ThreadsAdapter] Poll reply skipped for {post_id}: {poll_exc}")

        return ChannelPublishResult(
            channel=self.channel_name,
            status="published",
            external_id=post_id,
            url="https://www.threads.com/@issue.balance",
            reply_id=poll_reply_id,
            extra={
                "topic_tag": ctx.topic_tag,
                "caption": final_caption[:360],
            },
        )
