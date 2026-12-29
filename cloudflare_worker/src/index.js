const CALLBACK_RE = /^(approve|reject):([A-Za-z0-9_-]{1,50})$/;

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  if (ab.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < ab.length; i++) {
    diff |= ab[i] ^ bb[i];
  }
  return diff === 0;
}

function extractSenderId(update) {
  const keys = [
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
  ];
  for (const key of keys) {
    const payload = update?.[key];
    if (payload && typeof payload === "object" && payload.from && payload.from.id != null) {
      return String(payload.from.id);
    }
  }
  return null;
}

async function tgApi(env, method, body) {
  const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json().catch(() => ({}));
}

async function clearButtons(env, chatId, messageId) {
  if (!chatId || !messageId) return;
  await tgApi(env, "editMessageReplyMarkup", {
    chat_id: chatId,
    message_id: messageId,
    reply_markup: { inline_keyboard: [] },
  }).catch(() => {});
}

async function triggerGithubPublish(env, draftId) {
  const repo = env.GH_REPO || "bymerc/issue-balance-bot";
  return fetch(`https://api.github.com/repos/${repo}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_PAT}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "issue-balance-telegram-webhook",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      event_type: "approve_draft",
      client_payload: { draft_id: draftId },
    }),
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") {
      return new Response(JSON.stringify({ ok: true }), {
        headers: { "Content-Type": "application/json" },
      });
    }

    if (request.method !== "POST" || (url.pathname !== "/webhook" && url.pathname !== "/")) {
      return new Response("Not Found", { status: 404 });
    }

    // Verify Telegram webhook secret token header
    const secretHeader = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
    if (!env.TELEGRAM_WEBHOOK_SECRET || !timingSafeEqual(secretHeader, env.TELEGRAM_WEBHOOK_SECRET)) {
      return new Response("Forbidden", { status: 403 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("Bad Request", { status: 400 });
    }

    // Strict private whitelist check FIRST: silently ignore any unauthorized sender with zero Telegram replies
    const allowedId = String(env.ALLOWED_USER_ID || "").trim();
    const senderId = extractSenderId(update);
    if (!allowedId || !senderId || senderId !== allowedId) {
      return new Response("ok", { status: 200 });
    }

    const cb = update.callback_query;
    if (!cb) {
      return new Response("ok", { status: 200 });
    }

    const data = String(cb.data || "");
    const match = CALLBACK_RE.exec(data);
    if (!match) {
      await tgApi(env, "answerCallbackQuery", { callback_query_id: cb.id });
      return new Response("ok", { status: 200 });
    }

    const [, action, draftId] = match;
    const chatId = cb.message?.chat?.id ?? allowedId;
    const messageId = cb.message?.message_id;

    if (action === "reject") {
      await clearButtons(env, chatId, messageId);
      await tgApi(env, "answerCallbackQuery", {
        callback_query_id: cb.id,
        text: "이번 초안을 패스했습니다.",
      });
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `🗑 초안(${draftId}) 발행을 취소했습니다.`,
      });
      return new Response("ok", { status: 200 });
    }

    if (action === "approve") {
      await clearButtons(env, chatId, messageId);
      await tgApi(env, "answerCallbackQuery", {
        callback_query_id: cb.id,
        text: "승인 확인! 발행을 시작합니다.",
      });

      const ghRes = await triggerGithubPublish(env, draftId);
      if (ghRes.ok) {
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `🚀 승인 확인! 스레드(@issue.balance) 발행을 시작했습니다.\n(초안 ID: ${draftId}, 약 20~40초 소요)`,
        });
      } else {
        const errText = (await ghRes.text().catch(() => "")).slice(0, 300);
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `⚠️ 발행 워크플로우 호출 실패 (HTTP ${ghRes.status})\n${errText}`,
        });
      }
      return new Response("ok", { status: 200 });
    }

    return new Response("ok", { status: 200 });
  },
};
