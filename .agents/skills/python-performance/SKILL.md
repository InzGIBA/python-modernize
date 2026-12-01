---
name: python-performance
description: Evidence. Use when assessing scan latency, throughput, memory, or startup claims, or changing the parallel runner.
---

# Performance evidence

- Fix workload, bounds, metric, and baseline before optimizing; measure with `uv run python -m xtask.bench` on the release configuration and report variance.
- Budgets: `guidelines list --format compact` must stay under ~5 KB for `--impact high`; the scanner targets `>= 1,000 files/s` on the stdlib corpus; startup (catalog load) under 50 ms.
- Prefilter rules by substring needles before parsing positions; build parent maps and tokenize comments lazily.
- Keep the process pool optional and thresholded (`--jobs`); measure serial vs. parallel before changing the threshold.
- Treat static audits as hypotheses until measured; keep the simpler implementation when results are inconclusive.
