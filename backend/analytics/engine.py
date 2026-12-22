"""
ModelScope transparent analytics engine.

Strict guarantees:
- Missing benchmark scores remain None / "N/A" — NEVER coerced to 0.
- Percentage price changes are only computed when units and conditions match.
- Blended API pricing formula is explicit: (3 * input + 1 * output) / 4.
- Electricity cost is NEVER fabricated when unmeasured.
- Cloud API inference and local self-hosted hardware are kept strictly separate.
"""

from __future__ import annotations

import math
from typing import Any

BLENDED_INPUT_WEIGHT = 3.0
BLENDED_OUTPUT_WEIGHT = 1.0

# Transparent composite intelligence weights (only evaluated over available scores)
COMPOSITE_WEIGHTS: dict[str, float] = {
    "coding": 0.30,
    "reasoning": 0.25,
    "math": 0.20,
    "knowledge": 0.15,
    "multimodal": 0.10,
}

# Bytes per parameter by quantization format (approximate industry standard)
QUANT_BYTES_PER_PARAM: dict[str, float] = {
    "FP16": 2.0,
    "BF16": 2.0,
    "FP8": 1.0,
    "INT8": 1.05,
    "Q8_0": 1.08,
    "Q6_K": 0.82,
    "Q5_K_M": 0.70,
    "Q4_K_M": 0.58,
    "INT4": 0.52,
    "Q3_K_M": 0.48,
    "Q2_K": 0.38,
}

REFERENCE_GPUS: list[dict[str, Any]] = [
    {"slug": "rtx-4060-8gb", "name": "8 GB GPU (RTX 4060)", "vram_gb": 8},
    {"slug": "rtx-4060ti-16gb", "name": "16 GB GPU (RTX 4060 Ti / T4)", "vram_gb": 16},
    {"slug": "rtx-4090-24gb", "name": "24 GB GPU (RTX 3090 / 4090)", "vram_gb": 24},
    {"slug": "dual-t4-32gb", "name": "2× T4 32 GB (Kaggle Free)", "vram_gb": 32},
    {"slug": "a6000-48gb", "name": "48 GB GPU (L40S / A6000)", "vram_gb": 48},
    {"slug": "a100-80gb", "name": "80 GB GPU (A100 / H100)", "vram_gb": 80},
]


def blended_price_per_1m(
    input_per_1m: float | None,
    output_per_1m: float | None,
    input_weight: float = BLENDED_INPUT_WEIGHT,
    output_weight: float = BLENDED_OUTPUT_WEIGHT,
) -> float | None:
    """Compute weighted blended price ($/1M tokens). Returns None if either side missing."""
    if input_per_1m is None or output_per_1m is None:
        return None
    total_weight = input_weight + output_weight
    if total_weight <= 0:
        return None
    return round((input_weight * input_per_1m + output_weight * output_per_1m) / total_weight, 6)


def comparable_price_change_pct(
    old_price: float | None,
    new_price: float | None,
    old_unit: str,
    new_unit: str,
    old_condition: str = "standard",
    new_condition: str = "standard",
) -> dict[str, Any]:
    """
    Calculate percentage price change ONLY when units and conditions match.
    Returns status='non_comparable' when units/conditions differ or baseline is 0/None.
    """
    if old_unit != new_unit or old_condition != new_condition:
        return {
            "comparable": False,
            "pct_change": None,
            "reason": f"Non-comparable unit/condition ({old_unit}/{old_condition} vs {new_unit}/{new_condition})",
        }
    if old_price is None or new_price is None:
        return {"comparable": False, "pct_change": None, "reason": "Missing price data"}
    if old_price == 0:
        if new_price == 0:
            return {"comparable": True, "pct_change": 0.0, "reason": "Both free ($0)"}
        return {"comparable": False, "pct_change": None, "reason": "Previous price was free ($0); % undefined"}
    pct = round(((new_price - old_price) / old_price) * 100.0, 2)
    return {"comparable": True, "pct_change": pct, "reason": "Exact unit and condition match"}


