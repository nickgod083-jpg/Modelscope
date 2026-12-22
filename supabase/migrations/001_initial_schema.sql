-- ============================================================================
-- ModelScope — Supabase PostgreSQL Schema & Row Level Security (RLS)
-- Free-Tier Designed (500 MB DB cap, 50K MAU Auth free)
-- Migration: 001_initial_schema.sql
-- ============================================================================

create extension if not exists "pgcrypto";

-- ----------------------------------------------------------------------------
-- 1. USERS (Profiles extending Supabase auth.users — zero plaintext passwords)
-- ----------------------------------------------------------------------------
create table if not exists public.users (
    id uuid primary key references auth.users(id) on delete cascade,
    email text unique not null,
    display_name text not null default '',
    role text not null default 'user' check (role in ('user', 'admin')),
    avatar_url text,
    theme_preference text not null default 'dark' check (theme_preference in ('dark', 'light')),
    email_notifications boolean not null default false,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 2. DEVELOPERS (Model creators: OpenAI, Anthropic, Google, DeepSeek, Qwen...)
-- ----------------------------------------------------------------------------
create table if not exists public.developers (
    id uuid primary key default gen_random_uuid(),
    slug text unique not null,
    name text not null,
    website_url text,
    country text,
    is_open_source_focused boolean not null default false,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 3. PROVIDERS (API hosts / inference endpoints: OpenRouter, Direct, Groq...)
-- ----------------------------------------------------------------------------
create table if not exists public.providers (
    id uuid primary key default gen_random_uuid(),
    slug text unique not null,
    name text not null,
    api_base_url text,
    website_url text,
    provider_type text not null default 'cloud' check (provider_type in ('cloud', 'aggregator', 'local')),
    created_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 4. DATA SOURCES (Track collector health, rate limits, licenses)
-- ----------------------------------------------------------------------------
create table if not exists public.data_sources (
    id uuid primary key default gen_random_uuid(),
    slug text unique not null,
    name text not null,
    source_type text not null check (source_type in ('api', 'leaderboard', 'official_docs', 'manual')),
    base_url text not null,
    status text not null default 'healthy' check (status in ('healthy', 'degraded', 'rate_limited', 'offline', 'quota_paused')),
    last_checked_at timestamptz,
    last_success_at timestamptz,
    last_error text,
    retry_count integer not null default 0,
    records_fetched integer not null default 0,
    rate_limit_note text,
    is_active boolean not null default true,
    created_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 5. MODELS (Core registry of proprietary & open-weight AI models)
-- ----------------------------------------------------------------------------
create table if not exists public.models (
    id text primary key, -- canonical slug, e.g., 'deepseek/deepseek-r1'
    canonical_slug text not null,
    name text not null,
    developer_id uuid references public.developers(id) on delete set null,
    developer_slug text not null,
    hugging_face_id text,
    description text,
    model_type text not null check (model_type in ('proprietary', 'open_weight')),
    license_name text,
    commercial_use boolean,
    weights_available boolean not null default false,
    api_available boolean not null default true,
    local_deploy_support boolean not null default false,
    gguf_available boolean not null default false,
    release_date date,
    knowledge_cutoff text,
    official_url text,
    source_id uuid references public.data_sources(id) on delete set null,
    review_status text not null default 'approved' check (review_status in ('approved', 'pending', 'rejected')),
    popularity_downloads bigint,
    popularity_likes integer,
    is_active boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists idx_models_developer on public.models(developer_slug);
create index if not exists idx_models_type on public.models(model_type);
create index if not exists idx_models_release_date on public.models(release_date desc nulls last);
create index if not exists idx_models_review_status on public.models(review_status);
create index if not exists idx_models_hf_id on public.models(hugging_face_id);

-- ----------------------------------------------------------------------------
-- 6. MODEL VERSIONS (Track revisions, checkpoints, dated snapshots)
-- ----------------------------------------------------------------------------
create table if not exists public.model_versions (
    id uuid primary key default gen_random_uuid(),
    model_id text not null references public.models(id) on delete cascade,
    version_tag text not null,
    released_at date,
    changelog text,
    is_current boolean not null default true,
    source_url text,
    created_at timestamptz not null default now(),
    unique (model_id, version_tag)
);

-- ----------------------------------------------------------------------------
-- 7. SPECIFICATIONS (Architecture, params, context, modalities, capabilities)
-- ----------------------------------------------------------------------------
create table if not exists public.specifications (
    model_id text primary key references public.models(id) on delete cascade,
    architecture text,
    total_params_b numeric(12, 3),
    active_params_b numeric(12, 3),
    num_experts integer,
    active_experts integer,
    context_window integer,
    max_output_tokens integer,
    input_modalities text[] not null default array['text'],
    output_modalities text[] not null default array['text'],
    tool_calling boolean,
    structured_output boolean,
    reasoning_mode boolean,
    tokenizer text,
    quantizations_available text[] not null default array[]::text[],
    updated_at timestamptz not null default now()
);

create index if not exists idx_specs_context on public.specifications(context_window desc nulls last);

-- ----------------------------------------------------------------------------
-- 8. PRICING (Append-only historical records per model/provider/unit)
-- ----------------------------------------------------------------------------
create table if not exists public.pricing (
    id uuid primary key default gen_random_uuid(),
    model_id text not null references public.models(id) on delete cascade,
    provider_id uuid references public.providers(id) on delete set null,
    provider_slug text not null default 'openrouter',
    pricing_unit text not null default 'usd_per_1m_tokens',
    input_price_per_1m numeric(12, 6),
    output_price_per_1m numeric(12, 6),
    cached_input_per_1m numeric(12, 6),
    cache_write_per_1m numeric(12, 6),
    batch_input_per_1m numeric(12, 6),
    batch_output_per_1m numeric(12, 6),
    reasoning_per_1m numeric(12, 6),
    image_price numeric(12, 6),
    audio_price_per_1m numeric(12, 6),
    is_free_tier boolean not null default false,
    effective_date date not null default current_date,
    source_name text not null default 'OpenRouter API',
    source_url text,
    is_latest boolean not null default true,
    recorded_at timestamptz not null default now()
);

create index if not exists idx_pricing_model_latest on public.pricing(model_id, is_latest);
create index if not exists idx_pricing_recorded_at on public.pricing(recorded_at desc);

-- ----------------------------------------------------------------------------
-- 9. BENCHMARKS (Catalog of evaluation suites, versions & methodologies)
-- ----------------------------------------------------------------------------
create table if not exists public.benchmarks (
    id text primary key, -- e.g., 'swe-bench-verified', 'aime-2024'
    name text not null,
    version text not null,
    category text not null check (category in ('reasoning', 'coding', 'math', 'knowledge', 'instruction', 'agentic', 'multimodal', 'composite')),
    unit text not null default '%',
    scale_min numeric(8, 2) not null default 0,
    scale_max numeric(8, 2) not null default 100,
    higher_is_better boolean not null default true,
    methodology text not null,
    evaluation_provider text not null,
    source_url text,
    description text,
    created_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 10. BENCHMARK RESULTS (Never invent scores; separate provenance strictly)
-- ----------------------------------------------------------------------------
create table if not exists public.benchmark_results (
    id uuid primary key default gen_random_uuid(),
    benchmark_id text not null references public.benchmarks(id) on delete cascade,
    model_id text references public.models(id) on delete set null,
    model_name_raw text not null,
    score numeric(10, 4), -- NULL means unavailable (never coerce to 0)
    benchmark_version text not null,
    provenance text not null check (provenance in ('independent', 'provider', 'community', 'unavailable')),
    evaluation_date date,
    methodology_notes text,
    agent_harness text,
    cost_usd numeric(12, 4),
    source_name text not null,
    source_url text,
    is_verified boolean not null default false,
    recorded_at timestamptz not null default now()
);

create index if not exists idx_bench_results_bench on public.benchmark_results(benchmark_id, score desc nulls last);
create index if not exists idx_bench_results_model on public.benchmark_results(model_id);
create index if not exists idx_bench_results_provenance on public.benchmark_results(provenance);

-- ----------------------------------------------------------------------------
-- 11. HARDWARE CONFIGURATIONS (Reference GPUs / machines for local models)
-- ----------------------------------------------------------------------------
create table if not exists public.hardware_configurations (
    id uuid primary key default gen_random_uuid(),
    slug text unique not null,
    name text not null,
    vendor text not null,
    vram_gb numeric(8, 2) not null,
    ram_gb numeric(8, 2),
    memory_bandwidth_gbs numeric(10, 2),
    tdp_watts numeric(8, 2),
    category text not null check (category in ('consumer_gpu', 'workstation_gpu', 'datacenter_gpu', 'apple_silicon', 'cpu_only')),
    created_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 12. EFFICIENCY MEASUREMENTS (Cloud throughput vs Local hardware profiles)
-- ----------------------------------------------------------------------------
create table if not exists public.efficiency_measurements (
    id uuid primary key default gen_random_uuid(),
    model_id text not null references public.models(id) on delete cascade,
    provider_id uuid references public.providers(id) on delete set null,
    hardware_id uuid references public.hardware_configurations(id) on delete set null,
    environment text not null check (environment in ('cloud_api', 'local_self_hosted')),
    quantization text,
    tokens_per_second numeric(10, 2),
    ttft_ms numeric(10, 2),
    latency_s numeric(10, 3),
    throughput_rps numeric(10, 3),
    download_size_gb numeric(10, 2),
    min_vram_gb numeric(10, 2),
    min_ram_gb numeric(10, 2),
    cost_per_task_usd numeric(12, 6),
    electricity_cost_per_1m_usd numeric(12, 6), -- NULL unless physically measured
    electricity_measured boolean not null default false,
    measured_at date,
    source_name text not null,
    source_url text,
    provenance text not null default 'community' check (provenance in ('independent', 'provider', 'community', 'estimated', 'unavailable')),
    recorded_at timestamptz not null default now()
);

create index if not exists idx_efficiency_model on public.efficiency_measurements(model_id);
create index if not exists idx_efficiency_env on public.efficiency_measurements(environment);

-- ----------------------------------------------------------------------------
-- 13. HISTORICAL SNAPSHOTS (Periodic immutable registry snapshots)
-- ----------------------------------------------------------------------------
create table if not exists public.historical_snapshots (
    id uuid primary key default gen_random_uuid(),
    model_id text not null references public.models(id) on delete cascade,
    snapshot_type text not null check (snapshot_type in ('pricing', 'specs', 'benchmarks', 'discovery')),
    payload jsonb not null,
    snapshot_date date not null default current_date,
    source_name text,
    created_at timestamptz not null default now()
);

create index if not exists idx_snapshots_model_date on public.historical_snapshots(model_id, snapshot_date desc);

-- ----------------------------------------------------------------------------
-- 14. UPDATE HISTORY (Collector run logs, failures, change summaries)
-- ----------------------------------------------------------------------------
create table if not exists public.update_history (
    id uuid primary key default gen_random_uuid(),
    job_name text not null,
    source_slug text,
    status text not null check (status in ('success', 'partial', 'failed', 'skipped_quota')),
    models_added integer not null default 0,
    models_updated integer not null default 0,
    prices_changed integer not null default 0,
    benchmarks_added integer not null default 0,
    duplicates_skipped integer not null default 0,
    duration_ms integer,
    error_message text,
    started_at timestamptz not null default now(),
    finished_at timestamptz
);

create index if not exists idx_update_history_started on public.update_history(started_at desc);

-- ----------------------------------------------------------------------------
-- 15. SAVED MODELS (Private per user — favourites & bookmarks)
-- ----------------------------------------------------------------------------
create table if not exists public.saved_models (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users(id) on delete cascade,
    model_id text not null references public.models(id) on delete cascade,
    is_favourite boolean not null default false,
    notes text,
    created_at timestamptz not null default now(),
    unique (user_id, model_id)
);

-- ----------------------------------------------------------------------------
-- 16. SAVED COMPARISONS (Private per user — 2 to 5 model sets)
-- ----------------------------------------------------------------------------
create table if not exists public.saved_comparisons (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users(id) on delete cascade,
    title text not null,
    model_ids text[] not null check (array_length(model_ids, 1) between 2 and 5),
    is_public boolean not null default false,
    last_viewed_at timestamptz not null default now(),
    created_at timestamptz not null default now()
);

-- ----------------------------------------------------------------------------
-- 17. WATCHLISTS (Private alerts for price drops, releases, benchmark updates)
-- ----------------------------------------------------------------------------
create table if not exists public.watchlists (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users(id) on delete cascade,
    model_id text not null references public.models(id) on delete cascade,
    alert_on_price_change boolean not null default true,
    alert_on_benchmark boolean not null default true,
    alert_on_release boolean not null default true,
    target_input_price_per_1m numeric(12, 6),
    created_at timestamptz not null default now(),
    unique (user_id, model_id)
);

-- ----------------------------------------------------------------------------
-- 18. NOTIFICATIONS (Private user alerts & recently viewed tracking)
-- ----------------------------------------------------------------------------
create table if not exists public.notifications (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users(id) on delete cascade,
    model_id text references public.models(id) on delete set null,
    notification_type text not null check (notification_type in ('price_drop', 'price_increase', 'new_release', 'benchmark_update', 'system')),
    title text not null,
    message text not null,
    is_read boolean not null default false,
    created_at timestamptz not null default now()
);

create table if not exists public.recently_viewed (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references public.users(id) on delete cascade,
    model_id text not null references public.models(id) on delete cascade,
    viewed_at timestamptz not null default now(),
    unique (user_id, model_id)
);

-- ----------------------------------------------------------------------------
-- TRIGGER: Sync new Supabase Auth signups to public.users automatically
-- ----------------------------------------------------------------------------
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer set search_path = public
as $$
begin
    insert into public.users (id, email, display_name)
    values (
        new.id,
        new.email,
        coalesce(new.raw_user_meta_data ->> 'display_name', split_part(new.email, '@', 1))
    )
    on conflict (id) do nothing;
    return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
    after insert on auth.users
    for each row execute procedure public.handle_new_user();

-- ----------------------------------------------------------------------------
-- HELPER: Check if current authenticated user is an admin
-- ----------------------------------------------------------------------------
create or replace function public.is_admin()
returns boolean
language sql
stable
security definer set search_path = public
as $$
    select exists (
        select 1 from public.users
        where id = auth.uid() and role = 'admin'
    );
$$;

-- ============================================================================
-- ROW LEVEL SECURITY (RLS) POLICIES
-- ============================================================================

-- Enable RLS on every table
alter table public.users enable row level security;
alter table public.developers enable row level security;
alter table public.providers enable row level security;
alter table public.data_sources enable row level security;
alter table public.models enable row level security;
alter table public.model_versions enable row level security;
alter table public.specifications enable row level security;
alter table public.pricing enable row level security;
alter table public.benchmarks enable row level security;
alter table public.benchmark_results enable row level security;
alter table public.hardware_configurations enable row level security;
alter table public.efficiency_measurements enable row level security;
alter table public.historical_snapshots enable row level security;
alter table public.update_history enable row level security;
alter table public.saved_models enable row level security;
alter table public.saved_comparisons enable row level security;
alter table public.watchlists enable row level security;
alter table public.notifications enable row level security;
alter table public.recently_viewed enable row level security;

-- Public read-only access for catalog & intelligence data (no login required)
create policy "public_read_developers" on public.developers for select using (true);
create policy "public_read_providers" on public.providers for select using (true);
create policy "public_read_data_sources" on public.data_sources for select using (true);
create policy "public_read_approved_models" on public.models for select using (review_status = 'approved' or public.is_admin());
create policy "public_read_model_versions" on public.model_versions for select using (true);
create policy "public_read_specifications" on public.specifications for select using (true);
create policy "public_read_pricing" on public.pricing for select using (true);
create policy "public_read_benchmarks" on public.benchmarks for select using (true);
create policy "public_read_benchmark_results" on public.benchmark_results for select using (true);
create policy "public_read_hardware" on public.hardware_configurations for select using (true);
create policy "public_read_efficiency" on public.efficiency_measurements for select using (true);
create policy "public_read_snapshots" on public.historical_snapshots for select using (true);
create policy "public_read_update_history" on public.update_history for select using (true);

-- Admin-only write access for catalog & collector tables
create policy "admin_write_developers" on public.developers for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_providers" on public.providers for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_data_sources" on public.data_sources for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_models" on public.models for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_model_versions" on public.model_versions for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_specifications" on public.specifications for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_pricing" on public.pricing for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_benchmarks" on public.benchmarks for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_benchmark_results" on public.benchmark_results for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_hardware" on public.hardware_configurations for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_efficiency" on public.efficiency_measurements for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_snapshots" on public.historical_snapshots for all using (public.is_admin()) with check (public.is_admin());
create policy "admin_write_update_history" on public.update_history for all using (public.is_admin()) with check (public.is_admin());

-- Strict owner-only isolation for private user data
create policy "users_select_own" on public.users for select using (auth.uid() = id or public.is_admin());
create policy "users_update_own" on public.users for update using (auth.uid() = id) with check (auth.uid() = id and role = (select role from public.users where id = auth.uid()));

create policy "saved_models_own" on public.saved_models for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "saved_comparisons_select" on public.saved_comparisons for select using (auth.uid() = user_id or is_public = true);
create policy "saved_comparisons_write" on public.saved_comparisons for insert with check (auth.uid() = user_id);
create policy "saved_comparisons_update" on public.saved_comparisons for update using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "saved_comparisons_delete" on public.saved_comparisons for delete using (auth.uid() = user_id);

create policy "watchlists_own" on public.watchlists for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "notifications_own" on public.notifications for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "recently_viewed_own" on public.recently_viewed for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ============================================================================
-- EXPLICIT LEAST-PRIVILEGE GRANTS (Required on Supabase 2025-2026 projects;
-- RLS policies above continue enforcing strict row-level isolation)
-- ============================================================================
grant usage on schema public to anon, authenticated, service_role;

grant select on public.developers, public.providers, public.data_sources,
    public.models, public.model_versions, public.specifications, public.pricing,
    public.benchmarks, public.benchmark_results, public.hardware_configurations,
    public.efficiency_measurements, public.historical_snapshots, public.update_history
    to anon;

grant select, insert, update, delete on public.developers, public.providers,
    public.data_sources, public.models, public.model_versions, public.specifications,
    public.pricing, public.benchmarks, public.benchmark_results,
    public.hardware_configurations, public.efficiency_measurements,
    public.historical_snapshots, public.update_history
    to authenticated;

grant select, update on public.users to authenticated;
grant select, insert, update, delete on public.saved_models, public.saved_comparisons,
    public.watchlists, public.notifications, public.recently_viewed
    to authenticated;

grant all on all tables in schema public to service_role;
grant usage, select on all sequences in schema public to authenticated, service_role;
grant execute on function public.is_admin() to anon, authenticated, service_role;
