const CALLBACK_RE = /^(approve|reject|cancel):([A-Za-z0-9_-]{1,50})$/;
const STATE_KEY = "queue_state_v1";

// Daily 12 publish slots (KST): 9 daytime general + 3 overnight global
const GENERAL_SLOTS = ["07:30", "09:00", "11:00", "12:30", "14:30", "16:30", "18:00", "20:00", "22:00"];
const GLOBAL_SLOTS = ["00:30", "03:00", "05:30"];
const ALL_SLOTS = [
  ...GLOBAL_SLOTS.map((t) => ({ time: t, queue: "global" })),
  ...GENERAL_SLOTS.map((t) => ({ time: t, queue: "general" })),
].sort((a, b) => a.time.localeCompare(b.time));

const MAX_DRAFT_AGE_HOURS = 48;
const MIN_OPTOUT_MINUTES = 10;
const CLOUD_FALLBACK_COOLDOWN_MS = 90 * 60 * 1000;
const ANTI_STARVATION_MS = 24 * 60 * 60 * 1000;

const SLOT_RULES = {
  "07:30": { mode: "tier_then_score", order: ["major", "mid", "buzz"] },
  "09:00": { mode: "tier_then_score", order: ["major", "mid", "buzz"] },
  "11:00": { mode: "tier_then_score", order: ["mid", "major", "buzz"] },
  "12:30": { mode: "tier_then_score", order: ["buzz", "mid", "major"] },
  "14:30": { mode: "tier_then_score", order: ["mid", "buzz", "major"] },
  "16:30": { mode: "tier_then_score", order: ["buzz", "mid", "major"] },
  "18:00": { mode: "highest_score" },
  "20:00": { mode: "highest_score" },
  "22:00": { mode: "highest_score" },
  "00:30": { mode: "highest_score" },
  "03:00": { mode: "highest_score" },
  "05:30": { mode: "highest_score" },
};

function normalizeTier(item) {
  const t = String(item?.tier || "").trim().toLowerCase();
  if (t === "major" || t === "mid" || t === "buzz") return t;
  return item?.track === "buzz" ? "buzz" : "major";
}

function effectiveScore(item, nowMs) {
  const raw = Number(item?.priority_score);
  const base = Number.isFinite(raw) ? raw : 50;
  const ageMs = item?.enqueued_at ? Math.max(0, nowMs - Number(item.enqueued_at)) : 0;
  return base + (ageMs >= ANTI_STARVATION_MS ? 20 : 0);
}

export function pickDraftIndexForSlot(list, slotEntry, nowMs = Date.now()) {
  if (!Array.isArray(list) || list.length === 0) return -1;
  const minReadyAt = nowMs - MIN_OPTOUT_MINUTES * 60 * 1000;
  const readyIndices = [];
  for (let i = 0; i < list.length; i++) {
    const enq = Number(list[i]?.enqueued_at || 0);
    if (!enq || enq <= minReadyAt) readyIndices.push(i);
  }
  const pool = readyIndices.length > 0 ? readyIndices : list.map((_, i) => i);
  const rule = (slotEntry && SLOT_RULES[slotEntry.time]) || { mode: "highest_score" };

  if (rule.mode === "tier_then_score" && Array.isArray(rule.order)) {
    for (const wantedTier of rule.order) {
      const matched = pool.filter((idx) => normalizeTier(list[idx]) === wantedTier);
      if (matched.length > 0) {
        matched.sort((a, b) => {
          const scoreDiff = effectiveScore(list[b], nowMs) - effectiveScore(list[a], nowMs);
          if (Math.abs(scoreDiff) > 0.01) return scoreDiff;
          return Number(list[a]?.enqueued_at || 0) - Number(list[b]?.enqueued_at || 0);
        });
        return matched[0];
      }
    }
  }

  pool.sort((a, b) => {
    const scoreDiff = effectiveScore(list[b], nowMs) - effectiveScore(list[a], nowMs);
    if (Math.abs(scoreDiff) > 0.01) return scoreDiff;
    return Number(list[a]?.enqueued_at || 0) - Number(list[b]?.enqueued_at || 0);
  });
  return pool[0];
}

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

