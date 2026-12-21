/*
 * ModelScope Runtime Configuration (Zero-Cost Deployment)
 *
 * Modes:
 *   1. Direct Cloud Mode (recommended for 24/7 online Cloudflare Pages Free):
 *      Fill SUPABASE_URL and SUPABASE_ANON_KEY (public anon key ONLY).
 *      NEVER put a service_role or sb_secret_* key in this file!
 *   2. Local SQLite Mode:
 *      Leave SUPABASE_URL & SUPABASE_ANON_KEY blank and run:
 *        python -m backend.standalone_server
 *   3. Static Catalog Mode (zero backend):
 *      Leave everything blank on Cloudflare Pages Free to browse catalog.json publicly.
 */
window.MODELSCOPE_CONFIG = {
  API_BASE: "", 
  SUPABASE_URL: ""https://rcworzpzikpkoonldmlq.supabase.co"", 
  SUPABASE_ANON_KEY:"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InJjd29yenB6aWtwa29vbmxkbWxxIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTc4NjE0NzAsImV4cCI6MjExMzQzNzQ3MH0.gWmi_w8_IqUjNG6cmvYnk-UXgJocQ-2p4XoOh8z5W1Q",
  USE_SUPABASE_CATALOG: false, // false = ultra-fast Cloudflare static catalog.json; true = query Supabase catalog tables
  PASSWORD_RESET_REDIRECT_URL: "", // Optional override; defaults to current site's /pages/login.html
  CATALOG_FALLBACK_URL: null, // Auto-resolved relative to current page depth
  ZERO_COST_MODE: true,
};
