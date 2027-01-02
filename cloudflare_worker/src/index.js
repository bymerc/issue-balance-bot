export const CALLBACK_RE = /^(approve|reject|cancel|shorts):([A-Za-z0-9_-]{1,50})$/;
const STATE_KEY = "queue_state_v1";

// Daily 12 publish slots (KST): 9 daytime general + 3 overnight global
const GENERAL_SLOTS = ["07:30", "09:00", "11:00", "12:30", "14:30", "16:30", "18:00", "20:00", "22:00"];
const GLOBAL_SLOTS = ["00:30", "03:00", "05:30"];
const ALL_SLOTS = [
  ...GLOBAL_SLOTS.map((t) => ({ time: t, queue: "global" })),
  ...GENERAL_SLOTS.map((t) => ({ time: t, queue: "general" })),
].sort((a, b) => a.time.localeCompare(b.time));

const CATEGORIES = ["정치", "경제·부동산", "사회·교육·노동", "IT·생활·국제"];
const DEFAULT_GROWTH_PRIORITY = ["IT·생활·국제", "경제·부동산", "사회·교육·노동", "정치"];
const MATURE_MIN_POSTS = 20;
const MATURE_MIN_MEDIAN_VIEWS = 100;
const GROWTH_PRIORITY_REFRESH_DAYS = 3;
const PRIORITY_REFRESH_DAYS = 7;
const DAILY_MAX_CAP = 8;
const SHORTS_DAILY_CAP = 2;
const MIN_GAP_GRACE_MS = 5 * 60 * 1000; // 5m cron jitter grace so 07:30:34 doesn't miss 11:00:00

const MAX_DRAFT_AGE_HOURS = 48;
const MIN_OPTOUT_MINUTES = 10;
const DRY_ALERT_AFTER_MS = 48 * 60 * 60 * 1000;
const DRY_ALERT_COOLDOWN_MS = 24 * 60 * 60 * 1000;

export const CADENCE_TIER_ORDER = ["cold", "warm", "traction", "scale"];
export const CADENCE_TIERS = {
  cold: {
    tier: "cold",
    label: "초기(Cold)",
    dailyCap: 2,
    minGapHours: 5,
    minScore: 60,
    overnightCap: 0,
    targetGeneral: 3,
    targetGlobal: 0,
    refillThreshold: 1,
  },
  warm: {
    tier: "warm",
    label: "반응(Warm)",
    dailyCap: 4,
    minGapHours: 3.5,
    minScore: 57,
    overnightCap: 0,
    targetGeneral: 4,
    targetGlobal: 0,
    refillThreshold: 2,
  },
  traction: {
    tier: "traction",
    label: "안착(Traction)",
    dailyCap: 6,
    minGapHours: 2.5,
    minScore: 54,
    overnightCap: 1,
    targetGeneral: 5,
    targetGlobal: 1,
    refillThreshold: 2,
  },
  scale: {
    tier: "scale",
    label: "확장(Scale)",
    dailyCap: 8,
    minGapHours: 2,
    minScore: 52,
    overnightCap: 2,
    targetGeneral: 6,
    targetGlobal: 2,
    refillThreshold: 3,
  },
};

function defaultDistribution() {
  return {
    phase: "growth",
    pending_phase: null,
    pending_hits: 0,
    priority_categories: [...DEFAULT_GROWTH_PRIORITY],
    category_weights: {},
    period_days: GROWTH_PRIORITY_REFRESH_DAYS,
    locked_until_ms: 0,
    last_refresh_kst: "",
    total_sample_size: 0,
    median_views: 0,
  };
}

function normalizePriorityCategories(rawList) {
  const out = [];
  if (Array.isArray(rawList)) {
    for (const item of rawList) {
      const cat = String(item || "").trim();
      if (CATEGORIES.includes(cat) && !out.includes(cat)) out.push(cat);
    }
  }
  for (const fallback of DEFAULT_GROWTH_PRIORITY) {
    if (!out.includes(fallback)) out.push(fallback);
  }
  return out;
}

function normalizeDistribution(raw) {
  const base = defaultDistribution();
  if (!raw || typeof raw !== "object") return base;
  const phase = raw.phase === "balanced_boost" ? "balanced_boost" : "growth";
  const pendingPhase = raw.pending_phase === "balanced_boost" ? "balanced_boost" : null;
  const pendingHits = Number.isFinite(Number(raw.pending_hits)) ? Math.max(0, Math.floor(Number(raw.pending_hits))) : 0;
  const periodDays = Number.isFinite(Number(raw.period_days))
    ? Math.max(1, Math.min(30, Math.floor(Number(raw.period_days))))
    : PRIORITY_REFRESH_DAYS;
  const lockedUntilMs = Number.isFinite(Number(raw.locked_until_ms)) ? Math.max(0, Number(raw.locked_until_ms)) : 0;
  const totalSample = Number.isFinite(Number(raw.total_sample_size))
    ? Math.max(0, Math.floor(Number(raw.total_sample_size)))
    : 0;
  const medianViews = Number.isFinite(Number(raw.median_views))
    ? Math.max(0, Math.round(Number(raw.median_views) * 10) / 10)
    : 0;
  const weights = {};
  if (raw.category_weights && typeof raw.category_weights === "object") {
    for (const cat of CATEGORIES) {
      const val = Number(raw.category_weights[cat]);
      if (Number.isFinite(val)) weights[cat] = Math.round(val * 100) / 100;
    }
  }
  return {
    phase,
    pending_phase: pendingPhase,
    pending_hits: pendingHits,
    priority_categories: normalizePriorityCategories(raw.priority_categories),
    category_weights: weights,
    period_days: periodDays,
    locked_until_ms: lockedUntilMs,
    last_refresh_kst: String(raw.last_refresh_kst || ""),
    total_sample_size: totalSample,
    median_views: medianViews,
  };
}

export function applyMetricsToDistribution(prevDist, payload, nowMs = Date.now(), nowKstStr = "") {
  const cur = normalizeDistribution(prevDist);
  const next = {
    ...cur,
    priority_categories: [...cur.priority_categories],
    category_weights: { ...cur.category_weights },
  };
  const totalSample = Number.isFinite(Number(payload?.total_sample_size))
    ? Math.max(0, Math.floor(Number(payload.total_sample_size)))
    : (Number.isFinite(Number(payload?.sample_size)) ? Math.max(0, Math.floor(Number(payload.sample_size))) : cur.total_sample_size);
  const medianViews = Number.isFinite(Number(payload?.median_views))
    ? Math.max(0, Math.round(Number(payload.median_views) * 10) / 10)
    : cur.median_views;

  next.total_sample_size = totalSample;
  next.median_views = medianViews;

  let graduated = false;
  if (cur.phase === "growth") {
    if (totalSample >= MATURE_MIN_POSTS && medianViews >= MATURE_MIN_MEDIAN_VIEWS) {
      const hits = cur.pending_phase === "balanced_boost" ? cur.pending_hits + 1 : 1;
      if (hits >= 2) {
        next.phase = "balanced_boost";
        next.pending_phase = null;
        next.pending_hits = 0;
        graduated = true;
      } else {
        next.pending_phase = "balanced_boost";
        next.pending_hits = hits;
      }
    } else {
      next.pending_phase = null;
      next.pending_hits = 0;
    }
  }

  let refreshed = false;
  const forceRefresh = Boolean(payload?.force_refresh);
  const defaultPeriodDays = next.phase === "balanced_boost" ? PRIORITY_REFRESH_DAYS : GROWTH_PRIORITY_REFRESH_DAYS;
  const rawPeriod = Number(payload?.period_days);
  const requestedShorterGrowthLock =
    next.phase === "growth" &&
    Number.isFinite(rawPeriod) &&
    rawPeriod > 0 &&
    rawPeriod <= GROWTH_PRIORITY_REFRESH_DAYS &&
    Number(cur.period_days || PRIORITY_REFRESH_DAYS) > GROWTH_PRIORITY_REFRESH_DAYS;
  const lockExpired = !cur.last_refresh_kst || nowMs >= Number(cur.locked_until_ms || 0) || requestedShorterGrowthLock;
  if (forceRefresh || lockExpired) {
    if (Array.isArray(payload?.priority_categories) && payload.priority_categories.length > 0) {
      next.priority_categories = normalizePriorityCategories(payload.priority_categories);
    }
    if (payload?.category_weights && typeof payload.category_weights === "object") {
      const cleanW = {};
      for (const cat of CATEGORIES) {
        const val = Number(payload.category_weights[cat]);
        if (Number.isFinite(val)) cleanW[cat] = Math.round(val * 100) / 100;
      }
      next.category_weights = cleanW;
    }
    const periodDays = Number.isFinite(rawPeriod)
      ? Math.max(1, Math.min(30, Math.floor(rawPeriod)))
      : defaultPeriodDays;
    next.period_days = periodDays;
    next.locked_until_ms = nowMs + periodDays * 24 * 60 * 60 * 1000;
    next.last_refresh_kst = nowKstStr || cur.last_refresh_kst;
    refreshed = true;
  }

  return { distribution: next, graduated, refreshed };
}

