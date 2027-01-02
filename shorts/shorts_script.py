"""Convert VS News vs_json or dilemma_bank item into a v3 high-tempo 5-beat Shorts JSON.

v3 Format Specs (25~30s target @ 1.24x pace):
- 5 beats: hook (host) -> fact (host) -> side_a (voice A) -> side_b (voice B) -> cta (host)
- Clean, non-begging closing: "여러분은 어떻게 생각하시나요?" (no comment begging)
- Includes 2~4 word kinetic caption chunks + gold keyword highlights + keyword insert card tags
- Supports `--mode pro-prompt` for local Antigravity Ultra (--model=pro) at 0 won
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _strip_quotes(text: str) -> str:
    return _clean(text).strip("“”\"'‘’")


def _truncate_word_safe(text: str, max_len: int) -> str:
    cleaned = _clean(text)
    if len(cleaned) <= max_len:
        return cleaned
    words = cleaned.split()
    acc: list[str] = []
    for w in words:
        cand = " ".join(acc + [w])
        if len(cand) <= max_len - 1:
            acc.append(w)
        else:
            break
    if acc:
        return " ".join(acc).rstrip(",.;:") + "…"
    return cleaned[: max(1, max_len - 1)] + "…"


def _split_korean_two_lines(text: str, max_first: int = 12) -> tuple[str, str]:
    """Split a Korean headline cleanly on word boundaries without slicing syllables."""
    cleaned = _clean(text)
    if not cleaned:
        return "", ""
    words = cleaned.split()
    if len(words) == 1:
        return (cleaned, "") if len(cleaned) <= max_first + 4 else (cleaned[:max_first], cleaned[max_first:])
    if len(cleaned) <= max_first:
        return cleaned, ""
    line1_words: list[str] = []
    best_split = 1
    best_diff = 999
    target = len(cleaned) / 2.0
    for idx in range(1, len(words)):
        left = " ".join(words[:idx])
        right = " ".join(words[idx:])
        diff = abs(len(left) - target)
        if len(left) <= max_first + 2 and diff < best_diff:
            best_diff = diff
            best_split = idx
    line1_words = words[:best_split]
    line2_words = words[best_split:]
    return " ".join(line1_words), " ".join(line2_words)


def _chunk_caption(text: str, highlight: str = "") -> list[list[str]]:
    """Split a Korean sentence into punchy 2~4 word caption chunks [line, highlight]."""
    words = _clean(text).split()
    chunks: list[list[str]] = []
    cur: list[str] = []
    for w in words:
        cur.append(w)
        joined = " ".join(cur)
        if len(cur) >= 3 or len(joined) >= 13 or w.endswith((".", "?", "!", ",")):
            hi = highlight if (highlight and highlight in joined) else cur[-1].strip(".,?!")
            chunks.append([joined.rstrip("."), hi])
            cur = []
    if cur:
        joined = " ".join(cur)
        hi = highlight if (highlight and highlight in joined) else cur[-1].strip(".,?!")
        chunks.append([joined.rstrip("."), hi])
    return chunks[:4] or [[_clean(text), ""]]


def build_v3_script(draft: dict[str, Any]) -> dict[str, Any]:
    vs = draft.get("vs_json", draft)
    draft_id = draft.get("draft_id") or vs.get("draftId") or draft.get("dilemma_id") or "shorts_v3"
    category = draft.get("category") or vs.get("category") or "일상·돈"
    title = _clean(vs.get("s1Title") or draft.get("topic") or draft.get("title") or "")
    fact = _clean(vs.get("s1Fact") or draft.get("summary") or "")

    left_label = _clean(vs.get("s1LeftLabel", "1번 · 찬성"))
    right_label = _clean(vs.get("s1RightLabel", "2번 · 반대"))
    left_quote = _strip_quotes(vs.get("s1LeftQuote", ""))
    right_quote = _strip_quotes(vs.get("s1RightQuote", ""))
    t1_left = _clean(vs.get("s2T1LeftText", ""))
    t1_right = _clean(vs.get("s2T1RightText", ""))
    t2_left = _clean(vs.get("s2T2LeftText", ""))
    t2_right = _clean(vs.get("s2T2RightText", ""))

    opt_a = _clean(vs.get("pollOptionA") or f"{left_label}에 공감")
    opt_b = _clean(vs.get("pollOptionB") or f"{right_label}에 공감")

    # Compact high-tempo narrations (~200~260 chars total -> ~26~30s at 1.24x)
    hook_nar = title if title.endswith("?") else f"{title}, 여러분의 선택은?"
    fact_nar = fact
    side_a_nar = f"{left_label}. {left_quote} {t1_left}."
    side_b_nar = f"반면 {right_label}. {right_quote} {t1_right}."
    cta_nar = f"{opt_a}, 아니면 {opt_b}. 여러분은 어떻게 생각하시나요?"

    for bad, good in [("됨.", "됐다는 입장입니다."), ("함.", "한다는 지적입니다."), ("임.", "이라는 주장입니다."), (".. ", ". ")]:
        side_a_nar = side_a_nar.replace(bad, good)
        side_b_nar = side_b_nar.replace(bad, good)

    # Extract big highlight number if present for Fact count-up
    m_num = re.search(r"(\d[\d,.]*\s*(?:조|억|만\s*원|원|%|년|명))", f"{title} {fact}")
    hero_stat = m_num.group(1) if m_num else "핵심 팩트"
    head_top, head_bottom = _split_korean_two_lines(title, max_first=12)

    beats = [
        {
            "id": "hook",
            "speaker": "host",
            "bg_key": "hook",
            "zoom_in": True,
            "badge": f"HOT · {category}",
            "headline_top": head_top,
            "headline_bottom": head_bottom or "당신의 선택은?",
            "sub_pill": f"{left_label}  VS  {right_label}",
            "insert_tag": f"KEYWORD · {category}",
            "insert_query": title,
            "narration": hook_nar,
            "chunks": _chunk_caption(hook_nar),
        },
        {
            "id": "fact",
            "speaker": "host",
            "bg_key": "fact",
            "zoom_in": True,
            "stat_label": "지금 핵심 쟁점",
            "stat_value": hero_stat,
            "fact_quote": _truncate_word_safe(fact, 34),
            "narration": fact_nar,
            "chunks": _chunk_caption(fact_nar, hero_stat),
        },
        {
            "id": "side_a",
            "speaker": "side_a",
            "bg_key": "versus",
            "zoom_in": True,
            "label": left_label,
            "quote": f"“{left_quote}”",
            "bullets": [p for p in [t1_left, t2_left] if p][:2],
            "insert_tag": f"KEYWORD · {left_label}",
            "insert_query": left_quote,
            "narration": side_a_nar,
            "chunks": _chunk_caption(side_a_nar),
        },
        {
            "id": "side_b",
            "speaker": "side_b",
            "bg_key": "versus",
            "zoom_in": False,
            "label": right_label,
            "quote": f"“{right_quote}”",
            "bullets": [p for p in [t1_right, t2_right] if p][:2],
            "insert_tag": f"KEYWORD · {right_label}",
            "insert_query": right_quote,
            "narration": side_b_nar,
            "chunks": _chunk_caption(side_b_nar),
        },
        {
            "id": "cta",
            "speaker": "host",
            "bg_key": "hook",
            "zoom_in": False,
            "heading_top": "여러분은 어떻게",
            "heading_bottom": "생각하시나요?",
            "options": [
                ["1번", opt_a],
                ["2번", opt_b],
            ],
            "narration": cta_nar,
            "chunks": _chunk_caption(cta_nar, "어떻게"),
        },
    ]

    yt_title = title if len(title) <= 34 else title[:33].rstrip() + "…"
    sources = vs.get("sourceUrls") or []
    src_block = "\n".join(f"- {u}" for u in sources[:4]) if sources else "- 이슈밸 팩트체크 기반"
    yt_desc = (
        f"[이슈밸 VS] {title}\n\n"
        f"{fact}\n\n"
        f"1번 · {left_label}: {left_quote}\n"
        f"2번 · {right_label}: {right_quote}\n\n"
        f"여러분은 어떻게 생각하시나요?\n\n"
        f"Threads: https://www.threads.com/@issue.balance\n"
        f"참고:\n{src_block}\n\n"
        f"#Shorts #이슈밸 #딜레마 #{category.replace('·', ' #')}"
    )

    return {
        "version": "v3",
        "draft_id": draft_id,
        "category": category,
        "topic": title,
        "left_gauge_label": left_label[:14],
        "right_gauge_label": right_label[:14],
        "beats": beats,
        "youtube": {
            "title": f"{yt_title} #Shorts" if len(yt_title) <= 32 else yt_title,
            "description": yt_desc,
            "tags": ["이슈밸", "딜레마", "시사", "일상", "직장인", category, "Shorts"],
            "category_id": "25",
            "made_for_kids": False,
            "default_privacy": "private",
        },
    }


def build_antigravity_pro_prompt(draft: dict[str, Any]) -> str:
    """Emit prompt for local Antigravity Ultra (--model=pro) to craft a viral 27s v3 script."""
    base = build_v3_script(draft)
    return (
        "아래 `v3 shorts_script.json` 초안을 유튜브 쇼츠에서 1.5초 안에 시선을 잡는 "
        "고속(26~29초) 일상·돈·직장·사회 딜레마 대본으로 다듬어 JSON으로 반환해줘.\n"
        "- 절대 규칙 1: 마지막 엔딩은 반드시 '여러분은 어떻게 생각하시나요?'로 깔끔하게 끝낼 것 (댓글 구걸 금지).\n"
        "- 절대 규칙 2: 원문에 없는 허위 사실·수치 추가 금지. 1번/2번 분량 편차 ±15% 이내.\n"
        "- 호흡 규칙: 5개 beat 합계 narration 210~280자, 각 beat `chunks`는 2~4단어씩 3~4개([문구, 강조키워드]).\n"
        "- 인서트 규칙: 각 `insert_tag`는 짧은 핵심 키워드(예: 'KEYWORD · 5만 원 송금')로 작성.\n\n"
        + json.dumps(base, ensure_ascii=False, indent=2)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate v3 high-tempo YouTube Shorts script JSON")
    parser.add_argument("input_json", type=Path)
    parser.add_argument("-o", "--output", type=Path, default=None)
    parser.add_argument("--mode", choices=["deterministic", "pro-prompt"], default="deterministic")
    args = parser.parse_args()

    draft = json.loads(args.input_json.read_text(encoding="utf-8"))
    if args.mode == "pro-prompt":
        print(build_antigravity_pro_prompt(draft))
        return

    script = build_v3_script(draft)
    out_path = args.output or args.input_json.with_name(f"{script['draft_id']}_v3_script.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved v3 Shorts script -> {out_path}")


if __name__ == "__main__":
    main()
