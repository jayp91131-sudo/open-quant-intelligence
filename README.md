# Open Quant Intelligence (V2)

**Milestones M0–M7: Offline Quantitative Research & Simulation Platform**

Open Quant Intelligence is a research-first quantitative cryptocurrency research platform designed for reproducible strategy evaluation, time-series integrity, and transparent data quality auditing.

> **CRITICAL DISCLAIMER**: This repository is research software. It is **NOT** a live trading bot, does not place orders, does not contain exchange API credentials, does not execute trades, and does not provide financial or investment advice. Live order execution (M8) is explicitly out of scope.

## Implemented Scope (M0–M7)

- **M0 — Domain Contracts & Validation**: `src/` package layout (`Python >=3.11, <3.13`), immutable `Candle`, `MarketIdentity`, and `SupportedTimeframe` models, half-open `[open_time, close_time)` UTC validation, explicit gap reporting, and `open-quant validate` CLI.
- **M1 — Public Data Ingestion & Storage**: Read-only CCXT Binance spot adapter, pagination, clock/close-time checks, recovery manifests, atomic no-clobber Parquet storage, and DuckDB catalog (`SET TimeZone = 'UTC'` + UTC normalization).
- **M2 — Strategy Framework & V1.1 Baseline**: Two-stage causal `StrategyEvaluator` bound to committed M1 snapshots and `V11BaselineStrategy` (`1h`, `REJECT_INTERNAL_GAPS`, `LONG`/`HOLD`).
- **M3 — Simulation Engine**: Event-driven spot `SimulationEngine` with `T+1` next-bar open execution, fee/slippage modeling, and per-bar equity conservation invariants.
- **M4 — Performance Metrics & Benchmarking**: `MetricsCalculator` (with short-window `< 7d` CAGR guard) and aligned Buy-and-Hold benchmarking.
- **M5 — Walk-Forward & Holdout Validation**: Chronological `ChronologicalSplitter` and `ValidationRunner` with in-memory and persistent `DuckDBCatalog` holdout locks.
- **M6 — Market Regimes**: Causal bar-by-bar regime classification (`Trend`, `Volatility`, `Momentum`, `Volume`, `Composite`) and trade attribution (`ml_model_used=False`).
- **M7 — Research Dashboard**: Read-only loopback `DashboardServer` (`GET /`, `/?exp=<index>`, `/api/summary`) and self-contained HTML bento renderer.

## Time Semantics Contract

Candle intervals strictly use the **half-open interval convention** `[open_time, close_time)`:
- `open_time` is the **inclusive start instant** (e.g. `10:00:00Z`).
- `close_time` is the **exclusive upper boundary instant** (`11:00:00Z` for `1h`).
- All trades where `10:00:00Z <= t < 11:00:00Z` belong to this candle. A trade at exactly `11:00:00Z` belongs strictly to the subsequent `11:00` candle.
- In adjacent continuous series, `candle[i].close_time == candle[i+1].open_time`.

## Installation

### Prerequisites
- Python 3.11 or 3.12

### Editable Install (Development Mode)
```bash
python -m pip install -e ".[dev]"
```

## Running Verification Commands

```bash
# 1. Run unit tests
pytest -q

# 2. Run Ruff linter
ruff check .

# 3. Verify Python bytecode compilation
python -m compileall -q src tests

# 4. Run the CSV validator CLI
open-quant validate path/to/candles.csv
# or directly
open-quant-validate path/to/candles.csv
# or via Python module
python -m open_quant_intelligence.cli validate path/to/candles.csv

# 5. Run end-to-end M2-M7 research and open the read-only dashboard
open-quant research --snapshot BTC/USDT --walk-forward --output-html report.html
open-quant dashboard --snapshot BTC/USDT --port 8080
```

## Canonical CSV Specification

Required columns:
```csv
exchange_id,market_type,symbol,timeframe,open_time,open,high,low,close,base_volume
```

Example valid row:
```csv
binance,spot,BTC/USDT,1h,2026-01-01T00:00:00Z,50000.0,50500.0,49800.0,50200.0,123.45
```

## Roadmap

- **M0**: Project bootstrap and domain contracts (**Completed**)
- **M1**: Public data adapter and ingestion (CCXT Binance public data, Parquet storage, DuckDB catalog) (**Completed**)
- **M2**: Strategy interface and baseline migration (**Completed**)
- **M3**: Research simulation engine (**Completed**)
- **M4**: Performance metrics and benchmarking (**Completed**)
- **M5**: Robust validation (walk-forward, persistent holdouts) (**Completed**)
- **M6**: Market regimes and optional ML (**Completed — causal rule-based baseline, ML omitted**)
- **M7**: Research dashboard (**Completed — read-only loopback UI**)
- **M8**: Live execution (Excluded; requires separate future engineering, security, and governance approvals)
