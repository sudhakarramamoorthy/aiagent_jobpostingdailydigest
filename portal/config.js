// Public client configuration for Cloudflare Pages + Supabase.
// The Supabase "anon" key is safe for public frontends because PostgreSQL
// Row-Level Security (RLS) enforces strict per-user data isolation.
//
// Leave SUPABASE_URL blank to run in Interactive Multi-User Demo Mode
// (lets you test User A vs User B signup, onboarding, and isolation locally).
window.PORTAL_CONFIG = {
  APP_NAME: "Job Digest Portal",
  SUPABASE_URL: "",       // e.g. "https://xxxxxxxxxxxx.supabase.co"
  SUPABASE_ANON_KEY: "",  // e.g. "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
};