function getKstInfo(nowMs = Date.now()) {
  const kstMs = nowMs + 9 * 60 * 60 * 1000;
  const d = new Date(kstMs);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(d.getUTCDate()).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mi = String(d.getUTCMinutes()).padStart(2, "0");
  // Snap to :00 or :30 slot within ±5 minutes for Cron jitter safety
  const rawMin = d.getUTCMinutes();
  let slotMin = null;
  if (rawMin <= 5) slotMin = "00";
  else if (rawMin >= 25 && rawMin <= 35) slotMin = "30";
  const slotHHMM = slotMin !== null ? `${hh}:${slotMin}` : `${hh}:${mi}`;
  return {
    nowMs,
    dateTimeStr: `${yyyy}-${mm}-${dd} ${hh}:${mi}`,
    hhmm: `${hh}:${mi}`,
    slotHHMM,
  };
}

function findNextSlot(hhmm, startAfterMs = 0, nowMs = Date.now()) {
  if (startAfterMs && nowMs < startAfterMs - 5 * 60 * 1000) {
    const startKst = getKstInfo(startAfterMs);
    const matched = ALL_SLOTS.find((s) => s.time >= startKst.hhmm);
    const label = matched ? (matched.queue === "global" ? "글로벌" : "일반") : "일반";
    const slotTime = matched ? matched.time : startKst.hhmm;
    return `${startKst.dateTimeStr.slice(0, 10)} ${slotTime} KST (${label} · 시작 예약)`;
  }
  for (const s of ALL_SLOTS) {
    if (s.time > hhmm) return `${s.time} KST (${s.queue === "global" ? "글로벌" : "일반"})`;
  }
  const first = ALL_SLOTS[0];
  return `내일 ${first.time} KST (${first.queue === "global" ? "글로벌" : "일반"})`;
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

async function loadState(env) {
  if (!env.QUEUE_KV) {
    return {
      paused: false,
      start_after_ms: 0,
      last_cloud_fallback_ms: 0,
      general: [],
      global: [],
      dispatched: [],
      manual_requests: [],
    };
  }
  const raw = await env.QUEUE_KV.get(STATE_KEY, "json");
  if (!raw || typeof raw !== "object") {
    return {
      paused: false,
      start_after_ms: 0,
      last_cloud_fallback_ms: 0,
      general: [],
      global: [],
      dispatched: [],
      manual_requests: [],
    };
  }
  return {
    paused: Boolean(raw.paused),
    start_after_ms: Number(raw.start_after_ms || 0),
    last_cloud_fallback_ms: Number(raw.last_cloud_fallback_ms || 0),
    general: Array.isArray(raw.general) ? raw.general : [],
    global: Array.isArray(raw.global) ? raw.global : [],
    dispatched: Array.isArray(raw.dispatched) ? raw.dispatched : [],
    manual_requests: Array.isArray(raw.manual_requests) ? raw.manual_requests : [],
  };
}

async function saveState(env, state) {
  if (!env.QUEUE_KV) return;
  const trimmed = {
    paused: Boolean(state.paused),
    start_after_ms: Number(state.start_after_ms || 0),
    last_cloud_fallback_ms: Number(state.last_cloud_fallback_ms || 0),
    general: state.general.slice(-30),
    global: state.global.slice(-30),
    dispatched: state.dispatched.slice(-150),
    manual_requests: (state.manual_requests || []).slice(-20),
  };
  await env.QUEUE_KV.put(STATE_KEY, JSON.stringify(trimmed));
}

function pruneStale(items, nowMs) {
  const cutoff = nowMs - MAX_DRAFT_AGE_HOURS * 60 * 60 * 1000;
  return items.filter((item) => !item.enqueued_at || item.enqueued_at >= cutoff);
}

function removeDraftFromState(state, draftId) {
  const beforeGen = state.general.length;
  const beforeGlob = state.global.length;
  state.general = state.general.filter((x) => x.draft_id !== draftId);
  state.global = state.global.filter((x) => x.draft_id !== draftId);
  return state.general.length < beforeGen || state.global.length < beforeGlob;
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

async function triggerGithubManualTopic(env, topic) {
  const repo = env.GH_REPO || "bymerc/issue-balance-bot";
  return fetch(`https://api.github.com/repos/${repo}/actions/workflows/daily_vs_news.yml/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_PAT}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "issue-balance-telegram-webhook",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      ref: "main",
      inputs: { manual_topic: topic, auto_publish: "false" },
    }),
  });
}

async function triggerGithubCloudFallback(env, topicMode) {
  const repo = env.GH_REPO || "bymerc/issue-balance-bot";
  return fetch(`https://api.github.com/repos/${repo}/actions/workflows/daily_vs_news.yml/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_PAT}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "issue-balance-telegram-webhook",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      ref: "main",
      inputs: {
        manual_topic: "",
        auto_publish: "false",
        enqueue_mode: "true",
        topic_mode: topicMode === "global" ? "global" : "general",
      },
    }),
  });
}