function defaultDailySupply() {
  return {
    kst_date: "",
    general_publishable: 0,
    global_publishable: 0,
    total_publishable: 0,
    per_category: {},
    updated_kst: "",
  };
}

function normalizeDailySupply(raw) {
  const base = defaultDailySupply();
  if (!raw || typeof raw !== "object") return base;
  const genPub = Number.isFinite(Number(raw.general_publishable))
    ? Math.max(0, Math.min(20, Math.floor(Number(raw.general_publishable))))
    : 0;
  const globPub = Number.isFinite(Number(raw.global_publishable))
    ? Math.max(0, Math.min(20, Math.floor(Number(raw.global_publishable))))
    : 0;
  const totalRaw = Number(raw.total_publishable);
  const totalPub = Number.isFinite(totalRaw)
    ? Math.max(0, Math.min(20, Math.floor(totalRaw)))
    : Math.min(20, genPub + globPub);
  const perCategory = {};
  if (raw.per_category && typeof raw.per_category === "object") {
    for (const cat of CATEGORIES) {
      const val = Number(raw.per_category[cat]);
      if (Number.isFinite(val)) perCategory[cat] = Math.max(0, Math.floor(val));
    }
  }
  return {
    kst_date: String(raw.kst_date || ""),
    general_publishable: genPub,
    global_publishable: globPub,
    total_publishable: totalPub,
    per_category: perCategory,
    updated_kst: String(raw.updated_kst || ""),
  };
}

function defaultCadence() {
  return {
    tier: "cold",
    pending_tier: null,
    pending_hits: 0,
    median_views: 0,
    sample_size: 0,
    recent_reactions_total: 0,
    recent_avg_reactions: 0,
    min_score_override: null,
    updated_kst: "",
  };
}

function normalizeCadence(raw) {
  const base = defaultCadence();
  if (!raw || typeof raw !== "object") return base;
  const tier = CADENCE_TIERS[raw.tier] ? raw.tier : "cold";
  const pendingTier = CADENCE_TIERS[raw.pending_tier] ? raw.pending_tier : null;
  const pendingHits = Number.isFinite(Number(raw.pending_hits)) ? Math.max(0, Math.floor(Number(raw.pending_hits))) : 0;
  const medianViews = Number.isFinite(Number(raw.median_views)) ? Math.max(0, Number(raw.median_views)) : 0;
  const sampleSize = Number.isFinite(Number(raw.sample_size)) ? Math.max(0, Math.floor(Number(raw.sample_size))) : 0;
  const reactionsTotal = Number.isFinite(Number(raw.recent_reactions_total))
    ? Math.max(0, Math.floor(Number(raw.recent_reactions_total)))
    : 0;
  const avgReactions = Number.isFinite(Number(raw.recent_avg_reactions))
    ? Math.max(0, Math.round(Number(raw.recent_avg_reactions) * 100) / 100)
    : 0;
  const overrideRaw = raw.min_score_override;
  const minScoreOverride =
    overrideRaw !== null && overrideRaw !== undefined && overrideRaw !== "" && Number.isFinite(Number(overrideRaw))
      ? Math.max(0, Math.min(100, Number(overrideRaw)))
      : null;
  return {
    tier,
    pending_tier: pendingTier,
    pending_hits: pendingHits,
    median_views: Math.round(medianViews * 10) / 10,
    sample_size: sampleSize,
    recent_reactions_total: reactionsTotal,
    recent_avg_reactions: avgReactions,
    min_score_override: minScoreOverride,
    updated_kst: String(raw.updated_kst || ""),
  };
}

export function targetTierForMetrics(medianViews, recentReactionsTotal = 0, recentAvgReactions = 0) {
  const v = Number(medianViews || 0);
  const rt = Number(recentReactionsTotal || 0);
  const ra = Number(recentAvgReactions || 0);
  if (v >= 2000 && ra >= 1.0) return "scale";
  if (v >= 500 && rt >= 1) return "traction";
  if (v >= 100) return "warm";
  return "cold";
}

export function getCadencePolicy(cadence) {
  const c = normalizeCadence(cadence);
  const spec = CADENCE_TIERS[c.tier] || CADENCE_TIERS.cold;
  return {
    ...spec,
    minScore: c.min_score_override !== null ? c.min_score_override : spec.minScore,
    minScoreOverride: c.min_score_override,
  };
}

export function applyMetricsToCadence(prevCadence, medianViews, sampleSize, nowKstStr = "", externalMetrics = null) {
  const cur = normalizeCadence(prevCadence);
  const mv = Number.isFinite(Number(medianViews)) ? Math.max(0, Math.round(Number(medianViews) * 10) / 10) : cur.median_views;
  const ss = Number.isFinite(Number(sampleSize)) ? Math.max(0, Math.floor(Number(sampleSize))) : cur.sample_size;
  const rt = externalMetrics && Number.isFinite(Number(externalMetrics.recent_reactions_total))
    ? Math.max(0, Math.floor(Number(externalMetrics.recent_reactions_total)))
    : cur.recent_reactions_total;
  const ra = externalMetrics && Number.isFinite(Number(externalMetrics.recent_avg_reactions))
    ? Math.max(0, Math.round(Number(externalMetrics.recent_avg_reactions) * 100) / 100)
    : cur.recent_avg_reactions;

  const target = targetTierForMetrics(mv, rt, ra);
  const curIdx = CADENCE_TIER_ORDER.indexOf(cur.tier);
  const targetIdx = CADENCE_TIER_ORDER.indexOf(target);

  let nextTier = cur.tier;
  let nextPendingTier = null;
  let nextPendingHits = 0;

  if (targetIdx > curIdx) {
    // Promotion requires 2 consecutive syncs in the higher bracket (hysteresis)
    if (cur.pending_tier === target) {
      const hits = cur.pending_hits + 1;
      if (hits >= 2) {
        nextTier = target;
        nextPendingTier = null;
        nextPendingHits = 0;
      } else {
        nextPendingTier = target;
        nextPendingHits = hits;
      }
    } else {
      nextPendingTier = target;
      nextPendingHits = 1;
    }
  } else if (targetIdx < curIdx) {
    // Demotion applies immediately once sample_size >= 5
    if (ss >= 5) {
      nextTier = target;
      nextPendingTier = null;
      nextPendingHits = 0;
    } else {
      nextPendingTier = cur.pending_tier;
      nextPendingHits = cur.pending_hits;
    }
  }

  return {
    tier: nextTier,
    pending_tier: nextPendingTier,
    pending_hits: nextPendingHits,
    median_views: mv,
    sample_size: ss,
    recent_reactions_total: rt,
    recent_avg_reactions: ra,
    min_score_override: cur.min_score_override,
    updated_kst: nowKstStr || cur.updated_kst,
  };
}

