# Architecture & Data Methodology

## Real Data Sources Only (Zero Fabrication)
1. **OpenRouter Public Models API (`GET /api/v1/models`)**: Model IDs, developer slugs, release dates, context windows, modalities, tool-calling/structured-output/reasoning flags, open-weight flags, and live token pricing (`USD/1M` tokens).
2. **Hugging Face Hub Public API (`GET /api/models`)**: Open-weight licenses, GGUF tags, repository downloads, and likes.
3. **SWE-bench Public Leaderboard (`leaderboards.json`)**: Strictly separated subsets (`Verified`, `Lite`, `Test`, `Multilingual`, `Multimodal`). Entries with `checked: true` are badged `independent`; unchecked entries are badged `community`.

## Strict Integrity Rules
- **Missing = `N/A` (never `0`)**: A newly discovered model never receives invented benchmark scores.
- **Transparent Composite Formula**: `backend/analytics/engine.py` renormalizes weights strictly over *available* categories and reports `coverage_pct`.
- **Transparent Blended Pricing**: `(3 × Input + 1 × Output) / 4` per 1M tokens.
- **Comparable-Unit Price Diffs**: Percentage changes are only computed when `old_unit == new_unit`, `old_condition == new_condition`, and `old_price > 0`.
- **Cloud API vs Local Hardware**: Cloud API token prices are separated from local VRAM/RAM hardware estimates. Electricity cost is shown as `N/A` unless physically measured.

## Stitch UI Design Provenance
All 12 pages were designed in Google Stitch (`ModelScope Obsidian Intelligence` design system — `#060911` dark obsidian, `#22D3EE` cyan, `#818CF8` indigo, `#10B981` emerald, Space Grotesk / Inter / JetBrains Mono) and implemented in custom CSS3 variables (`frontend/css/styles.css`) + semantic HTML5 + Vanilla JS + Chart.js.
