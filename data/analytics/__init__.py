"""Wine analytics package: historical performance (CAGR-style) and
volatility per (wine_ref_id, vintage), plus a country-level rollup.

Reads the master DB read-only for its SELECTs; writes only to its own
two tables (``wine_analytics``, ``country_analytics``), never back into
``lots``/``wines`` -- same "read-only except for the one table this
build step owns" convention as data/forecast/.

See docs/analytics-methodology.md for the full, user-facing methodology
writeup (why year-median series, why CAGR from first-to-peak rather than
first-to-last, why volatility here is a raw std-dev of log-returns and
not an annualized figure).
"""
