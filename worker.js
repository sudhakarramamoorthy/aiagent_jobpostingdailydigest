/**
 * Cloudflare Worker for Job Digest Portal
 *  - Serves static portal assets from `./portal` via `env.ASSETS`.
 *  - POST /api/trigger-first-digest: Authenticated once-per-user GitHub Actions
 *    dispatch for first-time signup welcome email & first-criteria digest.
 *  - POST /api/live-job-search: Authenticated real-time live job posting search
 *    based on the logged-in user's configured job criteria (keywords + hubs).
 */

const LINKEDIN_REGION_HINTS = {
  uae: "United Arab Emirates",
  "united arab emirates": "United Arab Emirates",
  "saudi arabia": "Saudi Arabia",
  ksa: "Saudi Arabia",
  qatar: "Qatar",
  kuwait: "Kuwait",
  oman: "Oman",
  bahrain: "Bahrain",
  "middle east": "United Arab Emirates",
  gcc: "United Arab Emirates",
  switzerland: "Switzerland",
  luxembourg: "Luxembourg",
  austria: "Austria",
  india: "India",
  uk: "United Kingdom",
  "united kingdom": "United Kingdom",
  usa: "United States",
  us: "United States",
  singapore: "Singapore",
  germany: "Germany",
  netherlands: "Netherlands",
  france: "France",
  belgium: "Belgium",
  ireland: "Ireland",
  spain: "Spain",
  italy: "Italy",
  portugal: "Portugal",
  poland: "Poland",
  sweden: "Sweden",
  europe: "European Union",
  eu: "European Union",
  australia: "Australia",
};

const FRESHNESS_TO_TPR = {
  "24h": "r86400",
  "7d": "r604800",
  "30d": "r2592000",
};

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}

function decodeHtmlEntities(str) {
  return String(str || "")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&#x27;/g, "'")
    .replace(/&nbsp;/g, " ");
}

function escapeRegExp(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function compilePhraseRegexes(csvStr) {
  const out = [];
  for (const raw of String(csvStr || "").split(/[,;]+/)) {
    const cleaned = raw.replace(/\([^)]*\)/g, "").trim();
    if (cleaned.length < 2) continue;
    const escaped = escapeRegExp(cleaned).replace(/\s+/g, "\\s+");
    out.push({ phrase: cleaned, re: new RegExp(`\\b${escaped}\\b`, "i") });
  }
  return out;
}

function parseLinkedinCards(htmlBody, region, hub) {
  const blocks = String(htmlBody || "").split(/<li[^>]*>/i).slice(1);
  const results = [];
  for (const block of blocks) {
    const titleM = block.match(/base-search-card__title[^>]*>\s*([^<]+?)\s*</i);
    const orgM = block.match(/base-search-card__subtitle[^>]*>([\s\S]*?)<\/h4>/i);
    const urlM = block.match(/base-card__full-link[^>]*href="([^"]+)"/i);
    const locM = block.match(/job-search-card__location[^>]*>\s*([^<]+?)\s*</i);
    const timeM = block.match(/<time[^>]*datetime="([^"]+)"[^>]*>\s*([^<]*?)\s*<\/time>/i);
    if (!titleM || !urlM) continue;

    const title = decodeHtmlEntities(titleM[1].replace(/\s+/g, " ").trim());
    const orgRaw = orgM ? orgM[1].replace(/<[^>]+>/g, " ") : "";
    const organization = decodeHtmlEntities(orgRaw.replace(/\s+/g, " ").trim()) || "Confidential / Executive Search";
    const applyUrl = decodeHtmlEntities(urlM[1]).split("?")[0].trim();
    const locationDetail = locM ? decodeHtmlEntities(locM[1].replace(/\s+/g, " ").trim()) : hub;

    let postedFreshness = "Live · LinkedIn";
    let postedDate = "";
    if (timeM) {
      postedDate = timeM[1].trim();
      const rel = timeM[2].replace(/\s+/g, " ").trim();
      postedFreshness = rel ? `${rel} (${postedDate}) · LinkedIn` : `${postedDate} · LinkedIn`;
    }

    if (title && /^https?:\/\//i.test(applyUrl)) {
      results.push({
        title,
        organization,
        region,
        city: hub,
        location_detail: locationDetail,
        posted_date: postedDate,
        posted_freshness: postedFreshness,
        apply_url: applyUrl,
        source: "LinkedIn Live",
      });
    }
  }
  return results;
}