function formatQueueMessage(state, hhmm, nowMs = Date.now()) {
  const statusLine = state.paused ? "⏸ 상태: 일시정지 (자동 발행 멈춤)" : "▶️ 상태: 자동 발행 활성 (하루 12건)";
  const tierLabel = { major: "대형", mid: "중형", buzz: "화제" };
  const genLines = state.general.length
    ? state.general
        .map((x, i) => {
          const t = normalizeTier(x);
          const sc = Number.isFinite(Number(x.priority_score)) ? Math.round(Number(x.priority_score)) : 50;
          return `  ${i + 1}. [${tierLabel[t]}|${sc}점] ${x.title || x.draft_id}`;
        })
        .join("\n")
    : "  (비어 있음)";
  const globLines = state.global.length
    ? state.global
        .map((x, i) => {
          const sc = Number.isFinite(Number(x.priority_score)) ? Math.round(Number(x.priority_score)) : 50;
          return `  ${i + 1}. [글로벌|${sc}점] ${x.title || x.draft_id}`;
        })
        .join("\n")
    : "  (비어 있음)";
  const manualList = state.manual_requests || [];
  const manualSection = manualList.length
    ? `\n\n🔎 Antigravity 생성 대기 중인 수동 주제 (${manualList.length}건)\n` +
      manualList.map((x, i) => `  ${i + 1}. ${x.topic}`).join("\n")
    : "";
  return (
    `📋 이슈밸 예약 큐 현황\n` +
    `${statusLine}\n` +
    `⏰ 다음 슬롯: ${findNextSlot(hhmm, state.start_after_ms, nowMs)}\n\n` +
    `📌 일과 일반 큐 (${state.general.length}/8)\n${genLines}\n\n` +
    `🌍 새벽 글로벌 큐 (${state.global.length}/3)\n${globLines}` +
    `${manualSection}\n\n` +
    `명령어: /큐 · /일시정지 · /재개 · /주제 <키워드>`
  );
}

