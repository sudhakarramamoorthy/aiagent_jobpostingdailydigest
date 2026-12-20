// Public client configuration for Cloudflare Pages + Supabase.
// The Supabase "anon" key is safe for public frontends because PostgreSQL
// Row-Level Security (RLS) enforces strict per-user data isolation.
//
// Leave SUPABASE_URL blank to run in Interactive Multi-User Demo Mode
// (lets you test User A vs User B signup, onboarding, and isolation locally).
window.PORTAL_CONFIG = {
  APP_NAME: "Job Digest Portal",
  SUPABASE_URL: "https://uyyrtwfkdpsnkqljsjtg.supabase.co",
  SUPABASE_ANON_KEY: "sb_publishable_OFbDQzUPRK3AQvGnUHx3gw_ldMgWFnj",
};
