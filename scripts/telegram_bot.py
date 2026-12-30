"""Telegram preview & 1-tap inline-button approval helper."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Load local .env values without overriding already-set environment variables."""
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


_load_dotenv()


def _get_allowed_user_id() -> str:
    _load_dotenv()
    return os.getenv("ALLOWED_USER_ID", "").strip()


def _extract_sender_id(update: dict[str, Any]) -> str | None:
    """Extract sender's from.id from any incoming Telegram update."""
    for key in (
        "callback_query",
        "message",
        "edited_message",
        "channel_post",
        "edited_channel_post",
        "inline_query",
        "chosen_inline_result",
        "my_chat_member",
        "chat_member",
        "chat_join_request",
    ):
        payload = update.get(key)
        if isinstance(payload, dict):
            sender = payload.get("from")
            if isinstance(sender, dict) and sender.get("id") is not None:
                return str(sender["id"])
    return None


def is_allowed_user(update: dict[str, Any]) -> bool:
    """Return True strictly if the sender's from.id matches ALLOWED_USER_ID."""
    allowed_id = _get_allowed_user_id()
    if not allowed_id:
        return False
    sender_id = _extract_sender_id(update)
    return sender_id is not None and sender_id == allowed_id


def _handle_update(
    upd: dict[str, Any],
    chat_id: str,
    cb_token: str,
    prompt_msg_id: int | None,
) -> str | None:
    """Handle an incoming update. Silently ignore any non-whitelisted sender immediately."""
    if not is_allowed_user(upd):
        return None

    cb = upd.get("callback_query")
    if cb:
        from_chat = str(cb.get("message", {}).get("chat", {}).get("id", ""))
        if from_chat != str(chat_id):
            return None
        data = cb.get("data", "")
        cb_id = cb["id"]
        if data == f"approve:{cb_token}":
            requests.post(
                _api("answerCallbackQuery"),
                data={"callback_query_id": cb_id, "text": "승인 확인! 발행을 시작합니다."},
                timeout=15,
            )
            _clear_buttons(chat_id, prompt_msg_id)
            return "approved"
        if data == f"reject:{cb_token}":
            requests.post(
                _api("answerCallbackQuery"),
                data={"callback_query_id": cb_id, "text": "이번 초안을 패스했습니다."},
                timeout=15,
            )
            _clear_buttons(chat_id, prompt_msg_id)
            return "rejected"
        requests.post(_api("answerCallbackQuery"), data={"callback_query_id": cb_id}, timeout=15)
        return None

    msg = upd.get("message")
    if msg and str(msg.get("chat", {}).get("id", "")) == str(chat_id):
        txt = (msg.get("text") or "").strip()
        if txt in ("승인", "/ok", "발행"):
            _clear_buttons(chat_id, prompt_msg_id)
            return "approved"
        if txt in ("취소", "패스", "/cancel"):
            _clear_buttons(chat_id, prompt_msg_id)
            return "rejected"
    return None


def _api(method: str) -> str:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    return f"https://api.telegram.org/bot{token}/{method}"


def _post_with_retry(
    method: str,
    data: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
    timeout: int = 30,
    attempts: int = 4,
) -> requests.Response:
    """POST to Telegram Bot API with retry/backoff for transient TLS/connection resets."""
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(
                _api(method),
                data=data,
                files=files,
                timeout=timeout,
            )
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < attempts:
                wait_sec = 2 * attempt
                print(f"[Telegram] {method} HTTP {resp.status_code} (attempt {attempt}/{attempts}), retrying in {wait_sec}s...")
                time.sleep(wait_sec)
                continue
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < attempts:
                wait_sec = 2 * attempt
                print(f"[Telegram] {method} {type(exc).__name__} (attempt {attempt}/{attempts}), retrying in {wait_sec}s...")
                time.sleep(wait_sec)
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError(f"Telegram {method} failed unexpectedly")


def _safe_callback_token(draft_id: str) -> str:
    """Return an ASCII token guaranteed to keep callback_data well under Telegram's 64-byte limit."""
    ascii_only = "".join(ch for ch in draft_id if ch.isascii() and (ch.isalnum() or ch in ("_", "-")))
    if ascii_only and len(ascii_only) <= 40:
        return ascii_only
    return hashlib.sha1(draft_id.encode("utf-8")).hexdigest()[:16]


def send_text(text: str, reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": os.environ["TELEGRAM_CHAT_ID"],
        "text": text,
    }
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    r = _post_with_retry("sendMessage", data=payload, timeout=30)
    return r.json()


def send_error_alert(stage: str, error: Exception) -> None:
    """Best-effort error alert to Telegram when the pipeline fails."""
    if not os.getenv("TELEGRAM_BOT_TOKEN") or not os.getenv("TELEGRAM_CHAT_ID"):
        return
    try:
        send_text(f"⚠️ 이슈밸 자동화 오류 [{stage}]\n{type(error).__name__}: {str(error)[:600]}")
    except Exception:
        pass


def _clear_buttons(chat_id: str, message_id: int | None) -> None:
    if not message_id:
        return
    try:
        requests.post(
            _api("editMessageReplyMarkup"),
            data={
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": json.dumps({"inline_keyboard": []}),
            },
            timeout=15,
        )
    except Exception:
        pass