function scoreLivePosting(posting, criteria) {
  const title = posting.title || "";
  const fullText = `${title} ${posting.organization || ""} ${posting.location_detail || ""}`;

  const targetPats = compilePhraseRegexes(criteria.target_roles || "");
  const excludedPats = compilePhraseRegexes(criteria.excluded_roles || "");
  const domainTokens = String(criteria.core_domain_profile || "")
    .split(/[,;:/()\n]+/)
    .map((t) => t.trim())
    .filter((t) => t.length >= 3 && !/^(and|the|for|with|from|role|roles|leadership)$/i.test(t))
    .slice(0, 24);
  const negTokens = String(criteria.negative_filters || "")
    .split(/[,;:/()\n]+/)
    .map((t) => t.trim())
    .filter((t) => t.length >= 3)
    .slice(0, 14);

  const matchedTargets = targetPats.filter((p) => p.re.test(title)).map((p) => p.phrase);
  let excludedHit = "";
  for (const p of excludedPats) {
    if (!p.re.test(title)) continue;
    if (p.phrase.includes(" ") || matchedTargets.length === 0) {
      excludedHit = p.phrase;
      break;
    }
  }

  const matchedDomains = [];
  for (const tok of domainTokens) {
    const re = new RegExp(`\\b${escapeRegExp(tok)}\\b`, "i");
    if (re.test(fullText) && !matchedDomains.includes(tok)) {
      matchedDomains.push(tok);
    }
  }
  const negHit = negTokens.find((tok) => new RegExp(`\\b${escapeRegExp(tok)}\\b`, "i").test(title)) || "";

  if (excludedHit || negHit) {
    return {
      match_score: 30,
      relevance_tier: "Low Relevance",
      is_excluded: true,
      match_note: excludedHit
        ? `Excluded seniority/title match (${excludedHit}).`
        : `Negative filter keyword match (${negHit}).`,
    };
  }

  let score = 68;
  if (matchedTargets.length > 0) score += 14;
  if (matchedDomains.length >= 2) score += 11;
  else if (matchedDomains.length === 1) score += 6;
  score = Math.min(96, score);

  const minCut = Number(criteria.min_match_score ?? 80);
  const highThr = Number(criteria.high_relevance_threshold ?? 85);
  let tier = "Live Match";
  if (score > highThr) tier = "High Relevance";
  else if (score > minCut) tier = "Medium Relevance";

  const reasons = [];
  if (matchedTargets.length) reasons.push(`Matches target role (${matchedTargets.slice(0, 2).join(", ")})`);
  if (matchedDomains.length) reasons.push(`Domain signals: ${matchedDomains.slice(0, 3).join(", ")}`);
  if (!reasons.length) reasons.push(`Matched live search keywords in ${posting.city}, ${posting.region}`);

  return {
    match_score: score,
    relevance_tier: tier,
    is_excluded: false,
    match_note: reasons.join(" · "),
  };
}

async function authenticateSupabaseUser(request, env) {
  const authHeader = request.headers.get("Authorization") || "";
  const token = authHeader.startsWith("Bearer ") ? authHeader.slice(7).trim() : "";
  if (!token) {
    return { errorResponse: jsonResponse({ ok: false, error: "Missing Authorization bearer token" }, 401) };
  }

  const supabaseUrl = (env.SUPABASE_URL || "").trim().replace(/\/+$/, "");
  const supabaseAnonKey = (env.SUPABASE_ANON_KEY || "").trim();
  if (!supabaseUrl || !supabaseAnonKey) {
    return { errorResponse: jsonResponse({ ok: false, error: "Supabase configuration missing in Worker" }, 500) };
  }

  const userResp = await fetch(`${supabaseUrl}/auth/v1/user`, {
    method: "GET",
    headers: {
      apikey: supabaseAnonKey,
      Authorization: `Bearer ${token}`,
      Accept: "application/json",
    },
  });
  if (!userResp.ok) {
    return { errorResponse: jsonResponse({ ok: false, error: "Invalid or expired session token" }, 401) };
  }
  const user = await userResp.json();
  const userId = user && user.id ? String(user.id) : "";
  const userEmail = user && user.email ? String(user.email).trim() : "";
  if (!userId || !userEmail) {
    return { errorResponse: jsonResponse({ ok: false, error: "Authenticated user has no email" }, 400) };
  }

  return { token, supabaseUrl, supabaseAnonKey, userId, userEmail };
}

