/*
 * ModelScope Core API, Search, Analytics & Shell Service (v2)
 * Zero-cost 3-tier architecture:
 *   1. Direct Browser -> Supabase Auth & PostgreSQL (RLS) when SUPABASE_URL & SUPABASE_ANON_KEY are set
 *   2. Live Local Python Backend API (/api/...) when running standalone_server.py or FastAPI
 *   3. Static JSON snapshot (frontend/data/catalog.json) on Cloudflare Pages Free
 *
 * Privacy & Security:
 *   - Refuses service_role / secret keys in browser config.
 *   - Zero analytics tracking, zero stored search history.
 *   - In-flight request deduplication + client-side catalog caching.
 *   - Missing scores & electricity costs remain N/A (never coerced to 0).
 */
(function () {
  const TOKEN_KEY = "modelscope_token";
  const USER_KEY = "modelscope_user";
  const COMPARE_KEY = "modelscope_compare_ids";
  const THEME_KEY = "modelscope_theme";
  const SUPABASE_CDN = "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.49.4/dist/umd/supabase.min.js";
  const SITE_ORIGIN = "https://modelscope.pages.dev";

  const VARIANT_SUFFIX_RE = /:(batch|tee)$/i;
  const QUANT_BPP = {
    FP16: 2.0,
    BF16: 2.0,
    FP8: 1.0,
    INT8: 1.05,
    Q8_0: 1.08,
    Q6_K: 0.82,
    Q5_K_M: 0.7,
    Q4_K_M: 0.58,
    INT4: 0.52,
    Q3_K_M: 0.48,
    Q2_K: 0.38,
  };
  const REFERENCE_GPUS = [
    { slug: "rtx-4060-8gb", name: "RTX 4060 (8 GB)", vram_gb: 8 },
    { slug: "rtx-4060ti-16gb", name: "T4 / RTX 4060 Ti (16 GB)", vram_gb: 16 },
    { slug: "rtx-4090-24gb", name: "RTX 3090 / 4090 (24 GB)", vram_gb: 24 },
    { slug: "dual-t4-32gb", name: "2× T4 (32 GB)", vram_gb: 32 },
    { slug: "a6000-48gb", name: "A6000 / L40S (48 GB)", vram_gb: 48 },
    { slug: "a100-80gb", name: "A100 / H100 (80 GB)", vram_gb: 80 },
  ];

  let _catalogCache = null;
  let _catalogPromise = null;
  const _inflightGets = new Map();
  let _sbClient = null;
  let _sbInitPromise = null;
  let _sbError = null;
  let _authSubscribed = false;
  let _searchActiveIdx = -1;
  let _searchResultsFlat = [];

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
    const parts = k.split(".");
    if (parts.length === 3) {
      try {
        const payload = JSON.parse(atob(parts[1].replace(/-/g, "+").replace(/_/g, "/")));
        if (payload && String(payload.role || "").toLowerCase() === "service_role") return true;
      } catch { /* ignore */ }
    }
    return false;
  }

  function isSupabaseConfigured() {
    const c = cfg();
    return Boolean(c.SUPABASE_URL && c.SUPABASE_ANON_KEY && String(c.SUPABASE_URL).startsWith("http"));
  }

  function formatPrice(val) {
    if (val === null || val === undefined || val === "" || Number.isNaN(Number(val))) return "N/A";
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

  function formatNumber(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "N/A";
    const n = Number(val);
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
    if (n >= 1_000) return (n / 1_000).toFixed(1) + "K";
    return String(n);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeExternalUrl(rawUrl) {
    if (!rawUrl) return null;
    try {
      const parsed = new URL(String(rawUrl).trim());
      if (parsed.protocol === "https:" || parsed.protocol === "http:") return parsed.href;
    } catch { /* invalid URL */ }
    return null;
  }

  /* Fix broken relative OpenRouter API paths like /api/v1/models/.../endpoints */
  function resolveOfficialUrl(model) {
    if (!model) return null;
    const safe = safeExternalUrl(model.official_url);
    if (safe) return safe;
    if (model.source_slug === "openrouter" && model.id) {
      return safeExternalUrl(`https://openrouter.ai/${model.id}`);
    }
    if (model.hugging_face_id) {
      return formatHfUrl(model.hugging_face_id);
    }
    return null;
  }

  function formatHfUrl(hfId) {
    if (!hfId) return null;
    const clean = String(hfId).split("/").map((seg) => encodeURIComponent(seg)).join("/");
    return safeExternalUrl(`https://huggingface.co/${clean}`);
  }

  function getChartColors() {
    const isLight = (document.documentElement.getAttribute("data-theme") || "dark") === "light";
    return {
      tick: isLight ? "#404040" : "#a3a3a3",
      grid: isLight ? "rgba(0, 0, 0, 0.08)" : "rgba(255, 255, 255, 0.08)",
      cyan: isLight ? "#E02814" : "#FF3A26",
      cyanFill: isLight ? "rgba(224, 40, 20, 0.14)" : "rgba(255, 58, 38, 0.16)",
      emerald: isLight ? "#059669" : "#10B981",
      emeraldFill: isLight ? "rgba(5, 150, 105, 0.10)" : "rgba(16, 185, 129, 0.10)",
      indigo: isLight ? "#171717" : "#F5F5F5",
      amber: isLight ? "#d97706" : "#f59e0b",
      border: isLight ? "#ffffff" : "#000000",
    };
  }

  function exportCsv(filename, headers, rows) {
    const csv = [headers, ...rows]
      .map((r) => r.map((c) => `"${String(c ?? "N/A").replace(/"/g, '""')}"`).join(","))
      .join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  function setPageMeta({ title, description, canonicalPath, jsonLd }) {
    if (title) document.title = title;
    const upsertMeta = (attr, key, content) => {
      if (!content) return;
      let el = document.querySelector(`meta[${attr}="${key}"]`);
      if (!el) {
        el = document.createElement("meta");
        el.setAttribute(attr, key);
        document.head.appendChild(el);
      }
      el.setAttribute("content", content);
    };
    if (description) {
      upsertMeta("name", "description", description);
      upsertMeta("property", "og:description", description);
    }
    if (title) upsertMeta("property", "og:title", title);
    if (canonicalPath) {
      const fullUrl = canonicalPath.startsWith("http") ? canonicalPath : `${SITE_ORIGIN}${canonicalPath}`;
      let link = document.querySelector('link[rel="canonical"]');
      if (!link) {
        link = document.createElement("link");
        link.rel = "canonical";
        document.head.appendChild(link);
      }
      link.href = fullUrl;
      upsertMeta("property", "og:url", fullUrl);
    }
    if (jsonLd) {
      let script = document.getElementById("ms-jsonld");
      if (!script) {
        script = document.createElement("script");
        script.id = "ms-jsonld";
        script.type = "application/ld+json";
        document.head.appendChild(script);
      }
      script.textContent = JSON.stringify(jsonLd);
    }
  }

  function estimateVramLocal(totalParamsB, quant = "Q4_K_M", contextTokens = 8192, batchSize = 1) {
    const p = Number(totalParamsB);
    if (!p || p <= 0) return null;
    const q = String(quant || "Q4_K_M").toUpperCase();
    const bpp = QUANT_BPP[q] || QUANT_BPP.Q4_K_M;
    const bs = Math.max(1, Math.min(128, Number(batchSize) || 1));
    const ctx = Math.max(512, Number(contextTokens) || 8192);
    const weightsGb = p * bpp;
    const kvFactor = Math.max(0.08, Math.pow(p / 7.0, 0.55));
    const kvCacheGb = (ctx / 4096.0) * 0.48 * kvFactor * bs;
    const activationOverheadGb = 1.2 + Math.max(0, (bs - 1) * 0.12);
    const totalVramGb = Math.round((weightsGb + kvCacheGb + activationOverheadGb) * 100) / 100;
    return {
      total_params_b: p,
      quantization: q,
      context_tokens: ctx,
      batch_size: bs,
      weights_gb: Math.round(weightsGb * 100) / 100,
      kv_cache_gb: Math.round(kvCacheGb * 100) / 100,
      overhead_gb: Math.round(activationOverheadGb * 100) / 100,
      estimated_vram_gb: totalVramGb,
      estimated_download_gb: Math.round(weightsGb * 1.03 * 100) / 100,
      recommended_system_ram_gb: Math.round(Math.max(16.0, totalVramGb * 1.25) * 10) / 10,
      electricity_cost_usd: null,
      electricity_note: "N/A — electricity cost is only displayed when physically measured.",
      is_estimate: true,
      gpu_fit: REFERENCE_GPUS.map((g) => {
        const headroom = Math.round((g.vram_gb - totalVramGb) * 100) / 100;
        let verdict = "exceeds";
        if (headroom >= 2.0) verdict = "comfortable";
        else if (headroom >= 0) verdict = "tight";
        return {
          slug: g.slug,
          name: g.name,
          vram_gb: g.vram_gb,
          fits: totalVramGb <= g.vram_gb,
          verdict,
          headroom_gb: headroom,
        };
      }),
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
        auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
      });
      if (!_authSubscribed) {
        _authSubscribed = true;
        _sbClient.auth.onAuthStateChange((_event, session) => {
          if (!session) clearSession();
          else setTimeout(() => { syncSupabaseProfile(_sbClient, session).catch(() => {}); }, 0);
        });
      }
      const { data } = await _sbClient.auth.getSession();
      if (data?.session) await syncSupabaseProfile(_sbClient, data.session);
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
      try { await getSupabaseClient(); } catch (err) { if (_sbError) showToast(_sbError, true); }
    }
    return getUser();
  }

  async function loadCatalogFallback() {
    if (_catalogCache) return _catalogCache;
    if (_catalogPromise) return _catalogPromise;
    const url = cfg().CATALOG_FALLBACK_URL || `${rootPrefix()}/data/catalog.json`;
    _catalogPromise = fetch(url)
      .then((res) => {
        if (!res.ok) throw new Error("Could not load catalog snapshot (" + res.status + ")");
        return res.json();
      })
      .then((json) => {
        if (!json || !Array.isArray(json.models)) throw new Error("Catalog snapshot is empty or invalid.");
        _catalogCache = json;
        return json;
      })
      .finally(() => { _catalogPromise = null; });
    return _catalogPromise;
  }

  function enrichModelFromCatalog(cat, model) {
    if (!model) return null;
    const copy = { ...model };
    copy.official_url = resolveOfficialUrl(copy);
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
        FP16: estimateVramLocal(copy.total_params_b, "FP16", 8192, 1),
        Q8_0: estimateVramLocal(copy.total_params_b, "Q8_0", 8192, 1),
        Q4_K_M: estimateVramLocal(copy.total_params_b, "Q4_K_M", 8192, 1),
      };
    }
    return copy;
  }

  function buildComparisonSections(models) {
    if (!models || models.length < 2) return [];
    const bestMin = (vals) => {
      const nums = vals.map((v) => (v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v)));
      const present = nums.filter((n) => n !== null);
      if (present.length < 2) return null;
      const minVal = Math.min(...present);
      if (present.every((x) => x === minVal)) return null;
      return nums.findIndex((n) => n === minVal);
    };
    const bestMax = (vals) => {
      const nums = vals.map((v) => (v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v)));
      const present = nums.filter((n) => n !== null);
      if (present.length < 2) return null;
      const maxVal = Math.max(...present);
      if (present.every((x) => x === maxVal)) return null;
      return nums.findIndex((n) => n === maxVal);
    };
    const differs = (vals) => new Set(vals.map((v) => String(v ?? "N/A"))).size > 1;
    const mkRow = (label, provenance, values, best_index = null) => ({
      label, provenance, values, best_index, differs: differs(values),
    });

    return [
      {
        title: "Overview & Licensing",
        rows: [
          mkRow("Developer", "Registry", models.map((m) => m.developer_slug)),
          mkRow("Model Type", "Registry", models.map((m) => m.model_type === "open_weight" ? "Open-Weight" : "Proprietary")),
          mkRow("License", "HF / OpenRouter", models.map((m) => m.license_name || "N/A")),
          mkRow("Release Date", "Registry", models.map((m) => m.release_date || null)),
          mkRow("API Available", "Registry", models.map((m) => m.api_available ? "Yes" : "No")),
          mkRow("Weights Downloadable", "Registry", models.map((m) => m.weights_available ? "Yes (Open-Weight)" : "No (Cloud API)")),
          mkRow("GGUF Quantizations", "Hugging Face", models.map((m) => m.gguf_available ? "Available" : "No / Unknown")),
        ],
      },
      {
        title: "Architecture & Specifications",
        rows: [
          mkRow("Architecture / Pipeline", "OpenRouter", models.map((m) => m.architecture || null)),
          mkRow("Total Parameters", "OpenRouter / HF", models.map((m) => m.total_params_b ? `${m.total_params_b}B` : null)),
          mkRow("Active Parameters (MoE)", "OpenRouter", models.map((m) => m.active_params_b ? `${m.active_params_b}B` : null)),
          mkRow("Context Window", "OpenRouter / HF", models.map((m) => m.context_window ? formatContext(m.context_window) : null), bestMax(models.map((m) => m.context_window))),
          mkRow("Max Output Tokens", "OpenRouter", models.map((m) => m.max_output_tokens ? m.max_output_tokens.toLocaleString() : null), bestMax(models.map((m) => m.max_output_tokens))),
          mkRow("Input Modalities", "OpenRouter", models.map((m) => (m.input_modalities || ["text"]).join(", "))),
          mkRow("Output Modalities", "OpenRouter", models.map((m) => (m.output_modalities || ["text"]).join(", "))),
          mkRow("Tool Calling", "OpenRouter", models.map((m) => m.tool_calling === true ? "Supported" : m.tool_calling === false ? "No" : null)),
          mkRow("Structured Output", "OpenRouter", models.map((m) => m.structured_output === true ? "Supported" : m.structured_output === false ? "No" : null)),
          mkRow("Reasoning Mode", "OpenRouter", models.map((m) => m.reasoning_mode === true ? "Yes" : m.reasoning_mode === false ? "No" : null)),
        ],
      },
      {
        title: "Cloud API Pricing ($ / 1M tokens)",
        rows: [
          mkRow("Input $/1M", "OpenRouter API", models.map((m) => m.input_price_per_1m != null ? formatPrice(m.input_price_per_1m) : null), bestMin(models.map((m) => m.input_price_per_1m))),
          mkRow("Output $/1M", "OpenRouter API", models.map((m) => m.output_price_per_1m != null ? formatPrice(m.output_price_per_1m) : null), bestMin(models.map((m) => m.output_price_per_1m))),
          mkRow("Cached Input $/1M", "OpenRouter API", models.map((m) => m.cached_input_per_1m != null ? formatPrice(m.cached_input_per_1m) : null), bestMin(models.map((m) => m.cached_input_per_1m))),
          mkRow("Blended (3:1) $/1M", "Computed (3×In+Out)/4", models.map((m) => m.blended_price_per_1m != null ? formatPrice(m.blended_price_per_1m) : null), bestMin(models.map((m) => m.blended_price_per_1m))),
          mkRow("Free API Tier", "OpenRouter API", models.map((m) => m.is_free_tier ? "Yes ($0)" : "No")),
        ],
      },
      {
        title: "Speed & Latency (Verified Only)",
        rows: [
          mkRow("Throughput (tok/s)", "Not measured", models.map(() => null)),
          mkRow("TTFT Latency (ms)", "Not measured", models.map(() => null)),
        ],
      },
      {
        title: "Coding & Agentic Benchmarks (Separate Splits)",
        rows: [
          mkRow("SWE-bench Verified", "SWE-bench", models.map((m) => m.best_swebench_verified != null ? formatScore(m.best_swebench_verified) : null), bestMax(models.map((m) => m.best_swebench_verified))),
          mkRow("SWE-bench Lite", "SWE-bench", models.map((m) => m.benchmarks?.["swe-bench-lite"] != null ? formatScore(m.benchmarks["swe-bench-lite"]) : null), bestMax(models.map((m) => m.benchmarks?.["swe-bench-lite"]))),
          mkRow("SWE-bench Full Test", "SWE-bench", models.map((m) => m.benchmarks?.["swe-bench-test"] != null ? formatScore(m.benchmarks["swe-bench-test"]) : null), bestMax(models.map((m) => m.benchmarks?.["swe-bench-test"]))),
          mkRow("SWE-bench Multilingual", "SWE-bench", models.map((m) => m.benchmarks?.["swe-bench-multilingual"] != null ? formatScore(m.benchmarks["swe-bench-multilingual"]) : null), bestMax(models.map((m) => m.benchmarks?.["swe-bench-multilingual"]))),
          mkRow("SWE-bench Multimodal", "SWE-bench", models.map((m) => m.benchmarks?.["swe-bench-multimodal"] != null ? formatScore(m.benchmarks["swe-bench-multimodal"]) : null), bestMax(models.map((m) => m.benchmarks?.["swe-bench-multimodal"]))),
        ],
      },
    ];
  }

  function filterModelsList(sourceModels, searchParams) {
    let list = [...sourceModels];
    const q = (searchParams.get("q") || "").toLowerCase();
    const mt = searchParams.get("model_type") || "";
    const dev = (searchParams.get("developer") || "").toLowerCase();
    const lic = (searchParams.get("license") || "").toLowerCase();
    const arch = (searchParams.get("architecture") || "").toLowerCase();
    const paramsRange = searchParams.get("params_range") || "";
    const maxPriceStr = searchParams.get("max_price") || "";
    const year = searchParams.get("year") || "";
    const minCtx = Number(searchParams.get("min_context") || 0);
    const gguf = searchParams.get("gguf_only") === "true";
    const free = searchParams.get("free_only") === "true";
    const tools = searchParams.get("tool_calling_only") === "true";
    const reasoning = searchParams.get("reasoning_only") === "true";
    const hideVariants = searchParams.get("hide_variants") === "true";
    const mod = (searchParams.get("modality") || "").toLowerCase();
    const outMod = (searchParams.get("output_modality") || "").toLowerCase();
    const category = (searchParams.get("category") || "").toLowerCase();
    const sort = searchParams.get("sort") || "newest";

    if (q) {
      const norm = (s) => String(s || "").toLowerCase().replace(/[-_]/g, " ");
      const tokens = norm(q).split(/\s+/).filter(Boolean);
      list = list.filter((m) => {
        const hay = `${norm(m.name)} ${norm(m.id)} ${norm(m.developer_slug)} ${norm(m.architecture)} ${norm(m.license_name)} ${m.tool_calling ? "tool calling" : ""} ${m.reasoning_mode ? "reasoning" : ""}`;
        return tokens.every((t) => hay.includes(t));
      });
    }
    if (mt) list = list.filter((m) => m.model_type === mt);
    if (dev) list = list.filter((m) => String(m.developer_slug || "").toLowerCase() === dev);
    if (lic) list = list.filter((m) => String(m.license_name || "").toLowerCase().includes(lic));
    if (arch) list = list.filter((m) => String(m.architecture || "").toLowerCase() === arch);
    if (minCtx > 0) list = list.filter((m) => (m.context_window || 0) >= minCtx);
    if (gguf) list = list.filter((m) => m.gguf_available);
    if (free) list = list.filter((m) => m.is_free_tier);
    if (tools) list = list.filter((m) => m.tool_calling === true);
    if (reasoning) list = list.filter((m) => m.reasoning_mode === true);
    if (hideVariants) list = list.filter((m) => !VARIANT_SUFFIX_RE.test(String(m.id || "")));
    if (mod) list = list.filter((m) => (m.input_modalities || []).includes(mod));
    if (outMod) list = list.filter((m) => (m.output_modalities || []).includes(outMod));
    if (category) list = list.filter((m) => inferCategories(m).some((c) => c.toLowerCase() === category));
    if (year) list = list.filter((m) => String(m.release_date || "").startsWith(year));
    if (maxPriceStr !== "") {
      const mp = Number(maxPriceStr);
      if (!Number.isNaN(mp)) {
        list = list.filter((m) => m.input_price_per_1m != null && Number(m.input_price_per_1m) <= mp);
      }
    }
    if (paramsRange) {
      list = list.filter((m) => {
        const pb = Number(m.total_params_b);
        if (!pb || Number.isNaN(pb)) return false;
        if (paramsRange === "small") return pb <= 10;
        if (paramsRange === "medium") return pb > 10 && pb <= 40;
        if (paramsRange === "large") return pb > 40 && pb <= 100;
        if (paramsRange === "frontier") return pb > 100;
        return true;
      });
    }

    if (sort === "oldest") list.sort((a, b) => String(a.release_date || "9999").localeCompare(String(b.release_date || "9999")));
    else if (sort === "price_asc") list.sort((a, b) => (a.input_price_per_1m ?? 1e9) - (b.input_price_per_1m ?? 1e9));
    else if (sort === "blended_asc") list.sort((a, b) => (a.blended_price_per_1m ?? 1e9) - (b.blended_price_per_1m ?? 1e9));
    else if (sort === "context_desc") list.sort((a, b) => (b.context_window || 0) - (a.context_window || 0));
    else if (sort === "popular") list.sort((a, b) => (b.popularity_downloads || 0) - (a.popularity_downloads || 0) || (b.popularity_likes || 0) - (a.popularity_likes || 0));
    else if (sort === "benchmark_desc") list.sort((a, b) => (b.best_swebench_verified ?? -1) - (a.best_swebench_verified ?? -1) || String(b.release_date || "").localeCompare(String(a.release_date || "")));
    else if (sort === "name_asc") list.sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
    else list.sort((a, b) => String(b.release_date || "").localeCompare(String(a.release_date || "")) || String(a.name || "").localeCompare(String(b.name || "")));

    const page = Math.max(1, Number(searchParams.get("page") || 1));
    const size = Math.min(600, Math.max(1, Number(searchParams.get("page_size") || 25)));
    return { total: list.length, page, page_size: size, items: list.slice((page - 1) * size, page * size) };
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
      const qualityScore = Math.round((100 - Math.min(40, ((missingDesc * 0.5 + missingCtx) / Math.max(1, models.length)) * 100)) * 10) / 10;
      const sources = (srcRes.data && srcRes.data.length) ? srcRes.data : (cat.summary?.sources || []);
      const history = (histRes.data && histRes.data.length) ? histRes.data : (cat.summary?.recent_updates || []);
      const pending = pendRes.data || [];
      return {
        kpis: {
          total_models: totalModels,
          pending_reviews: pending.length,
          active_sources: sources.filter((s) => s.status === "healthy" || s.status === "degraded").length,
          total_sources: sources.length,
          failed_runs: history.filter((h) => h.status === "failed").length,
          data_quality_score: qualityScore,
        },
        pending_models: pending,
        sources,
        update_history: history,
        failures: history.filter((h) => h.status === "failed"),
        quality_issues: [
          { issue: "Models missing description", count: missingDesc, severity: "low" },
          { issue: "Models missing context window", count: missingCtx, severity: "medium" },
          { issue: "Models without public SWE-bench score (shown as N/A)", count: noBench, severity: "info" },
        ],
        quota: cat.summary?.quota || { overall_status: "safe", safe_stop_threshold_pct: 85, metrics: [] },
        cloud_mode: true,
      };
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
      const { data, error } = await sb.auth.signUp({
        email,
        password: String(payload.password || ""),
        options: { data: { display_name: String(payload.display_name || "").trim() || email.split("@")[0] } },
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
      const redirectTo = cfg().PASSWORD_RESET_REDIRECT_URL || `${window.location.origin}/pages/login.html`;
      const { error } = await sb.auth.resetPasswordForEmail(String(payload.email || "").trim().toLowerCase(), { redirectTo });
      if (error) throw new Error(error.message || "Could not send password reset email.");
      return { message: "If an account exists for that email, a password reset link has been sent." };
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
      const { error } = await sb.from("saved_models").upsert({ user_id: user.id, model_id: modelId, is_favourite: Boolean(payload.is_favourite) }, { onConflict: "user_id,model_id" });
      if (error) throw new Error(error.code === "23503" ? "This model is not synced into Supabase yet. Run Discover New AI Models in GitHub Actions." : error.message);
      return { saved: true, model_id: modelId, is_favourite: Boolean(payload.is_favourite) };
    }
    if (path === "/api/user/comparisons") {
      const { sb, user } = await requireSupabaseUser();
      const clean = (payload.model_ids || []).map((x) => String(x).trim()).filter(Boolean).slice(0, 5);
      if (clean.length < 2) throw new Error("Comparison requires 2 to 5 models.");
      const { data, error } = await sb.from("saved_comparisons").insert({ user_id: user.id, title: String(payload.title || "Untitled Comparison").trim() || "Untitled Comparison", model_ids: clean }).select("id, title, model_ids").single();
      if (error) throw new Error(error.message);
      return data;
    }
    if (path === "/api/user/watchlist") {
      const { sb, user } = await requireSupabaseUser();
      const modelId = String(payload.model_id || "").trim();
      const add = payload.add !== false;
      if (add) {
        const { error } = await sb.from("watchlists").upsert({ user_id: user.id, model_id: modelId }, { onConflict: "user_id,model_id" });
        if (error) throw new Error(error.code === "23503" ? "This model is not synced into Supabase yet." : error.message);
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
      const status = String(payload.status || "approved");
      if (!["approved", "pending", "rejected"].includes(status)) throw new Error("Invalid review status.");
      const { error } = await sb.from("models").update({ review_status: status, updated_at: new Date().toISOString() }).eq("id", String(payload.model_id || "").trim());
      if (error) throw new Error(error.message);
      return { id: payload.model_id, review_status: status };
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
      return { status: "success", quality_score: qualityScore, message: "Live quality check completed. Automated collection runs on schedule via GitHub Actions." };
    }
    throw new Error(`Unsupported cloud action: ${path}`);
  }

  async function supabaseDelete(path) {
    const { sb, user } = await requireSupabaseUser();
    if (path.startsWith("/api/user/saved-models/")) {
      const { error } = await sb.from("saved_models").delete().eq("user_id", user.id).eq("model_id", decodeURIComponent(path.slice("/api/user/saved-models/".length)));
      if (error) throw new Error(error.message);
      return true;
    }
    if (path.startsWith("/api/user/comparisons/")) {
      const { error } = await sb.from("saved_comparisons").delete().eq("user_id", user.id).eq("id", decodeURIComponent(path.slice("/api/user/comparisons/".length)));
      if (error) throw new Error(error.message);
      return true;
    }
    if (path.startsWith("/api/user/watchlist/")) {
      const { error } = await sb.from("watchlists").delete().eq("user_id", user.id).eq("model_id", decodeURIComponent(path.slice("/api/user/watchlist/".length)));
      if (error) throw new Error(error.message);
      return true;
    }
    throw new Error("Delete endpoint not supported.");
  }

  async function apiGet(path) {
    if (isSupabaseConfigured()) return supabaseGet(path);
    if (_inflightGets.has(path)) return _inflightGets.get(path);

    const reqPromise = (async () => {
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
      }
      return fallbackRoute(path);
    })().finally(() => { _inflightGets.delete(path); });

    _inflightGets.set(path, reqPromise);
    return reqPromise;
  }

  async function fallbackRoute(path) {
    const cat = await loadCatalogFallback();
    const u = new URL(path, "http://local");
    const p = u.pathname;
    if (p === "/api/analytics/dashboard") return cat.summary;
    if (p === "/api/pricing") {
      const mt = u.searchParams.get("model_type") || "";
      const base = cat.pricing || { summary: {}, items: [], recent_changes: [] };
      if (!mt) return base;
      const items = (base.items || []).filter((x) => x.model_type === mt);
      const paidIn = items.map((x) => x.input_price_per_1m).filter((v) => v != null && v > 0).sort((a, b) => a - b);
      const paidOut = items.map((x) => x.output_price_per_1m).filter((v) => v != null && v > 0).sort((a, b) => a - b);
      const med = (arr) => arr.length ? arr[Math.floor(arr.length / 2)] : null;
      return {
        ...base,
        items,
        summary: {
          total_priced: items.length,
          free_models: items.filter((x) => x.is_free_tier).length,
          median_input_per_1m: med(paidIn),
          median_output_per_1m: med(paidOut),
        },
      };
    }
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
      return {
        estimate: estimateVramLocal(
          Number(u.searchParams.get("params_b") || 32),
          u.searchParams.get("quant") || "Q4_K_M",
          Number(u.searchParams.get("context") || 8192),
          Number(u.searchParams.get("batch_size") || 1)
        ),
      };
    }
    if (p === "/api/models") return filterModelsList(cat.models || [], u.searchParams);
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
    if (isSupabaseConfigured()) return supabasePost(path, body);
    const base = cfg().API_BASE || "";
    const token = localStorage.getItem(TOKEN_KEY);
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = `Bearer ${token}`;
    let res;
    try {
      res = await fetch(`${base}${path}`, { method: "POST", headers, body: JSON.stringify(body || {}) });
    } catch {
      throw new Error("Backend API is offline. Run standalone_server.py locally or configure Supabase in config.js.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    return data;
  }

  async function apiDelete(path) {
    if (isSupabaseConfigured()) return supabaseDelete(path);
    const base = cfg().API_BASE || "";
    const token = localStorage.getItem(TOKEN_KEY);
    const res = await fetch(`${base}${path}`, { method: "DELETE", headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.detail || "Delete failed");
    }
    return true;
  }

  /* Multi-entity global search over cached catalog (zero network calls after first load, zero tracking) */
  async function searchEverything(query) {
    const cat = await loadCatalogFallback();
    const norm = (s) => String(s || "").toLowerCase().replace(/[-_]/g, " ");
    const q = norm(query).trim();
    const tokens = q.split(/\s+/).filter(Boolean);
    const matches = (text) => tokens.length === 0 || tokens.every((t) => norm(text).includes(t));
    const prefix = rootPrefix();

    const allModels = cat.models || [];
    const modelHits = allModels
      .filter((m) => matches(`${m.name} ${m.id} ${m.developer_slug} ${m.architecture || ""} ${m.license_name || ""} ${m.tool_calling ? "tools" : ""} ${m.reasoning_mode ? "reasoning" : ""}`))
      .sort((a, b) => (b.best_swebench_verified ?? -1) - (a.best_swebench_verified ?? -1) || String(b.release_date || "").localeCompare(String(a.release_date || "")))
      .slice(0, 8)
      .map((m) => ({
        title: m.name,
        sub: `${m.developer_slug} · ${m.model_type === "open_weight" ? "Open-Weight" : "Proprietary"} · ${formatContext(m.context_window)} ctx`,
        badge: m.best_swebench_verified != null ? formatScore(m.best_swebench_verified) : formatPrice(m.input_price_per_1m),
        href: `${prefix}/pages/model-detail.html?id=${encodeURIComponent(m.id)}`,
      }));

    const devsMap = new Map();
    const archMap = new Map();
    allModels.forEach((m) => {
      if (m.developer_slug) devsMap.set(m.developer_slug, (devsMap.get(m.developer_slug) || 0) + 1);
      if (m.architecture) archMap.set(m.architecture, (archMap.get(m.architecture) || 0) + 1);
    });

    const devHits = [...devsMap.entries()]
      .filter(([slug]) => matches(slug))
      .sort((a, b) => b[1] - a[1])
      .slice(0, 4)
      .map(([slug, cnt]) => ({
        title: slug,
        sub: `Developer / Provider`,
        badge: `${cnt} models`,
        href: `${prefix}/pages/models.html?developer=${encodeURIComponent(slug)}`,
      }));

    const archHits = [...archMap.entries()]
      .filter(([a]) => matches(a))
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([a, cnt]) => ({
        title: a,
        sub: `Modality / Architecture`,
        badge: `${cnt} models`,
        href: `${prefix}/pages/models.html?architecture=${encodeURIComponent(a)}`,
      }));

    const benchHits = (cat.benchmarks || [])
      .filter((b) => matches(`${b.name} ${b.id} ${b.category} ${b.evaluation_provider}`))
      .slice(0, 3)
      .map((b) => ({
        title: b.name,
        sub: `${b.category} benchmark · ${b.evaluation_provider}`,
        badge: `${b.result_count || 0} runs`,
        href: `${prefix}/pages/benchmarks.html?benchmark=${encodeURIComponent(b.id)}`,
      }));

    return { models: modelHits, developers: devHits, architectures: archHits, benchmarks: benchHits };
  }

  function renderSearchGroupsHtml(res) {
    const groups = [
      ["Models", res.models],
      ["Developers & Providers", res.developers],
      ["Architectures & Modalities", res.architectures],
      ["Benchmarks", res.benchmarks],
    ].filter(([, items]) => items && items.length > 0);
    _searchResultsFlat = [];
    if (!groups.length) {
      return `<div class="empty-state"><strong>No matching results</strong>Try searching a model name (e.g. "GPT", "DeepSeek", "Qwen"), developer ("openai"), capability ("reasoning"), or benchmark ("SWE-bench").</div>`;
    }
    return groups.map(([label, items]) => `
      <div class="search-group-label">${escapeHtml(label)}</div>
      ${items.map((it) => {
        const idx = _searchResultsFlat.length;
        _searchResultsFlat.push(it.href);
        return `<a class="search-result" data-sidx="${idx}" href="${escapeHtml(it.href)}">
          <div class="search-result-main">
            <div class="search-result-title">${escapeHtml(it.title)}</div>
            <div class="search-result-sub">${escapeHtml(it.sub)}</div>
          </div>
          <span class="badge badge-cyan tabular">${escapeHtml(it.badge)}</span>
        </a>`;
      }).join("")}`).join("");
  }

  function ensureGlobalSearchModal() {
    if (document.getElementById("ms-search-backdrop")) return;
    const wrap = document.createElement("div");
    wrap.id = "ms-search-backdrop";
    wrap.className = "search-backdrop";
    wrap.setAttribute("role", "dialog");
    wrap.setAttribute("aria-modal", "true");
    wrap.setAttribute("aria-label", "Global Search");
    wrap.innerHTML = `
      <div class="search-modal">
        <div class="search-modal-head">
          <span aria-hidden="true" style="color:var(--text-muted)">⌕</span>
          <input id="ms-search-input" type="search" placeholder="Search models, developers, architectures, benchmarks..." autocomplete="off" aria-label="Search ModelScope">
          <button class="btn btn-ghost btn-sm" id="ms-search-close" aria-label="Close search">Esc</button>
        </div>
        <div class="search-modal-body" id="ms-search-results">
          <div class="empty-state">Start typing to search 500+ models, developers, architectures &amp; benchmarks.</div>
        </div>
        <div class="search-modal-foot">
          <span>↑↓ navigate · Enter open · Esc close</span>
          <span>Privacy-first: searches stay in your browser</span>
        </div>
      </div>`;
    document.body.appendChild(wrap);

    const input = document.getElementById("ms-search-input");
    const box = document.getElementById("ms-search-results");
    let debounceTimer = null;

    const run = async () => {
      try {
        const res = await searchEverything(input.value);
        _searchActiveIdx = -1;
        box.innerHTML = renderSearchGroupsHtml(res);
      } catch (e) {
        box.innerHTML = `<div class="empty-state"><strong>Search unavailable</strong>${escapeHtml(e.message)}</div>`;
      }
    };

    input.addEventListener("input", () => {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(run, 100);
    });
    input.addEventListener("keydown", (e) => {
      const els = box.querySelectorAll(".search-result");
      if (e.key === "ArrowDown") {
        e.preventDefault();
        _searchActiveIdx = Math.min(els.length - 1, _searchActiveIdx + 1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        _searchActiveIdx = Math.max(0, _searchActiveIdx - 1);
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (_searchActiveIdx >= 0 && _searchResultsFlat[_searchActiveIdx]) {
          window.location.href = _searchResultsFlat[_searchActiveIdx];
        } else if (input.value.trim()) {
          window.location.href = `${rootPrefix()}/pages/models.html?q=${encodeURIComponent(input.value.trim())}`;
        }
        return;
      } else {
        return;
      }
      els.forEach((el, i) => el.classList.toggle("active", i === _searchActiveIdx));
      els[_searchActiveIdx]?.scrollIntoView({ block: "nearest" });
    });

    document.getElementById("ms-search-close").addEventListener("click", closeGlobalSearch);
    wrap.addEventListener("click", (e) => { if (e.target === wrap) closeGlobalSearch(); });
  }

  function openGlobalSearch(initialQuery = "") {
    ensureGlobalSearchModal();
    const wrap = document.getElementById("ms-search-backdrop");
    const input = document.getElementById("ms-search-input");
    wrap.classList.add("open");
    if (initialQuery) input.value = initialQuery;
    setTimeout(() => { input.focus(); input.dispatchEvent(new Event("input")); }, 10);
  }
  function closeGlobalSearch() {
    document.getElementById("ms-search-backdrop")?.classList.remove("open");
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
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.borderColor = isError ? "#ff3a26" : "var(--accent-cyan-border)";
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3600);
  }

  function applyTheme(theme) {
    const t = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", t);
    localStorage.setItem(THEME_KEY, t);
    const btn = document.getElementById("theme-toggle-btn");
    if (btn) {
      btn.textContent = t === "light" ? "🌙" : "☀";
      btn.setAttribute("title", t === "light" ? "Switch to Dark Theme" : "Switch to Light Theme");
    }
    window.dispatchEvent(new CustomEvent("ms:theme-changed", { detail: { theme: t } }));
  }

  function inferCategories(m) {
    if (!m) return [];
    const cats = new Set();
    const hay = `${m.id || ""} ${m.name || ""} ${m.description || ""} ${m.architecture || ""}`.toLowerCase();
    const inMods = m.input_modalities || ["text"];
    const outMods = m.output_modalities || ["text"];

    if (outMods.includes("image") || /image[- ]?gen|flux|stable[- ]?diffusion|nano[- ]?banana|imagen|seedream|dall[- ]?e/.test(hay)) cats.add("Image Gen");
    if (outMods.includes("video") || /video[- ]?gen|sora|veo|kling|runway|seedance/.test(hay)) cats.add("Video Gen");
    if (inMods.includes("audio") || outMods.includes("audio") || /lyria|whisper|tts|speech|audio|voice/.test(hay)) cats.add("Audio");
    if (/embed|bge-|e5-|text-embedding/.test(hay)) cats.add("Embedding");
    if (/rerank/.test(hay)) cats.add("Reranking");
    if (cats.size === 0 || outMods.includes("text")) cats.add("LLM");
    if (m.reasoning_mode === true || /\br1\b|\bo1\b|\bo3\b|think|reason/.test(hay)) cats.add("Reasoning");
    if (/\bcoder\b|\bcoding\b|\bcode\b|swe-?bench|codex|devstral|starcoder/.test(hay) || (m.best_swebench_verified != null)) cats.add("Coding");
    if (inMods.length > 1 || outMods.length > 1) cats.add("Multimodal");
    if (inMods.includes("image")) cats.add("Vision");
    if (m.tool_calling === true) cats.add("Agentic");
    if (m.total_params_b && Number(m.total_params_b) > 0 && Number(m.total_params_b) <= 10) cats.add("Small ≤10B");
    return [...cats];
  }

  function animateCounter(el, targetValue, opts = {}) {
    if (!el) return;
    const { duration = 520, prefix = "", suffix = "", decimals = 0 } = opts;
    const end = Number(targetValue);
    if (Number.isNaN(end)) { el.textContent = "—"; return; }
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || duration <= 0) {
      el.textContent = `${prefix}${decimals ? end.toFixed(decimals) : Math.round(end).toLocaleString()}${suffix}`;
      return;
    }
    const startTime = performance.now();
    const tick = (now) => {
      const p = Math.min(1, (now - startTime) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      const val = end * eased;
      el.textContent = `${prefix}${decimals ? val.toFixed(decimals) : Math.round(val).toLocaleString()}${suffix}`;
      if (p < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  function bindModelHoverPreviews() {
    if (window._msPreviewBound) return;
    window._msPreviewBound = true;
    const canHover = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    if (!canHover) return; // Touchscreens navigate on tap cleanly without stuck tooltips

    const card = document.createElement("div");
    card.id = "ms-model-preview";
    card.className = "model-preview-card";
    card.setAttribute("aria-hidden", "true");
    document.body.appendChild(card);

    let timer = null;
    let activeAnchor = null;

    const hide = () => {
      clearTimeout(timer);
      activeAnchor = null;
      card.classList.remove("show");
    };

    const showForAnchor = async (a) => {
      try {
        const href = a.getAttribute("href") || "";
        const u = new URL(href, window.location.href);
        const id = u.searchParams.get("id");
        if (!id) return;
        const cat = await loadCatalogFallback();
        const m = (cat.models || []).find((x) => x.id === id);
        if (!m || activeAnchor !== a) return;
        const cats = inferCategories(m).slice(0, 3);
        const rect = a.getBoundingClientRect();
        card.innerHTML = `
          <div class="mpc-title">${escapeHtml(m.name)}</div>
          <div class="mpc-sub">${escapeHtml(m.developer_slug)} · ${m.model_type === "open_weight" ? "Open-Weight" : "Proprietary"} · ${escapeHtml(m.release_date || "N/A")}</div>
          <div class="mpc-grid">
            <div><div class="mpc-k">Context</div><div class="mpc-v">${formatContext(m.context_window)}</div></div>
            <div><div class="mpc-k">Params</div><div class="mpc-v">${m.total_params_b ? m.total_params_b + "B" : "N/A"}</div></div>
            <div><div class="mpc-k">Input / 1M</div><div class="mpc-v text-cyan">${formatPrice(m.input_price_per_1m)}</div></div>
            <div><div class="mpc-k">Output / 1M</div><div class="mpc-v">${formatPrice(m.output_price_per_1m)}</div></div>
            <div><div class="mpc-k">SWE-bench</div><div class="mpc-v">${m.best_swebench_verified != null ? formatScore(m.best_swebench_verified) : "N/A"}</div></div>
            <div><div class="mpc-k">License</div><div class="mpc-v" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(m.license_name || "N/A")}</div></div>
          </div>
          <div class="mpc-foot"><span>${escapeHtml(cats.join(" · "))}</span><span>Click for profile →</span></div>`;

        const vw = window.innerWidth;
        const vh = window.innerHeight;
        let left = rect.left + 8;
        let top = rect.bottom + 8;
        if (left + 324 > vw) left = Math.max(12, vw - 332);
        if (top + 210 > vh) top = Math.max(12, rect.top - 196);
        card.style.left = `${left}px`;
        card.style.top = `${top}px`;
        card.classList.add("show");
      } catch { /* ignore */ }
    };

    document.addEventListener("mouseover", (e) => {
      const a = e.target.closest('a[href*="model-detail.html?id="]');
      if (!a || a === activeAnchor) return;
      clearTimeout(timer);
      activeAnchor = a;
      timer = setTimeout(() => showForAnchor(a), 280);
    });
    document.addEventListener("mouseout", (e) => {
      if (activeAnchor && !e.relatedTarget?.closest?.('a[href*="model-detail.html?id="]')) hide();
    });
    window.addEventListener("scroll", hide, { passive: true });
    window.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); });
  }

  function bindSpotlightCards() {
    if (window._msSpotBound) return;
    window._msSpotBound = true;
    document.addEventListener("pointermove", (e) => {
      const card = e.target.closest(".bento-kpi, .finder-card");
      if (!card) return;
      const r = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${e.clientX - r.left}px`);
      card.style.setProperty("--my", `${e.clientY - r.top}px`);
    }, { passive: true });
  }

  function bindGlobalShortcuts() {
    if (window._msShortcutsBound) return;
    window._msShortcutsBound = true;
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openGlobalSearch();
      } else if (e.key === "Escape") {
        closeGlobalSearch();
        document.getElementById("nav-links")?.classList.remove("open");
      } else if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement?.tagName || ""))) {
        e.preventDefault();
        openGlobalSearch();
      }
    });
  }

  function renderShell(activeKey) {
    const prefix = rootPrefix();
    const user = getUser();

    if (!document.querySelector('link[rel="icon"]')) {
      const ico = document.createElement("link");
      ico.rel = "icon";
      ico.type = "image/svg+xml";
      ico.href = `${prefix}/assets/logo.svg?v=2`;
      document.head.appendChild(ico);
    }

    if (!document.querySelector(".skip-link")) {
      const mainEl = document.querySelector("main");
      if (mainEl && !mainEl.id) mainEl.id = "main-content";
      const skip = document.createElement("a");
      skip.className = "skip-link";
      skip.href = "#main-content";
      skip.textContent = "Skip to content";
      document.body.prepend(skip);
    }

    if (!document.querySelector('link[rel="ard"]')) {
      const ard = document.createElement("link");
      ard.rel = "ard";
      ard.href = `${prefix}/.well-known/ard.json`;
      document.head.appendChild(ard);
    }

    const navItems = [
      { key: "dashboard", label: "Dashboard", href: `${prefix}/pages/dashboard.html` },
      { key: "models", label: "Models", href: `${prefix}/pages/models.html` },
      { key: "finder", label: "Finder", href: `${prefix}/pages/finder.html` },
      { key: "compare", label: "Compare", href: `${prefix}/pages/compare.html` },
      { key: "benchmarks", label: "Benchmarks", href: `${prefix}/pages/benchmarks.html` },
      { key: "pricing", label: "Pricing", href: `${prefix}/pages/pricing.html` },
      { key: "efficiency", label: "VRAM", href: `${prefix}/pages/efficiency.html` },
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
            <img src="${prefix}/assets/logo.svg?v=2" alt="Modelscope Logo" width="28" height="28">
            <span>Modelscope</span>
          </a>
          <nav class="nav-links" id="nav-links" aria-label="Primary navigation">
            ${navItems.map((it) => `<a class="nav-link ${it.key === activeKey ? "active" : ""}" ${it.key === activeKey ? 'aria-current="page"' : ""} href="${it.href}">${it.label}</a>`).join("")}
            <div class="mobile-auth-links">
              ${
                user
                  ? `<a class="nav-link" href="${prefix}/pages/account.html">Account (${escapeHtml(user.display_name || user.email.split("@")[0])})</a>`
                  : `<a class="nav-link" href="${prefix}/pages/login.html">Sign In</a>
                     <a class="nav-link" href="${prefix}/pages/register.html" style="color:var(--accent-cyan);font-weight:700">Free Account</a>`
              }
            </div>
          </nav>
          <div class="nav-actions">
            <button class="search-trigger" id="global-search-btn" type="button" aria-label="Search models and benchmarks">
              <span aria-hidden="true">⌕</span>
              <span class="st-label">Search</span>
              <kbd>Ctrl K</kbd>
            </button>
            <button class="btn btn-icon" id="theme-toggle-btn" title="Toggle Dark/Light Theme" aria-label="Toggle Theme">☀</button>
            ${
              user
                ? `<a class="btn btn-sm nav-auth-btn" href="${prefix}/pages/account.html">${escapeHtml(user.display_name || user.email.split("@")[0])}</a>
                   <button class="btn btn-ghost btn-sm nav-auth-btn" id="logout-btn">Logout</button>`
                : `<a class="btn btn-ghost btn-sm nav-auth-btn" href="${prefix}/pages/login.html">Sign In</a>
                   <a class="btn btn-primary btn-sm nav-auth-btn" href="${prefix}/pages/register.html">Free Account</a>`
            }
            <button class="mobile-menu-btn" id="mobile-menu-btn" aria-label="Toggle navigation" aria-expanded="false">☰</button>
          </div>
        </div>`;

      document.getElementById("global-search-btn")?.addEventListener("click", () => openGlobalSearch());
      document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
        const cur = document.documentElement.getAttribute("data-theme") || "dark";
        applyTheme(cur === "dark" ? "light" : "dark");
      });
      document.getElementById("mobile-menu-btn")?.addEventListener("click", (e) => {
        const nav = document.getElementById("nav-links");
        const open = nav?.classList.toggle("open");
        e.currentTarget.setAttribute("aria-expanded", String(Boolean(open)));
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
            <span class="badge badge-emerald">₹0 Free Platform</span>
            <span>ModelScope — Real public data from OpenRouter, Hugging Face &amp; SWE-bench. Missing metrics display <strong>N/A</strong> (never 0).</span>
          </div>
          <div class="footer-links">
            <a href="${prefix}/pages/models.html">Catalogue</a>
            <a href="${prefix}/pages/compare.html">Compare</a>
            <a href="${prefix}/pages/benchmarks.html">Benchmarks</a>
            <a href="${prefix}/pages/pricing.html">Pricing</a>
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
    bindGlobalShortcuts();
    bindModelHoverPreviews();
    bindSpotlightCards();

    if (isSupabaseConfigured() && !_sbInitPromise && activeKey !== "account" && activeKey !== "admin") {
      const prevUserJson = localStorage.getItem(USER_KEY);
      ready().then(() => {
        if (localStorage.getItem(USER_KEY) !== prevUserJson) renderShell(activeKey);
      }).catch(() => {});
    }
  }

  function renderChartFooter(source, units, updated) {
    return `<div class="chart-footer"><span>Source: ${escapeHtml(source)}</span><span>Units: ${escapeHtml(units)} · Updated: ${escapeHtml(updated)}</span></div>`;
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

  function skeletonTableRows(cols, rows = 6) {
    return Array.from({ length: rows }, () =>
      `<tr class="skeleton-row">${Array.from({ length: cols }, () => `<td><span class="skeleton" style="width:${60 + Math.floor(Math.random() * 35)}%"></span></td>`).join("")}</tr>`
    ).join("");
  }

  window.ModelScope = {
    apiGet,
    apiPost,
    apiDelete,
    loadCatalogFallback,
    searchEverything,
    renderSearchGroupsHtml,
    openGlobalSearch,
    closeGlobalSearch,
    ready,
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
    skeletonTableRows,
    resolveOfficialUrl,
    safeExternalUrl,
    formatHfUrl,
    getChartColors,
    exportCsv,
    setPageMeta,
    estimateVramLocal,
    inferCategories,
    animateCounter,
    formatPrice,
    formatContext,
    formatScore,
    formatNumber,
    escapeHtml,
    rootPrefix,
    applyTheme,
    QUANT_BPP,
    REFERENCE_GPUS,
  };
})();
