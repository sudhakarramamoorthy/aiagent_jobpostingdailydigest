/**
 * Cloudflare Worker for Job Digest Portal (Static Assets + First-Signup Trigger API).
 *
 * - Serves static portal assets from `./portal` via `env.ASSETS`.
 * - Exposes authenticated `POST /api/trigger-first-digest`:
 *     1. Validates the caller's Supabase JWT via `${SUPABASE_URL}/auth/v1/user`.
 *     2. Checks `jd_user_profiles` (using caller's own RLS-scoped JWT) so the
 *        first-signup / first-criteria email fires at most once per user.
 *     3. Dispatches GitHub Actions `daily_digest.yml` with `target_user_email`
 *        and `trigger_reason` using Worker secret `GITHUB_DISPATCH_TOKEN`.
 */

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}

async function handleTriggerFirstDigest(request, env) {
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
  }

  const authHeader = request.headers.get("Authorization") || "";
  const token = authHeader.startsWith("Bearer ") ? authHeader.slice(7).trim() : "";
  if (!token) {
    return jsonResponse({ ok: false, error: "Missing Authorization bearer token" }, 401);
  }

  const supabaseUrl = (env.SUPABASE_URL || "").trim().replace(/\/+$/, "");
  const supabaseAnonKey = (env.SUPABASE_ANON_KEY || "").trim();
  const githubToken = (env.GITHUB_DISPATCH_TOKEN || "").trim();
  const githubRepo = (env.GITHUB_REPO || "sudhakarramamoorthy/aiagent_jobpostingdailydigest").trim();
  const workflowFile = (env.GITHUB_WORKFLOW_FILE || "daily_digest.yml").trim();

  if (!supabaseUrl || !supabaseAnonKey) {
    return jsonResponse({ ok: false, error: "Supabase configuration missing in Worker" }, 500);
  }

  let body = {};
  try {
    body = await request.json();
  } catch (_err) {
    body = {};
  }
  const mode = body.mode === "first_criteria" ? "first_criteria" : "first_signup";
  const flagColumn = mode === "first_criteria" ? "first_criteria_digest_sent" : "welcome_digest_sent";

  // 1. Verify caller's Supabase JWT -> get authoritative user id & email
  const userResp = await fetch(`${supabaseUrl}/auth/v1/user`, {
    method: "GET",
    headers: {
      apikey: supabaseAnonKey,
      Authorization: `Bearer ${token}`,
      Accept: "application/json",
    },
  });
  if (!userResp.ok) {
    return jsonResponse({ ok: false, error: "Invalid or expired session token" }, 401);
  }
  const user = await userResp.json();
  const userId = user && user.id ? String(user.id) : "";
  const userEmail = user && user.email ? String(user.email).trim() : "";
  if (!userId || !userEmail) {
    return jsonResponse({ ok: false, error: "Authenticated user has no email" }, 400);
  }

  // 2. Check idempotency flag in jd_user_profiles (graceful if columns not yet migrated)
  let columnAvailable = true;
  try {
    const profResp = await fetch(
      `${supabaseUrl}/rest/v1/jd_user_profiles?id=eq.${encodeURIComponent(userId)}&select=id,${flagColumn}`,
      {
        headers: {
          apikey: supabaseAnonKey,
          Authorization: `Bearer ${token}`,
          Accept: "application/json",
        },
      }
    );
    if (profResp.ok) {
      const rows = await profResp.json();
      if (Array.isArray(rows) && rows[0] && rows[0][flagColumn] === true) {
        return jsonResponse({ ok: false, already_sent: true, email: userEmail, mode }, 200);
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

  // 3. Trigger GitHub Actions workflow_dispatch scoped strictly to this new user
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
          target_user_email: userEmail,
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

  // 4. Mark flag sent on jd_user_profiles (best-effort)
  if (columnAvailable) {
    await fetch(
      `${supabaseUrl}/rest/v1/jd_user_profiles?id=eq.${encodeURIComponent(userId)}`,
      {
        method: "PATCH",
        headers: {
          apikey: supabaseAnonKey,
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
          Prefer: "return=minimal",
        },
        body: JSON.stringify({ [flagColumn]: true }),
      }
    ).catch(() => {});
  }

  return jsonResponse({ ok: true, triggered: true, email: userEmail, mode }, 200);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/trigger-first-digest") {
      return handleTriggerFirstDigest(request, env);
    }
    return env.ASSETS.fetch(request);
  },
};