def send_preview_only(
    png_paths: list[Path],
    caption: str,
    topic_tag: str,
    draft_id: str,
) -> dict[str, Any]:
    """Send 3-slide preview and inline approve/reject buttons without blocking (for webhook mode)."""
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    cb_token = _safe_callback_token(draft_id)

    media = []
    files = {}
    for idx, path in enumerate(png_paths):
        attach_key = f"slide{idx}"
        item: dict[str, Any] = {"type": "photo", "media": f"attach://{attach_key}"}
        if idx == 0:
            item["caption"] = f"[VS 뉴스 초안 미리보기] 태그: #{topic_tag}"
        media.append(item)
        files[attach_key] = (path.name, path.read_bytes(), "image/png")

    _post_with_retry(
        "sendMediaGroup",
        data={"chat_id": chat_id, "media": json.dumps(media, ensure_ascii=False)},
        files=files,
        timeout=60,
    )

    prompt_text = (
        f"📌 스레드 본문 미리보기 (주제 태그: #{topic_tag})\n\n"
        f"{caption}\n\n"
        f"⏱ 시간 제한 없이 원하실 때 아래 버튼을 눌러 주세요."
    )
    keyboard = {
        "inline_keyboard": [[
            {"text": "✅ 지금 스레드 발행", "callback_data": f"approve:{cb_token}"},
            {"text": "❌ 이번 초안 패스", "callback_data": f"reject:{cb_token}"},
        ]]
    }
    return send_text(prompt_text, reply_markup=keyboard)


def send_queued_preview(
    png_paths: list[Path],
    caption: str,
    topic_tag: str,
    draft_id: str,
    queue_type: str = "general",
    queue_count: int = 1,
) -> dict[str, Any]:
    """Send Opt-out monitoring preview for a draft already enqueued for scheduled auto-publish."""
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    cb_token = _safe_callback_token(draft_id)
    q_label = "새벽 글로벌 큐 (00:30·03:00·05:30)" if queue_type == "global" else "일과 일반 큐 (07:30~22:00 · 9슬롯)"

    media = []
    files = {}
    for idx, path in enumerate(png_paths):
        attach_key = f"slide{idx}"
        item: dict[str, Any] = {"type": "photo", "media": f"attach://{attach_key}"}
        if idx == 0:
            item["caption"] = f"[예약 큐 등록 완료 · {q_label}] #{topic_tag}"
        media.append(item)
        files[attach_key] = (path.name, path.read_bytes(), "image/png")

    _post_with_retry(
        "sendMediaGroup",
        data={"chat_id": chat_id, "media": json.dumps(media, ensure_ascii=False)},
        files=files,
        timeout=60,
    )

    prompt_text = (
        f"🗂 자동발행 예약 큐 등록 완료 (#{topic_tag})\n"
        f"• 대상 큐: {q_label} (현재 대기 {queue_count}건)\n"
        f"• 초안 ID: {draft_id}\n\n"
        f"{caption}\n\n"
        f"👉 별도 조작 없으면 다음 슬롯에 자동 발행됩니다. (취소하려면 아래 '큐에서 빼기' 클릭)"
    )
    keyboard = {
        "inline_keyboard": [[
            {"text": "🗑 큐에서 빼기", "callback_data": f"cancel:{cb_token}"},
            {"text": "⚡ 지금 즉시 발행", "callback_data": f"approve:{cb_token}"},
        ]]
    }
    return send_text(prompt_text, reply_markup=keyboard)


def send_preview_and_wait_approval(
    png_paths: list[Path],
    caption: str,
    topic_tag: str,
    draft_id: str,
    wait_minutes: int = 60,
) -> str:
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    cb_token = _safe_callback_token(draft_id)

    offset = 0
    try:
        init_updates = requests.get(_api("getUpdates"), params={"timeout": 1}, timeout=15).json()
        if init_updates.get("result"):
            offset = init_updates["result"][-1]["update_id"] + 1
    except Exception:
        offset = 0

    media = []
    files = {}
    for idx, path in enumerate(png_paths):
        attach_key = f"slide{idx}"
        item: dict[str, Any] = {"type": "photo", "media": f"attach://{attach_key}"}
        if idx == 0:
            item["caption"] = f"[VS 뉴스 초안 미리보기] 태그: #{topic_tag}"
        media.append(item)
        files[attach_key] = (path.name, path.read_bytes(), "image/png")

    _post_with_retry(
        "sendMediaGroup",
        data={"chat_id": chat_id, "media": json.dumps(media, ensure_ascii=False)},
        files=files,
        timeout=60,
    )

    prompt_text = (
        f"📌 스레드 본문 미리보기 (주제 태그: #{topic_tag})\n\n"
        f"{caption}\n\n"
        f"⏱ {wait_minutes}분 안에 아래 버튼을 눌러 주세요. "
        f"(시간 초과 시 초안은 GitHub에 보관되며 나중에 수동 발행할 수 있습니다.)"
    )
    keyboard = {
        "inline_keyboard": [[
            {"text": "✅ 지금 스레드 발행", "callback_data": f"approve:{cb_token}"},
            {"text": "❌ 이번 초안 패스", "callback_data": f"reject:{cb_token}"},
        ]]
    }
    sent = send_text(prompt_text, reply_markup=keyboard)
    prompt_msg_id = sent.get("result", {}).get("message_id")

    deadline = time.time() + wait_minutes * 60
    while time.time() < deadline:
        try:
            resp = requests.get(
                _api("getUpdates"),
                params={"offset": offset, "timeout": 20},
                timeout=30,
            ).json()
        except requests.RequestException:
            time.sleep(3)
            continue

        for upd in resp.get("result", []):
            offset = upd["update_id"] + 1
            decision = _handle_update(upd, chat_id, cb_token, prompt_msg_id)
            if decision in ("approved", "rejected"):
                return decision
        time.sleep(2)

    _clear_buttons(chat_id, prompt_msg_id)
    send_text(
        f"⌛ {wait_minutes}분 대기 시간이 지나 자동 발행을 보류했습니다. "
        "나중에 발행하려면 GitHub Actions → 'Publish Latest VS News Draft'를 실행하세요."
    )
    return "timeout"