def transparent_composite_score(
    category_scores: dict[str, float | None],
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """
    Compute a transparent weighted intelligence index over ONLY available categories.
    Never treats missing scores as 0. Returns coverage ratio alongside score.
    """
    w = weights or COMPOSITE_WEIGHTS
    used_weight = 0.0
    weighted_sum = 0.0
    used_categories: list[str] = []
    missing_categories: list[str] = []

    for cat, weight in w.items():
        val = category_scores.get(cat)
        if val is None or (isinstance(val, float) and math.isnan(val)):
            missing_categories.append(cat)
            continue
        weighted_sum += val * weight
        used_weight += weight
        used_categories.append(cat)

    if used_weight == 0:
        return {
            "score": None,
            "coverage_pct": 0.0,
            "used_categories": [],
            "missing_categories": missing_categories,
            "formula": "No verified benchmark scores available (missing scores are never coerced to 0).",
        }

    score = round(weighted_sum / used_weight, 2)
    total_possible = sum(w.values())
    coverage = round((used_weight / total_possible) * 100.0, 1) if total_possible else 0.0
    return {
        "score": score,
        "coverage_pct": coverage,
        "used_categories": used_categories,
        "missing_categories": missing_categories,
        "formula": "Weighted average over available benchmark categories only; weights renormalized to sum=1.0.",
    }


def estimate_local_vram_gb(
    total_params_b: float,
    quantization: str = "Q4_K_M",
    context_tokens: int = 8192,
    overhead_gb: float = 1.2,
    kv_precision_bytes: float = 2.0,
    batch_size: int = 1,
) -> dict[str, Any]:
    """
    Estimate VRAM requirements for running an open-weight model locally.
    Clearly labeled as an estimate — distinct from measured benchmarks.
    """
    if total_params_b <= 0:
        raise ValueError("total_params_b must be positive")
    quant_key = quantization.upper()
    bpp = QUANT_BYTES_PER_PARAM.get(quant_key, QUANT_BYTES_PER_PARAM["Q4_K_M"])
    bs = max(1, min(128, int(batch_size or 1)))
    weights_gb = total_params_b * bpp

    # Approximate KV cache scaling proportional to sqrt-adjusted model size + context length * batch size
    kv_factor = max(0.08, (total_params_b / 7.0) ** 0.55)
    kv_cache_gb = (context_tokens / 4096.0) * 0.48 * kv_factor * (kv_precision_bytes / 2.0) * bs
    effective_overhead_gb = overhead_gb + max(0.0, (bs - 1) * 0.12)

    total_vram_gb = round(weights_gb + kv_cache_gb + effective_overhead_gb, 2)
    recommended_ram_gb = round(max(16.0, total_vram_gb * 1.25), 1)
    download_size_gb = round(weights_gb * 1.03, 2)

    gpu_fit = [
        {
            "slug": gpu["slug"],
            "name": gpu["name"],
            "vram_gb": gpu["vram_gb"],
            "fits": total_vram_gb <= gpu["vram_gb"],
            "headroom_gb": round(gpu["vram_gb"] - total_vram_gb, 2),
        }
        for gpu in REFERENCE_GPUS
    ]

    return {
        "total_params_b": total_params_b,
        "quantization": quant_key,
        "context_tokens": context_tokens,
        "batch_size": bs,
        "weights_gb": round(weights_gb, 2),
        "kv_cache_gb": round(kv_cache_gb, 2),
        "overhead_gb": round(effective_overhead_gb, 2),
        "estimated_vram_gb": total_vram_gb,
        "estimated_download_gb": download_size_gb,
        "recommended_system_ram_gb": recommended_ram_gb,
        "electricity_cost_usd": None,
        "electricity_note": "N/A — electricity cost is only displayed when physically measured.",
        "is_estimate": True,
        "gpu_fit": gpu_fit,
    }


def compute_value_ranking(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Rank models with BOTH a verified score and positive comparable API pricing.
    Formula: value_index = score / blended_price_per_1m (3:1 input:output).
    Free models ($0) are flagged separately to avoid division-by-zero distortion.
    """
    ranked = []
    for m in models:
        score = m.get("score")
        in_p = m.get("input_price_per_1m")
        out_p = m.get("output_price_per_1m")
        blended = blended_price_per_1m(in_p, out_p)
        if score is None or blended is None:
            continue
        if blended == 0:
            ranked.append({**m, "blended_price_per_1m": 0.0, "value_index": None, "value_note": "Free tier API ($0)"})
        else:
            ranked.append({
                **m,
                "blended_price_per_1m": blended,
                "value_index": round(score / blended, 2),
                "value_note": "Score / Blended $/1M (3:1 input:output)",
            })
    ranked.sort(key=lambda x: (x["value_index"] is None, -(x["value_index"] or 0)))
    return ranked


def build_comparison_matrix(models: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare 2 to 5 models across Intelligence, Efficiency, Specs, and Licensing."""
    if len(models) < 2 or len(models) > 5:
        raise ValueError("Comparison requires between 2 and 5 models.")

    def _best_index(values: list[float | int | None], higher_is_better: bool = True) -> int | None:
        valid = [(i, v) for i, v in enumerate(values) if v is not None]
        if len(valid) < 2:
            return None
        best = max(valid, key=lambda p: p[1]) if higher_is_better else min(valid, key=lambda p: p[1])
        return best[0]

    ctx_vals = [m.get("context_window") for m in models]
    in_vals = [m.get("input_price_per_1m") for m in models]
    out_vals = [m.get("output_price_per_1m") for m in models]
    blended_vals = [blended_price_per_1m(m.get("input_price_per_1m"), m.get("output_price_per_1m")) for m in models]
    swe_vals = [m.get("benchmarks", {}).get("swe-bench-verified") for m in models]
    swe_lite_vals = [m.get("benchmarks", {}).get("swe-bench-lite") for m in models]
    swe_multi_vals = [m.get("benchmarks", {}).get("swe-bench-multilingual") for m in models]
    param_vals = [m.get("total_params_b") for m in models]

    return {
        "model_count": len(models),
        "models": models,
        "sections": [
            {
                "id": "intelligence",
                "title": "Intelligence Benchmarks (Verified Public Sources)",
                "rows": [
                    {
                        "label": "SWE-bench Verified (%)",
                        "provenance": "independent / public",
                        "values": swe_vals,
                        "best_index": _best_index(swe_vals, True),
                        "unit": "%",
                    },
                    {
                        "label": "SWE-bench Lite (%)",
                        "provenance": "independent / public",
                        "values": swe_lite_vals,
                        "best_index": _best_index(swe_lite_vals, True),
                        "unit": "%",
                    },
                    {
                        "label": "SWE-bench Multilingual (%)",
                        "provenance": "independent / public",
                        "values": swe_multi_vals,
                        "best_index": _best_index(swe_multi_vals, True),
                        "unit": "%",
                    },
                ],
            },
            {
                "id": "pricing",
                "title": "Cloud API Pricing (Separate from Local Hardware)",
                "rows": [
                    {
                        "label": "Input Price ($/1M tokens)",
                        "provenance": "OpenRouter API",
                        "values": in_vals,
                        "best_index": _best_index(in_vals, False),
                        "unit": "USD/1M",
                    },
                    {
                        "label": "Output Price ($/1M tokens)",
                        "provenance": "OpenRouter API",
                        "values": out_vals,
                        "best_index": _best_index(out_vals, False),
                        "unit": "USD/1M",
                    },
                    {
                        "label": "Blended Price 3:1 ($/1M tokens)",
                        "provenance": "Calculated (3:1)",
                        "values": blended_vals,
                        "best_index": _best_index(blended_vals, False),
                        "unit": "USD/1M",
                    },
                ],
            },
            {
                "id": "specs",
                "title": "Technical Specifications",
                "rows": [
                    {
                        "label": "Context Window (tokens)",
                        "provenance": "OpenRouter / HF",
                        "values": ctx_vals,
                        "best_index": _best_index(ctx_vals, True),
                        "unit": "tokens",
                    },
                    {
                        "label": "Total Parameters (B)",
                        "provenance": "Model Metadata",
                        "values": param_vals,
                        "best_index": None,
                        "unit": "B",
                    },
                    {
                        "label": "Modalities",
                        "provenance": "OpenRouter API",
                        "values": [", ".join(m.get("input_modalities") or ["text"]) for m in models],
                        "best_index": None,
                        "unit": "",
                    },
                    {
                        "label": "Tool Calling",
                        "provenance": "OpenRouter API",
                        "values": ["Yes" if m.get("tool_calling") else "No / N/A" for m in models],
                        "best_index": None,
                        "unit": "",
                    },
                ],
            },
            {
                "id": "licensing",
                "title": "Licensing & Deployment",
                "rows": [
                    {
                        "label": "Distribution Type",
                        "provenance": "Registry",
                        "values": ["Open-Weight" if m.get("model_type") == "open_weight" else "Proprietary" for m in models],
                        "best_index": None,
                        "unit": "",
                    },
                    {
                        "label": "License",
                        "provenance": "HF / Provider",
                        "values": [m.get("license_name") or "N/A" for m in models],
                        "best_index": None,
                        "unit": "",
                    },
                    {
                        "label": "Weights Downloadable",
                        "provenance": "Hugging Face",
                        "values": ["Yes" if m.get("weights_available") else "No (Cloud API)" for m in models],
                        "best_index": None,
                        "unit": "",
                    },
                    {
                        "label": "GGUF Available",
                        "provenance": "Hugging Face",
                        "values": ["Yes" if m.get("gguf_available") else "No / N/A" for m in models],
                        "best_index": None,
                        "unit": "",
                    },
                ],
            },
        ],
        "notes": [
            "Missing benchmark scores are displayed as N/A and are never coerced to 0.",
            "Cloud API token prices apply to hosted endpoints only; open-weight models can also be self-hosted (see Efficiency & Hardware VRAM estimates).",
            "Electricity cost is never fabricated; shown as N/A unless physically measured.",
        ],
    }
