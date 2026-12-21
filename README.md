# ModelScope — Free AI Model Intelligence Platform

> **"Understand. Compare. Discover the Intelligence Behind AI."**

A complete, publicly accessible AI model intelligence and comparison platform built for a strict **₹0 budget** using real public data from **OpenRouter**, **Hugging Face Hub**, and **SWE-bench**.

---

## Key Features
- **Public Catalog (500+ Real Models):** Search, filter (type, modality, context window, free API, GGUF), sort, table/grid views, pagination.
- **Intelligence Dashboard:** Release velocity, SWE-bench Verified leaders, cloud vs open-weight distribution, developer breakdown, source health & free-tier quota status.
- **2–5 Model Comparison Matrix:** Side-by-side benchmarks, pricing, technical specs, licensing, interactive charts, CSV export, and saveable comparisons.
- **Benchmark Explorer:** Separated `Verified`, `Lite`, `Test`, `Multilingual`, and `Multimodal` splits with Independent vs Community provenance badges and strict `N/A` handling.
- **Pricing & Value Explorer:** Live token pricing per 1M tokens, scatter distribution, transparent `3:1` blended cost formula, comparable-unit price diff logic.
- **Efficiency & Hardware Explorer:** Interactive VRAM & GPU Fit estimator (8 GB → 80 GB, including 2× T4 32 GB) with honest `N/A` unmeasured electricity notice.
- **Free User Accounts & Strict Isolation:** PBKDF2-HMAC-SHA256 hashed auth locally + full **Supabase Auth & PostgreSQL Row Level Security (RLS)** migration for production. Saved models, favourites, comparisons, watchlists, notifications, and password recovery.
- **Protected Admin Console:** Role-gated registry governance, collector health telemetry, data quality checks, update history, and free-tier safe-stop monitor.
- **Zero-Cost Automation:** 5 ready-to-activate GitHub Actions workflows in `.github/workflows/`.
- **Optional Light Theme:** Dark obsidian default + persistent dark/light switcher.

---

## Quick Start (Zero-Dependency Local Run)

No `pip install` or paid keys required! Runs directly on Python 3.10+:

```bash
# 1. Start the local server (serves frontend + full /api/* REST API + SQLite DB)
python -m backend.standalone_server

# 2. Open in your browser:
#    http://127.0.0.1:8000
```

*(On Windows MSYS2 Python where bare `python` hits the Windows Store stub, use `C:\msys64\ucrt64\bin\python.exe -m backend.standalone_server`.)*

### Optional FastAPI + SQLAlchemy Mode
```bash
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

### Rebuild Database & Static Snapshot from Raw Public Feeds
```bash
python scripts/build_seed_from_live.py
```

### Run Automated Tests
```bash
# Zero-dependency stdlib test runner:
python -m unittest discover -s tests -v

# Or with pytest (when installed):
pytest -v
```

---

## Project Structure

```text
ModelScope/
├── frontend/               # 12 HTML5 pages, custom CSS3 design system, JS, Chart.js, static catalog.json
│   ├── index.html          # Homepage
│   ├── pages/              # dashboard, models, compare, model-detail, benchmarks, pricing, efficiency, login, register, account, admin
│   ├── css/styles.css      # Custom CSS variables (Dark default + Light theme)
│   ├── js/                 # config.js, api.js (live API + static fallback)
│   ├── assets/logo.svg     # Brand prism emblem
│   └── data/catalog.json   # Real snapshot for Cloudflare Pages Free
├── backend/                # FastAPI + SQLAlchemy + Zero-Dependency Stdlib Server
│   ├── config.py           # Environment & ₹0 quota settings
│   ├── database.py         # SQLAlchemy session factory
│   ├── main.py             # FastAPI REST API
│   ├── standalone_server.py# Zero-dependency stdlib HTTP + SQLite server
│   ├── analytics/engine.py # Transparent scoring, blended pricing, VRAM estimator
│   ├── collectors/         # OpenRouter, Hugging Face, SWE-bench collectors
│   ├── models/orm.py       # SQLAlchemy ORM models
│   ├── schemas/            # Pydantic API schemas
│   ├── services/           # SQLite repository, auth, RLS isolation, history
│   └── scheduler/          # CLI jobs & free-tier safe-stop quota guard
├── supabase/
│   ├── migrations/001_initial_schema.sql  # 19 tables + indexes + RLS policies
│   └── seed.sql                           # Real public seed subset
├── .github/workflows/      # 5 scheduled workflows (manual activation after upload)
├── tests/                  # Analytics, collectors, API, auth, isolation & security tests
├── docs/                   # Zero-cost deployment & methodology docs
├── scripts/                # Live data seed builder
├── .env.example
├── .gitignore
└── requirements.txt
```

## Security & Privacy Notes
- Never commit `.env` or API secrets.
- No GitHub account was accessed or modified while building this project — upload the folder manually when ready.
- See [docs/ZERO_COST_DEPLOYMENT.md](docs/ZERO_COST_DEPLOYMENT.md) for Cloudflare Pages Free, Supabase Free, and free custom SMTP instructions (including the Supabase 2 emails/hour default limit).
