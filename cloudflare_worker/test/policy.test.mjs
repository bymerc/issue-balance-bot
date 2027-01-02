import test from "node:test";
import assert from "node:assert/strict";
import {
  CALLBACK_RE,
  CADENCE_TIERS,
  applyMetricsToCadence,
  applyMetricsToDistribution,
  computeDailyPolicy,
  dispatchShortsRequest,
  targetTierForMetrics,
} from "../src/index.js";

function makeMemoryEnv() {
  const store = new Map();
  const calls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method || "GET", body: init.body ? JSON.parse(init.body) : null });
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  };
  const env = {
    GH_REPO: "bymerc/issue-balance-bot",
    GH_PAT: "test-pat",
    TELEGRAM_BOT_TOKEN: "test-tg",
    ALLOWED_USER_ID: "12345",
    QUEUE_KV: {
      async get(k, mode) {
        const v = store.get(k);
        if (!v) return null;
        return mode === "json" ? JSON.parse(v) : v;
      },
      async put(k, v) {
        store.set(k, v);
      },
    },
  };
  return { env, calls, restore: () => { globalThis.fetch = origFetch; } };
}

test("Cold tier keeps hard ceiling even when daily supply is huge", () => {
  const nowMs = Date.parse("2027-01-02T17:00:00+09:00");
  const state = {
    cadence: { tier: "cold", median_views: 18, sample_size: 7 },
    daily_supply: { kst_date: "2027-01-02", total_publishable: 15 },
    general: Array.from({ length: 6 }, (_, i) => ({ draft_id: `g${i}`, priority_score: 70 })),
    global: [{ draft_id: "gl0", priority_score: 72 }],
    publish_log: [],
    shorts_log: [],
  };
  const policy = computeDailyPolicy(state, nowMs);
  assert.equal(policy.tier, "cold");
  assert.equal(policy.dailyCap, 2);
  assert.equal(policy.minGapHours, 5);
  assert.equal(policy.minScore, 60);
  assert.equal(policy.overnightCap, 0);
  assert.equal(policy.targetGeneral, 3);
  assert.equal(policy.targetGlobal, 0);
  assert.equal(policy.refillThreshold, 1);
  assert.equal(policy.shortsDailyCap, 2);
});

test("Tier promotion requires views AND external reactions (2 consecutive syncs)", () => {
  assert.equal(targetTierForMetrics(18, 0, 0), "cold");
  assert.equal(targetTierForMetrics(150, 0, 0), "warm");
  // High views with zero external reactions stays in warm, does not promote to traction
  assert.equal(targetTierForMetrics(600, 0, 0), "warm");
  assert.equal(targetTierForMetrics(600, 1, 0.14), "traction");
  // Scale requires median_views >= 2000 AND recent_avg_reactions >= 1.0
  assert.equal(targetTierForMetrics(2500, 4, 0.57), "traction");
  assert.equal(targetTierForMetrics(2500, 7, 1.0), "scale");

  const c1 = applyMetricsToCadence({ tier: "cold" }, 180, 7, "2027-01-02 18:00", {
    recent_reactions_total: 0,
    recent_avg_reactions: 0,
  });
  assert.equal(c1.tier, "cold");
  assert.equal(c1.pending_tier, "warm");
  assert.equal(c1.pending_hits, 1);

  const c2 = applyMetricsToCadence(c1, 210, 7, "2027-01-03 00:00", {
    recent_reactions_total: 2,
    recent_avg_reactions: 0.29,
  });
  assert.equal(c2.tier, "warm");
  assert.equal(CADENCE_TIERS.warm.dailyCap, 4);
  assert.equal(CADENCE_TIERS.warm.minScore, 57);
});

test("Growth phase shortens 7-day priority lock to 3 days", () => {
  const nowMs = Date.parse("2027-01-02T19:00:00+09:00");
  const prev = {
    phase: "growth",
    priority_categories: ["경제·부동산", "사회·교육·노동", "IT·생활·국제", "정치"],
    period_days: 7,
    locked_until_ms: nowMs + 5 * 24 * 60 * 60 * 1000,
    last_refresh_kst: "2026-12-31 10:56",
    total_sample_size: 27,
    median_views: 18,
  };
  const { distribution, refreshed } = applyMetricsToDistribution(
    prev,
    {
      total_sample_size: 27,
      median_views: 18,
      priority_categories: ["IT·생활·국제", "경제·부동산", "사회·교육·노동", "정치"],
      period_days: 3,
    },
    nowMs,
    "2027-01-02 19:00",
  );
  assert.equal(refreshed, true);
  assert.equal(distribution.period_days, 3);
  assert.equal(distribution.priority_categories[0], "IT·생활·국제");
});

test("CALLBACK_RE matches shorts action and dispatchShortsRequest enforces dedup & daily cap", async () => {
  assert.ok(CALLBACK_RE.test("shorts:vsnews_20270102_1131_60b233"));
  const { env, calls, restore } = makeMemoryEnv();
  try {
    const nowMs = Date.parse("2027-01-02T19:00:00+09:00");
    const state = { shorts_dispatched: [], shorts_log: [] };

    const r1 = await dispatchShortsRequest(env, state, "draft_1", { chatId: "12345", nowMs });
    assert.equal(r1.ok, true);
    assert.equal(r1.today_shorts_count, 1);
    const gh1 = calls.find((c) => c.url.includes("/dispatches"));
    assert.equal(gh1.body.event_type, "render_shorts");
    assert.equal(gh1.body.client_payload.upload_youtube, true);
    assert.equal(gh1.body.client_payload.privacy, "private");

    const dup = await dispatchShortsRequest(env, state, "draft_1", { chatId: "12345", nowMs });
    assert.equal(dup.ok, false);
    assert.equal(dup.reason, "already_dispatched");

    const r2 = await dispatchShortsRequest(env, state, "draft_2", { chatId: "12345", nowMs });
    assert.equal(r2.ok, true);
    assert.equal(r2.today_shorts_count, 2);

    const r3 = await dispatchShortsRequest(env, state, "draft_3", { chatId: "12345", nowMs });
    assert.equal(r3.ok, false);
    assert.equal(r3.reason, "shorts_daily_cap_reached");
  } finally {
    restore();
  }
});