async function handleTextCommand(env, msg, allowedId, nowMs) {
  const text = String(msg.text || "").trim();
  const chatId = msg.chat?.id ?? allowedId;
  if (!text.startsWith("/")) return;

  const [cmdRaw, ...rest] = text.split(/\s+/);
  const cmd = cmdRaw.split("@")[0].toLowerCase();
  const arg = rest.join(" ").trim();
  const kst = getKstInfo(nowMs);

  if (cmd === "/큐" || cmd === "/queue" || cmd === "/status") {
    const state = await loadState(env);
    state.general = pruneStale(state.general, nowMs);
    state.global = pruneStale(state.global, nowMs);
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: formatQueueMessage(state, kst.hhmm, nowMs),
    });
    return;
  }

  if (cmd === "/일시정지" || cmd === "/pause") {
    const state = await loadState(env);
    state.paused = true;
    await saveState(env, state);
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: "⏸ 예약 자동 발행을 일시정지했습니다. 대기 큐는 유지되며 /재개 입력 시 다시 시작됩니다.",
    });
    return;
  }

  if (cmd === "/재개" || cmd === "/resume") {
    const state = await loadState(env);
    state.paused = false;
    await saveState(env, state);
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: `▶️ 예약 자동 발행을 재개했습니다.\n다음 슬롯: ${findNextSlot(kst.hhmm, state.start_after_ms, nowMs)}`,
    });
    return;
  }

  if (cmd === "/주제" || cmd === "/topic") {
    if (!arg) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: "사용법: /주제 서울 토지거래허가구역 연장\n(글로벌 큐 지정: /주제 글로벌 미국 관세 정책)",
      });
      return;
    }
    let queueType = "general";
    let topicText = arg;
    if (arg.startsWith("글로벌 ")) {
      queueType = "global";
      topicText = arg.slice("글로벌 ".length).trim();
    }
    const state = await loadState(env);
    const reqId = `man_${nowMs}_${Math.random().toString(36).slice(2, 6)}`;
    state.manual_requests.push({
      id: reqId,
      topic: topicText,
      queue_type: queueType,
      requested_at: nowMs,
      requested_kst: kst.dateTimeStr,
    });
    await saveState(env, state);
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text:
        `🔎 수동 주제 요청 등록 완료 (Antigravity 상위 모델)\n` +
        `• 주제: ${topicText}\n` +
        `• 대상 큐: ${queueType === "global" ? "새벽 글로벌 큐" : "일과 일반 큐"}\n` +
        `⏱ 로컬 자동화가 활성화되어 있으면 최대 30분 내에 생성 시작 → 렌더링 후 미리보기가 도착합니다.`,
    });
    return;
  }

  if (cmd === "/도움" || cmd === "/help") {
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text:
        "🤖 이슈밸 리모컨 명령어\n" +
        "• /큐 : 예약 대기 목록 및 다음 발행 슬롯 확인\n" +
        "• /일시정지 : 정시 자동 발행 일시중지\n" +
        "• /재개 : 정시 자동 발행 재개\n" +
        "• /주제 <키워드> : 특정 이슈 초안 즉시 생성\n\n" +
        "발행 스케줄 (하루 12건 KST)\n" +
        "• 일과(일반 9건): 07:30 · 09:00 · 11:00 · 12:30 · 14:30 · 16:30 · 18:00 · 20:00 · 22:00\n" +
        "• 새벽(글로벌 3건): 00:30 · 03:00 · 05:30",
    });
  }
}