async function handleLiveJobSearch(request, env) {
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
  }

  const auth = await authenticateSupabaseUser(request, env);
  if (auth.errorResponse) return auth.errorResponse;

  let body = {};
  try {
    body = await request.json();
  } catch (_err) {
    body = {};
  }

  const criteriaId = String(body.criteria_id || "").trim();
  const hubFilter = String(body.hub_filter || "ALL").trim();
  const hubFilters = Array.isArray(body.hub_filters)
    ? body.hub_filters.map((h) => String(h || "").trim()).filter(Boolean)
    : [];
  const freshness = FRESHNESS_TO_TPR[body.freshness] ? body.freshness : "7d";
  const keywordOverride = String(body.keyword_override || "").trim();
  const tprCode = FRESHNESS_TO_TPR[freshness];

  if (!criteriaId) {
    return jsonResponse({ ok: false, error: "criteria_id is required" }, 400);
  }

  // Fetch the user's own criteria row via RLS-scoped JWT
  const critResp = await fetch(
    `${auth.supabaseUrl}/rest/v1/jd_job_criteria?id=eq.${encodeURIComponent(criteriaId)}&select=*`,
    {
      headers: {
        apikey: auth.supabaseAnonKey,
        Authorization: `Bearer ${auth.token}`,
        Accept: "application/json",
      },
    }
  );
  if (!critResp.ok) {
    return jsonResponse({ ok: false, error: "Could not load job criteria from Supabase" }, 502);
  }
  const critRows = await critResp.json();
  if (!Array.isArray(critRows) || !critRows.length) {
    return jsonResponse({ ok: false, error: "Criteria not found or access denied" }, 404);
  }
  const criteria = critRows[0];

  const allActiveHubs = (Array.isArray(criteria.locations) ? criteria.locations : []).filter(
    (l) => l && l.active !== false && l.region && l.city
  );
  let selectedHubs;
  if (hubFilters.length > 0) {
    const wanted = new Set(hubFilters.map((s) => s.toLowerCase()));
    selectedHubs = allActiveHubs
      .filter((l) => wanted.has(`${l.city}, ${l.region}`.toLowerCase()) || wanted.has(String(l.city).toLowerCase()))
      .slice(0, 6);
  } else if (hubFilter !== "ALL") {
    selectedHubs = allActiveHubs.filter((l) => `${l.city}, ${l.region}` === hubFilter || l.city === hubFilter);
  } else {
    selectedHubs = allActiveHubs.slice(0, 6);
  }

  if (!selectedHubs.length) {
    return jsonResponse({ ok: false, error: "No active hubs configured for this criteria" }, 400);
  }

  let queries = [];
  if (keywordOverride) {
    queries = [keywordOverride];
  } else {
    queries = String(criteria.search_keywords || "")
      .split(/[;\n]+/)
      .map((s) => s.trim())
      .filter(Boolean)
      .slice(0, 2);
    if (!queries.length && criteria.target_roles) {
      const topRoles = String(criteria.target_roles)
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 3);
      if (topRoles.length) queries = [topRoles.join(" OR ")];
    }
    if (!queries.length) queries = [criteria.name || "Director"];
  }

  // Cap total parallel subrequests cleanly for fast 2-4s Worker response
  const tasks = [];
  for (const loc of selectedHubs) {
    const isRemote = String(loc.region).trim().toLowerCase() === "remote";
    const primaryCity = String(loc.city).split("/")[0].trim();
    const countryHint = LINKEDIN_REGION_HINTS[String(loc.region).trim().toLowerCase()] || String(loc.region).trim();
    const locationParam = isRemote ? "Worldwide" : `${primaryCity}, ${countryHint}`;

    for (const rawKw of queries) {
      if (tasks.length >= 8) break;
      const kw = isRemote && !/remote/i.test(rawKw) ? `${rawKw} Remote` : rawKw;
      const params = new URLSearchParams({
        keywords: kw,
        location: locationParam,
        f_TPR: tprCode,
        start: "0",
      });
      if (isRemote) params.set("f_WT", "2");

      const url = `https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?${params.toString()}`;
      tasks.push({ region: loc.region, hub: loc.city, keyword: kw, url });
    }
  }

  const headers = {
    "User-Agent":
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    Accept: "text/html,application/xhtml+xml",
  };

  let rateLimitedCount = 0;
  const settled = await Promise.allSettled(
    tasks.map(async (t) => {
      const resp = await fetch(t.url, { headers });
      if (resp.status === 429 || resp.status === 999) {
        rateLimitedCount += 1;
        return [];
      }
      if (!resp.ok) return [];
      const html = await resp.text();
      return parseLinkedinCards(html, t.region, t.hub);
    })
  );

  const seenUrls = new Set();
  const seenKeys = new Set();
  const liveJobs = [];

  for (const res of settled) {
    if (res.status !== "fulfilled" || !Array.isArray(res.value)) continue;
    for (const card of res.value) {
      const urlNorm = card.apply_url.toLowerCase().replace(/\/+$/, "");
      const dedupKey = `${card.organization.toLowerCase()}|${card.title.toLowerCase()}|${card.city.toLowerCase()}`;
      if (seenUrls.has(urlNorm) || seenKeys.has(dedupKey)) continue;
      seenUrls.add(urlNorm);
      seenKeys.add(dedupKey);

      const scored = scoreLivePosting(card, criteria);
      liveJobs.push({ ...card, ...scored });
    }
  }

  liveJobs.sort((a, b) => {
    if (a.is_excluded !== b.is_excluded) return a.is_excluded ? 1 : -1;
    if (b.match_score !== a.match_score) return b.match_score - a.match_score;
    return String(b.posted_date || "").localeCompare(String(a.posted_date || ""));
  });

  const primaryQuery = queries[0] || criteria.name || "";
  const primaryHub = selectedHubs[0];
  const primaryCityText = primaryHub
    ? primaryHub.region.toLowerCase() === "remote"
      ? "Remote"
      : `${primaryHub.city.split("/")[0].trim()}, ${primaryHub.region}`
    : "";

  const quickPortalLinks = [
    {
      label: "LinkedIn Live",
      url: `https://www.linkedin.com/jobs/search/?keywords=${encodeURIComponent(primaryQuery)}&location=${encodeURIComponent(primaryCityText)}&f_TPR=${tprCode}`,
    },
    {
      label: "Indeed Live",
      url: `https://www.indeed.com/jobs?q=${encodeURIComponent(primaryQuery)}&l=${encodeURIComponent(primaryCityText)}`,
    },
    {
      label: "Naukri Live",
      url: `https://www.naukri.com/${encodeURIComponent(primaryQuery.toLowerCase().replace(/[^a-z0-9]+/g, "-"))}-jobs`,
    },
    {
      label: "Google Jobs",
      url: `https://www.google.com/search?q=${encodeURIComponent(`${primaryQuery} jobs in ${primaryCityText}`)}&ibp=htl;jobs`,
    },
  ];

  return jsonResponse({
    ok: true,
    criteria_name: criteria.name,
    freshness,
    hubs_searched: selectedHubs.map((h) => `${h.city}, ${h.region}`),
    queries_used: queries,
    rate_limited_queries: rateLimitedCount,
    fetched_at: new Date().toISOString(),
    total_found: liveJobs.length,
    jobs: liveJobs.slice(0, 60),
    quick_portal_links: quickPortalLinks,
  });
}

