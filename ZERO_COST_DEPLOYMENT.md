# Zero-Cost Deployment Guide (₹0 Budget)

ModelScope is strictly designed for **₹0 recurring cost** using free-tier cloud infrastructure. Never enter payment details or enable pay-as-you-go billing.

---

## Verified Free-Tier Limits (2025–2026)

| Service | Free Allowance | Key Constraint & Safe Behavior |
| :--- | :--- | :--- |
| **Cloudflare Pages Free** | **Unlimited** static bandwidth & requests; **500 builds/month**; 1 concurrent build; 20,000 files/site; 25 MiB max file | Deploy `frontend/` as a pure static site (`*.pages.dev` free subdomain). No Python server required! |
| **Supabase Free** | **500 MB** PostgreSQL DB; **50,000 MAUs** Auth; 2 active projects | Projects **auto-pause after 7 days of inactivity**. Daily GitHub Actions sync keeps it awake. Built-in SMTP allows only **2 emails/hour**. |
| **GitHub Actions** | **Public repo:** Free & unlimited standard runners. **Private repo:** $12/mo compute credit (~2,000 Linux 2-core min/mo, $0 default spending cap) | All 5 workflows total ~185 min/mo, so **even a Private repo stays ₹0**. |
| **Optional Free Custom SMTP** | **Brevo Free:** 300 emails/day (~9,000/mo). **Resend Free:** 100 emails/day (3,000/mo) | Required only if signup/recovery emails exceed Supabase's built-in 2 emails/hour limit. |

---

## Step 1: Set Up Supabase Free (PostgreSQL + Auth + RLS)
1. Create a free project at `https://supabase.com` (no credit card).
2. Open **SQL Editor** and run `supabase/migrations/001_initial_schema.sql`.
3. Optionally run `supabase/seed.sql` to load initial real OpenRouter, Hugging Face, and SWE-bench records.
4. Confirm **Row Level Security (RLS)** is enabled on every table (enabled automatically by migration 001).
5. In **Project Settings → API**, copy:
   - **Project URL** → `SUPABASE_URL` in `frontend/js/config.js`
   - **anon public key** → `SUPABASE_ANON_KEY` in `frontend/js/config.js`
   - **Never** put `service_role` or `sb_secret_*` keys in `frontend/js/config.js`! (The browser client also actively blocks them.)
6. Sign up once on your live site, then promote **only your own account** to Admin in Supabase SQL Editor:
   ```sql
   update public.users set role = 'admin' where email = 'you@example.com';
   ```
7. *(Optional Email Fix)* Under **Authentication → SMTP Settings**, connect a free **Brevo** or **Resend** SMTP relay if you expect more than 2 verification/recovery emails per hour.

## Step 2: Deploy Frontend to Cloudflare Pages Free (24/7 Online, No PowerShell)
1. Create a free Cloudflare account (`https://pages.cloudflare.com`).
2. Connect your GitHub repository (recommended so auto-commits redeploy automatically):
   - **Build command:** *(leave empty — pure HTML/CSS/JS!)*
   - **Build output directory:** `frontend`
3. Your site goes live globally on `https://<project>.pages.dev` with unlimited static bandwidth.
4. Direct Cloud Mode handles Login, Register, Password Reset, Saved Models, Watchlists, Saved Comparisons, and Admin Console straight from the browser via Supabase Auth + RLS — **zero Python server required**.
5. Public browsing uses `frontend/data/catalog.json` (served free at the Cloudflare edge) with optional live Supabase catalog queries via `USE_SUPABASE_CATALOG: true`.

## Step 3: Hands-Free Automated Updates (GitHub Actions)
1. Upload the clean `ModelScope` folder (excluding `*.zip`, `data/*.db`, `__pycache__`) to your own GitHub repository (**Private or Public** — both stay ₹0).
2. In your repo go to **Settings → Secrets and variables → Actions** and add:
   - `SUPABASE_URL` *(same Project URL)*
   - `SUPABASE_SERVICE_ROLE_KEY` *(Actions Secret ONLY — enables zero-dependency PostgREST sync into Supabase & prevents the 7-day auto-pause!)*
   - *(Optional)* `HF_TOKEN` (free read-only Hugging Face token to raise rate limits)
   - *(Optional)* `SUPABASE_DB_URL` (only needed if you prefer running with `psycopg` installed)
3. Open the **Actions** tab and enable all 5 workflows:
   - `discover_models.yml` (every 12 hours)
   - `update_pricing.yml` (every 12 hours)
   - `update_benchmarks.yml` (daily)
   - `reconcile_db.yml` (daily)
   - `data_quality_check.yml` (weekly)
4. Each workflow refreshes `frontend/data/catalog.json`, commits it back ONLY if changed (triggering an automatic Cloudflare Pages update), and syncs catalog tables into Supabase PostgreSQL without touching private user tables.

## Free-Tier Safe-Stop Guarantee
- `backend/scheduler/quota_guard.py` monitors DB storage, Cloudflare build usage, MAUs, and hourly email counts.
- At **85%**, status switches to `warning`.
- At **100%**, scheduled collectors log `skipped_quota`, halt safely, and preserve all existing data without incurring any charge.