function summarizePublishLog(publishLog, todayStr) {
  const log = Array.isArray(publishLog) ? publishLog : [];
  let todayCount = 0;
  let todayOvernightCount = 0;
  let lastPublishTs = 0;
  let lastCategory = "";
  const todayCategoryCounts = {};
  for (const c of CATEGORIES) todayCategoryCounts[c] = 0;
  for (const row of log) {
    const ts = Number(row?.ts || 0);
    const cat = String(row?.category || "").trim();
    if (ts > lastPublishTs) {
      lastPublishTs = ts;
      lastCategory = cat;
    }
    if (row?.kst_date === todayStr) {
      todayCount += 1;
      if (row?.queue === "global") todayOvernightCount += 1;
      if (CATEGORIES.includes(cat)) todayCategoryCounts[cat] += 1;
    }
  }
  return { todayCount, todayOvernightCount, lastPublishTs, todayCategoryCounts, lastCategory };
}

export function summarizeShortsLog(shortsLog, todayStr) {
  const log = Array.isArray(shortsLog) ? shortsLog : [];
  let todayShortsCount = 0;
  let lastShortsTs = 0;
  for (const row of log) {
    const ts = Number(row?.ts || 0);
    if (ts > lastShortsTs) lastShortsTs = ts;
    if (row?.kst_date === todayStr) todayShortsCount += 1;
  }
  return { todayShortsCount, lastShortsTs };
}

export function computeDailyPolicy(state, nowMs = Date.now()) {
  const kst = getKstInfo(nowMs);
  const todayStr = kst.dateTimeStr.slice(0, 10);
  const cadencePolicy = getCadencePolicy(state?.cadence);
  const dist = normalizeDistribution(state?.distribution);
  const stats = summarizePublishLog(state?.publish_log, todayStr);
  const shortsStats = summarizeShortsLog(state?.shorts_log, todayStr);
  const generalList = Array.isArray(state?.general) ? state.general : [];
  const globalList = Array.isArray(state?.global) ? state.global : [];
  const eligibleGen = generalList.filter((x) => effectiveScore(x) >= cadencePolicy.minScore).length;
  const eligibleGlob = globalList.filter((x) => effectiveScore(x) >= cadencePolicy.minScore).length;
  const supply = normalizeDailySupply(state?.daily_supply);
  const reportedSupply = supply.kst_date === todayStr ? Number(supply.total_publishable || 0) : 0;
  const observedSupply = stats.todayCount + eligibleGen + eligibleGlob;
  const supplyCount = Math.max(reportedSupply, observedSupply);

  // Performance-first hard ceiling: supply NEVER overrides CADENCE_TIERS caps.
  const dailyCap = cadencePolicy.dailyCap;
  const minGapHours = cadencePolicy.minGapHours;
  const overnightCap = cadencePolicy.overnightCap;

  return {
    ...cadencePolicy,
    dailyCap,
    dailyMin: 0,
    dailyMax: DAILY_MAX_CAP,
    minGapHours,
    overnightCap,
    targetGeneral: cadencePolicy.targetGeneral,
    targetGlobal: cadencePolicy.targetGlobal,
    refillThreshold: cadencePolicy.refillThreshold,
    supplyCount,
    reportedSupply,
    observedSupply,
    todayCategoryCounts: stats.todayCategoryCounts,
    lastCategory: stats.lastCategory,
    distributionPhase: dist.phase,
    priorityCategories: dist.priority_categories,
    topPriorityCategories: dist.priority_categories.slice(0, 2),
    priorityLockedUntilKst: dist.locked_until_ms ? getKstInfo(dist.locked_until_ms).dateTimeStr : "",
    matureMinPosts: MATURE_MIN_POSTS,
    matureMinMedianViews: MATURE_MIN_MEDIAN_VIEWS,
    totalSampleSize: dist.total_sample_size,
    shortsDailyCap: SHORTS_DAILY_CAP,
    todayShortsCount: shortsStats.todayShortsCount,
  };
}

function buildEffectivePolicyResponse(state, nowMs) {
  const kst = getKstInfo(nowMs);
  const todayStr = kst.dateTimeStr.slice(0, 10);
  const cadence = normalizeCadence(state.cadence);
  const policy = computeDailyPolicy(state, nowMs);
  const stats = summarizePublishLog(state.publish_log, todayStr);
  return {
    tier: policy.tier,
    label: policy.label,
    daily_cap: policy.dailyCap,
    daily_min: policy.dailyMin,
    daily_max: policy.dailyMax,
    supply_count: policy.supplyCount,
    reported_supply: policy.reportedSupply,
    observed_supply: policy.observedSupply,
    min_gap_hours: policy.minGapHours,
    min_score: policy.minScore,
    min_score_override: policy.minScoreOverride,
    overnight_cap: policy.overnightCap,
    target_general: policy.targetGeneral,
    target_global: policy.targetGlobal,
    refill_threshold: policy.refillThreshold,
    today_published: stats.todayCount,
    today_overnight_published: stats.todayOvernightCount,
    today_category_counts: policy.todayCategoryCounts,
    last_category: policy.lastCategory,
    last_publish_ts: stats.lastPublishTs,
    median_views: cadence.median_views,
    sample_size: cadence.sample_size,
    recent_reactions_total: cadence.recent_reactions_total,
    recent_avg_reactions: cadence.recent_avg_reactions,
    shorts_daily_cap: policy.shortsDailyCap,
    today_shorts_count: policy.todayShortsCount,
    distribution_phase: policy.distributionPhase,
    priority_categories: policy.priorityCategories,
    top_priority_categories: policy.topPriorityCategories,
    priority_locked_until_kst: policy.priorityLockedUntilKst,
    mature_min_posts: policy.matureMinPosts,
    mature_min_median_views: policy.matureMinMedianViews,
    total_sample_size: policy.totalSampleSize,
  };
}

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

function effectiveScore(item) {
  const raw = Number(item?.priority_score);
  return Number.isFinite(raw) ? raw : 50;
}

function scoreGrowthCandidate(item, todayCategoryCounts, lastCategory, priorityCats, dailyCap) {
  const cat = String(item?.category || "").trim();
  const catCount = (todayCategoryCounts && cat && Object.prototype.hasOwnProperty.call(todayCategoryCounts, cat))
    ? Number(todayCategoryCounts[cat] || 0)
    : 0;
  const maxPerCat = Math.max(2, Math.ceil(Number(dailyCap || 8) * 0.5));
  const underCeiling = catCount < maxPerCat ? 0 : 1;
  const rank = priorityCats.indexOf(cat);
  const bonusTable = [12, 8, 2, -4];
  const priorityBonus = rank >= 0 ? bonusTable[Math.min(rank, bonusTable.length - 1)] : 0;
  const repeatPenalty = Boolean(lastCategory && cat && cat === lastCategory) ? -4 : 0;
  return {
    underCeiling,
    boostedScore: effectiveScore(item) + priorityBonus + repeatPenalty,
  };
}