function parseRecipientEmails(rawStr, fallbackEmail) {
  const out = [];
  const seen = new Set();
  for (const token of String(rawStr || "").split(/[,;\s]+/)) {
    const cleaned = token.trim();
    if (!cleaned || !cleaned.includes("@")) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      out.push(cleaned);
    }
  }
  if (!out.length && fallbackEmail) out.push(fallbackEmail);
  return out;
}

async function handleMailLiveSearch(request, env) {
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
  }

  const auth = await authenticateSupabaseUser(request, env);
  if (auth.errorResponse) return auth.errorResponse;

  const githubToken = (env.GITHUB_DISPATCH_TOKEN || "").trim();
  const githubRepo = (env.GITHUB_REPO || "sudhakarramamoorthy/aiagent_jobpostingdailydigest").trim();
  const workflowFile = (env.GITHUB_WORKFLOW_FILE || "daily_digest.yml").trim();

  let body = {};
  try {
    body = await request.json();
  } catch (_err) {
    body = {};
  }

  const criteriaId = String(body.criteria_id || "").trim();
  const rawJobs = Array.isArray(body.jobs) ? body.jobs : [];
  if (!criteriaId) {
    return jsonResponse({ ok: false, error: "criteria_id is required" }, 400);
  }
  if (!rawJobs.length) {
    return jsonResponse({ ok: false, error: "No live search postings to mail. Run a live search first." }, 400);
  }

  // Fetch authoritative criteria & recipient_emails via RLS-scoped user JWT
  const critResp = await fetch(
    `${auth.supabaseUrl}/rest/v1/jd_job_criteria?id=eq.${encodeURIComponent(criteriaId)}&select=id,name,recipient_emails`,
    {
      headers: {
        apikey: auth.supabaseAnonKey,
        Authorization: `Bearer ${auth.token}`,
        Accept: "application/json",
      },
    }
  );
  if (!critResp.ok) {
    return jsonResponse({ ok: false, error: "Could not verify criteria in Supabase" }, 502);
  }
  const critRows = await critResp.json();
  if (!Array.isArray(critRows) || !critRows.length) {
    return jsonResponse({ ok: false, error: "Criteria not found or access denied" }, 404);
  }
  const criteria = critRows[0];
  const recipients = parseRecipientEmails(criteria.recipient_emails, auth.userEmail);

  // Compact & sanitize jobs safely under GitHub workflow_dispatch payload limit (~26 KB max)
  const compactJobs = [];
  let runningBytes = 2;
  for (const j of rawJobs.slice(0, 30)) {
    const item = {
      title: String(j.title || "").slice(0, 140),
      organization: String(j.organization || "").slice(0, 100),
      region: String(j.region || "Global").slice(0, 50),
      city: String(j.city || j.location_detail || "").slice(0, 60),
      posted_freshness: String(j.posted_freshness || "Live · LinkedIn").slice(0, 60),
      match_score: Math.max(0, Math.min(100, Number(j.match_score || 0))),
      relevance_tier: String(j.relevance_tier || "Live Match").slice(0, 30),
      reason: String(j.match_note || j.reason || "Live search result").slice(0, 220),
      apply_url: String(j.apply_url || "").slice(0, 260),
    };
    const serializedLen = JSON.stringify(item).length + 2;
    if (runningBytes + serializedLen > 26000) break;
    runningBytes += serializedLen;
    compactJobs.push(item);
  }

  if (!githubToken) {
    return jsonResponse(
      { ok: false, error: "GITHUB_DISPATCH_TOKEN secret is not configured in Cloudflare Worker Settings." },
      503
    );
  }

  const ghResp = await fetch(
    `https://api.github.com/repos/${githubRepo}/actions/workflows/${workflowFile}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${githubToken}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "JobDigestPortalWorker/1.0",
      },
      body: JSON.stringify({
        ref: "main",
        inputs: {
          target_user_email: auth.userEmail,
          trigger_reason: "mail_live_search",
          criteria_id: criteria.id,
          live_jobs_json: JSON.stringify(compactJobs),
        },
      }),
    }
  );

  if (!ghResp.ok) {
    const errText = await ghResp.text().catch(() => "");
    return jsonResponse(
      { ok: false, error: `Email dispatch failed (${ghResp.status}): ${errText.slice(0, 200)}` },
      502
    );
  }

  return jsonResponse({
    ok: true,
    criteria_name: criteria.name,
    recipients,
    jobs_count: compactJobs.length,
  });
}

async function handleTriggerFirstDigest(request, env) {
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
  }

  const auth = await authenticateSupabaseUser(request, env);
  if (auth.errorResponse) return auth.errorResponse;

  const githubToken = (env.GITHUB_DISPATCH_TOKEN || "").trim();
  const githubRepo = (env.GITHUB_REPO || "sudhakarramamoorthy/aiagent_jobpostingdailydigest").trim();
  const workflowFile = (env.GITHUB_WORKFLOW_FILE || "daily_digest.yml").trim();

  let body = {};
  try {
    body = await request.json();
  } catch (_err) {
    body = {};
  }
  const mode = body.mode === "first_criteria" ? "first_criteria" : "first_signup";
  const flagColumn = mode === "first_criteria" ? "first_criteria_digest_sent" : "welcome_digest_sent";

  // Check idempotency flag in jd_user_profiles (graceful if columns not yet migrated)
  let columnAvailable = true;
  try {
    const profResp = await fetch(
      `${auth.supabaseUrl}/rest/v1/jd_user_profiles?id=eq.${encodeURIComponent(auth.userId)}&select=id,${flagColumn}`,
      {
        headers: {
          apikey: auth.supabaseAnonKey,
          Authorization: `Bearer ${auth.token}`,
          Accept: "application/json",
        },
      }
    );
    if (profResp.ok) {
      const rows = await profResp.json();
      if (Array.isArray(rows) && rows[0] && rows[0][flagColumn] === true) {
        return jsonResponse({ ok: false, already_sent: true, email: auth.userEmail, mode }, 200);
      }
    } else {
      columnAvailable = false;
    }
  } catch (_err) {
    columnAvailable = false;
  }

  if (!githubToken) {
    return jsonResponse(
      {
        ok: false,
        setup_required: true,
        error: "GITHUB_DISPATCH_TOKEN secret not yet configured in Cloudflare Worker Settings.",
      },
      503
    );
  }

  const ghResp = await fetch(
    `https://api.github.com/repos/${githubRepo}/actions/workflows/${workflowFile}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${githubToken}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "JobDigestPortalWorker/1.0",
      },
      body: JSON.stringify({
        ref: "main",
        inputs: {
          target_user_email: auth.userEmail,
          trigger_reason: mode,
        },
      }),
    }
  );

  if (!ghResp.ok) {
    const errText = await ghResp.text().catch(() => "");
    return jsonResponse(
      {
        ok: false,
        error: `GitHub workflow dispatch failed (${ghResp.status}): ${errText.slice(0, 200)}`,
      },
      502
    );
  }

  if (columnAvailable) {
    await fetch(
      `${auth.supabaseUrl}/rest/v1/jd_user_profiles?id=eq.${encodeURIComponent(auth.userId)}`,
      {
        method: "PATCH",
        headers: {
          apikey: auth.supabaseAnonKey,
          Authorization: `Bearer ${auth.token}`,
          "Content-Type": "application/json",
          Prefer: "return=minimal",
        },
        body: JSON.stringify({ [flagColumn]: true }),
      }
    ).catch(() => {});
  }

  return jsonResponse({ ok: true, triggered: true, email: auth.userEmail, mode }, 200);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/trigger-first-digest") {
      return handleTriggerFirstDigest(request, env);
    }
    if (url.pathname === "/api/live-job-search") {
      return handleLiveJobSearch(request, env);
    }
    if (url.pathname === "/api/mail-live-search") {
      return handleMailLiveSearch(request, env);
    }
    return env.ASSETS.fetch(request);
  },
};