export async function runScheduledTick(env, nowMs = Date.now()) {
  const kst = getKstInfo(nowMs);
  const slotEntry = ALL_SLOTS.find((s) => s.time === kst.slotHHMM);

  const state = await loadState(env);
  const beforeGen = state.general.length;
  const beforeGlob = state.global.length;
  state.general = pruneStale(state.general, nowMs);
  state.global = pruneStale(state.global, nowMs);
  let stateDirty = state.general.length !== beforeGen || state.global.length !== beforeGlob;

  if (state.paused) {
    if (stateDirty) await saveState(env, state);
    return { triggered: false, reason: "paused" };
  }

  if (state.start_after_ms && nowMs < state.start_after_ms - 5 * 60 * 1000) {
    if (stateDirty) await saveState(env, state);
    return { triggered: false, reason: `before start_after (${getKstInfo(state.start_after_ms).dateTimeStr} KST)` };
  }

  let publishResult = { triggered: false, reason: `non-publish slot ${kst.slotHHMM}` };
  const chatId = String(env.ALLOWED_USER_ID || "").trim();

  if (slotEntry) {
    const queueKey = slotEntry.queue;
    const list = state[queueKey];
    if (!list.length) {
      publishResult = { triggered: false, reason: `${queueKey} queue empty at ${kst.slotHHMM}` };
    } else {
      // Slot-aware 3-tier + priority_score picker (with 24h anti-starvation boost)
      let pickIdx = pickDraftIndexForSlot(list, slotEntry, nowMs);
      if (pickIdx < 0) pickIdx = 0;

      const [chosen] = list.splice(pickIdx, 1);
      if (state.dispatched.includes(chosen.draft_id)) {
        stateDirty = true;
        publishResult = { triggered: false, reason: `already dispatched ${chosen.draft_id}` };
      } else {
        state.dispatched.push(chosen.draft_id);
        await saveState(env, state);
        stateDirty = false;

        const ghRes = await triggerGithubPublish(env, chosen.draft_id);
        if (!ghRes.ok) {
          // Roll back queue removal so transient GitHub API errors never lose a draft
          list.unshift(chosen);
          state.dispatched = state.dispatched.filter((id) => id !== chosen.draft_id);
          await saveState(env, state);
          if (chatId) {
            const errText = (await ghRes.text().catch(() => "")).slice(0, 250);
            await tgApi(env, "sendMessage", {
              chat_id: chatId,
              text: `⚠️ [${kst.slotHHMM} 자동발행 호출 실패 · 큐 복구 완료] HTTP ${ghRes.status}\n초안: ${chosen.draft_id}\n${errText}`,
            });
          }
          publishResult = { triggered: false, rolled_back: true, draft_id: chosen.draft_id, queue: queueKey, slot: kst.slotHHMM };
        } else {
          if (chatId) {
            const label = queueKey === "global" ? "글로벌" : "일반";
            const tLabel = { major: "대형", mid: "중형", buzz: "화제" }[normalizeTier(chosen)] || "일반";
            const sc = Number.isFinite(Number(chosen.priority_score)) ? Math.round(Number(chosen.priority_score)) : 50;
            await tgApi(env, "sendMessage", {
              chat_id: chatId,
              text: `⏰ [${kst.slotHHMM} ${label} 자동발행 시작]\n[${tLabel}|${sc}점] ${chosen.title || chosen.draft_id}\n남은 대기: 일반 ${state.general.length}건 · 글로벌 ${state.global.length}건`,
            });
          }
          publishResult = { triggered: true, draft_id: chosen.draft_id, queue: queueKey, slot: kst.slotHHMM };
        }
      }
    }
  }

  // MacBook-offline Cloud Auto-Fallback: if either queue hits 0, trigger GitHub Actions Gemini 2-Pass
  let cloudFallback = null;
  if (
    (state.general.length === 0 || state.global.length === 0) &&
    nowMs - (state.last_cloud_fallback_ms || 0) >= CLOUD_FALLBACK_COOLDOWN_MS
  ) {
    const fallbackQueue = state.general.length === 0 ? "general" : "global";
    const fbRes = await triggerGithubCloudFallback(env, fallbackQueue);
    if (fbRes.ok) {
      state.last_cloud_fallback_ms = nowMs;
      await saveState(env, state);
      stateDirty = false;
      cloudFallback = { triggered: true, queue: fallbackQueue };
      if (chatId) {
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text:
            `☁️ [클라우드 자동 보충 시작]\n` +
            `${fallbackQueue === "global" ? "글로벌" : "일반"} 큐가 0건이라 GitHub Actions(Gemini)에서 대체 초안을 생성·적재합니다.\n` +
            `(로컬 맥북이 꺼져 있어도 발행이 이어집니다)`,
        });
      }
    } else {
      cloudFallback = { triggered: false, queue: fallbackQueue, status: fbRes.status };
    }
  }

  if (stateDirty) {
    await saveState(env, state);
  }
  return cloudFallback ? { ...publishResult, cloud_fallback: cloudFallback } : publishResult;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const nowMs = Date.now();

    if (request.method === "GET" && url.pathname === "/health") {
      return new Response(JSON.stringify({ ok: true }), {
        headers: { "Content-Type": "application/json" },
      });
    }

    // Admin queue endpoints (used by GitHub Actions render_incoming & local Antigravity pre-gate)
    if (
      url.pathname === "/queue/status" ||
      url.pathname === "/queue/enqueue" ||
      url.pathname === "/queue/enqueue-batch" ||
      url.pathname === "/queue/ack-manual" ||
      url.pathname === "/queue/config"
    ) {
      const adminSecret = request.headers.get("X-Admin-Secret") || "";
      if (!env.TELEGRAM_WEBHOOK_SECRET || !timingSafeEqual(adminSecret, env.TELEGRAM_WEBHOOK_SECRET)) {
        return new Response("Forbidden", { status: 403 });
      }

      if (request.method === "GET" && url.pathname === "/queue/status") {
        const state = await loadState(env);
        const beforeGen = state.general.length;
        const beforeGlob = state.global.length;
        state.general = pruneStale(state.general, nowMs);
        state.global = pruneStale(state.global, nowMs);
        if (state.general.length !== beforeGen || state.global.length !== beforeGlob) {
          await saveState(env, state);
        }
        const kst = getKstInfo(nowMs);
        return new Response(
          JSON.stringify({
            paused: state.paused,
            start_after_ms: state.start_after_ms,
            start_after_kst: state.start_after_ms ? getKstInfo(state.start_after_ms).dateTimeStr : "",
            general_count: state.general.length,
            global_count: state.global.length,
            manual_count: state.manual_requests.length,
            general: state.general,
            global: state.global,
            manual_requests: state.manual_requests,
            now_kst: kst.dateTimeStr,
            next_slot_kst: findNextSlot(kst.hhmm, state.start_after_ms, nowMs),
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/config") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const state = await loadState(env);
        if (typeof body?.paused === "boolean") {
          state.paused = body.paused;
        }
        if (typeof body?.start_after_iso === "string") {
          if (!body.start_after_iso.trim()) {
            state.start_after_ms = 0;
          } else {
            const parsed = Date.parse(body.start_after_iso);
            if (Number.isNaN(parsed)) {
              return new Response("Invalid start_after_iso", { status: 400 });
            }
            state.start_after_ms = parsed;
          }
        }
        await saveState(env, state);
        const kst = getKstInfo(nowMs);
        return new Response(
          JSON.stringify({
            ok: true,
            paused: state.paused,
            start_after_ms: state.start_after_ms,
            start_after_kst: state.start_after_ms ? getKstInfo(state.start_after_ms).dateTimeStr : "",
            next_slot_kst: findNextSlot(kst.hhmm, state.start_after_ms, nowMs),
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/ack-manual") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const ids = new Set(Array.isArray(body?.ids) ? body.ids.map(String) : []);
        const state = await loadState(env);
        const before = state.manual_requests.length;
        state.manual_requests = state.manual_requests.filter((x) => !ids.has(String(x.id)));
        if (state.manual_requests.length !== before) {
          await saveState(env, state);
        }
        return new Response(
          JSON.stringify({ ok: true, removed: before - state.manual_requests.length, remaining: state.manual_requests.length }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/enqueue-batch") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const items = Array.isArray(body?.items) ? body.items : [];
        const state = await loadState(env);
        state.general = pruneStale(state.general, nowMs);
        state.global = pruneStale(state.global, nowMs);
        let added = 0;

        for (const item of items) {
          const draftId = String(item?.draft_id || "").trim();
          const queueType = item?.queue_type === "global" ? "global" : "general";
          if (!draftId || !/^[A-Za-z0-9_-]{1,50}$/.test(draftId)) continue;
          if (state.dispatched.includes(draftId)) continue;
          const exists =
            state.general.some((x) => x.draft_id === draftId) ||
            state.global.some((x) => x.draft_id === draftId);
          if (exists) continue;
          const resolvedTier = normalizeTier(item);
          const rawScore = Number(item?.priority_score);
          state[queueType].push({
            draft_id: draftId,
            title: String(item?.title || ""),
            category: String(item?.category || ""),
            issue_cluster: String(item?.issue_cluster || ""),
            track: resolvedTier === "buzz" ? "buzz" : "core",
            tier: resolvedTier,
            priority_score: Number.isFinite(rawScore) ? rawScore : 50,
            topic_tag: String(item?.topic_tag || ""),
            created_kst: String(item?.created_kst || getKstInfo(nowMs).dateTimeStr),
            enqueued_at: nowMs,
          });
          added += 1;
        }
        if (added > 0) {
          await saveState(env, state);
        }
        return new Response(
          JSON.stringify({
            ok: true,
            added,
            general_count: state.general.length,
            global_count: state.global.length,
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/enqueue") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const draftId = String(body?.draft_id || "").trim();
        const queueType = body?.queue_type === "global" ? "global" : "general";
        if (!draftId || !/^[A-Za-z0-9_-]{1,50}$/.test(draftId)) {
          return new Response("Invalid draft_id", { status: 400 });
        }
        const state = await loadState(env);
        state.general = pruneStale(state.general, nowMs);
        state.global = pruneStale(state.global, nowMs);

        if (!state.dispatched.includes(draftId)) {
          const exists =
            state.general.some((x) => x.draft_id === draftId) ||
            state.global.some((x) => x.draft_id === draftId);
          if (!exists) {
            const resolvedTier = normalizeTier(body);
            const rawScore = Number(body?.priority_score);
            state[queueType].push({
              draft_id: draftId,
              title: String(body?.title || ""),
              category: String(body?.category || ""),
              issue_cluster: String(body?.issue_cluster || ""),
              track: resolvedTier === "buzz" ? "buzz" : "core",
              tier: resolvedTier,
              priority_score: Number.isFinite(rawScore) ? rawScore : 50,
              topic_tag: String(body?.topic_tag || ""),
              created_kst: String(body?.created_kst || getKstInfo(nowMs).dateTimeStr),
              enqueued_at: nowMs,
            });
            await saveState(env, state);
          }
        }
        return new Response(
          JSON.stringify({
            ok: true,
            queue_type: queueType,
            general_count: state.general.length,
            global_count: state.global.length,
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("Method Not Allowed", { status: 405 });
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

    if (update.message && update.message.text) {
      await handleTextCommand(env, update.message, allowedId, nowMs);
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

    if (action === "cancel" || action === "reject") {
      const state = await loadState(env);
      const removed = removeDraftFromState(state, draftId);
      if (removed) await saveState(env, state);
      await clearButtons(env, chatId, messageId);
      await tgApi(env, "answerCallbackQuery", {
        callback_query_id: cb.id,
        text: removed ? "예약 큐에서 제외했습니다." : "이번 초안을 패스했습니다.",
      });
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: removed
          ? `🗑 초안(${draftId})을 예약 큐에서 뺐습니다. (자동 발행 취소)`
          : `🗑 초안(${draftId}) 발행을 취소했습니다.`,
      });
      return new Response("ok", { status: 200 });
    }

    if (action === "approve") {
      const state = await loadState(env);
      removeDraftFromState(state, draftId);
      if (!state.dispatched.includes(draftId)) {
        state.dispatched.push(draftId);
      }
      await saveState(env, state);

      await clearButtons(env, chatId, messageId);
      await tgApi(env, "answerCallbackQuery", {
        callback_query_id: cb.id,
        text: "승인 확인! 즉시 발행을 시작합니다.",
      });

      const ghRes = await triggerGithubPublish(env, draftId);
      if (ghRes.ok) {
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `🚀 승인 확인! 스레드(@issue.balance) 즉시 발행을 시작했습니다.\n(초안 ID: ${draftId}, 약 20~40초 소요)`,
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

  async scheduled(event, env, ctx) {
    ctx.waitUntil(runScheduledTick(env, event?.scheduledTime || Date.now()));
  },
};