export function pickDraftIndexForSlot(
  list,
  slotEntry,
  nowMs = Date.now(),
  minScore = 0,
  todayCategoryCounts = null,
  lastCategory = "",
  distOptions = null,
) {
  if (!Array.isArray(list) || list.length === 0) return -1;
  const minReadyAt = nowMs - MIN_OPTOUT_MINUTES * 60 * 1000;
  const readyIndices = [];
  for (let i = 0; i < list.length; i++) {
    const enq = Number(list[i]?.enqueued_at || 0);
    if (!enq || enq <= minReadyAt) readyIndices.push(i);
  }
  const readyPool = readyIndices.length > 0 ? readyIndices : list.map((_, i) => i);
  const threshold = Number.isFinite(Number(minScore)) ? Number(minScore) : 0;
  const pool = readyPool.filter((idx) => effectiveScore(list[idx]) >= threshold);
  if (pool.length === 0) return -1;
  const rule = (slotEntry && SLOT_RULES[slotEntry.time]) || { mode: "highest_score" };

  const phase = distOptions?.phase === "growth" ? "growth" : "balanced_boost";
  const priorityCats = normalizePriorityCategories(distOptions?.priorityCategories);
  const dailyCap = Number(distOptions?.dailyCap || 8);

  const catCountFor = (idx) => {
    const cat = String(list[idx]?.category || "").trim();
    if (todayCategoryCounts && cat && Object.prototype.hasOwnProperty.call(todayCategoryCounts, cat)) {
      return Number(todayCategoryCounts[cat] || 0);
    }
    return 0;
  };
  const sameAsLastFor = (idx) => {
    const cat = String(list[idx]?.category || "").trim();
    return Boolean(lastCategory && cat && cat === lastCategory) ? 1 : 0;
  };
  const tierRankFor = (idx) => {
    if (rule.mode === "tier_then_score" && Array.isArray(rule.order)) {
      const rank = rule.order.indexOf(normalizeTier(list[idx]));
      return rank >= 0 ? rank : 99;
    }
    return 0;
  };

  if (phase === "growth") {
    pool.sort((a, b) => {
      const ga = scoreGrowthCandidate(list[a], todayCategoryCounts, lastCategory, priorityCats, dailyCap);
      const gb = scoreGrowthCandidate(list[b], todayCategoryCounts, lastCategory, priorityCats, dailyCap);
      if (ga.underCeiling !== gb.underCeiling) return ga.underCeiling - gb.underCeiling;
      if (Math.abs(gb.boostedScore - ga.boostedScore) > 0.01) return gb.boostedScore - ga.boostedScore;
      const tierDiff = tierRankFor(a) - tierRankFor(b);
      if (tierDiff !== 0) return tierDiff;
      return Number(list[a]?.enqueued_at || 0) - Number(list[b]?.enqueued_at || 0);
    });
    return pool[0];
  }

  // Mature phase (`balanced_boost`): guarantee min 1/category first, then boost Top 2 priority categories on extra slots
  const adjustedCountFor = (idx) => {
    const c = catCountFor(idx);
    if (c === 0) return 0;
    const cat = String(list[idx]?.category || "").trim();
    if (cat === priorityCats[0]) return c - 0.6;
    if (cat === priorityCats[1]) return c - 0.3;
    return c;
  };

  pool.sort((a, b) => {
    const adjDiff = adjustedCountFor(a) - adjustedCountFor(b);
    if (Math.abs(adjDiff) > 0.001) return adjDiff;
    const repeatDiff = sameAsLastFor(a) - sameAsLastFor(b);
    if (repeatDiff !== 0) return repeatDiff;
    const tierDiff = tierRankFor(a) - tierRankFor(b);
    if (tierDiff !== 0) return tierDiff;
    const scoreDiff = effectiveScore(list[b]) - effectiveScore(list[a]);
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

export function findNextSlot(hhmm, startAfterMs = 0, nowMs = Date.now(), state = null) {
  const policy = computeDailyPolicy(state, nowMs);
  const todayStr = getKstInfo(nowMs).dateTimeStr.slice(0, 10);
  const stats = summarizePublishLog(state?.publish_log, todayStr);
  const eligibleSlots = policy.overnightCap > 0 ? ALL_SLOTS : ALL_SLOTS.filter((s) => s.queue === "general");
  const fallbackPool = eligibleSlots.length > 0 ? eligibleSlots : ALL_SLOTS;

  if (startAfterMs && nowMs < startAfterMs - 5 * 60 * 1000) {
    const startKst = getKstInfo(startAfterMs);
    const matched = fallbackPool.find((s) => s.time >= startKst.hhmm);
    const label = matched ? (matched.queue === "global" ? "글로벌" : "일반") : "일반";
    const slotTime = matched ? matched.time : startKst.hhmm;
    return `${startKst.dateTimeStr.slice(0, 10)} ${slotTime} KST (${label} · 시작 예약)`;
  }

  const first = fallbackPool[0];
  if (stats.todayCount >= policy.dailyCap) {
    return `내일 ${first.time} KST (${first.queue === "global" ? "글로벌" : "일반"} · 오늘 상한 도달)`;
  }

  const minReadyTs =
    stats.lastPublishTs > 0
      ? stats.lastPublishTs + policy.minGapHours * 60 * 60 * 1000 - MIN_GAP_GRACE_MS
      : 0;
  for (const s of fallbackPool) {
    if (s.time > hhmm) {
      const slotTs = Date.parse(`${todayStr}T${s.time}:00+09:00`);
      if (!minReadyTs || slotTs >= minReadyTs) {
        return `${s.time} KST (${s.queue === "global" ? "글로벌" : "일반"})`;
      }
    }
  }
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
      last_dry_alert_ms: 0,
      cadence: defaultCadence(),
      distribution: defaultDistribution(),
      daily_supply: defaultDailySupply(),
      publish_log: [],
      shorts_log: [],
      shorts_dispatched: [],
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
      last_dry_alert_ms: 0,
      cadence: defaultCadence(),
      distribution: defaultDistribution(),
      daily_supply: defaultDailySupply(),
      publish_log: [],
      shorts_log: [],
      shorts_dispatched: [],
      general: [],
      global: [],
      dispatched: [],
      manual_requests: [],
    };
  }
  return {
    paused: Boolean(raw.paused),
    start_after_ms: Number(raw.start_after_ms || 0),
    last_dry_alert_ms: Number(raw.last_dry_alert_ms || 0),
    cadence: normalizeCadence(raw.cadence),
    distribution: normalizeDistribution(raw.distribution),
    daily_supply: normalizeDailySupply(raw.daily_supply),
    publish_log: Array.isArray(raw.publish_log) ? raw.publish_log : [],
    shorts_log: Array.isArray(raw.shorts_log) ? raw.shorts_log : [],
    shorts_dispatched: Array.isArray(raw.shorts_dispatched) ? raw.shorts_dispatched : [],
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
    last_dry_alert_ms: Number(state.last_dry_alert_ms || 0),
    cadence: normalizeCadence(state.cadence),
    distribution: normalizeDistribution(state.distribution),
    daily_supply: normalizeDailySupply(state.daily_supply),
    publish_log: (Array.isArray(state.publish_log) ? state.publish_log : []).slice(-30),
    shorts_log: (Array.isArray(state.shorts_log) ? state.shorts_log : []).slice(-30),
    shorts_dispatched: (Array.isArray(state.shorts_dispatched) ? state.shorts_dispatched : []).slice(-150),
    general: (Array.isArray(state.general) ? state.general : []).slice(-30),
    global: (Array.isArray(state.global) ? state.global : []).slice(-30),
    dispatched: (Array.isArray(state.dispatched) ? state.dispatched : []).slice(-150),
    manual_requests: (Array.isArray(state.manual_requests) ? state.manual_requests : []).slice(-20),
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

async function triggerGithubPublish(env, draftId, userNote = "") {
  const repo = env.GH_REPO || "bymerc/issue-balance-bot";
  const payload = { draft_id: draftId };
  const cleanNote = String(userNote || "").trim();
  if (cleanNote) payload.user_note = cleanNote;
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
      client_payload: payload,
    }),
  });
}

