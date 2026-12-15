"""Pydantic response models for the price API (Phase 1 "Fundament").

Named per-endpoint so Swagger UI (/v1/docs) shows the real response shape
instead of "any" -- see routes.py for how each is used.
"""
from pydantic import BaseModel


class WineSummary(BaseModel):
    """One row of /search or /wines/top -- both endpoints return the same
    shape (id/name/producer/region/lot_count), just ranked differently."""
    wine_id: int
    canonical_name: str
    producer: str | None
    region: str | None
    lot_count: int


class SearchResponse(BaseModel):
    results: list[WineSummary]


class TopWinesResponse(BaseModel):
    results: list[WineSummary]


class VintageEntry(BaseModel):
    vintage: int | None
    lot_count: int


class VintagesResponse(BaseModel):
    wine_id: int
    vintages: list[VintageEntry]


class ForecastQuantiles(BaseModel):
    """Matches db._empty_forecast()'s shape exactly, including the
    all-null case: a horizon with no row comes back with every quantile
    null and flags="INSUFFICIENT_DATA", never a missing key."""
    median: float | None
    q025: float | None
    q10: float | None
    q25: float | None
    q75: float | None
    q90: float | None
    q975: float | None
    # NULL when the forecast is a real calibrated band (no flag to
    # raise); only set to e.g. "INSUFFICIENT_DATA" when the Stufe-3
    # decision rule actually flags this horizon -- confirmed against
    # the real data shape in test_main.py's fixture.
    flags: str | None
    n_obs: int
    last_obs_date: str | None


class ForecastResponse(BaseModel):
    wine_id: int
    vintage: int | None
    size_class: float
    # Keys are the literal horizon strings "next"/"12m" -- not valid
    # Python identifiers, so this is a dict, not a model with named
    # fields (see data/forecast/build_price_forecasts.py's HORIZON_NEXT/
    # HORIZON_12M constants, which this API intentionally doesn't import).
    forecasts: dict[str, ForecastQuantiles]


class PriceObservation(BaseModel):
    lot_date: str
    price: float
    currency: str
    provider: str | None
    location: str | None


class PricesResponse(BaseModel):
    """Interim shape, not yet the fix for the exposure docs/data-api-
    security-plan.md's D1/Stufe 4 flags: this is the raw, unaggregated
    per-lot price series the UI happens to render today. Phase 1 only
    formalizes this existing shape with a schema; it does not add
    tiering/aggregation/redaction (that's Stufe 4, a later phase). Do not
    extend this model with more raw fields."""
    wine_id: int
    vintage: int | None
    prices: list[PriceObservation]
