-- =============================================================================
-- Multi-Tenant Job Digest Portal — Supabase PostgreSQL Schema & RLS Policies
-- =============================================================================
-- Safe to run in Supabase SQL Editor on an existing project (uses dedicated
-- tables prefixed or scoped cleanly without modifying unrelated tables).
-- =============================================================================

-- Enable pgcrypto for gen_random_uuid() if not already enabled
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -----------------------------------------------------------------------------
-- 1. User Profiles (1:1 with Supabase auth.users)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.jd_user_profiles (
    id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    onboarding_completed BOOLEAN NOT NULL DEFAULT FALSE,
    welcome_digest_sent BOOLEAN NOT NULL DEFAULT FALSE,
    first_criteria_digest_sent BOOLEAN NOT NULL DEFAULT FALSE,
    is_master_user BOOLEAN NOT NULL DEFAULT FALSE,
    criteria_reminder_count INTEGER NOT NULL DEFAULT 0 CHECK (criteria_reminder_count BETWEEN 0 AND 3),
    last_criteria_reminder_at TIMESTAMPTZ,
    criteria_reminder_disabled BOOLEAN NOT NULL DEFAULT FALSE,
    max_criteria_limit INTEGER NOT NULL DEFAULT 5 CHECK (max_criteria_limit BETWEEN 1 AND 50),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Safe incremental columns for already-provisioned databases
ALTER TABLE public.jd_user_profiles
    ADD COLUMN IF NOT EXISTS welcome_digest_sent BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE public.jd_user_profiles
    ADD COLUMN IF NOT EXISTS first_criteria_digest_sent BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE public.jd_user_profiles
    ADD COLUMN IF NOT EXISTS is_master_user BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE public.jd_user_profiles
    ADD COLUMN IF NOT EXISTS criteria_reminder_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE public.jd_user_profiles
    ADD COLUMN IF NOT EXISTS last_criteria_reminder_at TIMESTAMPTZ;
ALTER TABLE public.jd_user_profiles
    ADD COLUMN IF NOT EXISTS criteria_reminder_disabled BOOLEAN NOT NULL DEFAULT FALSE;

-- -----------------------------------------------------------------------------
-- 2. Per-User Job Search Criteria (User A sees only A's; User B sees only B's)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.jd_job_criteria (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(trim(name)) >= 2),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    recipient_emails TEXT NOT NULL DEFAULT '',
    min_match_score INTEGER NOT NULL DEFAULT 80 CHECK (min_match_score BETWEEN 0 AND 99),
    high_relevance_threshold INTEGER NOT NULL DEFAULT 85 CHECK (high_relevance_threshold BETWEEN 0 AND 99),
    target_roles TEXT NOT NULL DEFAULT '',
    excluded_roles TEXT NOT NULL DEFAULT '',
    core_domain_profile TEXT NOT NULL DEFAULT '',
    negative_filters TEXT NOT NULL DEFAULT '',
    search_keywords TEXT NOT NULL DEFAULT '',
    comp_format TEXT NOT NULL DEFAULT 'Monthly Gross in INR Lakhs (e.g., ₹10.0 L – ₹14.2 L/mo)',
    locations JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT jd_criteria_threshold_order CHECK (high_relevance_threshold >= min_match_score)
);

CREATE INDEX IF NOT EXISTS idx_jd_job_criteria_user_id ON public.jd_job_criteria(user_id);
CREATE INDEX IF NOT EXISTS idx_jd_job_criteria_active ON public.jd_job_criteria(active) WHERE active = TRUE;

-- -----------------------------------------------------------------------------
-- 3. Per-User Tracked Job Listings (Deduplicated & Live Expiry Monitored)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.jd_tracked_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    criteria_id UUID NOT NULL REFERENCES public.jd_job_criteria(id) ON DELETE CASCADE,
    job_key TEXT NOT NULL,
    title TEXT NOT NULL,
    organization TEXT NOT NULL,
    region TEXT NOT NULL,
    city TEXT NOT NULL,
    match_score INTEGER NOT NULL CHECK (match_score BETWEEN 0 AND 100),
    relevance_tier TEXT NOT NULL CHECK (
        relevance_tier IN ('High Relevance', 'Medium Relevance', 'Borderline', 'Low Relevance')
    ),
    status TEXT NOT NULL DEFAULT 'Active' CHECK (
        status IN ('Active', 'About to Expire', 'Expired')
    ),
    closing_date TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    salary_estimate TEXT NOT NULL DEFAULT '',
    tax_rate TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',
    posted_freshness TEXT NOT NULL DEFAULT '',
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (criteria_id, job_key)
);

CREATE INDEX IF NOT EXISTS idx_jd_tracked_jobs_user_criteria ON public.jd_tracked_jobs(user_id, criteria_id);
CREATE INDEX IF NOT EXISTS idx_jd_tracked_jobs_status ON public.jd_tracked_jobs(criteria_id, status, match_score DESC);

-- -----------------------------------------------------------------------------
-- 4. Triggers: updated_at, Auto-Create User Profile, Per-User Quota Guard
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.jd_set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_jd_user_profiles_updated_at ON public.jd_user_profiles;
CREATE TRIGGER trg_jd_user_profiles_updated_at
    BEFORE UPDATE ON public.jd_user_profiles
    FOR EACH ROW EXECUTE FUNCTION public.jd_set_updated_at();

DROP TRIGGER IF EXISTS trg_jd_job_criteria_updated_at ON public.jd_job_criteria;
CREATE TRIGGER trg_jd_job_criteria_updated_at
    BEFORE UPDATE ON public.jd_job_criteria
    FOR EACH ROW EXECUTE FUNCTION public.jd_set_updated_at();

