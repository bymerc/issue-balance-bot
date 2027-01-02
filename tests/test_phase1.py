"""Lightweight regression tests for Phase 1 operational hardening & multichannel adapters."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "shorts"))

from channels.base import ChannelPublishResult, DraftContext, record_channel_result  # noqa: E402
from insights_learner import compute_recent_external_reactions  # noqa: E402
from issue_selector import (  # noqa: E402
    pick_next_caption_style,
    validate_poll_fields,
    validate_threads_caption,
)
from select_shorts_topic import select_from_archive  # noqa: E402
from shorts_script import _split_korean_two_lines, build_v3_script  # noqa: E402


class Phase1Tests(unittest.TestCase):
    def test_caption_and_poll_validators(self) -> None:
        short_ok = (
            "최저임금 1만700원 시행, 월급 기준은 올랐지만 동네 가게는 인건비를 걱정한다. "
            "가계 소득 방어가 먼저일까, 일자리 유지가 먼저일까."
        )
        self.assertEqual(validate_threads_caption(short_ok, recent_captions=[]), [])
        too_long = "가" * 245
        self.assertTrue(any("너무 깁니다" in m for m in validate_threads_caption(too_long)))

        style = pick_next_caption_style(["A?", "B?"], recent_styles=["dilemma_choice", "stat_contrast"])
        self.assertNotEqual(style["id"], "cutoff_question")

        self.assertEqual(validate_poll_fields("최저임금 인상, 어느 걱정이 큰가요?", "생활비가 아직 빠듯", "가게 인건비 부담 큼"), [])
        self.assertTrue(validate_poll_fields("질문", "타당한 조치라고 생각한다", "반대"))

    def test_external_reactions_sum(self) -> None:
        rows = [
            {"age_hours": 10, "likes": 2, "replies": 1, "reposts": 0, "quotes": 0},
            {"age_hours": 20, "likes": 1, "replies": 0, "reposts": 1, "quotes": 0},
        ]
        total, avg = compute_recent_external_reactions(rows, window=7)
        self.assertEqual(total, 5)
        self.assertEqual(avg, 2.5)

    def test_channel_adapter_history_schema(self) -> None:
        sample = {
            "draft_id": "vsnews_test_01",
            "category": "경제·부동산",
            "vs_json": {"s1Title": "테스트 제목", "s1Fact": "테스트 팩트 요약입니다."},
            "image_urls": ["https://example.com/1.png", "https://example.com/2.png"],
        }
        ctx = DraftContext.from_meta(sample, user_note="운영자 메모")
        self.assertEqual(ctx.draft_id, "vsnews_test_01")
        self.assertEqual(ctx.user_note, "운영자 메모")
        entry = {"title": ctx.title, "threads_post_id": "123"}
        res = ChannelPublishResult(channel="threads", status="published", external_id="123", reply_id="456")
        record_channel_result(entry, res)
        self.assertEqual(entry["threads_post_id"], "123")
        self.assertEqual(entry["channels"]["threads"]["reply_id"], "456")

    def test_shorts_archive_selection_and_word_wrap(self) -> None:
        top, bot = _split_korean_two_lines("최저임금 1만700원, 월급과 폐업 걱정", max_first=12)
        self.assertNotIn("  ", top)
        self.assertTrue(len(top) > 0 and len(bot) > 0)

        arch = select_from_archive(top_n=2, lookback_hours=240)
        self.assertIn("candidates", arch)
        if arch["candidates"]:
            cand = arch["candidates"][0]
            meta = json.loads((ROOT / cand["draft_path"]).read_text(encoding="utf-8"))
            script = build_v3_script(meta)
            self.assertEqual(script["version"], "v3")
            self.assertTrue(script["beats"][-1]["narration"].endswith("여러분은 어떻게 생각하시나요?"))


if __name__ == "__main__":
    unittest.main()
