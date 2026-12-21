/*
 * ModelScope Core API & Data Service
 * Seamless 3-tier zero-cost architecture:
 *   1. Direct Browser -> Supabase Auth & PostgreSQL (RLS) when SUPABASE_URL & SUPABASE_ANON_KEY are set
 *   2. Live Local Python Backend API (/api/...) when running standalone_server.py or FastAPI
 *   3. Static JSON snapshot (frontend/data/catalog.json) on Cloudflare Pages Free
 *
 * Security:
 *   - Refuses service_role / secret keys in browser config.
 *   - All Supabase writes rely strictly on Row Level Security (RLS).
 *   - Missing scores & electricity costs remain N/A (never coerced to 0).
 */
(function () {
  const TOKEN_KEY = "modelscope_token";
  const USER_KEY = "modelscope_user";
  const COMPARE_KEY = "modelscope_compare_ids";
  const THEME_KEY = "modelscope_theme";
  const SUPABASE_CDN = "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.49.4/dist/umd/supabase.min.js";

  const VARIANT_SUFFIX_RE = /:(batch|tee)$/i;
  const QUANT_BPP = { FP16: 2.0, BF16: 2.0, FP8: 1.0, Q8_0: 1.08, Q6_K: 0.82, Q5_K_M: 0.7, Q4_K_M: 0.58, Q3_K_M: 0.48, Q2_K: 0.38 };
  const REFERENCE_GPUS = [
    { slug: "rtx-4060-8gb", name: "8 GB GPU (RTX 4060)", vram_gb: 8 },
    { slug: "rtx-4060ti-16gb", name: "16 GB GPU (RTX 4060 Ti / T4)", vram_gb: 16 },
    { slug: "rtx-4090-24gb", name: "24 GB GPU (RTX 3090 / 4090)", vram_gb: 24 },
    { slug: "dual-t4-32gb", name: "2× T4 32 GB (Kaggle Free)", vram_gb: 32 },
    { slug: "a6000-48gb", name: "48 GB GPU (L40S / A6000)", vram_gb: 48 },
    { slug: "a100-80gb", name: "80 GB GPU (A100 / H100)", vram_gb: 80 },
  ];

  let _catalogCache = null;
  let _sbClient = null;
  let _sbInitPromise = null;
  let _sbError = null;
  let _authSubscribed = false;

  function cfg() {
    return window.MODELSCOPE_CONFIG || {};
  }

  function isSubPage() {
    return window.location.pathname.includes("/pages/");
  }

  function rootPrefix() {
    return isSubPage() ? ".." : ".";
  }

  function isUnsafeKey(key) {
    const k = String(key || "").trim();
    if (!k) return false;
    if (k.startsWith("sb_secret_")) return true;
    // Detect JWT with service_role claim without verifying signature
    const parts = k.split(".");
    if (parts.length === 3) {
      try {
        const payload = JSON.parse(atob(parts[1].replace(/-/g, "+").replace(/_/g, "/")));
        if (payload && String(payload.role || "").toLowerCase() === "service_role") return true;
      } catch {
        // Not a base64 JWT payload; ignore
      }
    }
    return false;
  }

  function isSupabaseConfigured() {
    const c = cfg();
    return Boolean(c.SUPABASE_URL && c.SUPABASE_ANON_KEY && String(c.SUPABASE_URL).startsWith("http"));
  }

  function getMode() {
    if (isSupabaseConfigured()) return "supabase";
    if (cfg().API_BASE || window.location.protocol.startsWith("http")) return "local-or-static";
    return "static";
  }

  function formatPrice(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "N/A";
    const n = Number(val);
    if (n === 0) return "$0.00";
    if (n < 0.01) return "$" + n.toFixed(4);
    if (n < 1) return "$" + n.toFixed(3);
    return "$" + n.toFixed(2);
  }

  function formatContext(ctx) {
    if (!ctx) return "N/A";
    const n = Number(ctx);
    if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 === 0 ? 0 : 1) + "M";
    if (n >= 1000) return Math.round(n / 1000) + "K";
    return String(n);
  }

  function formatScore(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "N/A";
    return Number(val).toFixed(1) + "%";
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function estimateVramLocal(totalParamsB, quant = "Q4_K_M", contextTokens = 8192) {
    const p = Number(totalParamsB);
    if (!p || p <= 0) return null;
    const q = String(quant || "Q4_K_M").toUpperCase();
    const bpp = QUANT_BPP[q] || QUANT_BPP.Q4_K_M;
    const weightsGb = p * bpp;
    const kvFactor = Math.max(0.08, Math.pow(p / 7.0, 0.55));
    const kvCacheGb = (Number(contextTokens || 8192) / 4096.0) * 0.48 * kvFactor;
    const overheadGb = 1.2;
    const totalVramGb = Math.round((weightsGb + kvCacheGb + overheadGb) * 100) / 100;
    return {
      total_params_b: p,
      quantization: q,
      context_tokens: Number(contextTokens || 8192),
      weights_gb: Math.round(weightsGb * 100) / 100,
      kv_cache_gb: Math.round(kvCacheGb * 100) / 100,
      overhead_gb: overheadGb,
      estimated_vram_gb: totalVramGb,
      estimated_download_gb: Math.round(weightsGb * 1.03 * 100) / 100,
      recommended_system_ram_gb: Math.round(Math.max(16.0, totalVramGb * 1.25) * 10) / 10,
      electricity_cost_usd: null,
      electricity_note: "N/A — electricity cost is only displayed when physically measured.",
      is_estimate: true,
      gpu_fit: REFERENCE_GPUS.map((g) => ({
        slug: g.slug,
        name: g.name,
        vram_gb: g.vram_gb,
        fits: totalVramGb <= g.vram_gb,
        headroom_gb: Math.round((g.vram_gb - totalVramGb) * 100) / 100,
      })),
    };
  }

  function loadScriptOnce(src) {
    return new Promise((resolve, reject) => {
      const existing = document.querySelector(`script[src="${src}"]`);
      if (existing) {
        if (window.supabase?.createClient) return resolve();
        existing.addEventListener("load", () => resolve(), { once: true });
        existing.addEventListener("error", () => reject(new Error("Failed to load Supabase SDK.")), { once: true });
        return;
      }
      const s = document.createElement("script");
      s.src = src;
      s.async = true;
      s.crossOrigin = "anonymous";
      s.onload = () => resolve();
      s.onerror = () => reject(new Error("Failed to load @supabase/supabase-js from CDN."));
      document.head.appendChild(s);
    });
  }

  function mapSupabaseUser(authUser, profile) {
    if (!authUser) return null;
    return {
      id: authUser.id,
      email: authUser.email || profile?.email || "",
      display_name: profile?.display_name || authUser.user_metadata?.display_name || (authUser.email || "").split("@")[0],
      role: profile?.role || "user",
      theme_preference: profile?.theme_preference || "dark",
    };
  }

  async function syncSupabaseProfile(sb, session) {
    if (!session?.user) {
      clearSession();
      return null;
    }
    let profile = null;
    try {
      const { data } = await sb
        .from("users")
        .select("id, email, display_name, role, theme_preference")
        .eq("id", session.user.id)
        .maybeSingle();
      profile = data || null;
    } catch {
      profile = null;
    }
    const mapped = mapSupabaseUser(session.user, profile);
    setSession(mapped, session.access_token);
    return mapped;
  }

  async function getSupabaseClient() {
    if (!isSupabaseConfigured()) return null;
    if (_sbClient) return _sbClient;
    if (_sbInitPromise) return _sbInitPromise;

    _sbInitPromise = (async () => {
      const c = cfg();
      if (isUnsafeKey(c.SUPABASE_ANON_KEY)) {
        _sbError = "Security stop: service_role / secret key detected in frontend config.js. Use the public anon key only.";
        throw new Error(_sbError);
      }
      if (!window.supabase?.createClient) {
        await loadScriptOnce(SUPABASE_CDN);
      }
      _sbClient = window.supabase.createClient(String(c.SUPABASE_URL).replace(/\/+$/, ""), String(c.SUPABASE_ANON_KEY).trim(), {
        auth: {
          persistSession: true,
          autoRefreshToken: true,
          detectSessionInUrl: true,
        },
      });
      if (!_authSubscribed) {
        _authSubscribed = true;
        _sbClient.auth.onAuthStateChange((_event, session) => {
          if (!session) {
            clearSession();
          } else {
            // Defer profile fetch to avoid blocking auth callback
            setTimeout(() => { syncSupabaseProfile(_sbClient, session).catch(() => {}); }, 0);
          }
        });
      }
      const { data } = await _sbClient.auth.getSession();
      if (data?.session) {
        await syncSupabaseProfile(_sbClient, data.session);
      }
      return _sbClient;
    })();

    try {
      return await _sbInitPromise;
    } catch (err) {
      _sbInitPromise = null;
      throw err;
    }
  }

  async function ready() {
    if (isSupabaseConfigured()) {
      try {
        await getSupabaseClient();
      } catch (err) {
        if (_sbError) showToast(_sbError, true);
      }
    }
    return getUser();
  }

  async function loadCatalogFallback() {
    if (_catalogCache) return _catalogCache;
    const url = cfg().CATALOG_FALLBACK_URL || `${rootPrefix()}/data/catalog.json`;
    const res = await fetch(url);
    if (!res.ok) throw new Error("Could not load catalog snapshot");
    _catalogCache = await res.json();
    return _catalogCache;
  }

  function enrichModelFromCatalog(cat, model) {
    if (!model) return null;
    const copy = { ...model };
    const benchRows = [];
    const lbs = cat.leaderboards || {};
    Object.keys(lbs).forEach((bid) => {
      const lb = lbs[bid];
      const bname = lb?.benchmark?.name || bid;
      (lb?.results || []).forEach((r) => {
        if (r.model_id === copy.id) {
          benchRows.push({ ...r, benchmark_id: bid, benchmark_name: bname });
        }
      });
    });
    benchRows.sort((a, b) => Number(b.score ?? -1) - Number(a.score ?? -1));
    copy.benchmark_results = benchRows;
    if (copy.total_params_b && Number(copy.total_params_b) > 0) {
      copy.vram_estimates = {
        FP16: estimateVramLocal(copy.total_params_b, "FP16", 8192),
        Q8_0: estimateVramLocal(copy.total_params_b, "Q8_0", 8192),
        Q4_K_M: estimateVramLocal(copy.total_params_b, "Q4_K_M", 8192),
      };
    }
    return copy;
  }

  function buildComparisonSections(models) {
    if (!models || models.length < 2) return [];
    const bestMin = (vals) => {
      const nums = vals.map((v) => (v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v)));
      const present = nums.filter((n) => n !== null);
      if (!present.length) return null;
      const minVal = Math.min(...present);
      return nums.findIndex((n) => n === minVal);
    };
    const bestMax = (vals) => {
      const nums = vals.map((v) => (v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v)));
      const present = nums.filter((n) => n !== null);
      if (!present.length) return null;
      const maxVal = Math.max(...present);
      return nums.findIndex((n) => n === maxVal);
    };
    return [
      {
        title: "Overview & Licensing",
        rows: [
          { label: "Developer", provenance: "Registry", values: models.map((m) => m.developer_slug), best_index: null },
          { label: "Model Type", provenance: "Registry", values: models.map((m) => m.model_type === "open_weight" ? "Open-Weight" : "Proprietary"), best_index: null },
          { label: "License", provenance: "HF / OpenRouter", values: models.map((m) => m.license_name || "N/A"), best_index: null },
          { label: "Release Date", provenance: "Registry", values: models.map((m) => m.release_date || null), best_index: null },
          { label: "Weights Downloadable", provenance: "Registry", values: models.map((m) => (m.weights_available ? "Yes" : "No (Cloud API)")), best_index: null },
          { label: "GGUF Available", provenance: "Hugging Face", values: models.map((m) => (m.gguf_available ? "Yes" : "No")), best_index: null },
        ],
      },
      {
        title: "Specifications",
        rows: [
          { label: "Context Window", provenance: "OpenRouter / HF", values: models.map((m) => (m.context_window ? formatContext(m.context_window) : null)), best_index: bestMax(models.map((m) => m.context_window)) },
          { label: "Total Params", provenance: "OpenRouter / HF", values: models.map((m) => (m.total_params_b ? `${m.total_params_b}B` : null)), best_index: null },
          { label: "Max Output Tokens", provenance: "OpenRouter", values: models.map((m) => (m.max_output_tokens ? m.max_output_tokens.toLocaleString() : null)), best_index: bestMax(models.map((m) => m.max_output_tokens)) },
          { label: "Input Modalities", provenance: "OpenRouter", values: models.map((m) => (m.input_modalities || ["text"]).join(", ")), best_index: null },
          { label: "Tool Calling", provenance: "OpenRouter", values: models.map((m) => (m.tool_calling === true ? "Yes" : m.tool_calling === false ? "No" : null)), best_index: null },
          { label: "Reasoning Mode", provenance: "OpenRouter", values: models.map((m) => (m.reasoning_mode === true ? "Yes" : m.reasoning_mode === false ? "No" : null)), best_index: null },
        ],
      },
      {
        title: "Cloud API Pricing ($ / 1M tokens)",
        rows: [
          { label: "Input $/1M", provenance: "OpenRouter API", values: models.map((m) => (m.input_price_per_1m != null ? formatPrice(m.input_price_per_1m) : null)), best_index: bestMin(models.map((m) => m.input_price_per_1m)) },
          { label: "Output $/1M", provenance: "OpenRouter API", values: models.map((m) => (m.output_price_per_1m != null ? formatPrice(m.output_price_per_1m) : null)), best_index: bestMin(models.map((m) => m.output_price_per_1m)) },
          { label: "Blended (3:1) $/1M", provenance: "Computed", values: models.map((m) => (m.blended_price_per_1m != null ? formatPrice(m.blended_price_per_1m) : null)), best_index: bestMin(models.map((m) => m.blended_price_per_1m)) },
          { label: "Free API Tier", provenance: "OpenRouter API", values: models.map((m) => (m.is_free_tier ? "Yes ($0)" : "No")), best_index: null },
        ],
      },
      {
        title: "Verified Public Benchmarks",
        rows: [
          { label: "SWE-bench Verified", provenance: "SWE-bench", values: models.map((m) => (m.best_swebench_verified != null ? formatScore(m.best_swebench_verified) : null)), best_index: bestMax(models.map((m) => m.best_swebench_verified)) },
          { label: "SWE-bench Lite", provenance: "SWE-bench", values: models.map((m) => (m.benchmarks?.["swe-bench-lite"] != null ? formatScore(m.benchmarks["swe-bench-lite"]) : null)), best_index: bestMax(models.map((m) => m.benchmarks?.["swe-bench-lite"])) },
          { label: "SWE-bench Multilingual", provenance: "SWE-bench", values: models.map((m) => (m.benchmarks?.["swe-bench-multilingual"] != null ? formatScore(m.benchmarks["swe-bench-multilingual"]) : null)), best_index: bestMax(models.map((m) => m.benchmarks?.["swe-bench-multilingual"])) },
        ],
      },
    ];
  }

  async function requireSupabaseUser() {
    const sb = await getSupabaseClient();
    const { data, error } = await sb.auth.getSession();
    if (error || !data?.session?.user) {
      clearSession();
      const e = new Error("Authentication required. Please sign in.");
      e.status = 401;
      throw e;
    }
    return { sb, session: data.session, user: await syncSupabaseProfile(sb, data.session) };
  }

  async function supabaseGet(path) {
    const u = new URL(path, "http://local");
    const p = u.pathname;

    if (p === "/api/user/workspace") {
      const { sb, user } = await requireSupabaseUser();
      const cat = await loadCatalogFallback().catch(() => ({ models: [] }));
      const modelById = new Map((cat.models || []).map((m) => [m.id, m]));

      const [savedRes, cmpRes, watchRes, notifRes, recentRes] = await Promise.all([
        sb.from("saved_models").select("model_id, is_favourite, notes, created_at").eq("user_id", user.id).order("created_at", { ascending: false }),
        sb.from("saved_comparisons").select("id, title, model_ids, last_viewed_at, created_at").eq("user_id", user.id).order("last_viewed_at", { ascending: false }),
        sb.from("watchlists").select("id, model_id, alert_on_price_change, alert_on_benchmark, alert_on_release, target_input_price_per_1m, created_at").eq("user_id", user.id).order("created_at", { ascending: false }),
        sb.from("notifications").select("id, model_id, notification_type, title, message, is_read, created_at").eq("user_id", user.id).order("created_at", { ascending: false }).limit(30),
        sb.from("recently_viewed").select("model_id, viewed_at").eq("user_id", user.id).order("viewed_at", { ascending: false }).limit(12),
      ]);

      const err = savedRes.error || cmpRes.error || watchRes.error || notifRes.error || recentRes.error;
      if (err) throw new Error(err.message);

      const saved = (savedRes.data || []).map((sm) => {
        const m = modelById.get(sm.model_id) || {};
        return {
          ...sm,
          name: m.name || sm.model_id,
          developer_slug: m.developer_slug || "unknown",
          model_type: m.model_type || "proprietary",
          context_window: m.context_window ?? null,
          input_price_per_1m: m.input_price_per_1m ?? null,
          output_price_per_1m: m.output_price_per_1m ?? null,
        };
      });
      const comparisons = (cmpRes.data || []).map((c) => ({ ...c, model_ids: Array.isArray(c.model_ids) ? c.model_ids : [] }));
      const watchlists = (watchRes.data || []).map((w) => {
        const m = modelById.get(w.model_id) || {};
        return { ...w, name: m.name || w.model_id, developer_slug: m.developer_slug || "unknown", input_price_per_1m: m.input_price_per_1m ?? null };
      });
      const notifications = notifRes.data || [];
      const recent = (recentRes.data || []).map((r) => {
        const m = modelById.get(r.model_id) || {};
        return { ...r, name: m.name || r.model_id, model_type: m.model_type || "proprietary" };
      });

      return {
        saved_models: saved,
        saved_comparisons: comparisons,
        watchlists,
        notifications,
        recently_viewed: recent,
        counts: {
          saved_models: saved.length,
          favourites: saved.filter((s) => s.is_favourite).length,
          saved_comparisons: comparisons.length,
          watchlists: watchlists.length,
          unread_notifications: notifications.filter((n) => !n.is_read).length,
        },
      };
    }

    if (p === "/api/admin/overview") {
      const { sb, user } = await requireSupabaseUser();
      if (user.role !== "admin") {
        const e = new Error("Administrator role required.");
        e.status = 403;
        throw e;
      }
      const cat = await loadCatalogFallback().catch(() => ({ models: [], summary: { sources: [], recent_updates: [], quota: { overall_status: "safe", safe_stop_threshold_pct: 85, metrics: [] } } }));
      const [srcRes, histRes, pendRes, totalRes] = await Promise.all([
        sb.from("data_sources").select("*").order("slug"),
        sb.from("update_history").select("*").order("started_at", { ascending: false }).limit(30),
        sb.from("models").select("id, name, developer_slug, model_type, review_status, created_at").eq("review_status", "pending").order("created_at", { ascending: false }),
        sb.from("models").select("id", { count: "exact", head: true }),
      ]);

      const models = cat.models || [];
      const totalModels = totalRes.count || models.length;
      const missingDesc = models.filter((m) => !m.description).length;
      const missingCtx = models.filter((m) => !m.context_window).length;
      const noBench = models.filter((m) => m.best_swebench_verified == null && (!m.benchmarks || Object.keys(m.benchmarks).length === 0)).length;
      const denom = Math.max(1, models.length);
      const qualityScore = Math.round((100 - Math.min(40, ((missingDesc * 0.5 + missingCtx) / denom) * 100)) * 10) / 10;

      const sources = (srcRes.data && srcRes.data.length) ? srcRes.data : (cat.summary?.sources || []);
      const history = (histRes.data && histRes.data.length) ? histRes.data : (cat.summary?.recent_updates || []);
      const pending = pendRes.data || [];
      const failures = history.filter((h) => h.status === "failed");

      return {
        kpis: {
          total_models: totalModels,
          pending_reviews: pending.length,
          active_sources: sources.filter((s) => s.status === "healthy" || s.status === "degraded").length,
          total_sources: sources.length,
          failed_runs: failures.length,
          data_quality_score: qualityScore,
        },
        pending_models: pending,
        sources,
        update_history: history,
        failures,
        quality_issues: [
          { issue: "Models missing description", count: missingDesc, severity: "low" },
          { issue: "Models missing context window", count: missingCtx, severity: "medium" },
          { issue: "Models without public SWE-bench score (shown as N/A)", count: noBench, severity: "info" },
        ],
        quota: cat.summary?.quota || { overall_status: "safe", safe_stop_threshold_pct: 85, metrics: [] },
        cloud_mode: true,
      };
    }

    // Optional Supabase public catalog reads (off by default to save egress & stay ultra-fast)
    if (cfg().USE_SUPABASE_CATALOG && p === "/api/models") {
      try {
        const sb = await getSupabaseClient();
        let query = sb
          .from("models")
          .select("id, canonical_slug, name, developer_slug, hugging_face_id, description, model_type, license_name, weights_available, api_available, local_deploy_support, gguf_available, release_date, official_url, review_status, popularity_downloads, popularity_likes, specifications(context_window, total_params_b, active_params_b, max_output_tokens, input_modalities, output_modalities, tool_calling, structured_output, reasoning_mode), pricing(input_price_per_1m, output_price_per_1m, is_free_tier, is_latest)")
          .eq("review_status", "approved");
        const mt = u.searchParams.get("model_type") || "";
        if (mt === "open_weight" || mt === "proprietary") query = query.eq("model_type", mt);
        const { data, error } = await query.order("release_date", { ascending: false, nullsFirst: false }).limit(600);
        if (!error && Array.isArray(data) && data.length > 0) {
          const flat = data.map((row) => {
            const sp = Array.isArray(row.specifications) ? (row.specifications[0] || {}) : (row.specifications || {});
            const prs = Array.isArray(row.pricing) ? row.pricing : (row.pricing ? [row.pricing] : []);
            const pr = prs.find((x) => x.is_latest) || prs[0] || {};
            const inP = pr.input_price_per_1m != null ? Number(pr.input_price_per_1m) : null;
            const outP = pr.output_price_per_1m != null ? Number(pr.output_price_per_1m) : null;
            return {
              ...row,
              context_window: sp.context_window ?? null,
              total_params_b: sp.total_params_b != null ? Number(sp.total_params_b) : null,
              active_params_b: sp.active_params_b != null ? Number(sp.active_params_b) : null,
              max_output_tokens: sp.max_output_tokens ?? null,
              input_modalities: sp.input_modalities || ["text"],
              output_modalities: sp.output_modalities || ["text"],
              tool_calling: sp.tool_calling ?? null,
              structured_output: sp.structured_output ?? null,
              reasoning_mode: sp.reasoning_mode ?? null,
              input_price_per_1m: inP,
              output_price_per_1m: outP,
              blended_price_per_1m: inP != null && outP != null ? (3 * inP + outP) / 4 : null,
              is_free_tier: Boolean(pr.is_free_tier),
              benchmarks: {},
              best_swebench_verified: null,
            };
          });
          return filterModelsList(flat, u.searchParams);
        }
      } catch {
        // Fall through cleanly to static catalog.json
      }
    }

    return fallbackRoute(path);
  }

  async function supabasePost(path, body) {
    const payload = body || {};

    if (path === "/api/auth/login") {
      const sb = await getSupabaseClient();
      const { data, error } = await sb.auth.signInWithPassword({
        email: String(payload.email || "").trim().toLowerCase(),
        password: String(payload.password || ""),
      });
      if (error) throw new Error(error.message || "Invalid email or password.");
      const user = await syncSupabaseProfile(sb, data.session);
      return { user, token: data.session.access_token };
    }

    if (path === "/api/auth/register") {
      const sb = await getSupabaseClient();
      const email = String(payload.email || "").trim().toLowerCase();
      const password = String(payload.password || "");
      const displayName = String(payload.display_name || "").trim();
      const { data, error } = await sb.auth.signUp({
        email,
        password,
        options: { data: { display_name: displayName || email.split("@")[0] } },
      });
      if (error) throw new Error(error.message || "Registration failed.");
      if (!data.session) {
        return {
          confirmation_required: true,
          message: "Account created! Please check your email inbox to confirm your address before signing in (Supabase built-in limit: 2 emails/hour).",
          user: null,
          token: null,
        };
      }
      const user = await syncSupabaseProfile(sb, data.session);
      return { user, token: data.session.access_token };
    }

    if (path === "/api/auth/forgot-password") {
      const sb = await getSupabaseClient();
      const redirectTo = cfg().PASSWORD_RESET_REDIRECT_URL || `${window.location.origin}${rootPrefix() === ".." ? "/pages/login.html" : "/pages/login.html"}`;
      const { error } = await sb.auth.resetPasswordForEmail(String(payload.email || "").trim().toLowerCase(), { redirectTo });
      if (error) throw new Error(error.message || "Could not send password reset email.");
      return { message: "If an account exists for that email, a password reset link has been sent (subject to Supabase's 2 emails/hr built-in limit)." };
    }

    if (path === "/api/auth/reset-password") {
      const sb = await getSupabaseClient();
      const { error } = await sb.auth.updateUser({ password: String(payload.new_password || "") });
      if (error) throw new Error(error.message || "Password update failed.");
      return { message: "Password updated successfully." };
    }

    if (path === "/api/user/saved-models") {
      const { sb, user } = await requireSupabaseUser();
      const modelId = String(payload.model_id || "").trim();
      if (!modelId) throw new Error("Missing model_id.");
      const { error } = await sb.from("saved_models").upsert(
        { user_id: user.id, model_id: modelId, is_favourite: Boolean(payload.is_favourite) },
        { onConflict: "user_id,model_id" }
      );
      if (error) {
        if (error.code === "23503") throw new Error("This model has not been synced into your Supabase catalog table yet. Run the sync workflow or seed.sql.");
        throw new Error(error.message);
      }
      return { saved: true, model_id: modelId, is_favourite: Boolean(payload.is_favourite) };
    }

    if (path === "/api/user/comparisons") {
      const { sb, user } = await requireSupabaseUser();
      const clean = (payload.model_ids || []).map((x) => String(x).trim()).filter(Boolean).slice(0, 5);
      if (clean.length < 2) throw new Error("Comparison requires 2 to 5 models.");
      const title = String(payload.title || "Untitled Comparison").trim() || "Untitled Comparison";
      const { data, error } = await sb.from("saved_comparisons").insert({ user_id: user.id, title, model_ids: clean }).select("id, title, model_ids").single();
      if (error) throw new Error(error.message);
      return data;
    }

    if (path === "/api/user/watchlist") {
      const { sb, user } = await requireSupabaseUser();
      const modelId = String(payload.model_id || "").trim();
      const add = payload.add !== false;
      if (!modelId) throw new Error("Missing model_id.");
      if (add) {
        const { error } = await sb.from("watchlists").upsert({ user_id: user.id, model_id: modelId }, { onConflict: "user_id,model_id" });
        if (error) {
          if (error.code === "23503") throw new Error("This model has not been synced into your Supabase catalog table yet. Run the sync workflow or seed.sql.");
          throw new Error(error.message);
        }
      } else {
        const { error } = await sb.from("watchlists").delete().eq("user_id", user.id).eq("model_id", modelId);
        if (error) throw new Error(error.message);
      }
      return { watching: add, model_id: modelId };
    }

    if (path === "/api/user/notifications/read") {
      const { sb, user } = await requireSupabaseUser();
      const { error } = await sb.from("notifications").update({ is_read: true }).eq("user_id", user.id).eq("is_read", false);
      if (error) throw new Error(error.message);
      return { ok: true };
    }

    if (path === "/api/admin/review") {
      const { sb, user } = await requireSupabaseUser();
      if (user.role !== "admin") throw new Error("Administrator role required.");
      const modelId = String(payload.model_id || "").trim();
      const status = String(payload.status || "approved");
      if (!["approved", "pending", "rejected"].includes(status)) throw new Error("Invalid review status.");
      const { error } = await sb.from("models").update({ review_status: status, updated_at: new Date().toISOString() }).eq("id", modelId);
      if (error) throw new Error(error.message);
      return { id: modelId, review_status: status };
    }

    if (path === "/api/admin/trigger") {
      const { sb, user } = await requireSupabaseUser();
      if (user.role !== "admin") throw new Error("Administrator role required.");
      const cat = await loadCatalogFallback().catch(() => ({ models: [] }));
      const models = cat.models || [];
      const missingDesc = models.filter((m) => !m.description).length;
      const missingCtx = models.filter((m) => !m.context_window).length;
      const qualityScore = Math.round((100 - Math.min(40, ((missingDesc * 0.5 + missingCtx) / Math.max(1, models.length)) * 100)) * 10) / 10;
      await sb.from("update_history").insert({
        job_name: String(payload.job_name || "data_quality_check"),
        source_slug: "browser-admin",
        status: "success",
        models_added: 0,
        models_updated: 0,
        benchmarks_added: 0,
        duplicates_skipped: 0,
        duration_ms: 0,
      }).then(() => {}, () => {});
      return {
        status: "success",
        quality_score: qualityScore,
        message: "Live audit completed. Automated catalog collectors run on schedule via GitHub Actions.",
      };
    }

    throw new Error(`Unsupported cloud action: ${path}`);
  }

  async function supabaseDelete(path) {
    const { sb, user } = await requireSupabaseUser();
    if (path.startsWith("/api/user/saved-models/")) {
      const modelId = decodeURIComponent(path.slice("/api/user/saved-models/".length));
      const { error } = await sb.from("saved_models").delete().eq("user_id", user.id).eq("model_id", modelId);
      if (error) throw new Error(error.message);
      return true;
    }
    if (path.startsWith("/api/user/comparisons/")) {
      const cid = decodeURIComponent(path.slice("/api/user/comparisons/".length));
      const { error } = await sb.from("saved_comparisons").delete().eq("user_id", user.id).eq("id", cid);
      if (error) throw new Error(error.message);
      return true;
    }
    if (path.startsWith("/api/user/watchlist/")) {
      const modelId = decodeURIComponent(path.slice("/api/user/watchlist/".length));
      const { error } = await sb.from("watchlists").delete().eq("user_id", user.id).eq("model_id", modelId);
      if (error) throw new Error(error.message);
      return true;
    }
    throw new Error("Delete endpoint not supported.");
  }

  function filterModelsList(sourceModels, searchParams) {
    let list = [...sourceModels];
    const q = (searchParams.get("q") || "").toLowerCase();
    const mt = searchParams.get("model_type") || "";
    const dev = (searchParams.get("developer") || "").toLowerCase();
    const minCtx = Number(searchParams.get("min_context") || 0);
    const gguf = searchParams.get("gguf_only") === "true";
    const free = searchParams.get("free_only") === "true";
    const hideVariants = searchParams.get("hide_variants") === "true";
    const mod = (searchParams.get("modality") || "").toLowerCase();
    const sort = searchParams.get("sort") || "newest";
    if (q) {
      const norm = (s) => String(s || "").toLowerCase().replace(/[-_]/g, " ");
      const tokens = norm(q).split(/\s+/).filter(Boolean);
      list = list.filter((m) => {
        const hay = `${norm(m.name)} ${norm(m.id)} ${norm(m.developer_slug)}`;
        return tokens.every((t) => hay.includes(t));
      });
    }
    if (mt) list = list.filter((m) => m.model_type === mt);
    if (dev) list = list.filter((m) => String(m.developer_slug || "").toLowerCase() === dev);
    if (minCtx > 0) list = list.filter((m) => (m.context_window || 0) >= minCtx);
    if (gguf) list = list.filter((m) => m.gguf_available);
    if (free) list = list.filter((m) => m.is_free_tier);
    if (hideVariants) list = list.filter((m) => !VARIANT_SUFFIX_RE.test(String(m.id || "")));
    if (mod) list = list.filter((m) => (m.input_modalities || []).includes(mod));
    if (sort === "price_asc") list.sort((a, b) => (a.input_price_per_1m ?? 1e9) - (b.input_price_per_1m ?? 1e9));
    else if (sort === "context_desc") list.sort((a, b) => (b.context_window || 0) - (a.context_window || 0));
    else if (sort === "popular") list.sort((a, b) => (b.popularity_downloads || 0) - (a.popularity_downloads || 0));
    else if (sort === "name_asc") list.sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
    else list.sort((a, b) => String(b.release_date || "").localeCompare(String(a.release_date || "")) || String(a.name || "").localeCompare(String(b.name || "")));
    const page = Math.max(1, Number(searchParams.get("page") || 1));
    const size = Math.min(500, Math.max(1, Number(searchParams.get("page_size") || 25)));
    return { total: list.length, page, page_size: size, items: list.slice((page - 1) * size, page * size) };
  }

  async function apiGet(path) {
    if (isSupabaseConfigured()) {
      return supabaseGet(path);
    }
    const base = cfg().API_BASE || "";
    const token = localStorage.getItem(TOKEN_KEY);
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    try {
      const res = await fetch(`${base}${path}`, { headers });
      if (res.ok) return await res.json();
      if (res.status === 401 || res.status === 403) {
        const err = await res.json().catch(() => ({ detail: "Unauthorized" }));
        const e = new Error(err.detail || "Unauthorized");
        e.status = res.status;
        throw e;
      }
    } catch (err) {
      if (err && (err.status === 401 || err.status === 403)) throw err;
      // Fall through to static snapshot for public read routes
    }
    return fallbackRoute(path);
  }

  async function fallbackRoute(path) {
    const cat = await loadCatalogFallback();
    const u = new URL(path, "http://local");
    const p = u.pathname;
    if (p === "/api/analytics/dashboard") return cat.summary;
    if (p === "/api/pricing") return cat.pricing;
    if (p === "/api/benchmarks") return { items: cat.benchmarks };
    if (p === "/api/leaderboards") {
      const bid = u.searchParams.get("benchmark") || "swe-bench-verified";
      const lb = cat.leaderboards[bid] || { benchmark: null, total: 0, results: [] };
      const prov = (u.searchParams.get("provenance") || "").toLowerCase();
      const q = (u.searchParams.get("q") || "").toLowerCase().trim();
      const mt = (u.searchParams.get("model_type") || "").toLowerCase();
      let results = [...(lb.results || [])];
      if (prov) results = results.filter((r) => String(r.provenance || "").toLowerCase() === prov);
      if (mt === "open_weight") results = results.filter((r) => Boolean(r.is_open_weight));
      if (mt === "proprietary") results = results.filter((r) => !r.is_open_weight);
      if (q) results = results.filter((r) => `${r.model_name_raw || ""} ${r.model_org || ""} ${r.agent_harness || ""}`.toLowerCase().includes(q));
      return { benchmark: lb.benchmark, total: results.length, results };
    }
    if (p === "/api/efficiency") {
      const paramsB = Number(u.searchParams.get("params_b") || 32);
      const quant = u.searchParams.get("quant") || "Q4_K_M";
      const ctx = Number(u.searchParams.get("context") || 8192);
      return { estimate: estimateVramLocal(paramsB, quant, ctx) };
    }
    if (p === "/api/models") {
      return filterModelsList(cat.models || [], u.searchParams);
    }
    if (p.startsWith("/api/models/")) {
      const id = decodeURIComponent(p.slice("/api/models/".length));
      const found = (cat.models || []).find((m) => m.id === id) || null;
      return enrichModelFromCatalog(cat, found);
    }
    if (p === "/api/compare") {
      const ids = (u.searchParams.get("ids") || "").split(",").filter(Boolean);
      const found = ids.map((id) => (cat.models || []).find((m) => m.id === id)).filter(Boolean);
      return { model_count: found.length, models: found, sections: buildComparisonSections(found) };
    }
    throw new Error("Sign in or connect Supabase in config.js to use this feature.");
  }

  async function apiPost(path, body) {
    if (isSupabaseConfigured()) {
      return supabasePost(path, body);
    }
    const base = cfg().API_BASE || "";
    const token = localStorage.getItem(TOKEN_KEY);
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    let res;
    try {
      res = await fetch(`${base}${path}`, { method: "POST", headers, body: JSON.stringify(body || {}) });
    } catch {
      throw new Error("Backend API is offline. Run standalone_server.py locally or configure SUPABASE_URL & SUPABASE_ANON_KEY in frontend/js/config.js.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    return data;
  }

  async function apiDelete(path) {
    if (isSupabaseConfigured()) {
      return supabaseDelete(path);
    }
    const base = cfg().API_BASE || "";
    const token = localStorage.getItem(TOKEN_KEY);
    const res = await fetch(`${base}${path}`, { method: "DELETE", headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.detail || "Delete failed");
    }
    return true;
  }

  function getUser() {
    try { return JSON.parse(localStorage.getItem(USER_KEY) || "null"); } catch { return null; }
  }
  function setSession(user, token) {
    if (user) localStorage.setItem(USER_KEY, JSON.stringify(user));
    if (token) localStorage.setItem(TOKEN_KEY, token);
  }
  function clearSession() {
    localStorage.removeItem(USER_KEY);
    localStorage.removeItem(TOKEN_KEY);
  }
  async function logout() {
    if (_sbClient) {
      try { await _sbClient.auth.signOut(); } catch { /* ignore */ }
    }
    clearSession();
  }

  function getCompareList() {
    try { return JSON.parse(localStorage.getItem(COMPARE_KEY) || "[]"); } catch { return []; }
  }
  function toggleCompare(modelId) {
    let list = getCompareList();
    if (list.includes(modelId)) {
      list = list.filter((x) => x !== modelId);
    } else {
      if (list.length >= 5) {
        showToast("Compare supports up to 5 models at a time.");
        return list;
      }
      list.push(modelId);
    }
    localStorage.setItem(COMPARE_KEY, JSON.stringify(list));
    updateCompareDock();
    return list;
  }
  function clearCompare() {
    localStorage.setItem(COMPARE_KEY, "[]");
    updateCompareDock();
  }

  function updateCompareDock() {
    const dock = document.getElementById("compare-dock");
    if (!dock) return;
    const list = getCompareList();
    const countEl = dock.querySelector("#compare-dock-count");
    if (countEl) countEl.textContent = `${list.length} model${list.length === 1 ? "" : "s"} selected`;
    dock.classList.toggle("show", list.length > 0);
  }

  function showToast(msg, isError = false) {
    let el = document.getElementById("ms-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "ms-toast";
      el.className = "toast";
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.borderColor = isError ? "rgba(239,68,68,0.5)" : "var(--accent-cyan-border)";
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3600);
  }

  function applyTheme(theme) {
    const t = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", t);
    localStorage.setItem(THEME_KEY, t);
    const btn = document.getElementById("theme-toggle-btn");
    if (btn) btn.textContent = t === "light" ? "🌙" : "☀";
  }

  function renderShell(activeKey) {
    const prefix = rootPrefix();
    const user = getUser();
    const navItems = [
      { key: "dashboard", label: "Dashboard", href: `${prefix}/pages/dashboard.html` },
      { key: "models", label: "Models", href: `${prefix}/pages/models.html` },
      { key: "compare", label: "Compare", href: `${prefix}/pages/compare.html` },
      { key: "benchmarks", label: "Benchmarks", href: `${prefix}/pages/benchmarks.html` },
      { key: "pricing", label: "Pricing", href: `${prefix}/pages/pricing.html` },
      { key: "efficiency", label: "Efficiency", href: `${prefix}/pages/efficiency.html` },
    ];
    if (user?.role === "admin") {
      navItems.push({ key: "admin", label: "Admin", href: `${prefix}/pages/admin.html` });
    }

    const navEl = document.getElementById("site-header");
    if (navEl) {
      navEl.className = "navbar";
      navEl.innerHTML = `
        <div class="container navbar-inner">
          <a class="brand" href="${prefix}/index.html">
            <img src="${prefix}/assets/logo.svg" alt="ModelScope Logo">
            <span>ModelScope</span>
          </a>
          <nav class="nav-links" id="nav-links">
            ${navItems.map((it) => `<a class="nav-link ${it.key === activeKey ? "active" : ""}" href="${it.href}">${it.label}</a>`).join("")}
          </nav>
          <div class="nav-actions">
            <button class="btn btn-icon" id="theme-toggle-btn" title="Toggle Dark/Light Theme" aria-label="Toggle Theme">☀</button>
            ${
              user
                ? `<a class="btn btn-sm" href="${prefix}/pages/account.html">${escapeHtml(user.display_name || user.email.split("@")[0])}</a>
                   <button class="btn btn-ghost btn-sm" id="logout-btn">Logout</button>`
                : `<a class="btn btn-ghost btn-sm" href="${prefix}/pages/login.html">Sign In</a>
                   <a class="btn btn-primary btn-sm" href="${prefix}/pages/register.html">Free Account</a>`
            }
            <button class="mobile-menu-btn" id="mobile-menu-btn" aria-label="Toggle navigation">☰</button>
          </div>
        </div>`;

      document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
        const cur = document.documentElement.getAttribute("data-theme") || "dark";
        applyTheme(cur === "dark" ? "light" : "dark");
      });
      document.getElementById("mobile-menu-btn")?.addEventListener("click", () => {
        document.getElementById("nav-links")?.classList.toggle("open");
      });
      document.getElementById("logout-btn")?.addEventListener("click", async () => {
        await logout();
        window.location.href = `${prefix}/index.html`;
      });
    }

    const footEl = document.getElementById("site-footer");
    if (footEl) {
      footEl.className = "footer";
      footEl.innerHTML = `
        <div class="container footer-inner">
          <div class="flex flex-wrap gap-2" style="align-items:center">
            <span class="badge badge-emerald">Zero-Cost ₹0 Architecture</span>
            <span>ModelScope — Real public data from OpenRouter, Hugging Face &amp; SWE-bench. Missing scores display <strong>N/A</strong> (never 0).</span>
          </div>
          <div class="footer-links">
            <a href="${prefix}/pages/benchmarks.html">Methodology</a>
            <a href="${prefix}/pages/pricing.html">Pricing Notes</a>
            <a href="${prefix}/pages/efficiency.html">VRAM Estimator</a>
            <a href="${prefix}/pages/account.html">My Workspace</a>
          </div>
        </div>`;
    }

    if (!document.getElementById("compare-dock") && activeKey !== "compare") {
      const dock = document.createElement("div");
      dock.id = "compare-dock";
      dock.className = "compare-dock";
      dock.innerHTML = `
        <span id="compare-dock-count" class="text-sm" style="font-weight:600">0 models selected</span>
        <a class="btn btn-primary btn-sm" href="${prefix}/pages/compare.html">Compare Now</a>
        <button class="btn btn-ghost btn-sm" id="compare-dock-clear">Clear</button>`;
      document.body.appendChild(dock);
      dock.querySelector("#compare-dock-clear")?.addEventListener("click", clearCompare);
      updateCompareDock();
    }

    applyTheme(localStorage.getItem(THEME_KEY) || "dark");

    if (isSupabaseConfigured() && !_sbInitPromise && activeKey !== "account" && activeKey !== "admin") {
      const prevUserJson = localStorage.getItem(USER_KEY);
      ready().then(() => {
        if (localStorage.getItem(USER_KEY) !== prevUserJson) renderShell(activeKey);
      }).catch(() => {});
    }
  }

  function renderChartFooter(source, units, updated) {
    return `<div class="chart-footer"><span>Source: ${escapeHtml(source)}</span><span>Units: ${escapeHtml(units)} | Updated: ${escapeHtml(updated)}</span></div>`;
  }

  function drawSimpleBarFallback(container, labels, values, unit = "") {
    const max = Math.max(1, ...values.map((v) => Number(v) || 0));
    container.innerHTML = `<div style="display:flex;flex-direction:column;gap:8px;overflow-y:auto;max-height:230px;padding-right:4px">` +
      labels.map((lbl, i) => {
        const v = Number(values[i]) || 0;
        const w = Math.max(2, (v / max) * 100);
        return `<div style="display:grid;grid-template-columns:130px 1fr 56px;align-items:center;gap:8px;font-size:0.78rem">
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary)">${escapeHtml(lbl)}</span>
          <div class="progress-track"><div class="progress-bar" style="width:${w}%"></div></div>
          <span class="tabular" style="text-align:right;font-weight:600">${v}${escapeHtml(unit)}</span>
        </div>`;
      }).join("") + `</div>`;
  }

  window.ModelScope = {
    apiGet,
    apiPost,
    apiDelete,
    ready,
    getMode,
    isSupabaseConfigured,
    getUser,
    setSession,
    clearSession,
    logout,
    getCompareList,
    toggleCompare,
    clearCompare,
    showToast,
    renderShell,
    renderChartFooter,
    drawSimpleBarFallback,
    formatPrice,
    formatContext,
    formatScore,
    escapeHtml,
    rootPrefix,
    applyTheme,
  };
})();