-- Auto-create jd_user_profiles row whenever a new user signs up via Google or Email
CREATE OR REPLACE FUNCTION public.jd_handle_new_user()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
    INSERT INTO public.jd_user_profiles (id, email, full_name, onboarding_completed)
    VALUES (
        NEW.id,
        COALESCE(NEW.email, ''),
        COALESCE(NEW.raw_user_meta_data->>'full_name', NEW.raw_user_meta_data->>'name', ''),
        FALSE
    )
    ON CONFLICT (id) DO NOTHING;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS on_auth_user_created_jd ON auth.users;
CREATE TRIGGER on_auth_user_created_jd
    AFTER INSERT ON auth.users
    FOR EACH ROW EXECUTE FUNCTION public.jd_handle_new_user();

-- Backfill any pre-existing auth.users rows (safe when sharing an existing Supabase project)
INSERT INTO public.jd_user_profiles (id, email, full_name, onboarding_completed)
SELECT
    id,
    COALESCE(email, ''),
    COALESCE(raw_user_meta_data->>'full_name', raw_user_meta_data->>'name', ''),
    FALSE
FROM auth.users
WHERE email IS NOT NULL
ON CONFLICT (id) DO NOTHING;

-- Enforce per-user max criteria limit (default 5 per user)
CREATE OR REPLACE FUNCTION public.jd_enforce_criteria_quota()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    current_count INTEGER;
    allowed_limit INTEGER;
BEGIN
    SELECT COALESCE(max_criteria_limit, 5)
    INTO allowed_limit
    FROM public.jd_user_profiles
    WHERE id = NEW.user_id;

    IF allowed_limit IS NULL THEN
        allowed_limit := 5;
    END IF;

    SELECT COUNT(*)
    INTO current_count
    FROM public.jd_job_criteria
    WHERE user_id = NEW.user_id;

    IF current_count >= allowed_limit THEN
        RAISE EXCEPTION 'Criteria limit reached (% of %). Delete an existing criteria or request a higher limit.',
            current_count, allowed_limit;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_jd_enforce_criteria_quota ON public.jd_job_criteria;
CREATE TRIGGER trg_jd_enforce_criteria_quota
    BEFORE INSERT ON public.jd_job_criteria
    FOR EACH ROW EXECUTE FUNCTION public.jd_enforce_criteria_quota();

-- Automatically disable missing-criteria reminder emails once a user creates any job criteria
CREATE OR REPLACE FUNCTION public.jd_disable_criteria_reminder_on_insert()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
    UPDATE public.jd_user_profiles
    SET criteria_reminder_disabled = TRUE
    WHERE id = NEW.user_id
      AND criteria_reminder_disabled = FALSE;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_jd_disable_criteria_reminder ON public.jd_job_criteria;
CREATE TRIGGER trg_jd_disable_criteria_reminder
    AFTER INSERT ON public.jd_job_criteria
    FOR EACH ROW EXECUTE FUNCTION public.jd_disable_criteria_reminder_on_insert();

-- Backfill: disable reminders for existing users who already created at least one job criteria
UPDATE public.jd_user_profiles p
SET criteria_reminder_disabled = TRUE
WHERE p.criteria_reminder_disabled = FALSE
  AND EXISTS (
      SELECT 1 FROM public.jd_job_criteria c WHERE c.user_id = p.id
  );

-- -----------------------------------------------------------------------------
-- 5. Strict Row-Level Security (RLS) — Multi-Tenant Isolation
-- -----------------------------------------------------------------------------
ALTER TABLE public.jd_user_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.jd_job_criteria ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.jd_tracked_jobs ENABLE ROW LEVEL SECURITY;

-- jd_user_profiles: Users can only read/insert/update their own profile
DROP POLICY IF EXISTS "jd_profiles_select_own" ON public.jd_user_profiles;
CREATE POLICY "jd_profiles_select_own" ON public.jd_user_profiles
    FOR SELECT USING (auth.uid() = id);

DROP POLICY IF EXISTS "jd_profiles_insert_own" ON public.jd_user_profiles;
CREATE POLICY "jd_profiles_insert_own" ON public.jd_user_profiles
    FOR INSERT WITH CHECK (auth.uid() = id);

DROP POLICY IF EXISTS "jd_profiles_update_own" ON public.jd_user_profiles;
CREATE POLICY "jd_profiles_update_own" ON public.jd_user_profiles
    FOR UPDATE USING (auth.uid() = id) WITH CHECK (auth.uid() = id);

-- jd_job_criteria: Strict user_id isolation (User A cannot see/touch User B's criteria)
DROP POLICY IF EXISTS "jd_criteria_select_own" ON public.jd_job_criteria;
CREATE POLICY "jd_criteria_select_own" ON public.jd_job_criteria
    FOR SELECT USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "jd_criteria_insert_own" ON public.jd_job_criteria;
CREATE POLICY "jd_criteria_insert_own" ON public.jd_job_criteria
    FOR INSERT WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS "jd_criteria_update_own" ON public.jd_job_criteria;
CREATE POLICY "jd_criteria_update_own" ON public.jd_job_criteria
    FOR UPDATE USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS "jd_criteria_delete_own" ON public.jd_job_criteria;
CREATE POLICY "jd_criteria_delete_own" ON public.jd_job_criteria
    FOR DELETE USING (auth.uid() = user_id);

-- jd_tracked_jobs: Users can only view/delete their own tracked jobs
DROP POLICY IF EXISTS "jd_jobs_select_own" ON public.jd_tracked_jobs;
CREATE POLICY "jd_jobs_select_own" ON public.jd_tracked_jobs
    FOR SELECT USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "jd_jobs_delete_own" ON public.jd_tracked_jobs;
CREATE POLICY "jd_jobs_delete_own" ON public.jd_tracked_jobs
    FOR DELETE USING (auth.uid() = user_id);
