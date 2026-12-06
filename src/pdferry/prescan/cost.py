"""Cost + time estimate (roadmap §6.2; configurable per-provider pricing).

Prices come from config (`llm.providers.<name>.input_price_per_1m/output_price_per_1m`),
never hard-coded. If pricing is 0/unknown, cost is reported as null + note, not invented.
"""

from __future__ import annotations

from pydantic import BaseModel

from ..config import ProviderProfile
from .stats import DocumentStats


class CostEstimate(BaseModel):
    source_tokens: int
    estimated_output_tokens: int
    estimated_total_tokens: int
    input_price_per_1m: float
    output_price_per_1m: float
    estimated_cost_usd: float | None  # None if pricing unknown
    cost_known: bool
    estimated_time_seconds: float
    time_seconds_per_1k_tokens: float
    output_token_ratio: float
    note: str = ""


def estimate_cost_time(
    stats: DocumentStats,
    profile: ProviderProfile,
    *,
    output_token_ratio: float = 1.0,
    time_seconds_per_1k_tokens: float = 2.0,
    translation_passes: int = 1,
) -> CostEstimate:
    source_tokens = stats.source_token_count
    # Output tokens for translation ~ ratio * source; target language may differ. Configurable.
    est_output = round(source_tokens * output_token_ratio)
    total = source_tokens + est_output
    in_price = profile.input_price_per_1m or 0.0
    out_price = profile.output_price_per_1m or 0.0
    pricing_known = (profile.input_price_per_1m or 0) > 0 or (profile.output_price_per_1m or 0) > 0
    cost = (
        (source_tokens / 1_000_000 * in_price + est_output / 1_000_000 * out_price) * translation_passes
        if pricing_known
        else None
    )
    # prescan itself also costs LLM tokens; note separately, not added silently.
    est_time = (total / 1000.0) * time_seconds_per_1k_tokens * translation_passes
    note = (
        "estimate only; token count uses model tokenizer if available else documented approximation; "
        "pricing from config; prescan LLM calls not included in translation-cost line"
    )
    return CostEstimate(
        source_tokens=source_tokens,
        estimated_output_tokens=est_output,
        estimated_total_tokens=total,
        input_price_per_1m=in_price,
        output_price_per_1m=out_price,
        estimated_cost_usd=(round(cost, 6) if cost is not None else None),
        cost_known=pricing_known,
        estimated_time_seconds=round(est_time, 2),
        time_seconds_per_1k_tokens=time_seconds_per_1k_tokens,
        output_token_ratio=output_token_ratio,
        note=note,
    )
