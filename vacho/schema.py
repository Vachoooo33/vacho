"""Common output schema shared by every platform.

Decision: one flat row shape (platform, campaign, date, spend, impressions,
clicks, results, cost_per_result) + `extra` for platform-specific metrics.
Claude can then compare/blend platforms without knowing each API's field
names, while nothing platform-specific (reach, VTR, channel type...) is lost.

Decision: `spend` is None (not 0) when a platform doesn't know spend (GA4).
0 would mean "we spent nothing", which is a different statement.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


def safe_div(num: float | None, den: float | None) -> float | None:
    if num is None or not den:
        return None
    return num / den


def money(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


@dataclass
class PerfRow:
    platform: str
    campaign: str
    date: str
    spend: float | None
    impressions: int | None
    clicks: int | None
    results: float
    cost_per_result: float | None = None
    level: str = "campaign"
    entity_id: str | None = None
    entity_name: str | None = None
    result_type: str | None = None
    currency: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.cost_per_result is None:
            self.cost_per_result = safe_div(self.spend, self.results)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["spend"] = money(self.spend)
        d["cost_per_result"] = money(self.cost_per_result)
        d["results"] = round(self.results, 2)
        return d


def totals(rows: list[PerfRow]) -> dict:
    """Additive totals only. Reach/frequency are NOT additive, so never summed."""
    spend_known = [r.spend for r in rows if r.spend is not None]
    spend = sum(spend_known) if spend_known else None
    results = sum(r.results for r in rows)
    ctr = safe_div(sum(r.clicks or 0 for r in rows), sum(r.impressions or 0 for r in rows))
    return {
        "spend": money(spend),
        "impressions": sum(r.impressions or 0 for r in rows),
        "clicks": sum(r.clicks or 0 for r in rows),
        "results": round(results, 2),
        "cost_per_result": money(safe_div(spend, results)),
        "ctr_pct": round(100 * ctr, 2) if ctr is not None else None,  # None: no impressions (GA4)
    }


def envelope(platform: str, dr, rows: list[PerfRow], max_rows: int, **meta: Any) -> dict:
    """Standard tool response. Rows sorted by spend desc and capped.

    Decision: cap rows (default 200) so a big ad-level pull doesn't flood
    Claude's context; totals are computed on ALL rows before truncation.
    """
    rows = sorted(rows, key=lambda r: (r.spend or 0, r.results), reverse=True)
    return {
        "platform": platform,
        "date_range": dr.as_dict(),
        **meta,
        "row_count": len(rows),
        "truncated": len(rows) > max_rows,
        "totals": totals(rows),
        "rows": [r.to_dict() for r in rows[:max_rows]],
    }