async function triggerGithubRenderShorts(env, draftId, { uploadYoutube = true, privacy = "private" } = {}) {
  const repo = env.GH_REPO || "bymerc/issue-balance-bot";
  const safePrivacy = ["private", "unlisted", "public"].includes(privacy) ? privacy : "private";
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
      event_type: "render_shorts",
      client_payload: {
        draft_id: draftId,
        draft_path: `drafts/archive/${draftId}.json`,
        upload_youtube: Boolean(uploadYoutube),
        privacy: safePrivacy,
      },
    }),
  });
}

export async function dispatchShortsRequest(
  env,
  state,
  draftId,
  { chatId = "", nowMs = Date.now(), force = false, uploadYoutube = true, privacy = "private", title = "" } = {},
) {
  const cleanId = String(draftId || "").trim();
  if (!cleanId || !/^[A-Za-z0-9_-]{1,50}$/.test(cleanId)) {
    return { ok: false, reason: "invalid_draft_id" };
  }
  const kst = getKstInfo(nowMs);
  const todayStr = kst.dateTimeStr.slice(0, 10);
  const { todayShortsCount } = summarizeShortsLog(state.shorts_log, todayStr);
  const dispatched = Array.isArray(state.shorts_dispatched) ? state.shorts_dispatched : [];

  if (!force && dispatched.includes(cleanId)) {
    return { ok: false, reason: "already_dispatched", draft_id: cleanId, today_shorts_count: todayShortsCount };
  }
  if (!force && todayShortsCount >= SHORTS_DAILY_CAP) {
    return {
      ok: false,
      reason: "shorts_daily_cap_reached",
      shorts_daily_cap: SHORTS_DAILY_CAP,
      today_shorts_count: todayShortsCount,
    };
  }

  state.shorts_dispatched = [...dispatched.filter((id) => id !== cleanId), cleanId];
  await saveState(env, state);

  const ghRes = await triggerGithubRenderShorts(env, cleanId, { uploadYoutube, privacy });
  if (!ghRes.ok) {
    state.shorts_dispatched = state.shorts_dispatched.filter((id) => id !== cleanId);
    await saveState(env, state);
    const errText = (await ghRes.text().catch(() => "")).slice(0, 250);
    if (chatId && env.TELEGRAM_BOT_TOKEN) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `⚠️ 쇼츠 워크플로 호출 실패 (HTTP ${ghRes.status})\n초안: ${cleanId}\n${errText}`,
      }).catch(() => {});
    }
    return { ok: false, reason: "github_dispatch_failed", status: ghRes.status, error: errText };
  }

  state.shorts_log = Array.isArray(state.shorts_log) ? state.shorts_log : [];
  state.shorts_log.push({
    ts: nowMs,
    kst_date: todayStr,
    draft_id: cleanId,
    title: String(title || ""),
  });
  await saveState(env, state);

  const modeLabel = uploadYoutube ? `${privacy} 자동 업로드` : "MP4 아티팩트만";
  if (chatId && env.TELEGRAM_BOT_TOKEN) {
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text:
        `🎬 YouTube Shorts v3 제작 시작! (${todayShortsCount + 1}/${SHORTS_DAILY_CAP})\n` +
        `• 초안: ${title || cleanId}\n` +
        `• 모드: ${modeLabel}\n` +
        `완료되면 YouTube Studio 검수 링크를 보내드립니다.`,
    }).catch(() => {});
  }
  return {
    ok: true,
    draft_id: cleanId,
    upload_youtube: Boolean(uploadYoutube),
    privacy,
    today_shorts_count: todayShortsCount + 1,
    shorts_daily_cap: SHORTS_DAILY_CAP,
  };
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
  const kst = getKstInfo(nowMs);
  const todayStr = kst.dateTimeStr.slice(0, 10);
  const cadence = normalizeCadence(state.cadence);
  const policy = computeDailyPolicy(state, nowMs);
  const stats = summarizePublishLog(state.publish_log, todayStr);
  const statusLine = state.paused
    ? "⏸ 상태: 일시정지 (자동 발행 멈춤)"
    : `▶️ 상태: 유입 성과 우선 동적 발행 (${policy.label})`;
  const tierLabel = { major: "대형", mid: "중형", buzz: "화제" };
  const genLines = state.general.length
    ? state.general
        .map((x, i) => {
          const t = normalizeTier(x);
          const sc = Number.isFinite(Number(x.priority_score)) ? Math.round(Number(x.priority_score)) : 50;
          const catTag = x.category ? `${x.category}|` : "";
          const noteTag = x.user_note ? " 💬코멘트" : "";
          const gateTag = sc < policy.minScore ? " (컷오프 미달)" : "";
          return `  ${i + 1}. [${catTag}${tierLabel[t]}|${sc}점] ${x.title || x.draft_id}${noteTag}${gateTag}`;
        })
        .join("\n")
    : "  (비어 있음)";
  const globLines = state.global.length
    ? state.global
        .map((x, i) => {
          const sc = Number.isFinite(Number(x.priority_score)) ? Math.round(Number(x.priority_score)) : 50;
          const catTag = x.category ? `${x.category}|` : "";
          const noteTag = x.user_note ? " 💬코멘트" : "";
          const gateTag = sc < policy.minScore ? " (컷오프 미달)" : "";
          return `  ${i + 1}. [${catTag}글로벌|${sc}점] ${x.title || x.draft_id}${noteTag}${gateTag}`;
        })
        .join("\n")
    : "  (비어 있음)";
  const manualList = state.manual_requests || [];
  const manualSection = manualList.length
    ? `\n\n🔎 Antigravity 생성 대기 중인 수동 주제 (${manualList.length}건)\n` +
      manualList.map((x, i) => `  ${i + 1}. ${x.topic}`).join("\n")
    : "";
  const catSummary = CATEGORIES.map((c) => `${c} ${policy.todayCategoryCounts[c] || 0}`).join(" · ");
  const phaseLabel =
    policy.distributionPhase === "balanced_boost"
      ? "균등분배+인기부스트 [확정]"
      : `초기 노출확대 (졸업: 표본 ${policy.totalSampleSize}/${policy.matureMinPosts} · 중앙값 ${cadence.median_views}/${policy.matureMinMedianViews}뷰)`;
  const priorityLine = policy.priorityCategories.map((c, idx) => `${idx + 1}.${c}`).join(" · ");
  const refreshSuffix = policy.priorityLockedUntilKst ? ` (다음 갱신: ${policy.priorityLockedUntilKst.slice(0, 10)})` : "";
  const overnightLabel = policy.overnightCap > 0 ? `ON (최대 ${policy.overnightCap}건)` : "OFF (주간 정예만)";
  const overrideSuffix = policy.minScoreOverride !== null ? " [수동]" : " [자동]";
  return (
    `📋 이슈밸 예약 큐 현황\n` +
    `${statusLine}\n` +
    `🎯 배분 모드: ${phaseLabel}\n` +
    `🏆 우선순위: ${priorityLine}${refreshSuffix}\n` +
    `📈 최근 7건: 중앙값 ${cadence.median_views}뷰 · 외부반응 ${cadence.recent_reactions_total}건 (평균 ${cadence.recent_avg_reactions})\n` +
    `🚦 오늘 발행: ${stats.todayCount}/${policy.dailyCap}건 (간격 ${policy.minGapHours}h · 컷오프 ${policy.minScore}점${overrideSuffix})\n` +
    `🎬 오늘 쇼츠: ${policy.todayShortsCount}/${policy.shortsDailyCap}편\n` +
    `🗂 오늘 카테고리: ${catSummary}\n` +
    `🌙 새벽 글로벌: ${overnightLabel}\n` +
    `⏰ 다음 슬롯: ${findNextSlot(hhmm, state.start_after_ms, nowMs, state)}\n\n` +
    `📌 일과 일반 큐 (${state.general.length}/${policy.targetGeneral})\n${genLines}\n\n` +
    `🌍 글로벌 큐 (${state.global.length}/${policy.targetGlobal})\n${globLines}` +
    `${manualSection}\n\n` +
    `명령어: /큐 · /쇼츠 · /일시정지 · /재개 · /컷오프 <점수|자동> · /주제 <키워드>`
  );
}

