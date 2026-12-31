/**
 * Job Digest Multi-Tenant Portal — Frontend Application
 *
 * Modes:
 *  1. Live Supabase Mode: Activated automatically when PORTAL_CONFIG.SUPABASE_URL
 *     and PORTAL_CONFIG.SUPABASE_ANON_KEY are configured in portal/config.js.
 *     Uses Supabase Auth (Google OAuth + Email/Password + Magic Link + TOTP 2FA)
 *     and PostgreSQL Row-Level Security (jd_user_profiles, jd_job_criteria, jd_tracked_jobs).
 *  2. Interactive Multi-User Sandbox Mode: Active when SUPABASE_URL is blank (or ?demo=1),
 *     storing isolated per-user data in localStorage so you can test User A (2 criteria) vs
 *     User B (new signup -> Self-Help Guide -> 5 criteria) safely before going live.
 */

(() => {
  "use strict";

  const CFG = window.PORTAL_CONFIG || {};
  const FORCE_DEMO = new URLSearchParams(window.location.search).get("demo") === "1";
  const IS_LIVE_SUPABASE =
    !FORCE_DEMO &&
    Boolean((CFG.SUPABASE_URL || "").trim()) &&
    Boolean((CFG.SUPABASE_ANON_KEY || "").trim()) &&
    Boolean(window.supabase && window.supabase.createClient);

  const sb = IS_LIVE_SUPABASE
    ? window.supabase.createClient(CFG.SUPABASE_URL.trim(), CFG.SUPABASE_ANON_KEY.trim())
    : null;

  // ---------------------------------------------------------------------------
  // Starter Templates for the Self-Help Onboarding Page
  // ---------------------------------------------------------------------------
  const STARTER_TEMPLATES = [
    {
      title: "Executive IT Leadership",
      desc: "Director / Head of IT / CIO roles across Retail, Omnichannel, POS/OMS & Enterprise ERP.",
      data: {
        name: "Executive IT Leadership",
        min_match_score: 80,
        high_relevance_threshold: 85,
        target_roles: "Director, Senior Director, Head of IT, Group CIO, Chief Information Officer (CIO)",
        excluded_roles: "Manager, Associate Director, Assistant Director, Team Lead, Project Manager, Program Manager",
        core_domain_profile:
          "Enterprise Applications & Retail Technology leadership: Store POS, EFT payments, Omnichannel OMS, Unified Commerce / BOPIS, ERP (SAP S/4HANA, Dynamics 365, Oracle), CRM, Supply Chain, Vendor/SLA Governance.",
        negative_filters:
          "Purely hands-on network, server, endpoint/EUC (Intune/SCCM/VDI), or L1/L2 Service Desk operations; mandatory non-English fluency.",
        search_keywords: "Director of IT Retail OR Enterprise Applications OR ERP; Head of IT OR Chief Information Officer",
        comp_format: "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
        locations: [
          { region: "UAE", city: "Dubai", active: true },
          { region: "Saudi Arabia", city: "Riyadh", active: true },
          { region: "India", city: "Bengaluru", active: true },
          { region: "India", city: "Chennai", active: true },
          { region: "Remote", city: "Global / India-Eligible Remote", active: true },
        ],
      },
    },
    {
      title: "Finance & Internal Audit Leadership",
      desc: "Head of Internal Audit, Financial Controller, SOX/ICFR & Interim CFO roles.",
      data: {
        name: "Finance Leadership Job Digest",
        min_match_score: 80,
        high_relevance_threshold: 85,
        target_roles: "Head of Internal Audit, Internal Audit Director, Financial Reporting Controller, SOX & ICFR Lead, Finance Transformation Lead, Interim CFO",
        excluded_roles: "Intern, Trainee, Fresher, Junior Accountant, Accounts Executive, Bookkeeper",
        core_domain_profile:
          "Enterprise Finance, Internal Audit, Statutory Reporting (US GAAP / IFRS / Ind AS), Record-to-Report (R2R), GCC / Shared Services Finance Leadership, Risk Advisory.",
        negative_filters: "Tax Associate, Payroll Executive, Data Entry, Insurance/Wealth Sales, Night-Shift Transaction Processing.",
        search_keywords: "Head of Finance OR Chief Finance Officer OR Head of Internal Audit; Director of Finance OR Financial Controller",
        comp_format: "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
        locations: [
          { region: "India", city: "Bengaluru", active: true },
          { region: "India", city: "Chennai", active: true },
          { region: "India", city: "Kochi", active: true },
          { region: "UAE", city: "Dubai", active: true },
          { region: "Remote", city: "Global / India-Eligible Remote", active: true },
        ],
      },
    },
    {
      title: "Senior Product Management",
      desc: "Principal PM, Group PM, Director of Product in SaaS, FinTech, or AI Platforms.",
      data: {
        name: "Product Leadership Digest",
        min_match_score: 80,
        high_relevance_threshold: 85,
        target_roles: "Principal Product Manager, Group Product Manager, Director of Product, VP Product",
        excluded_roles: "Intern, Associate Product Manager, Junior PM, Project Coordinator",
        core_domain_profile: "B2B SaaS, FinTech / Payments, Cloud & AI Platforms, Marketplace Growth & Monetization.",
        negative_filters: "Hardware-only manufacturing PM, agency project management without product P&L.",
        search_keywords: "Director of Product SaaS OR FinTech; Principal Product Manager AI OR Payments",
        comp_format: "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
        locations: [
          { region: "India", city: "Bengaluru", active: true },
          { region: "India", city: "Hyderabad", active: true },
          { region: "Remote", city: "India Remote", active: true },
        ],
      },
    },
    {
      title: "Cloud & Engineering Leadership",
      desc: "VP Engineering, Engineering Director, Principal Cloud Architect roles.",
      data: {
        name: "Engineering Leadership Digest",
        min_match_score: 80,
        high_relevance_threshold: 85,
        target_roles: "VP Engineering, Director of Engineering, Head of Platform, Principal Cloud Architect",
        excluded_roles: "Intern, Junior Engineer, QA Tester, Support Engineer",
        core_domain_profile: "Distributed Systems, AWS / Azure / GCP Architecture, Microservices, Platform Engineering, AI/ML Infrastructure.",
        negative_filters: "Purely manual QA, legacy on-prem helpdesk support.",
        search_keywords: "Director of Engineering Cloud OR Platform; VP Engineering SaaS",
        comp_format: "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
        locations: [
          { region: "India", city: "Bengaluru", active: true },
          { region: "India", city: "Chennai", active: true },
          { region: "Remote", city: "Global Remote", active: true },
        ],
      },
    },
  ];

  // ---------------------------------------------------------------------------
  // Interactive Sandbox Demo Store (localStorage — strictly isolated per user)
  // ---------------------------------------------------------------------------
  const DEMO_STORAGE_KEY = "jd_portal_demo_v1";

  function seedDemoStore() {
    const uidA = "demo-user-a";
    const c1Id = "demo-crit-a1";
    const c2Id = "demo-crit-a2";
    return {
      currentUserId: null,
      users: {
        [uidA]: {
          id: uidA,
          email: "usera@gmail.com",
          password: "password123",
          full_name: "User A (Executive)",
          onboarding_completed: true,
          max_criteria_limit: 5,
          mfa_enabled: false,
        },
      },
      criteria: [
        {
          id: c1Id,
          user_id: uidA,
          ...STARTER_TEMPLATES[0].data,
          active: true,
          recipient_emails: "usera@gmail.com",
          created_at: new Date().toISOString(),
        },
        {
          id: c2Id,
          user_id: uidA,
          ...STARTER_TEMPLATES[1].data,
          active: true,
          recipient_emails: "usera@gmail.com, partner@gmail.com",
          created_at: new Date().toISOString(),
        },
      ],
      jobs: [
        {
          id: "demo-job-1",
          user_id: uidA,
          criteria_id: c1Id,
          title: "Director of Ecommerce Technology & Engineering",
          organization: "eXtra (United Electronics Co.)",
          region: "Saudi Arabia",
          city: "Khobar / Dammam",
          match_score: 92,
          relevance_tier: "High Relevance",
          status: "Active",
          closing_date: "",
          salary_estimate: "₹13.5 L – ₹18.0 L/mo",
          tax_rate: "0%",
          reason: "Direct enterprise retail omnichannel, POS, and ecommerce platform leadership.",
          apply_url: "https://sa.linkedin.com/jobs/",
          first_seen_at: new Date().toISOString(),
        },
        {
          id: "demo-job-2",
          user_id: uidA,
          criteria_id: c1Id,
          title: "Senior Director, IT Applications & Infrastructure Services",
          organization: "Celestica",
          region: "India",
          city: "Chennai",
          match_score: 82,
          relevance_tier: "Medium Relevance",
          status: "About to Expire",
          closing_date: "2026-12-22",
          salary_estimate: "₹9.5 L – ₹12.5 L/mo",
          tax_rate: "~30%",
          reason: "Strong enterprise ERP & applications leadership in Chennai hub.",
          apply_url: "https://in.linkedin.com/jobs/",
          first_seen_at: new Date().toISOString(),
        },
      ],
    };
  }

  function readDemo() {
    try {
      const raw = localStorage.getItem(DEMO_STORAGE_KEY);
      if (raw) return JSON.parse(raw);
    } catch {
      // reset below
    }
    const seeded = seedDemoStore();
    localStorage.setItem(DEMO_STORAGE_KEY, JSON.stringify(seeded));
    return seeded;
  }

  function writeDemo(store) {
    localStorage.setItem(DEMO_STORAGE_KEY, JSON.stringify(store));
  }

  // ---------------------------------------------------------------------------
  // Application State & Helpers
  // ---------------------------------------------------------------------------
  const state = {
    user: null,          // { id, email }
    profile: null,       // jd_user_profiles row
    criteria: [],        // ONLY current user's criteria
    selectedCriteriaId: null,
    isNewCriteria: false,
    trackedJobs: [],
    allUserJobs: [],
    trackerSelectedLocations: new Set(),
    trackerSort: { key: "match_score", dir: "desc" },
    liveResults: [],
    liveSelectedLocations: new Set(),
    liveSort: { key: "match_score", dir: "desc" },
    liveMeta: null,
    liveSearching: false,
    pendingMfaFactorId: null,
    enrollingMfaFactorId: null,
  };

  function toast(msg, type = "info") {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "show" + (type === "error" ? " error" : type === "success" ? " success" : "");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => { el.className = ""; }, 4500);
  }

  function esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function genId() {
    return (crypto && crypto.randomUUID) ? crypto.randomUUID() : `id-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  // ---------------------------------------------------------------------------
  // Data Layer (Supabase RLS OR Sandbox Demo — Identical Interface)
  // ---------------------------------------------------------------------------
  async function fetchUserProfile(user) {
    if (IS_LIVE_SUPABASE) {
      let { data, error } = await sb
        .from("jd_user_profiles")
        .select("*")
        .eq("id", user.id)
        .maybeSingle();
      if (error) throw error;
      if (!data) {
        const insertPayload = {
          id: user.id,
          email: user.email || "",
          full_name: (user.user_metadata && (user.user_metadata.full_name || user.user_metadata.name)) || "",
          onboarding_completed: false,
        };
        const res = await sb.from("jd_user_profiles").insert(insertPayload).select("*").single();
        if (res.error) throw res.error;
        data = res.data;
      }
      return data;
    }

    const store = readDemo();
    return store.users[user.id];
  }

  async function markOnboardingDone() {
    if (!state.user) return;
    if (IS_LIVE_SUPABASE) {
      await sb.from("jd_user_profiles").update({ onboarding_completed: true }).eq("id", state.user.id);
    } else {
      const store = readDemo();
      if (store.users[state.user.id]) {
        store.users[state.user.id].onboarding_completed = true;
        writeDemo(store);
      }
    }
    if (state.profile) state.profile.onboarding_completed = true;
  }

  async function fetchUserCriteria() {
    if (IS_LIVE_SUPABASE) {
      const { data, error } = await sb
        .from("jd_job_criteria")
        .select("*")
        .eq("user_id", state.user.id)
        .order("created_at", { ascending: true });
      if (error) throw error;
      return data || [];
    }

    const store = readDemo();
    return store.criteria.filter((c) => c.user_id === state.user.id);
  }

  async function upsertUserCriteria(payload, existingId) {
    const maxLimit = (state.profile && state.profile.max_criteria_limit) || 5;
    if (IS_LIVE_SUPABASE) {
      if (existingId) {
        const { data, error } = await sb
          .from("jd_job_criteria")
          .update(payload)
          .eq("id", existingId)
          .eq("user_id", state.user.id)
          .select("*")
          .single();
        if (error) throw error;
        return data;
      }
      const { data, error } = await sb
        .from("jd_job_criteria")
        .insert({ ...payload, user_id: state.user.id })
        .select("*")
        .single();
      if (error) throw error;
      return data;
    }

    const store = readDemo();
    if (existingId) {
      const idx = store.criteria.findIndex((c) => c.id === existingId && c.user_id === state.user.id);
      if (idx === -1) throw new Error("Criteria not found.");
      store.criteria[idx] = { ...store.criteria[idx], ...payload };
      writeDemo(store);
      return store.criteria[idx];
    }
    const ownCount = store.criteria.filter((c) => c.user_id === state.user.id).length;
    if (ownCount >= maxLimit) {
      throw new Error(`Criteria limit reached (${ownCount} of ${maxLimit}). Delete one to add another.`);
    }
    const created = { id: genId(), user_id: state.user.id, ...payload, created_at: new Date().toISOString() };
    store.criteria.push(created);
    writeDemo(store);
    return created;
  }

  async function removeUserCriteria(criteriaId) {
    if (IS_LIVE_SUPABASE) {
      const { error } = await sb
        .from("jd_job_criteria")
        .delete()
        .eq("id", criteriaId)
        .eq("user_id", state.user.id);
      if (error) throw error;
      return;
    }
    const store = readDemo();
    store.criteria = store.criteria.filter((c) => !(c.id === criteriaId && c.user_id === state.user.id));
    store.jobs = store.jobs.filter((j) => !(j.criteria_id === criteriaId && j.user_id === state.user.id));
    writeDemo(store);
  }

  async function fetchTrackedJobs(criteriaId) {
    if (!criteriaId) return [];
    if (IS_LIVE_SUPABASE) {
      const { data, error } = await sb
        .from("jd_tracked_jobs")
        .select("*")
        .eq("user_id", state.user.id)
        .eq("criteria_id", criteriaId)
        .order("match_score", { ascending: false })
        .order("first_seen_at", { ascending: false });
      if (error) throw error;
      return data || [];
    }
    const store = readDemo();
    return store.jobs.filter((j) => j.user_id === state.user.id && j.criteria_id === criteriaId);
  }

  async function fetchAllUserTrackedJobs() {
    if (!state.user) return [];
    if (IS_LIVE_SUPABASE) {
      const { data, error } = await sb
        .from("jd_tracked_jobs")
        .select("*")
        .eq("user_id", state.user.id)
        .order("match_score", { ascending: false })
        .order("first_seen_at", { ascending: false })
        .limit(1000);
      if (error) throw error;
      return data || [];
    }
    const store = readDemo();
    return store.jobs.filter((j) => j.user_id === state.user.id);
  }

  // ---------------------------------------------------------------------------
  // First-Time Signup Email Trigger & Notification Banner
  // ---------------------------------------------------------------------------
  function showFirstDigestBanner(title, body) {
    document.getElementById("firstDigestBannerTitle").textContent = title;
    document.getElementById("firstDigestBannerBody").textContent = body;
    document.getElementById("firstDigestBanner").classList.remove("hidden");
  }

  document.getElementById("dismissFirstDigestBannerBtn").addEventListener("click", () => {
    document.getElementById("firstDigestBanner").classList.add("hidden");
  });

  async function triggerFirstSignupDigest(mode = "first_signup", criteriaName = "") {
    if (!state.user) return;
    const flagCol = mode === "first_criteria" ? "first_criteria_digest_sent" : "welcome_digest_sent";
    const localFlagKey = `jd_first_digest_${mode}_${state.user.id}`;
    if ((state.profile && state.profile[flagCol]) || localStorage.getItem(localFlagKey) === "1") {
      return;
    }

    const email = state.user.email || "your email";
    if (!IS_LIVE_SUPABASE) {
      localStorage.setItem(localFlagKey, "1");
      if (state.profile) state.profile[flagCol] = true;
      const store = readDemo();
      if (store.users[state.user.id]) {
        store.users[state.user.id][flagCol] = true;
        writeDemo(store);
      }
      if (mode === "first_criteria") {
        showFirstDigestBanner(
          `First Personalized Digest Triggered for "${criteriaName}"!`,
          `Your first job digest email has been triggered and sent to ${email}. Please check your email inbox (and Spam/Promotions folder) in 2–3 minutes.`
        );
      } else {
        showFirstDigestBanner(
          "Welcome! First Digest Mail Sent — Please Check Your Email",
          `A first-time welcome & digest email has been triggered and sent to ${email}. Please check your email inbox (and Spam/Promotions folder)!`
        );
      }
      toast(`First digest email triggered to ${email} — please check your inbox!`, "success");
      return;
    }

    try {
      const { data: sessData } = await sb.auth.getSession();
      const accessToken = sessData && sessData.session ? sessData.session.access_token : "";
      if (!accessToken) return;

      const resp = await fetch("/api/trigger-first-digest", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken}`,
        },
        body: JSON.stringify({ mode, criteria_name: criteriaName }),
      });
      const result = await resp.json().catch(() => ({}));

      if (resp.ok && result.ok) {
        localStorage.setItem(localFlagKey, "1");
        if (state.profile) state.profile[flagCol] = true;
        if (mode === "first_criteria") {
          showFirstDigestBanner(
            `First Job Digest Sent for "${criteriaName}"!`,
            `Your first personalized digest email has been triggered and sent to ${email}. Please check your email inbox (and Spam/Promotions folder) in 2–3 minutes.`
          );
        } else {
          showFirstDigestBanner(
            "Welcome! First Digest Mail Sent — Please Check Your Email",
            `Your first-time welcome & starter digest email has been triggered and sent to ${email}. Please check your inbox (and Spam/Promotions folder)!`
          );
        }
        toast(`First digest email triggered to ${email}. Please check your inbox!`, "success");
      } else if (result.already_sent) {
        localStorage.setItem(localFlagKey, "1");
        if (state.profile) state.profile[flagCol] = true;
      }
    } catch (_err) {
      // Non-blocking: never prevent a new user from configuring criteria if the endpoint is unavailable
    }
  }

  // ---------------------------------------------------------------------------
  // View / Page Navigation
  // ---------------------------------------------------------------------------
  function showTopLevel(viewName) {
    document.getElementById("view-auth-loading").classList.toggle("hidden", viewName !== "loading");
    document.getElementById("view-landing").classList.toggle("hidden", viewName !== "landing");
    document.getElementById("view-mfa-challenge").classList.toggle("hidden", viewName !== "mfa");
    document.getElementById("appHeader").classList.toggle("hidden", viewName !== "app");
    document.getElementById("appMain").classList.toggle("hidden", viewName !== "app");
    document.getElementById("mobileBottomNav").classList.toggle("hidden", viewName !== "app");
  }

  function showSigningInScreen(title = "Signing in...", subtitle = "Loading your job search workspace...") {
    document.getElementById("authLoadingTitle").textContent = title;
    document.getElementById("authLoadingSub").textContent = subtitle;
    showTopLevel("loading");
  }

  function sleepMs(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function showAppPage(pageName) {
    document.querySelectorAll(".nav-btn, .mob-nav-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.page === pageName)
    );
    ["criteria", "live", "jobs", "help", "security"].forEach((p) => {
      document.getElementById(`page-${p}`).classList.toggle("hidden", p !== pageName);
    });
    if (window.innerWidth <= 860) {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
    if (pageName === "live") initLiveSearchPage(true);
    if (pageName === "jobs") loadJobsForSelectedTracker();
    if (pageName === "security") refreshSecurityPage();
  }

  document.querySelectorAll(".nav-btn, .mob-nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => showAppPage(btn.dataset.page));
  });

  // ---------------------------------------------------------------------------
  // Authentication & 2FA Flows
  // ---------------------------------------------------------------------------
  document.getElementById("tabSignIn").addEventListener("click", () => {
    document.getElementById("tabSignIn").classList.add("active");
    document.getElementById("tabSignUp").classList.remove("active");
    document.getElementById("signInForm").classList.remove("hidden");
    document.getElementById("signUpForm").classList.add("hidden");
  });

  document.getElementById("tabSignUp").addEventListener("click", () => {
    document.getElementById("tabSignUp").classList.add("active");
    document.getElementById("tabSignIn").classList.remove("active");
    document.getElementById("signUpForm").classList.remove("hidden");
    document.getElementById("signInForm").classList.add("hidden");
  });

  // Google OAuth (inherits Google 2FA automatically)
  document.getElementById("googleAuthBtn").addEventListener("click", async () => {
    if (IS_LIVE_SUPABASE) {
      const { error } = await sb.auth.signInWithOAuth({
        provider: "google",
        options: { redirectTo: window.location.origin + window.location.pathname },
      });
      if (error) toast(error.message, "error");
      return;
    }
    // Demo simulation for Google login
    const store = readDemo();
    store.currentUserId = "demo-user-a";
    writeDemo(store);
    toast("Sandbox: Signed in via Google as User A (usera@gmail.com).", "success");
    await enterAuthenticatedSession(store.users["demo-user-a"]);
  });

  // Email Sign-In
  document.getElementById("signInForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = document.getElementById("siEmail").value.trim().toLowerCase();
    const password = document.getElementById("siPassword").value;

    if (IS_LIVE_SUPABASE) {
      const { data, error } = await sb.auth.signInWithPassword({ email, password });
      if (error) {
        toast(error.message, "error");
        return;
      }
      await handlePostLoginSession(data.user);
      return;
    }

    const store = readDemo();
    const user = Object.values(store.users).find((u) => u.email.toLowerCase() === email);
    if (!user || user.password !== password) {
      toast("Invalid email or password (in Sandbox Mode, register a new user or click 'Login as User A').", "error");
      return;
    }
    store.currentUserId = user.id;
    writeDemo(store);
    await enterAuthenticatedSession(user);
  });

  // One-Time Email Login Link (Magic Link / OTP — works with ANY email service)
  document.getElementById("magicLinkBtn").addEventListener("click", async () => {
    const email = document.getElementById("siEmail").value.trim().toLowerCase();
    if (!email || !email.includes("@")) {
      toast("Enter your email address above first.", "error");
      return;
    }
    if (IS_LIVE_SUPABASE) {
      const { error } = await sb.auth.signInWithOtp({
        email,
        options: { emailRedirectTo: window.location.origin + window.location.pathname },
      });
      if (error) toast(error.message, "error");
      else toast(`One-time sign-in link sent to ${email}! Check your inbox.`, "success");
      return;
    }
    toast(`Sandbox: One-time link simulated. Use 'Create Account' or 'Quick Sandbox Test Accounts' below.`, "info");
  });

  // New User Registration (Any Email -> Launches Self-Help Onboarding Guide)
  document.getElementById("signUpForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fullName = document.getElementById("suName").value.trim();
    const email = document.getElementById("suEmail").value.trim().toLowerCase();
    const password = document.getElementById("suPassword").value;

    if (IS_LIVE_SUPABASE) {
      const { data, error } = await sb.auth.signUp({
        email,
        password,
        options: {
          data: { full_name: fullName },
          emailRedirectTo: window.location.origin + window.location.pathname,
        },
      });
      if (error) {
        toast(error.message, "error");
        return;
      }
      if (data.session && data.user) {
        toast("Account created! Opening Self-Help Setup Guide...", "success");
        await handlePostLoginSession(data.user);
      } else {
        toast(`Verification email sent to ${email}. Confirm your email to launch the Self-Help Guide!`, "success");
      }
      return;
    }

    const store = readDemo();
    if (Object.values(store.users).some((u) => u.email.toLowerCase() === email)) {
      toast("An account with this email already exists. Switch to Sign In.", "error");
      return;
    }
    const newId = genId();
    store.users[newId] = {
      id: newId,
      email,
      password,
      full_name: fullName,
      onboarding_completed: false,
      max_criteria_limit: 5,
      mfa_enabled: false,
    };
    store.currentUserId = newId;
    writeDemo(store);
    toast(`Registered ${email}! Welcome to the Self-Help Setup Guide.`, "success");
    await enterAuthenticatedSession(store.users[newId]);
  });

  async function handlePostLoginSession(user) {
    if (IS_LIVE_SUPABASE) {
      const { data: aal } = await sb.auth.mfa.getAuthenticatorAssuranceLevel();
      if (aal && aal.nextLevel === "aal2" && aal.currentLevel !== "aal2") {
        const { data: factors } = await sb.auth.mfa.listFactors();
        const totp = factors && factors.totp && factors.totp.find((f) => f.status === "verified");
        if (totp) {
          state.pendingMfaFactorId = totp.id;
          state.user = user;
          document.getElementById("mfaCodeInput").value = "";
          showTopLevel("mfa");
          return;
        }
      }
    }
    await enterAuthenticatedSession(user);
  }

  document.getElementById("mfaChallengeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const code = document.getElementById("mfaCodeInput").value.trim();
    if (!IS_LIVE_SUPABASE || !state.pendingMfaFactorId) return;
    try {
      const { data: ch, error: chErr } = await sb.auth.mfa.challenge({ factorId: state.pendingMfaFactorId });
      if (chErr) throw chErr;
      const { error: vErr } = await sb.auth.mfa.verify({
        factorId: state.pendingMfaFactorId,
        challengeId: ch.id,
        code,
      });
      if (vErr) throw vErr;
      state.pendingMfaFactorId = null;
      toast("2FA verified!", "success");
      await enterAuthenticatedSession(state.user);
    } catch (err) {
      toast(`2FA verification failed: ${err.message}`, "error");
    }
  });

  async function signOut() {
    if (IS_LIVE_SUPABASE) {
      await sb.auth.signOut();
    } else {
      const store = readDemo();
      store.currentUserId = null;
      writeDemo(store);
    }
    state.user = null;
    state.profile = null;
    state.criteria = [];
    state.selectedCriteriaId = null;
    state.trackedJobs = [];
    showTopLevel("landing");
    toast("Signed out.", "info");
  }

  document.getElementById("signOutBtn").addEventListener("click", signOut);
  document.getElementById("mfaCancelBtn").addEventListener("click", signOut);

  async function enterAuthenticatedSession(user) {
    state.user = user;
    state.profile = await fetchUserProfile(user);
    state.criteria = await fetchUserCriteria();

    document.getElementById("headerUserEmail").textContent = user.email;
    document.getElementById("helpMaxLimit").textContent = String(state.profile.max_criteria_limit || 5);
    showTopLevel("app");
    renderStarterTemplates();
    renderCriteriaSidebar();

    // First-time user (or 0 criteria) automatically opens "How to Use — Self-Help"
    // and triggers their first-time welcome digest email automatically
    if (!state.profile.onboarding_completed || state.criteria.length === 0) {
      showAppPage("help");
      triggerFirstSignupDigest("first_signup");
    } else {
      showAppPage("criteria");
      selectCriteria(state.criteria[0].id);
    }
  }

  // ---------------------------------------------------------------------------
  // Self-Help Onboarding Page & Quick-Start Templates
  // ---------------------------------------------------------------------------
  function renderStarterTemplates() {
    const grid = document.getElementById("starterTemplatesGrid");
    grid.innerHTML = "";
    STARTER_TEMPLATES.forEach((tpl) => {
      const div = document.createElement("div");
      div.className = "template-card";
      div.innerHTML = `
        <div>
          <h4>${esc(tpl.title)}</h4>
          <p>${esc(tpl.desc)}</p>
        </div>
        <button type="button" class="btn btn-sm btn-primary">Use This Template</button>
      `;
      div.querySelector("button").addEventListener("click", async () => {
        await markOnboardingDone();
        showAppPage("criteria");
        openNewCriteriaForm(tpl.data);
      });
      grid.appendChild(div);
    });
  }

  document.getElementById("finishOnboardingBtn").addEventListener("click", async () => {
    await markOnboardingDone();
    showAppPage("criteria");
    if (state.criteria.length > 0 && !state.selectedCriteriaId) {
      selectCriteria(state.criteria[0].id);
    } else if (state.criteria.length === 0) {
      openNewCriteriaForm();
    }
  });

  document.getElementById("startBlankCriteriaBtn").addEventListener("click", async () => {
    await markOnboardingDone();
    showAppPage("criteria");
    openNewCriteriaForm();
  });

  document.getElementById("openHelpQuickBtn").addEventListener("click", () => showAppPage("help"));
  document.getElementById("openTrackerQuickBtn").addEventListener("click", () => showAppPage("jobs"));
  document.getElementById("openLiveQuickBtn").addEventListener("click", () => {
    const cid = state.selectedCriteriaId || (state.criteria[0] && state.criteria[0].id) || "";
    showAppPage("live");
    if (cid) {
      document.getElementById("liveCriteriaSelect").value = cid;
      populateLiveHubSelector(cid);
      runLiveJobSearch();
    }
  });

  // ---------------------------------------------------------------------------
  // Criteria Console CRUD (Per-User Isolated)
  // ---------------------------------------------------------------------------
  function renderCriteriaSidebar() {
    const list = document.getElementById("criteriaList");
    const trackerSel = document.getElementById("trackerCriteriaSelect");
    const maxLimit = (state.profile && state.profile.max_criteria_limit) || 5;

    document.getElementById("criteriaCountBadge").textContent = `${state.criteria.length} / ${maxLimit}`;
    document.getElementById("criteriaQuotaText").textContent =
      `Signed in as ${state.user.email} — showing only your ${state.criteria.length} job criteria (limit: ${maxLimit}).`;

    list.innerHTML = "";
    const prevTrackerVal = trackerSel.value || "ALL";
    trackerSel.innerHTML = `<option value="ALL">All Criteria Together (Overview)</option>`;

    if (!state.criteria.length) {
      list.innerHTML = `<div class="muted" style="text-align:center;padding:18px 8px;">No job criteria yet. Click <strong>+ New Job Criteria</strong> or open the <strong>Self-Help Guide</strong>.</div>`;
      return;
    }

    state.criteria.forEach((c) => {
      const locs = Array.isArray(c.locations) ? c.locations : [];
      const activeHubs = locs.filter((l) => l.active !== false).length;
      const item = document.createElement("div");
      item.className = "criteria-item" + (c.id === state.selectedCriteriaId && !state.isNewCriteria ? " selected" : "");
      item.innerHTML = `
        <div class="row-between" style="margin-bottom:4px;">
          <strong style="font-size:13.5px;">${esc(c.name)}</strong>
          <span class="badge ${c.active ? "b-active" : "b-paused"}">${c.active ? "ACTIVE" : "PAUSED"}</span>
        </div>
        <div class="muted">&#128205; ${activeHubs} location${activeHubs !== 1 ? "s" : ""} &bull; ${esc(resolveCompCurrency(c.comp_format))} Monthly</div>
        <div class="muted criteria-email-line" style="margin-top:2px;">&#9993; ${esc(c.recipient_emails || state.user.email)}</div>
      `;
      item.addEventListener("click", () => selectCriteria(c.id));
      list.appendChild(item);

      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = c.name;
      trackerSel.appendChild(opt);
    });

    if (prevTrackerVal === "ALL" || state.criteria.some((c) => c.id === prevTrackerVal)) {
      trackerSel.value = prevTrackerVal;
    } else {
      trackerSel.value = "ALL";
    }
  }

  function addLocationRow(region = "", city = "", active = true) {
    const tbody = document.getElementById("locationsBody");
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="loc-col-region" data-label="Country / Region"><input type="text" class="lr-region" value="${esc(region)}" placeholder="e.g. India or Remote" /></td>
      <td class="loc-col-city" data-label="City / Hub"><input type="text" class="lr-city" value="${esc(city)}" placeholder="e.g. Chennai or Global / Remote" /></td>
      <td class="loc-col-active" style="text-align:center;"><input type="checkbox" class="lr-active" ${active ? "checked" : ""} /></td>
      <td class="loc-col-del" style="text-align:center;"><button type="button" class="btn btn-danger btn-sm lr-del" title="Remove location">&times;</button></td>
    `;
    tr.querySelector(".lr-del").addEventListener("click", () => tr.remove());
    tbody.appendChild(tr);
  }

  function parseRecipientSlots(recipientEmailsStr, loginEmail) {
    const primary = (loginEmail || "").trim();
    const rawList = (recipientEmailsStr || "")
      .split(/[,;]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const extras = [];
    const seen = new Set(primary ? [primary.toLowerCase()] : []);
    for (const addr of rawList) {
      const key = addr.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      extras.push(addr);
      if (extras.length >= 2) break;
    }
    return {
      r1: primary,
      r2: extras[0] || "",
      r3: extras[1] || "",
    };
  }

  function buildRecipientEmailsString(loginEmail, r2, r3) {
    const emailRe = /^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/;
    const out = [];
    const seen = new Set();

    const addIfValid = (raw, label) => {
      const val = (raw || "").trim();
      if (!val) return true;
      if (!emailRe.test(val)) {
        toast(`Please enter a valid email address for ${label}.`, "error");
        return false;
      }
      const key = val.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        out.push(val);
      }
      return true;
    };

    const primary = (loginEmail || "").trim();
    if (primary) {
      seen.add(primary.toLowerCase());
      out.push(primary);
    }
    if (!addIfValid(r2, "Recipient Email #2")) return null;
    if (!addIfValid(r3, "Recipient Email #3")) return null;
    return out.join(", ");
  }

  const COMP_FORMAT_BY_CURRENCY = {
    INR: "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
    USD: "Monthly Gross in USD (e.g., $12,000 – $18,000/mo)",
    AUD: "Monthly Gross in AUD (e.g., A$15,000 – A$22,000/mo)",
    AED: "Monthly Gross in AED (e.g., AED 40,000 – AED 60,000/mo)",
    EUR: "Monthly Gross in EUR (e.g., €10,000 – €15,000/mo)",
    SGD: "Monthly Gross in SGD (e.g., S$14,000 – S$20,000/mo)",
  };

  function resolveCompCurrency(rawFormat) {
    const text = String(rawFormat || "").toUpperCase();
    for (const code of ["INR", "USD", "AUD", "AED", "EUR", "SGD"]) {
      if (new RegExp(`\\b${code}\\b`).test(text)) return code;
    }
    return "INR";
  }

  const CITIZEN_EXCL_TAG_RE = /\s*\[(?:Exclude Foreign Citizen\/Local-Only(?:;\s*Home:\s*([^\]]+))?|Allow Citizen\/Local-Only)\]\s*/gi;

  function parseCitizenExclusionFromNegFilters(rawNeg) {
    const text = String(rawNeg || "");
    let excludeCitizen = true;
    let homeCountry = "India";
    if (/\[Allow Citizen\/Local-Only\]/i.test(text)) {
      excludeCitizen = false;
    } else {
      const m = text.match(/\[Exclude Foreign Citizen\/Local-Only(?:;\s*Home:\s*([^\]]+))?\]/i);
      if (m) {
        excludeCitizen = true;
        if (m[1] && m[1].trim()) homeCountry = m[1].trim();
      }
    }
    const cleanText = text.replace(CITIZEN_EXCL_TAG_RE, " ").replace(/\s{2,}/g, " ").replace(/^;\s*|;\s*$/g, "").trim();
    return { excludeCitizen, homeCountry, cleanText };
  }

  function composeNegFiltersWithCitizenExclusion(cleanNeg, excludeCitizen, homeCountry) {
    const base = String(cleanNeg || "").replace(CITIZEN_EXCL_TAG_RE, " ").trim();
    const tag = excludeCitizen
      ? `[Exclude Foreign Citizen/Local-Only; Home: ${(homeCountry || "India").trim()}]`
      : "[Allow Citizen/Local-Only]";
    return base ? `${base}; ${tag}` : tag;
  }

  function updateCitizenExclusionControlState() {
    const cb = document.getElementById("c_exclude_citizen_only");
    const sel = document.getElementById("c_home_country");
    const lbl = document.getElementById("c_exclude_citizen_label");
    if (!cb || !sel || !lbl) return;
    sel.disabled = !cb.checked;
    lbl.textContent = cb.checked
      ? "Exclude foreign citizen / local-only jobs"
      : "Disabled — Include citizen / local-only jobs";
  }

  function resolveCompFormatValue(rawFormat) {
    return COMP_FORMAT_BY_CURRENCY[resolveCompCurrency(rawFormat)] || COMP_FORMAT_BY_CURRENCY.INR;
  }

  function fillCriteriaForm(c, isNew) {
    state.isNewCriteria = isNew;
    document.getElementById("editorEmptyState").classList.add("hidden");
    document.getElementById("criteriaForm").classList.remove("hidden");
    document.getElementById("deleteCriteriaBtn").classList.toggle("hidden", isNew);

    document.getElementById("editorTitle").textContent = isNew ? "Create New Job Criteria" : `Edit: ${c.name}`;
    document.getElementById("c_name").value = c.name || "";
    document.getElementById("c_active").checked = c.active !== false;
    updateActiveSwitchLabel();

    const slots = parseRecipientSlots(c.recipient_emails, state.user.email || "");
    document.getElementById("c_recipient_1").value = slots.r1;
    document.getElementById("c_recipient_2").value = slots.r2;
    document.getElementById("c_recipient_3").value = slots.r3;

    document.getElementById("c_min_score").value = c.min_match_score ?? 80;
    document.getElementById("c_high_thr").value = c.high_relevance_threshold ?? 85;
    document.getElementById("c_target_roles").value = c.target_roles || "";
    document.getElementById("c_excluded_roles").value = c.excluded_roles || "";
    document.getElementById("c_core_domain").value = c.core_domain_profile || "";
    const citizenCfg = parseCitizenExclusionFromNegFilters(c.negative_filters || "");
    document.getElementById("c_negative_filters").value = citizenCfg.cleanText;
    document.getElementById("c_exclude_citizen_only").checked = citizenCfg.excludeCitizen;
    const homeSel = document.getElementById("c_home_country");
    homeSel.value = Array.from(homeSel.options).some((o) => o.value === citizenCfg.homeCountry)
      ? citizenCfg.homeCountry
      : "India";
    updateCitizenExclusionControlState();
    document.getElementById("c_keywords").value = c.search_keywords || "";
    const resolvedCompFmt = resolveCompFormatValue(c.comp_format);
    document.getElementById("c_comp_format").value = resolvedCompFmt;

    const tbody = document.getElementById("locationsBody");
    tbody.innerHTML = "";
    const locs = Array.isArray(c.locations) && c.locations.length
      ? c.locations
      : [{ region: "Remote", city: "Global / Remote", active: true }];
    locs.forEach((l) => addLocationRow(l.region, l.city, l.active !== false));

    // Update live accordion subtitles & collapse secondary sections cleanly on Android/mobile
    const extraCount = (slots.r2 ? 1 : 0) + (slots.r3 ? 1 : 0);
    const totalRecipients = (slots.r1 ? 1 : 0) + extraCount;
    const recMeta = document.getElementById("secRecipientsMeta");
    if (recMeta) {
      recMeta.textContent = extraCount > 0
        ? `${totalRecipients} recipients (Default + ${extraCount} extra)`
        : `Default login email (${slots.r1 || "set"}) · Tap to add up to 2 more`;
    }
    const advMeta = document.getElementById("secAdvancedMeta");
    if (advMeta) {
      const curCode = resolveCompCurrency(resolvedCompFmt);
      advMeta.textContent = `Exclusions, filters & ${curCode} Monthly Gross`;
    }
    const isMobileViewport = window.innerWidth <= 860;
    const recAcc = document.getElementById("secRecipientsAccordion");
    const advAcc = document.getElementById("secAdvancedAccordion");
    if (recAcc) recAcc.open = !isMobileViewport;
    if (advAcc) advAcc.open = !isMobileViewport;
  }

  function updateActiveSwitchLabel() {
    const on = document.getElementById("c_active").checked;
    document.getElementById("c_active_label").textContent = on
      ? "Active — Daily automated email enabled"
      : "Paused — Skipped until reactivated";
  }
  document.getElementById("c_active").addEventListener("change", updateActiveSwitchLabel);
  document.getElementById("c_exclude_citizen_only").addEventListener("change", updateCitizenExclusionControlState);
  document.getElementById("addLocationRowBtn").addEventListener("click", () => addLocationRow("", "", true));

  function selectCriteria(id) {
    const found = state.criteria.find((c) => c.id === id);
    if (!found) return;
    state.selectedCriteriaId = id;
    fillCriteriaForm(found, false);
    renderCriteriaSidebar();
  }

  function openNewCriteriaForm(prefill = {}) {
    const maxLimit = (state.profile && state.profile.max_criteria_limit) || 5;
    if (state.criteria.length >= maxLimit) {
      toast(`You have reached your limit of ${maxLimit} job criteria.`, "error");
      return;
    }
    state.selectedCriteriaId = null;
    const defaultLocations = Array.isArray(prefill.locations) && prefill.locations.length
      ? prefill.locations.map((l) => ({ ...l }))
      : [{ region: "Remote", city: "Global / Remote", active: true }];
    if (!defaultLocations.some((l) => String(l.region || "").trim().toLowerCase() === "remote")) {
      defaultLocations.push({ region: "Remote", city: "Global / Remote", active: true });
    }
    fillCriteriaForm(
      {
        name: prefill.name || `Job Search Criteria #${state.criteria.length + 1}`,
        active: true,
        recipient_emails: state.user.email,
        min_match_score: prefill.min_match_score ?? 80,
        high_relevance_threshold: prefill.high_relevance_threshold ?? 85,
        target_roles: prefill.target_roles || "",
        excluded_roles: prefill.excluded_roles || "Intern, Trainee, Junior, Entry Level",
        core_domain_profile: prefill.core_domain_profile || "",
        negative_filters: prefill.negative_filters || "",
        search_keywords: prefill.search_keywords || "",
        comp_format: prefill.comp_format || "Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)",
        locations: defaultLocations,
      },
      true
    );
    renderCriteriaSidebar();
    if (window.innerWidth <= 860) {
      const card = document.getElementById("criteriaEditorCard");
      if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  document.getElementById("newCriteriaBtn").addEventListener("click", () => openNewCriteriaForm());

  document.getElementById("criteriaForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const locations = [];
    document.querySelectorAll("#locationsBody tr").forEach((tr) => {
      const region = tr.querySelector(".lr-region").value.trim();
      const city = tr.querySelector(".lr-city").value.trim();
      const active = tr.querySelector(".lr-active").checked;
      if (region && city) locations.push({ region, city, active });
    });
    if (!locations.length) {
      toast("Add at least one preferred job location.", "error");
      return;
    }

    const minScore = Number(document.getElementById("c_min_score").value);
    const highThr = Number(document.getElementById("c_high_thr").value);
    if (highThr < minScore) {
      toast("High Relevance % must be greater than or equal to Minimum Match %.", "error");
      return;
    }

    const recipientEmails = buildRecipientEmailsString(
      state.user.email,
      document.getElementById("c_recipient_2").value,
      document.getElementById("c_recipient_3").value
    );
    if (recipientEmails === null) return;

    const payload = {
      name: document.getElementById("c_name").value.trim(),
      active: document.getElementById("c_active").checked,
      recipient_emails: recipientEmails,
      min_match_score: minScore,
      high_relevance_threshold: highThr,
      target_roles: document.getElementById("c_target_roles").value.trim(),
      excluded_roles: document.getElementById("c_excluded_roles").value.trim(),
      core_domain_profile: document.getElementById("c_core_domain").value.trim(),
      negative_filters: composeNegFiltersWithCitizenExclusion(
        document.getElementById("c_negative_filters").value.trim(),
        document.getElementById("c_exclude_citizen_only").checked,
        document.getElementById("c_home_country").value
      ),
      search_keywords: document.getElementById("c_keywords").value.trim(),
      comp_format: document.getElementById("c_comp_format").value.trim(),
      locations,
    };

    const wasFirstCriteria = state.criteria.length === 0 && state.isNewCriteria;
    const btn = document.getElementById("saveCriteriaBtn");
    btn.disabled = true;
    try {
      const saved = await upsertUserCriteria(payload, state.isNewCriteria ? null : state.selectedCriteriaId);
      await markOnboardingDone();
      state.criteria = await fetchUserCriteria();
      selectCriteria(saved.id);
      toast(`Saved "${saved.name}" successfully!`, "success");
      if (wasFirstCriteria) {
        triggerFirstSignupDigest("first_criteria", saved.name);
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("deleteCriteriaBtn").addEventListener("click", async () => {
    if (!state.selectedCriteriaId) return;
    if (!confirm("Delete this job criteria and its tracked listings?")) return;
    try {
      await removeUserCriteria(state.selectedCriteriaId);
      state.criteria = await fetchUserCriteria();
      state.selectedCriteriaId = null;
      renderCriteriaSidebar();
      if (state.criteria.length > 0) {
        selectCriteria(state.criteria[0].id);
      } else {
        document.getElementById("criteriaForm").classList.add("hidden");
        document.getElementById("editorEmptyState").classList.remove("hidden");
      }
      toast("Criteria deleted.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // ---------------------------------------------------------------------------
  // Reusable Table Sorting Helper (Relevant Data Columns Only)
  // ---------------------------------------------------------------------------
  const STATUS_SORT_RANK = { Active: 0, "About to Expire": 1, Expired: 2 };

  function extractNumericComp(salaryText) {
    const m = String(salaryText || "").replace(/,/g, "").match(/(\d+(?:\.\d+)?)/);
    return m ? Number(m[1]) : -1;
  }

  function sortJobRows(rows, sortState) {
    const { key, dir } = sortState || { key: "match_score", dir: "desc" };
    const mul = dir === "asc" ? 1 : -1;
    const copy = rows.slice();
    copy.sort((a, b) => {
      let cmp = 0;
      if (key === "match_score") {
        cmp = Number(a.match_score || 0) - Number(b.match_score || 0);
      } else if (key === "date_added") {
        cmp = String(a.first_seen_at || "").localeCompare(String(b.first_seen_at || ""));
      } else if (key === "status") {
        const ra = STATUS_SORT_RANK[a.status] ?? 9;
        const rb = STATUS_SORT_RANK[b.status] ?? 9;
        cmp = ra - rb;
      } else if (key === "title") {
        const ta = `${a.title || ""} ${a.organization || ""}`.toLowerCase();
        const tb = `${b.title || ""} ${b.organization || ""}`.toLowerCase();
        cmp = ta.localeCompare(tb);
      } else if (key === "location") {
        const la = `${a.city || a.location_detail || ""} ${a.region || ""}`.toLowerCase();
        const lb = `${b.city || b.location_detail || ""} ${b.region || ""}`.toLowerCase();
        cmp = la.localeCompare(lb);
      } else if (key === "comp") {
        const ca = extractNumericComp(a.salary_estimate);
        const cb = extractNumericComp(b.salary_estimate);
        cmp = ca !== cb ? ca - cb : String(a.salary_estimate || "").localeCompare(String(b.salary_estimate || ""));
      } else if (key === "posted") {
        const pa = String(a.posted_date || a.posted_freshness || "");
        const pb = String(b.posted_date || b.posted_freshness || "");
        cmp = pa.localeCompare(pb);
      }
      if (cmp !== 0) return cmp * mul;
      return Number(b.match_score || 0) - Number(a.match_score || 0);
    });
    return copy;
  }

  function toggleSortState(sortState, clickedKey) {
    if (sortState.key === clickedKey) {
      sortState.dir = sortState.dir === "asc" ? "desc" : "asc";
    } else {
      sortState.key = clickedKey;
      sortState.dir = ["match_score", "date_added", "comp", "posted"].includes(clickedKey) ? "desc" : "asc";
    }
  }

  function renderSortHeaderCell(label, key, sortState) {
    const active = sortState.key === key;
    const arrow = !active ? "&#8597;" : sortState.dir === "asc" ? "&#9650;" : "&#9660;";
    return `<th class="th-sort${active ? " sort-active" : ""}" data-sort="${esc(key)}">${label} <span class="sort-ind">${arrow}</span></th>`;
  }

  function updateLiveTableSortHeaders() {
    document.querySelectorAll("#liveJobsTableHead th.th-sort").forEach((th) => {
      const key = th.dataset.sort;
      const active = state.liveSort.key === key;
      th.classList.toggle("sort-active", active);
      const ind = th.querySelector(".sort-ind");
      if (ind) ind.innerHTML = !active ? "&#8597;" : state.liveSort.dir === "asc" ? "&#9650;" : "&#9660;";
    });
  }

  // ---------------------------------------------------------------------------
  // Live "View Current Job Postings" Real-Time Search Page
  // ---------------------------------------------------------------------------
  function updateLiveLocationButtonLabel() {
    const btn = document.getElementById("liveLocationToggleBtn");
    const lbl = document.getElementById("liveLocationBtnLabel");
    const chosen = Array.from(state.liveSelectedLocations);
    if (!chosen.length) {
      lbl.textContent = "📍 All Active Hubs";
      btn.classList.remove("active-filter");
    } else if (chosen.length <= 2) {
      lbl.textContent = `📍 ${chosen.map((k) => k.split(",")[0]).join(", ")}`;
      btn.classList.add("active-filter");
    } else {
      lbl.textContent = `📍 ${chosen.length} Locations Selected`;
      btn.classList.add("active-filter");
    }
  }

  function updateLivePendingLocationCounter() {
    const boxes = Array.from(document.querySelectorAll("#liveLocationOptions .lv-loc-cb"));
    const checked = boxes.filter((cb) => cb.checked).length;
    document.getElementById("liveLocPendingCount").textContent =
      checked === 0 ? "All active hubs" : `${checked} selected (max 6 searched)`;
  }

  function populateLiveHubSelector(criteriaId) {
    const listEl = document.getElementById("liveLocationOptions");
    const crit = state.criteria.find((c) => c.id === criteriaId);
    const activeHubs = crit && Array.isArray(crit.locations)
      ? crit.locations.filter((l) => l && l.active !== false && l.region && l.city)
      : [];

    const validKeys = new Set(activeHubs.map((loc) => `${loc.city}, ${loc.region}`));
    for (const k of Array.from(state.liveSelectedLocations)) {
      if (!validKeys.has(k)) state.liveSelectedLocations.delete(k);
    }

    if (!activeHubs.length) {
      listEl.innerHTML = `<div class="muted" style="padding:10px;text-align:center;">No active hubs configured.</div>`;
    } else {
      listEl.innerHTML = activeHubs
        .map((loc) => {
          const key = `${loc.city}, ${loc.region}`;
          const checked = state.liveSelectedLocations.has(key) ? "checked" : "";
          return `
            <label class="multi-select-item">
              <span style="display:flex;align-items:center;gap:8px;min-width:0;">
                <input type="checkbox" class="lv-loc-cb" value="${esc(key)}" ${checked} />
                <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(loc.city)} (${esc(loc.region)})</span>
              </span>
            </label>
          `;
        })
        .join("");
      listEl.querySelectorAll(".lv-loc-cb").forEach((cb) => {
        cb.addEventListener("change", updateLivePendingLocationCounter);
      });
    }
    updateLivePendingLocationCounter();
    updateLiveLocationButtonLabel();
  }

  function initLiveSearchPage(autoRun = false) {
    const sel = document.getElementById("liveCriteriaSelect");
    const prevVal = sel.value;
    sel.innerHTML = "";

    if (!state.criteria.length) {
      state.liveSelectedLocations = new Set();
      document.getElementById("liveLocationOptions").innerHTML = `<div class="muted" style="padding:10px;text-align:center;">No criteria configured.</div>`;
      updateLiveLocationButtonLabel();
      document.getElementById("liveJobsTableBody").innerHTML =
        `<tr><td colspan="6" style="text-align:center;color:#64748b;padding:28px;">Create a Job Criteria first to search live current job postings.</td></tr>`;
      return;
    }

    state.criteria.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = `${c.name}${c.active ? "" : " (Paused)"}`;
      sel.appendChild(opt);
    });

    const chosen =
      (prevVal && state.criteria.some((c) => c.id === prevVal) && prevVal) ||
      (state.selectedCriteriaId && state.criteria.some((c) => c.id === state.selectedCriteriaId) && state.selectedCriteriaId) ||
      state.criteria[0].id;
    sel.value = chosen;
    populateLiveHubSelector(chosen);

    if (autoRun && !state.liveResults.length && !state.liveSearching) {
      runLiveJobSearch();
    } else {
      renderLiveSearchResults();
    }
  }

  function renderLiveSearchResults() {
    const all = state.liveResults || [];
    const meta = state.liveMeta;
    const relFilter = document.getElementById("liveRelevanceFilter").value;
    const q = document.getElementById("liveResultSearchInput").value.trim().toLowerCase();
    const hideExcl = document.getElementById("liveHideExcluded").checked;

    const visibleBase = all.filter((j) => !(hideExcl && j.is_excluded));
    document.getElementById("liveKpiTotal").textContent = visibleBase.length;
    document.getElementById("liveKpiHigh").textContent = visibleBase.filter((j) => j.relevance_tier === "High Relevance").length;
    document.getElementById("liveKpiMedium").textContent = visibleBase.filter((j) => j.relevance_tier === "Medium Relevance").length;
    document.getElementById("liveKpiHubs").textContent = meta && Array.isArray(meta.hubs_searched) ? meta.hubs_searched.length : 0;

    const quickBox = document.getElementById("liveQuickLinks");
    if (meta && Array.isArray(meta.quick_portal_links) && meta.quick_portal_links.length) {
      quickBox.innerHTML = meta.quick_portal_links
        .map(
          (lnk) =>
            `<a class="btn btn-sm" href="${esc(lnk.url)}" target="_blank" rel="noopener noreferrer">${esc(lnk.label)} &nearr;</a>`
        )
        .join("");
    } else {
      quickBox.innerHTML = "";
    }

    const rateBox = document.getElementById("liveRateLimitNotice");
    if (meta && meta.rate_limited_queries > 0 && visibleBase.length === 0) {
      document.getElementById("liveRateLimitText").textContent =
        "LinkedIn temporarily rate-limited live guest fetches from this cloud edge node. Use the direct portal links above to browse live postings immediately, or try selecting a single city hub and clicking Search Live Postings again.";
      rateBox.classList.remove("hidden");
    } else {
      rateBox.classList.add("hidden");
    }

    const filtered = sortJobRows(
      visibleBase.filter((j) => {
        if (state.liveSelectedLocations.size) {
          const jKey = formatJobLocationKey(j.city, j.region);
          if (!state.liveSelectedLocations.has(jKey)) return false;
        }
        if (relFilter !== "ALL" && j.relevance_tier !== relFilter) return false;
        if (q) {
          const hay = `${j.title} ${j.organization} ${j.location_detail} ${j.city} ${j.region} ${j.match_note}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      }),
      state.liveSort
    );
    updateLiveTableSortHeaders();

    state.liveFilteredResults = filtered;
    const mailBtn = document.getElementById("mailLiveSearchBtn");
    if (mailBtn) {
      mailBtn.disabled = state.liveSearching || filtered.length === 0;
    }

    const tbody = document.getElementById("liveJobsTableBody");
    if (state.liveSearching) {
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#1e40af;font-weight:600;padding:30px;">&#128269; Scouting live current job postings across your active hubs...</td></tr>`;
      return;
    }

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#64748b;padding:28px;">No live postings match the current filter. Try switching to <strong>Last 30 Days</strong>, selecting another city hub, or using the direct portal buttons above.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((j) => {
        const isHigh = j.relevance_tier === "High Relevance";
        const isMed = j.relevance_tier === "Medium Relevance";
        const isLow = j.relevance_tier === "Low Relevance";
        const relCls = isHigh ? "b-high" : isMed ? "b-medium" : isLow ? "b-low" : "b-blue";
        const btnCls = isHigh ? "btn-success" : "btn-primary";
        const applyBtn = /^https?:\/\//i.test(j.apply_url || "")
          ? `<a class="btn btn-sm ${btnCls}" href="${esc(j.apply_url)}" target="_blank" rel="noopener noreferrer">View &amp; Apply &rarr;</a>`
          : `<span class="muted">N/A</span>`;
        return `
          <tr>
            <td style="white-space:nowrap;"><span class="badge ${relCls}">${j.match_score}% ${esc(j.relevance_tier)}</span></td>
            <td><strong>${esc(j.title)}</strong><div class="muted">${esc(j.organization)}</div></td>
            <td>${esc(j.location_detail || j.city)}<div class="muted">${esc(j.region)}</div></td>
            <td style="white-space:nowrap;">${esc(j.posted_freshness)}</td>
            <td style="max-width:290px;">${esc(j.match_note || "")}</td>
            <td>${applyBtn}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function runLiveJobSearch() {
    const criteriaId = document.getElementById("liveCriteriaSelect").value;
    if (!criteriaId) {
      toast("Select a job criteria first.", "error");
      return;
    }

    const selectedHubFilters = Array.from(state.liveSelectedLocations);
    const freshness = document.getElementById("liveFreshnessSelect").value || "7d";
    const keywordOverride = document.getElementById("liveKeywordInput").value.trim();
    const btn = document.getElementById("runLiveSearchBtn");

    state.liveSearching = true;
    btn.disabled = true;
    btn.textContent = "Searching Live...";
    document.getElementById("liveSearchStatusText").textContent = "Fetching live postings right now...";
    renderLiveSearchResults();

    try {
      if (!IS_LIVE_SUPABASE) {
        const crit = state.criteria.find((c) => c.id === criteriaId) || state.criteria[0];
        const demoHubs = (crit.locations || []).filter((l) => l.active !== false);
        const h0 = demoHubs[0] || { city: "Bengaluru", region: "India" };
        state.liveResults = [
          {
            title: `Director of ${crit.name}`,
            organization: "Global Enterprise Corp (Sandbox Live)",
            region: h0.region,
            city: h0.city,
            location_detail: `${h0.city}, ${h0.region}`,
            posted_freshness: "3 hours ago · LinkedIn Live",
            apply_url: "https://www.linkedin.com/jobs/",
            match_score: 91,
            relevance_tier: "High Relevance",
            is_excluded: false,
            match_note: `Matches target role & live search keywords in ${h0.city}`,
          },
          {
            title: `Head of Technology — ${crit.name}`,
            organization: "Enterprise Retail Group (Sandbox Live)",
            region: h0.region,
            city: h0.city,
            location_detail: `${h0.city}, ${h0.region}`,
            posted_freshness: "1 day ago · LinkedIn Live",
            apply_url: "https://www.linkedin.com/jobs/",
            match_score: 83,
            relevance_tier: "Medium Relevance",
            is_excluded: false,
            match_note: `Aligned with domain keywords in ${h0.city}`,
          },
        ];
        state.liveMeta = {
          criteria_name: crit.name,
          hubs_searched: demoHubs.slice(0, 6).map((h) => `${h.city}, ${h.region}`),
          rate_limited_queries: 0,
          fetched_at: new Date().toISOString(),
          quick_portal_links: [
            { label: "LinkedIn Live", url: "https://www.linkedin.com/jobs/" },
            { label: "Indeed Live", url: "https://www.indeed.com/" },
          ],
        };
        document.getElementById("liveSearchStatusText").textContent =
          `Sandbox live search complete for "${crit.name}" (${state.liveResults.length} postings).`;
        return;
      }

      const { data: sessData } = await sb.auth.getSession();
      const accessToken = sessData && sessData.session ? sessData.session.access_token : "";
      if (!accessToken) {
        toast("Please sign in again to run a live search.", "error");
        return;
      }

      const resp = await fetch("/api/live-job-search", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken}`,
        },
        body: JSON.stringify({
          criteria_id: criteriaId,
          hub_filters: selectedHubFilters,
          freshness,
          keyword_override: keywordOverride,
        }),
      });
      const result = await resp.json().catch(() => ({}));
      if (!resp.ok || !result.ok) {
        throw new Error(result.error || `Live search failed (HTTP ${resp.status})`);
      }

      state.liveResults = result.jobs || [];
      state.liveMeta = result;
      const fetchedTime = new Date(result.fetched_at || Date.now()).toLocaleTimeString();
      document.getElementById("liveSearchStatusText").textContent =
        `Live results for "${result.criteria_name}" across ${(result.hubs_searched || []).length} hub(s) — fetched at ${fetchedTime}.`;
      toast(`Found ${result.total_found || 0} live posting(s)!`, "success");
    } catch (err) {
      document.getElementById("liveSearchStatusText").textContent = `Live search error: ${err.message}`;
      toast(err.message, "error");
    } finally {
      state.liveSearching = false;
      btn.disabled = false;
      btn.innerHTML = "&#128269; Search Live Postings";
      renderLiveSearchResults();
    }
  }

  async function mailLiveSearchResults() {
    const criteriaId = document.getElementById("liveCriteriaSelect").value;
    const jobsToMail = state.liveFilteredResults || [];
    if (!criteriaId || !jobsToMail.length) {
      toast("Run a live search with at least 1 visible posting first.", "error");
      return;
    }

    const crit = state.criteria.find((c) => c.id === criteriaId);
    const recipientsLabel = (crit && crit.recipient_emails) || (state.user && state.user.email) || "your email";
    const btn = document.getElementById("mailLiveSearchBtn");
    btn.disabled = true;
    btn.textContent = "Sending Email...";

    try {
      if (!IS_LIVE_SUPABASE) {
        toast(
          `Sandbox: Mailed ${jobsToMail.length} live posting(s) for "${crit ? crit.name : "Criteria"}" to ${recipientsLabel}!`,
          "success"
        );
        return;
      }

      const { data: sessData } = await sb.auth.getSession();
      const accessToken = sessData && sessData.session ? sessData.session.access_token : "";
      if (!accessToken) {
        toast("Please sign in again to email results.", "error");
        return;
      }

      const resp = await fetch("/api/mail-live-search", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken}`,
        },
        body: JSON.stringify({
          criteria_id: criteriaId,
          jobs: jobsToMail.slice(0, 30),
        }),
      });
      const result = await resp.json().catch(() => ({}));
      if (!resp.ok || !result.ok) {
        throw new Error(result.error || `Failed to mail search results (HTTP ${resp.status})`);
      }

      const toList = Array.isArray(result.recipients) && result.recipients.length
        ? result.recipients.join(", ")
        : recipientsLabel;
      document.getElementById("liveSearchStatusText").textContent =
        `Email triggered for ${result.jobs_count} live posting(s) -> ${toList} (arrives in ~1-2 minutes).`;
      toast(`Search results (${result.jobs_count} roles) queued for delivery to ${toList}!`, "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.innerHTML = "&#128231; Mail this search Result";
      btn.disabled = state.liveSearching || !(state.liveFilteredResults && state.liveFilteredResults.length);
    }
  }

  document.getElementById("liveCriteriaSelect").addEventListener("change", (e) => {
    state.liveSelectedLocations = new Set();
    populateLiveHubSelector(e.target.value);
  });
  document.getElementById("liveLocationToggleBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = document.getElementById("liveLocationMenu");
    if (menu.classList.contains("hidden")) {
      document.querySelectorAll("#liveLocationOptions .lv-loc-cb").forEach((cb) => {
        cb.checked = state.liveSelectedLocations.has(cb.value);
      });
      updateLivePendingLocationCounter();
    }
    menu.classList.toggle("hidden");
  });
  document.getElementById("liveLocSelectAllBtn").addEventListener("click", () => {
    document.querySelectorAll("#liveLocationOptions .lv-loc-cb").forEach((cb) => {
      cb.checked = true;
    });
    updateLivePendingLocationCounter();
  });
  document.getElementById("liveLocClearBtn").addEventListener("click", () => {
    document.querySelectorAll("#liveLocationOptions .lv-loc-cb").forEach((cb) => {
      cb.checked = false;
    });
    updateLivePendingLocationCounter();
  });
  document.getElementById("liveLocApplyBtn").addEventListener("click", () => {
    const nextSet = new Set();
    document.querySelectorAll("#liveLocationOptions .lv-loc-cb").forEach((cb) => {
      if (cb.checked) nextSet.add(cb.value);
    });
    state.liveSelectedLocations = nextSet;
    updateLiveLocationButtonLabel();
    document.getElementById("liveLocationMenu").classList.add("hidden");
    runLiveJobSearch();
  });
  document.getElementById("runLiveSearchBtn").addEventListener("click", runLiveJobSearch);
  document.getElementById("mailLiveSearchBtn").addEventListener("click", mailLiveSearchResults);
  document.getElementById("liveRelevanceFilter").addEventListener("change", renderLiveSearchResults);
  document.getElementById("liveResultSearchInput").addEventListener("input", renderLiveSearchResults);
  document.getElementById("liveHideExcluded").addEventListener("change", renderLiveSearchResults);
  document.querySelectorAll("#liveJobsTableHead th.th-sort").forEach((th) => {
    th.addEventListener("click", () => {
      toggleSortState(state.liveSort, th.dataset.sort);
      renderLiveSearchResults();
    });
  });

  // ---------------------------------------------------------------------------
  // Unified Saved Jobs & Live Expiry Tracker (All Criteria OR Single Criteria + CSV)
  // ---------------------------------------------------------------------------
  function formatJobLocationKey(city, region) {
    const c = String(city || "").trim();
    const r = String(region || "").trim();
    if (c && r) return `${c}, ${r}`;
    return c || r || "Unspecified";
  }

  function updateTrackerLocationButtonLabel() {
    const btn = document.getElementById("trackerLocationToggleBtn");
    const lbl = document.getElementById("trackerLocationBtnLabel");
    const chosen = Array.from(state.trackerSelectedLocations);
    if (!chosen.length) {
      lbl.textContent = "📍 All Locations";
      btn.classList.remove("active-filter");
    } else if (chosen.length <= 2) {
      lbl.textContent = `📍 ${chosen.map((k) => k.split(",")[0]).join(", ")}`;
      btn.classList.add("active-filter");
    } else {
      lbl.textContent = `📍 ${chosen.length} Locations Selected`;
      btn.classList.add("active-filter");
    }
  }

  function updatePendingLocationCounter() {
    const boxes = Array.from(document.querySelectorAll("#trackerLocationOptions .tl-loc-cb"));
    const checked = boxes.filter((cb) => cb.checked).length;
    document.getElementById("trackerLocPendingCount").textContent =
      checked === 0 ? "All locations" : `${checked} selected`;
  }

  function populateTrackerLocationOptions(scopedQualifying) {
    const counts = new Map();
    scopedQualifying.forEach((j) => {
      const key = formatJobLocationKey(j.city, j.region);
      counts.set(key, (counts.get(key) || 0) + 1);
    });

    const sortedKeys = Array.from(counts.keys()).sort((a, b) => a.localeCompare(b));
    // Prune any previously selected location not in the current scope
    for (const locKey of Array.from(state.trackerSelectedLocations)) {
      if (!counts.has(locKey)) state.trackerSelectedLocations.delete(locKey);
    }

    const listEl = document.getElementById("trackerLocationOptions");
    if (!sortedKeys.length) {
      listEl.innerHTML = `<div class="muted" style="padding:10px;text-align:center;">No saved job locations yet.</div>`;
    } else {
      listEl.innerHTML = sortedKeys
        .map((key) => {
          const checked = state.trackerSelectedLocations.has(key) ? "checked" : "";
          return `
            <label class="multi-select-item">
              <span style="display:flex;align-items:center;gap:8px;min-width:0;">
                <input type="checkbox" class="tl-loc-cb" value="${esc(key)}" ${checked} />
                <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(key)}</span>
              </span>
              <span class="badge b-blue">${counts.get(key)}</span>
            </label>
          `;
        })
        .join("");
      listEl.querySelectorAll(".tl-loc-cb").forEach((cb) => {
        cb.addEventListener("change", updatePendingLocationCounter);
      });
    }
    updatePendingLocationCounter();
    updateTrackerLocationButtonLabel();
  }

  async function loadJobsForSelectedTracker() {
    try {
      state.allUserJobs = await fetchAllUserTrackedJobs();
      renderTrackedJobs(true);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderTrackedJobs(rebuildLocations = false) {
    const selVal = document.getElementById("trackerCriteriaSelect").value || "ALL";
    const relFilter = document.getElementById("trackerRelevanceFilter").value;
    const stFilter = document.getElementById("trackerStatusFilter").value;
    const q = document.getElementById("trackerSearchInput").value.trim().toLowerCase();
    const container = document.getElementById("trackerCardsContainer");

    const criteriaToShow =
      selVal === "ALL" ? state.criteria : state.criteria.filter((c) => c.id === selVal);

    const jobsByCriteria = new Map();
    (state.allUserJobs || []).forEach((j) => {
      if (!jobsByCriteria.has(j.criteria_id)) jobsByCriteria.set(j.criteria_id, []);
      jobsByCriteria.get(j.criteria_id).push(j);
    });

    const scopedQualifying = [];
    criteriaToShow.forEach((c) => {
      const cutoff = Number(c.min_match_score || 80);
      (jobsByCriteria.get(c.id) || []).forEach((j) => {
        if (Number(j.match_score || 0) > cutoff) {
          scopedQualifying.push({ ...j, _criteria_name: c.name });
        }
      });
    });

    if (rebuildLocations) {
      populateTrackerLocationOptions(scopedQualifying);
    }

    const activeLocSet = state.trackerSelectedLocations;
    const locationScoped = activeLocSet.size
      ? scopedQualifying.filter((j) => activeLocSet.has(formatJobLocationKey(j.city, j.region)))
      : scopedQualifying;

    document.getElementById("kpiTotal").textContent = locationScoped.length;
    document.getElementById("kpiActive").textContent = locationScoped.filter((j) => j.status === "Active").length;
    document.getElementById("kpiAbout").textContent = locationScoped.filter((j) => j.status === "About to Expire").length;
    document.getElementById("kpiExpired").textContent = locationScoped.filter((j) => j.status === "Expired").length;

    const locSuffix = activeLocSet.size ? ` across ${activeLocSet.size} selected location(s)` : "";
    document.getElementById("trackerSummaryText").textContent =
      selVal === "ALL"
        ? `Showing all ${state.criteria.length} criteria for ${state.user.email} — ${locationScoped.length} qualifying saved posting(s)${locSuffix}.`
        : `Showing "${criteriaToShow[0] ? criteriaToShow[0].name : ""}" — ${locationScoped.length} qualifying saved posting(s)${locSuffix}.`;

    if (!state.criteria.length) {
      state.trackedJobs = [];
      container.innerHTML = `
        <div class="card">
          <div class="card-body" style="text-align:center;padding:32px;">
            <p class="muted" style="margin-bottom:12px;">You have not configured any job criteria yet.</p>
            <button type="button" class="btn btn-primary ov-empty-create-btn">+ Create Your First Job Criteria</button>
          </div>
        </div>
      `;
      const createBtn = container.querySelector(".ov-empty-create-btn");
      if (createBtn) {
        createBtn.addEventListener("click", () => {
          showAppPage("criteria");
          openNewCriteriaForm();
        });
      }
      return;
    }

    const exportList = [];
    container.innerHTML = "";

    criteriaToShow.forEach((c) => {
      const locs = Array.isArray(c.locations) ? c.locations.filter((l) => l.active !== false) : [];
      const rawJobs = (jobsByCriteria.get(c.id) || []).filter(
        (j) => Number(j.match_score || 0) > Number(c.min_match_score || 80)
      );
      const filteredJobs = sortJobRows(
        rawJobs.filter((j) => {
          if (activeLocSet.size && !activeLocSet.has(formatJobLocationKey(j.city, j.region))) return false;
          if (relFilter !== "ALL" && j.relevance_tier !== relFilter) return false;
          if (stFilter === "OPEN" && j.status === "Expired") return false;
          if (stFilter !== "ALL" && stFilter !== "OPEN" && j.status !== stFilter) return false;
          if (q) {
            const hay = `${c.name} ${j.title} ${j.organization} ${j.city} ${j.region} ${j.reason}`.toLowerCase();
            if (!hay.includes(q)) return false;
          }
          return true;
        }),
        state.trackerSort
      );

      filteredJobs.forEach((j) => exportList.push({ ...j, _criteria_name: c.name }));

      const highCnt = rawJobs.filter((j) => String(j.relevance_tier || "").toLowerCase().includes("high")).length;
      const activeCnt = rawJobs.filter((j) => j.status === "Active").length;
      const aboutCnt = rawJobs.filter((j) => j.status === "About to Expire").length;

      const rowsHtml = filteredJobs.length
        ? filteredJobs
            .map((j) => {
              const dt = String(j.first_seen_at || "").slice(0, 10);
              const stCls = j.status === "Expired" ? "b-expired" : j.status === "About to Expire" ? "b-about" : "b-active";
              const isHigh = String(j.relevance_tier || "").toLowerCase().includes("high");
              const relCls = isHigh ? "b-high" : "b-medium";
              const applyBtn = /^https?:\/\//i.test(j.apply_url || "")
                ? `<a class="btn btn-sm ${isHigh ? "btn-success" : "btn-primary"}" href="${esc(j.apply_url)}" target="_blank" rel="noopener noreferrer">Apply &rarr;</a>`
                : `<span class="muted">N/A</span>`;
              return `
                <tr>
                  <td style="white-space:nowrap;">${esc(dt)}</td>
                  <td><span class="badge ${stCls}">${esc(j.status)}</span>${j.closing_date ? `<div class="muted">Closes: ${esc(j.closing_date)}</div>` : ""}</td>
                  <td style="white-space:nowrap;"><span class="badge ${relCls}">${j.match_score}% ${esc(j.relevance_tier)}</span></td>
                  <td><strong>${esc(j.title)}</strong><div class="muted">${esc(j.organization)}</div></td>
                  <td>${esc(j.city)}<div class="muted">${esc(j.region)}</div></td>
                  <td style="white-space:nowrap;">${esc(j.salary_estimate)}<div class="muted">Tax: ${esc(j.tax_rate)}</div></td>
                  <td style="max-width:260px;">${esc(j.reason)}</td>
                  <td>${applyBtn}</td>
                </tr>
              `;
            })
            .join("")
        : `<tr><td colspan="8" style="text-align:center;color:#64748b;padding:22px;">No saved jobs match this filter yet for <strong>${esc(c.name)}</strong>. Daily automated scouting populates this list automatically.</td></tr>`;

      const card = document.createElement("div");
      card.className = "overview-card";
      card.innerHTML = `
        <div class="overview-head">
          <div class="row-between">
            <div>
              <div class="row-gap">
                <h3 style="margin:0;font-size:16.5px;font-weight:800;">${esc(c.name)}</h3>
                <span class="badge ${c.active ? "b-active" : "b-paused"}">${c.active ? "ACTIVE" : "PAUSED"}</span>
                <span class="badge b-blue">&gt;${c.min_match_score}% Match</span>
              </div>
              <div class="muted" style="margin-top:4px;">
                <strong>Roles:</strong> ${esc(c.target_roles || "Not specified")}
              </div>
            </div>
            <div class="row-gap">
              <span class="badge b-high">${highCnt} High Relevance</span>
              <span class="badge b-active">${activeCnt} Active</span>
              ${aboutCnt ? `<span class="badge b-about">${aboutCnt} About to Expire</span>` : ""}
              <button type="button" class="btn btn-success btn-sm ov-live-btn">&#128269; Live Postings</button>
              <button type="button" class="btn btn-sm ov-edit-btn">Edit Criteria</button>
            </div>
          </div>
          <div class="overview-meta">
            <span class="overview-chip">&#9993; ${esc(c.recipient_emails || state.user.email)}</span>
            <span class="overview-chip">&#128205; ${locs.length} active hub${locs.length !== 1 ? "s" : ""}: ${esc(locs.slice(0, 6).map((l) => l.city).join(", "))}${locs.length > 6 ? ` +${locs.length - 6} more` : ""}</span>
          </div>
        </div>
        <div class="overview-jobs-wrap">
          <div class="table-wrap" style="border:none;border-radius:0;">
            <table>
              <thead>
                <tr>
                  ${renderSortHeaderCell("Date Added", "date_added", state.trackerSort)}
                  ${renderSortHeaderCell("Status", "status", state.trackerSort)}
                  ${renderSortHeaderCell("Relevance", "match_score", state.trackerSort)}
                  ${renderSortHeaderCell("Role &amp; Organization", "title", state.trackerSort)}
                  ${renderSortHeaderCell("Location", "location", state.trackerSort)}
                  ${renderSortHeaderCell("Comp &amp; Tax", "comp", state.trackerSort)}
                  <th>Fit Summary</th>
                  <th>Apply</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </div>
      `;
      card.querySelectorAll("th.th-sort").forEach((th) => {
        th.addEventListener("click", () => {
          toggleSortState(state.trackerSort, th.dataset.sort);
          renderTrackedJobs(false);
        });
      });
      card.querySelector(".ov-edit-btn").addEventListener("click", () => {
        showAppPage("criteria");
        selectCriteria(c.id);
      });
      card.querySelector(".ov-live-btn").addEventListener("click", () => {
        showAppPage("live");
        document.getElementById("liveCriteriaSelect").value = c.id;
        populateLiveHubSelector(c.id);
        runLiveJobSearch();
      });
      container.appendChild(card);
    });

    state.trackedJobs = exportList;
  }

  document.getElementById("trackerCriteriaSelect").addEventListener("change", () => renderTrackedJobs(true));
  document.getElementById("trackerRelevanceFilter").addEventListener("change", () => renderTrackedJobs(false));
  document.getElementById("trackerStatusFilter").addEventListener("change", () => renderTrackedJobs(false));
  document.getElementById("trackerSearchInput").addEventListener("input", () => renderTrackedJobs(false));
  document.getElementById("refreshTrackerBtn").addEventListener("click", () => {
    loadJobsForSelectedTracker();
    toast("Refreshed saved jobs & live expiry statuses.", "info");
  });

  // Multi-select Location Filter Popover Controls
  document.getElementById("trackerLocationToggleBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = document.getElementById("trackerLocationMenu");
    const opening = menu.classList.contains("hidden");
    if (opening) {
      // Sync checkboxes with currently applied selection before displaying
      document.querySelectorAll("#trackerLocationOptions .tl-loc-cb").forEach((cb) => {
        cb.checked = state.trackerSelectedLocations.has(cb.value);
      });
      updatePendingLocationCounter();
    }
    menu.classList.toggle("hidden");
  });

  document.getElementById("trackerLocSelectAllBtn").addEventListener("click", () => {
    document.querySelectorAll("#trackerLocationOptions .tl-loc-cb").forEach((cb) => {
      cb.checked = true;
    });
    updatePendingLocationCounter();
  });

  document.getElementById("trackerLocClearBtn").addEventListener("click", () => {
    document.querySelectorAll("#trackerLocationOptions .tl-loc-cb").forEach((cb) => {
      cb.checked = false;
    });
    updatePendingLocationCounter();
  });

  document.getElementById("trackerLocApplyBtn").addEventListener("click", () => {
    const nextSet = new Set();
    document.querySelectorAll("#trackerLocationOptions .tl-loc-cb").forEach((cb) => {
      if (cb.checked) nextSet.add(cb.value);
    });
    state.trackerSelectedLocations = nextSet;
    updateTrackerLocationButtonLabel();
    document.getElementById("trackerLocationMenu").classList.add("hidden");
    renderTrackedJobs(false);
  });

  document.addEventListener("click", (e) => {
    const wrap = document.getElementById("trackerLocationWrap");
    const menu = document.getElementById("trackerLocationMenu");
    if (wrap && menu && !menu.classList.contains("hidden") && !wrap.contains(e.target)) {
      menu.classList.add("hidden");
    }
    const liveWrap = document.getElementById("liveLocationWrap");
    const liveMenu = document.getElementById("liveLocationMenu");
    if (liveWrap && liveMenu && !liveMenu.classList.contains("hidden") && !liveWrap.contains(e.target)) {
      liveMenu.classList.add("hidden");
    }
  });

  document.getElementById("exportCsvBtn").addEventListener("click", () => {
    if (!state.trackedJobs.length) {
      toast("No jobs to export for this filter.", "info");
      return;
    }
    const headers = ["Criteria", "Date_Added", "Status", "Match_%", "Relevance", "Title", "Organization", "Region", "City", "Comp", "Tax", "Reason", "Apply_URL"];
    const csvEscape = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = [
      headers.join(","),
      ...state.trackedJobs.map((j) =>
        [
          j._criteria_name || "",
          String(j.first_seen_at || "").slice(0, 10), j.status, j.match_score, j.relevance_tier,
          j.title, j.organization, j.region, j.city, j.salary_estimate, j.tax_rate, j.reason, j.apply_url,
        ].map(csvEscape).join(",")
      ),
    ];
    const blob = new Blob([rows.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "saved_jobs_tracker.csv";
    a.click();
    URL.revokeObjectURL(url);
  });

  // ---------------------------------------------------------------------------
  // Account & TOTP 2FA Security Page
  // ---------------------------------------------------------------------------
  async function refreshSecurityPage() {
    document.getElementById("secEmail").textContent = state.user ? state.user.email : "—";
    const maxLimit = (state.profile && state.profile.max_criteria_limit) || 5;
    document.getElementById("secQuota").textContent = `${state.criteria.length} of ${maxLimit} criteria used`;

    const badge = document.getElementById("mfaStatusBadge");
    const notEnrolled = document.getElementById("mfaNotEnrolledBox");
    const enrollFlow = document.getElementById("mfaEnrollFlow");
    const enrolledBox = document.getElementById("mfaEnrolledBox");

    enrollFlow.classList.add("hidden");

    if (IS_LIVE_SUPABASE) {
      const { data } = await sb.auth.mfa.listFactors();
      const verified = data && data.totp && data.totp.find((f) => f.status === "verified");
      if (verified) {
        badge.textContent = "2FA ACTIVE";
        badge.className = "badge b-active";
        notEnrolled.classList.add("hidden");
        enrolledBox.classList.remove("hidden");
        enrolledBox.dataset.factorId = verified.id;
      } else {
        badge.textContent = "NOT ENROLLED";
        badge.className = "badge b-paused";
        notEnrolled.classList.remove("hidden");
        enrolledBox.classList.add("hidden");
      }
      return;
    }

    const demoOn = Boolean(state.profile && state.profile.mfa_enabled);
    badge.textContent = demoOn ? "2FA ACTIVE (DEMO)" : "NOT ENROLLED";
    badge.className = demoOn ? "badge b-active" : "badge b-paused";
    notEnrolled.classList.toggle("hidden", demoOn);
    enrolledBox.classList.toggle("hidden", !demoOn);
  }

  document.getElementById("enrollMfaBtn").addEventListener("click", async () => {
    if (IS_LIVE_SUPABASE) {
      const { data, error } = await sb.auth.mfa.enroll({ factorType: "totp", friendlyName: "Job Digest Authenticator" });
      if (error) {
        toast(error.message, "error");
        return;
      }
      state.enrollingMfaFactorId = data.id;
      document.getElementById("mfaQrWrap").innerHTML = `<img src="${data.totp.qr_code}" alt="Scan QR Code" width="180" height="180" />`;
      document.getElementById("mfaManualSecret").textContent = data.totp.secret;
      document.getElementById("mfaNotEnrolledBox").classList.add("hidden");
      document.getElementById("mfaEnrollFlow").classList.remove("hidden");
      return;
    }
    const store = readDemo();
    store.users[state.user.id].mfa_enabled = true;
    writeDemo(store);
    state.profile.mfa_enabled = true;
    toast("Sandbox: TOTP 2FA enabled!", "success");
    refreshSecurityPage();
  });

  document.getElementById("confirmMfaBtn").addEventListener("click", async () => {
    const code = document.getElementById("mfaVerifyCode").value.trim();
    if (!IS_LIVE_SUPABASE || !state.enrollingMfaFactorId) return;
    try {
      const { data: ch, error: chErr } = await sb.auth.mfa.challenge({ factorId: state.enrollingMfaFactorId });
      if (chErr) throw chErr;
      const { error: vErr } = await sb.auth.mfa.verify({
        factorId: state.enrollingMfaFactorId,
        challengeId: ch.id,
        code,
      });
      if (vErr) throw vErr;
      state.enrollingMfaFactorId = null;
      toast("Google Authenticator 2FA activated!", "success");
      refreshSecurityPage();
    } catch (err) {
      toast(`Invalid 6-digit code: ${err.message}`, "error");
    }
  });

  document.getElementById("cancelMfaEnrollBtn").addEventListener("click", () => refreshSecurityPage());

  document.getElementById("disableMfaBtn").addEventListener("click", async () => {
    if (!confirm("Disable Authenticator App 2FA on this account?")) return;
    if (IS_LIVE_SUPABASE) {
      const fid = document.getElementById("mfaEnrolledBox").dataset.factorId;
      const { error } = await sb.auth.mfa.unenroll({ factorId: fid });
      if (error) toast(error.message, "error");
      else {
        toast("2FA disabled.", "info");
        refreshSecurityPage();
      }
      return;
    }
    const store = readDemo();
    store.users[state.user.id].mfa_enabled = false;
    writeDemo(store);
    state.profile.mfa_enabled = false;
    refreshSecurityPage();
  });

  // ---------------------------------------------------------------------------
  // Sandbox Demo Quick-Action Buttons
  // ---------------------------------------------------------------------------
  document.getElementById("demoLoginUserA").addEventListener("click", async () => {
    const store = readDemo();
    store.currentUserId = "demo-user-a";
    writeDemo(store);
    await enterAuthenticatedSession(store.users["demo-user-a"]);
    toast("Signed in as User A — viewing User A's 2 isolated criteria.", "success");
  });

  document.getElementById("demoSignupUserB").addEventListener("click", () => {
    document.getElementById("tabSignUp").click();
    document.getElementById("suName").value = "User B";
    document.getElementById("suEmail").value = `userb_${Math.floor(Math.random() * 900 + 100)}@outlook.com`;
    document.getElementById("suPassword").value = "Password123!";
    toast("Pre-filled User B registration form — click 'Register & Start Setup'!", "info");
  });

  document.getElementById("resetDemoBtn").addEventListener("click", () => {
    localStorage.removeItem(DEMO_STORAGE_KEY);
    toast("Sandbox data reset.", "info");
    window.location.reload();
  });

  // ---------------------------------------------------------------------------
  // Boot Application
  // ---------------------------------------------------------------------------
  async function boot() {
    showSigningInScreen("Signing in...", "Checking your session...");

    if (!IS_LIVE_SUPABASE) {
      document.getElementById("demoRibbon").classList.remove("hidden");
      document.getElementById("demoQuickLogins").classList.remove("hidden");
      const store = readDemo();
      if (store.currentUserId && store.users[store.currentUserId]) {
        const u = store.users[store.currentUserId];
        showSigningInScreen("Signing in...", `Welcome back, ${u.email}. Opening your workspace...`);
        await sleepMs(600);
        await enterAuthenticatedSession(u);
      } else {
        showTopLevel("landing");
      }
      return;
    }

    const startedAt = Date.now();
    const { data: sessionData } = await sb.auth.getSession();
    if (sessionData && sessionData.session && sessionData.session.user) {
      const u = sessionData.session.user;
      showSigningInScreen("Signing in...", `Signed in as ${u.email}. Loading your job criteria...`);
      const elapsed = Date.now() - startedAt;
      if (elapsed < 650) {
        await sleepMs(650 - elapsed);
      }
      await handlePostLoginSession(u);
    } else {
      showTopLevel("landing");
    }

    sb.auth.onAuthStateChange(async (event, session) => {
      if (event === "SIGNED_IN" && session && session.user && (!state.user || state.user.id !== session.user.id)) {
        showSigningInScreen("Signing in...", `Signed in as ${session.user.email}. Loading your job criteria...`);
        await sleepMs(450);
        await handlePostLoginSession(session.user);
      } else if (event === "SIGNED_OUT") {
        showTopLevel("landing");
      }
    });
  }

  boot().catch((err) => {
    showTopLevel("landing");
    toast(`Startup error: ${err.message}`, "error");
  });
})();