async function handleTextCommand(env, msg, allowedId, nowMs) {
  const text = String(msg.text || "").trim();
  const chatId = msg.chat?.id ?? allowedId;

  // Optional 1-line editor note by replying directly to a queued draft preview message
  const repliedText = String(msg.reply_to_message?.text || "");
  if (repliedText && !text.startsWith("/")) {
    const idMatch = /초안 ID:\s*([A-Za-z0-9_-]{1,50})/.exec(repliedText);
    if (idMatch) {
      const targetId = idMatch[1];
      const state = await loadState(env);
      const found =
        state.general.find((x) => x.draft_id === targetId) ||
        state.global.find((x) => x.draft_id === targetId);
      if (!found) {
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `ℹ️ 초안(${targetId})은 이미 발행되었거나 큐에 없습니다.`,
        });
        return;
      }
      if (text === "삭제" || text === "지우기") {
        found.user_note = "";
        await saveState(env, state);
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `🧹 초안(${targetId})의 한 줄 코멘트를 삭제했습니다.`,
        });
      } else {
        found.user_note = text.slice(0, 140);
        await saveState(env, state);
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: `💬 코멘트 저장 완료 (${targetId})\n캡션 첫 줄에 추가됩니다:\n"${found.user_note}"\n(지우려면 같은 메시지에 '삭제' 답장)`,
        });
      }
      return;
    }
  }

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
      text: `▶️ 예약 자동 발행을 재개했습니다.\n다음 슬롯: ${findNextSlot(kst.hhmm, state.start_after_ms, nowMs, state)}`,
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

  if (cmd === "/컷오프" || cmd === "/cutoff") {
    const state = await loadState(env);
    const cadence = normalizeCadence(state.cadence);
    if (!arg) {
      const policy = getCadencePolicy(cadence);
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text:
          `🎯 현재 품질 컷오프: ${policy.minScore}점 (${policy.minScoreOverride !== null ? "수동 고정" : `${policy.label} 자동`})\n` +
          `변경: /컷오프 60\n자동 복귀: /컷오프 자동`,
      });
      return;
    }
    if (arg === "자동" || arg.toLowerCase() === "auto") {
      cadence.min_score_override = null;
      state.cadence = cadence;
      await saveState(env, state);
      const policy = getCadencePolicy(cadence);
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `🔄 품질 컷오프를 자동 모드로 복귀했습니다. (현재 ${policy.label}: ${policy.minScore}점)`,
      });
      return;
    }
    const parsed = Number(arg);
    if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: "사용법: /컷오프 56 (0~100 사이 숫자) 또는 /컷오프 자동",
      });
      return;
    }
    cadence.min_score_override = Math.round(parsed * 10) / 10;
    state.cadence = cadence;
    await saveState(env, state);
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text: `🎯 품질 컷오프를 ${cadence.min_score_override}점으로 수동 고정했습니다. (미달 초안은 발행 SKIP)`,
    });
    return;
  }

  if (cmd === "/쇼츠" || cmd === "/shorts") {
    const state = await loadState(env);
    let force = false;
    let targetId = arg;
    if (targetId.startsWith("강제 ") || targetId.toLowerCase().startsWith("force ")) {
      force = true;
      targetId = targetId.split(/\s+/).slice(1).join(" ").trim();
    }
    if (!targetId || targetId === "최신" || targetId.toLowerCase() === "latest") {
      const log = Array.isArray(state.publish_log) ? state.publish_log : [];
      const latest = [...log].reverse().find((row) => row?.draft_id);
      if (!latest?.draft_id) {
        await tgApi(env, "sendMessage", {
          chat_id: chatId,
          text: "ℹ️ 최근 발행된 초안 ID를 찾지 못했습니다. `/쇼츠 <draft_id>`로 지정해 주세요.",
        });
        return;
      }
      targetId = String(latest.draft_id);
    }
    const res = await dispatchShortsRequest(env, state, targetId, {
      chatId,
      nowMs,
      force,
      uploadYoutube: true,
      privacy: "private",
    });
    if (!res.ok && res.reason === "already_dispatched") {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `ℹ️ 초안(${targetId})은 이미 쇼츠 제작 요청되었습니다. 다시 만들려면: /쇼츠 강제 ${targetId}`,
      });
    } else if (!res.ok && res.reason === "shorts_daily_cap_reached") {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `⏸ 오늘 쇼츠 제작 상한(${res.shorts_daily_cap}편)에 도달했습니다. 강제 실행: /쇼츠 강제 ${targetId}`,
      });
    } else if (!res.ok && res.reason === "invalid_draft_id") {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: "사용법: /쇼츠 최신  또는  /쇼츠 <draft_id>  (재실행: /쇼츠 강제 <draft_id>)",
      });
    }
    return;
  }

  if (cmd === "/도움" || cmd === "/help") {
    await tgApi(env, "sendMessage", {
      chat_id: chatId,
      text:
        "🤖 이슈밸 리모컨 명령어\n" +
        "• /큐 : 예약 대기 목록 · 조회수/반응 구간 · 다음 슬롯 확인\n" +
        "• /쇼츠 [최신|draft_id] : YouTube Shorts v3 제작·비공개 업로드 (일 2편 상한)\n" +
        "• /컷오프 <점수|자동> : 발행 최소 품질 점수 조정\n" +
        "• /일시정지 : 정시 자동 발행 일시중지\n" +
        "• /재개 : 정시 자동 발행 재개\n" +
        "• /주제 <키워드> : 특정 이슈 초안 즉시 생성\n" +
        "• 미리보기 메시지에 답장 : 본인 한 줄 코멘트를 캡션 첫 줄에 추가 ('삭제'로 제거)\n\n" +
        "유입 성과 우선 동적 발행 (공급량은 상한 초과 불가)\n" +
        "• Cold (<100뷰): 일 2건 · 5h · 60점 · 새벽 OFF\n" +
        "• Warm (100뷰+): 일 4건 · 3.5h · 57점 · 새벽 OFF\n" +
        "• Traction (500뷰+ & 외부반응 1+): 일 6건 · 2.5h · 54점 · 새벽 1\n" +
        "• Scale (2,000뷰+ & 평균 반응 1+): 일 8건 · 2h · 52점 · 새벽 2",
    });
  }
}

export async function runScheduledTick(env, nowMs = Date.now()) {
  const kst = getKstInfo(nowMs);
  const todayStr = kst.dateTimeStr.slice(0, 10);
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

  const policy = computeDailyPolicy(state, nowMs);
  const { todayCount, todayOvernightCount, lastPublishTs } = summarizePublishLog(state.publish_log, todayStr);

  let publishResult = { triggered: false, reason: `non-publish slot ${kst.slotHHMM}` };
  const chatId = String(env.ALLOWED_USER_ID || "").trim();

  if (slotEntry) {
    const queueKey = slotEntry.queue;
    if (todayCount >= policy.dailyCap) {
      publishResult = { triggered: false, reason: "daily_cap_reached", daily_cap: policy.dailyCap, today_count: todayCount };
    } else if (lastPublishTs > 0 && nowMs - lastPublishTs < policy.minGapHours * 60 * 60 * 1000 - MIN_GAP_GRACE_MS) {
      publishResult = { triggered: false, reason: "min_gap_cooldown", min_gap_hours: policy.minGapHours };
    } else if (queueKey === "global" && todayOvernightCount >= policy.overnightCap) {
      publishResult = { triggered: false, reason: "overnight_disabled_for_tier", tier: policy.tier, overnight_cap: policy.overnightCap };
    } else {
      const distOptions = {
        phase: policy.distributionPhase,
        priorityCategories: policy.priorityCategories,
        dailyCap: policy.dailyCap,
      };
      let activeQueue = queueKey;
      let pickIdx = pickDraftIndexForSlot(
        state[queueKey],
        slotEntry,
        nowMs,
        policy.minScore,
        policy.todayCategoryCounts,
        policy.lastCategory,
        distOptions,
      );
      // Daytime global fallback: phase-aware comparison between general and global queues
      if (queueKey === "general" && state.global.length > 0) {
        const globIdx = pickDraftIndexForSlot(
          state.global,
          slotEntry,
          nowMs,
          policy.minScore,
          policy.todayCategoryCounts,
          policy.lastCategory,
          distOptions,
        );
        if (globIdx >= 0) {
          if (pickIdx < 0) {
            activeQueue = "global";
            pickIdx = globIdx;
          } else if (policy.distributionPhase === "growth") {
            const gs = scoreGrowthCandidate(
              state.general[pickIdx],
              policy.todayCategoryCounts,
              policy.lastCategory,
              policy.priorityCategories,
              policy.dailyCap,
            );
            const ls = scoreGrowthCandidate(
              state.global[globIdx],
              policy.todayCategoryCounts,
              policy.lastCategory,
              policy.priorityCategories,
              policy.dailyCap,
            );
            if (ls.underCeiling === 0 && (gs.underCeiling > 0 || ls.boostedScore >= gs.boostedScore + 4)) {
              activeQueue = "global";
              pickIdx = globIdx;
            }
          } else {
            const genCat = String(state.general[pickIdx]?.category || "").trim();
            const globCat = String(state.global[globIdx]?.category || "").trim();
            const genCatCnt = genCat ? Number(policy.todayCategoryCounts[genCat] || 0) : 0;
            const globCatCnt = globCat ? Number(policy.todayCategoryCounts[globCat] || 0) : 0;
            if (globCatCnt === 0 && genCatCnt >= 1) {
              activeQueue = "global";
              pickIdx = globIdx;
            }
          }
        }
      }

      if (pickIdx < 0) {
        publishResult = {
          triggered: false,
          reason: "no_eligible_draft_above_min_score",
          queue: queueKey,
          min_score: policy.minScore,
        };
      } else {
        const list = state[activeQueue];
        const [chosen] = list.splice(pickIdx, 1);
        if (state.dispatched.includes(chosen.draft_id)) {
          stateDirty = true;
          publishResult = { triggered: false, reason: `already dispatched ${chosen.draft_id}` };
        } else {
          state.dispatched.push(chosen.draft_id);
          await saveState(env, state);
          stateDirty = false;

          const ghRes = await triggerGithubPublish(env, chosen.draft_id, chosen.user_note || "");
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
            publishResult = { triggered: false, rolled_back: true, draft_id: chosen.draft_id, queue: activeQueue, slot: kst.slotHHMM };
          } else {
            state.publish_log.push({
              ts: nowMs,
              kst_date: todayStr,
              queue: activeQueue,
              category: String(chosen.category || ""),
              draft_id: chosen.draft_id,
            });
            await saveState(env, state);
            if (chatId) {
              const label = activeQueue === "global" ? "글로벌" : "일반";
              const tLabel = { major: "대형", mid: "중형", buzz: "화제" }[normalizeTier(chosen)] || "일반";
              const sc = Number.isFinite(Number(chosen.priority_score)) ? Math.round(Number(chosen.priority_score)) : 50;
              await tgApi(env, "sendMessage", {
                chat_id: chatId,
                text:
                  `⏰ [${kst.slotHHMM} ${label} 자동발행 시작] (${todayCount + 1}/${policy.dailyCap})\n` +
                  `[${tLabel}|${sc}점] ${chosen.title || chosen.draft_id}\n` +
                  `남은 대기: 일반 ${state.general.length}건 · 글로벌 ${state.global.length}건`,
              });
            }
            publishResult = { triggered: true, draft_id: chosen.draft_id, queue: activeQueue, slot: kst.slotHHMM };
          }
        }
      }
    }
  }

  // 48h dry-spell notice (daytime 09:00~21:00 KST only, no forced generation)
  const kstHour = Number(kst.hhmm.slice(0, 2));
  if (
    !publishResult.triggered &&
    lastPublishTs > 0 &&
    nowMs - lastPublishTs >= DRY_ALERT_AFTER_MS &&
    nowMs - (state.last_dry_alert_ms || 0) >= DRY_ALERT_COOLDOWN_MS &&
    kstHour >= 9 &&
    kstHour <= 21
  ) {
    state.last_dry_alert_ms = nowMs;
    stateDirty = true;
    if (chatId) {
      await tgApi(env, "sendMessage", {
        chat_id: chatId,
        text: `ℹ️ 최근 48시간 동안 품질 컷오프(${policy.minScore}점) 통과 이슈가 없어 발행을 보류 중입니다.\n(기준 조정: /컷오프 <점수> 또는 수동 요청: /주제 <키워드>)`,
      });
    }
  }

  if (stateDirty) {
    await saveState(env, state);
  }
  return publishResult;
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
      url.pathname === "/queue/config" ||
      url.pathname === "/queue/metrics" ||
      url.pathname === "/queue/supply" ||
      url.pathname === "/queue/manage" ||
      url.pathname === "/queue/shorts-trigger"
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
            cadence: state.cadence,
            distribution: state.distribution,
            daily_supply: state.daily_supply,
            effective_policy: buildEffectivePolicyResponse(state, nowMs),
            general_count: state.general.length,
            global_count: state.global.length,
            manual_count: state.manual_requests.length,
            general: state.general,
            global: state.global,
            manual_requests: state.manual_requests,
            now_kst: kst.dateTimeStr,
            next_slot_kst: findNextSlot(kst.hhmm, state.start_after_ms, nowMs, state),
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/supply") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const state = await loadState(env);
        const kst = getKstInfo(nowMs);
        const kstDate = String(body?.kst_date || kst.dateTimeStr.slice(0, 10)).slice(0, 10);
        const updatedKst = String(body?.updated_kst || kst.dateTimeStr);
        const queueType = String(body?.queue_type || "general").toLowerCase();
        const rawCount = Number(body?.publishable_count);
        const count = Number.isFinite(rawCount) ? Math.max(0, Math.min(20, Math.floor(rawCount))) : 0;

        let supply = normalizeDailySupply(state.daily_supply);
        if (supply.kst_date !== kstDate) {
          supply = defaultDailySupply();
          supply.kst_date = kstDate;
        }
        if (queueType === "all" || queueType === "total") {
          supply.total_publishable = count;
        } else if (queueType === "global") {
          supply.global_publishable = count;
          supply.total_publishable = Math.min(20, supply.general_publishable + supply.global_publishable);
        } else {
          supply.general_publishable = count;
          supply.total_publishable = Math.min(20, supply.general_publishable + supply.global_publishable);
        }
        if (body?.per_category && typeof body.per_category === "object") {
          for (const cat of CATEGORIES) {
            if (Object.prototype.hasOwnProperty.call(body.per_category, cat)) {
              const v = Number(body.per_category[cat]);
              if (Number.isFinite(v) && (queueType === "general" || v > 0)) {
                supply.per_category[cat] = Math.max(0, Math.floor(v));
              }
            }
          }
        }
        supply.updated_kst = updatedKst;
        state.daily_supply = supply;
        await saveState(env, state);
        return new Response(
          JSON.stringify({
            ok: true,
            daily_supply: state.daily_supply,
            effective_policy: buildEffectivePolicyResponse(state, nowMs),
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/metrics") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const state = await loadState(env);
        const kst = getKstInfo(nowMs);
        const updatedKst = String(body?.updated_kst || kst.dateTimeStr);
        state.cadence = applyMetricsToCadence(
          state.cadence,
          body?.median_views,
          body?.sample_size,
          updatedKst,
          {
            recent_reactions_total: body?.recent_reactions_total,
            recent_avg_reactions: body?.recent_avg_reactions,
          },
        );
        const distRes = applyMetricsToDistribution(
          state.distribution,
          body,
          nowMs,
          updatedKst,
        );
        state.distribution = distRes.distribution;
        await saveState(env, state);

        if (distRes.graduated) {
          const chatId = String(env.ALLOWED_USER_ID || "").trim();
          if (chatId && env.TELEGRAM_BOT_TOKEN) {
            const orderLine = state.distribution.priority_categories.map((c, i) => `${i + 1}.${c}`).join(" · ");
            await tgApi(env, "sendMessage", {
              chat_id: chatId,
              text:
                `🎉 이슈밸 카테고리 배분 2단계 졸업 확정!\n` +
                `• 기준 달성: 표본 ${state.distribution.total_sample_size}건 · 중앙값 ${state.distribution.median_views}뷰 (2회 연속)\n` +
                `• 전환 모드: 균등분배(4분야 최소 1건) + 인기 카테고리 부스트 [확정]\n` +
                `• 현재 우선순위: ${orderLine}`,
            }).catch(() => {});
          }
        }
        return new Response(
          JSON.stringify({
            ok: true,
            cadence: state.cadence,
            distribution: state.distribution,
            graduated: distRes.graduated,
            refreshed: distRes.refreshed,
            daily_supply: state.daily_supply,
            effective_policy: buildEffectivePolicyResponse(state, nowMs),
          }),
          { headers: { "Content-Type": "application/json" } },
        );
      }

      if (request.method === "POST" && url.pathname === "/queue/shorts-trigger") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const state = await loadState(env);
        const draftId = String(body?.draft_id || "").trim();
        const res = await dispatchShortsRequest(env, state, draftId, {
          chatId: String(env.ALLOWED_USER_ID || "").trim(),
          nowMs,
          force: Boolean(body?.force),
          uploadYoutube: body?.upload_youtube !== false,
          privacy: String(body?.privacy || "private"),
          title: String(body?.title || ""),
        });
        return new Response(JSON.stringify(res), {
          status: res.ok ? 200 : 409,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (request.method === "POST" && url.pathname === "/queue/manage") {
        let body;
        try {
          body = await request.json();
        } catch {
          return new Response("Bad Request", { status: 400 });
        }
        const state = await loadState(env);
        const removeIds = new Set(Array.isArray(body?.remove_ids) ? body.remove_ids.map(String) : []);
        const updateScores = body?.update_scores && typeof body.update_scores === "object" ? body.update_scores : {};
        const moveToGeneral = new Set(Array.isArray(body?.move_to_general) ? body.move_to_general.map(String) : []);
        const removed = [];
        const updated = [];
        const moved = [];

        if (removeIds.size > 0) {
          for (const key of ["general", "global"]) {
            state[key] = state[key].filter((item) => {
              if (removeIds.has(String(item.draft_id))) {
                removed.push(item.draft_id);
                return false;
              }
              return true;
            });
          }
        }

        if (moveToGeneral.size > 0) {
          const remainingGlobal = [];
          for (const item of state.global) {
            if (moveToGeneral.has(String(item.draft_id))) {
              if (!state.general.some((x) => x.draft_id === item.draft_id)) {
                state.general.push(item);
              }
              moved.push(item.draft_id);
            } else {
              remainingGlobal.push(item);
            }
          }
          state.global = remainingGlobal;
        }

        for (const key of ["general", "global"]) {
          for (const item of state[key]) {
            const rawNew = updateScores[String(item.draft_id)];
            if (rawNew !== undefined && Number.isFinite(Number(rawNew))) {
              item.priority_score = Math.round(Number(rawNew) * 10) / 10;
              updated.push({ draft_id: item.draft_id, priority_score: item.priority_score });
            }
          }
        }

        await saveState(env, state);
        return new Response(
          JSON.stringify({
            ok: true,
            removed,
            moved,
            updated,
            general_count: state.general.length,
            global_count: state.global.length,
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
            next_slot_kst: findNextSlot(kst.hhmm, state.start_after_ms, nowMs, state),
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

    if (action === "shorts") {
      const state = await loadState(env);
      const res = await dispatchShortsRequest(env, state, draftId, {
        chatId,
        nowMs,
        force: false,
        uploadYoutube: true,
        privacy: "private",
      });
      await clearButtons(env, chatId, messageId);
      if (res.ok) {
        await tgApi(env, "answerCallbackQuery", {
          callback_query_id: cb.id,
          text: "쇼츠 제작·비공개 업로드를 시작합니다!",
        });
      } else if (res.reason === "already_dispatched") {
        await tgApi(env, "answerCallbackQuery", {
          callback_query_id: cb.id,
          text: "이미 쇼츠 제작 요청된 초안입니다.",
        });
      } else if (res.reason === "shorts_daily_cap_reached") {
        await tgApi(env, "answerCallbackQuery", {
          callback_query_id: cb.id,
          text: `오늘 쇼츠 상한(${SHORTS_DAILY_CAP}편)에 도달했습니다.`,
        });
      } else {
        await tgApi(env, "answerCallbackQuery", {
          callback_query_id: cb.id,
          text: "쇼츠 요청 실패 — 알림을 확인하세요.",
        });
      }
      return new Response("ok", { status: 200 });
    }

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
      const queuedItem =
        state.general.find((x) => x.draft_id === draftId) ||
        state.global.find((x) => x.draft_id === draftId);
      const userNote = queuedItem?.user_note || "";
      const kst = getKstInfo(nowMs);
      const todayStr = kst.dateTimeStr.slice(0, 10);
      const itemQueue = state.global.some((x) => x.draft_id === draftId) ? "global" : "general";
      const itemCategory = String(queuedItem?.category || "");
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

      const ghRes = await triggerGithubPublish(env, draftId, userNote);
      if (ghRes.ok) {
        state.publish_log.push({
          ts: nowMs,
          kst_date: todayStr,
          queue: itemQueue,
          category: itemCategory,
          draft_id: draftId,
        });
        await saveState(env, state);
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
