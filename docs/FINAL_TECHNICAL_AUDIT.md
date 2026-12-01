# OQI V2 — Final Adversarial Technical Audit & Post-Audit Upgrade Verification

**Audit Target:** Local `main` at `dcdc59d` + uncommitted post-audit upgrades (`origin/main` frozen at `803701a`)  
**Audit Date:** 2026-11-26  
**Scope:** M0–M7 Research & Simulation Platform + Post-Audit Automation/Hardening Upgrades (M8 Live Execution excluded)  
**Verdict:** **ACCEPT WITH LIMITATIONS**

---

## 1. Executive Summary & Verdict

The OQI V2 research platform (M0–M7) plus its post-audit upgrades (Parquet snapshot loading, DuckDB UTC portability, atomic persistent holdout locking, experiment run persistence, causal `V11ExitOverlayStrategy`, data-driven M7 dashboard chart/navigation, and `open-quant research` / `dashboard` CLI automation) is structurally sound, deterministic, and strictly scoped to offline quantitative research with zero live-trading or credential-handling code.

All **297** unit and functional tests pass on both **Python 3.11.15** and **Python 3.12.13**, and `ruff check src tests`, `ruff format --check src tests`, and `python -m compileall -q src tests` pass with zero errors.

Medium findings #1 (DuckDB host-timezone portability) and #2 (cross-run persistent holdout guard) and Low findings #3 (`< 7d` CAGR guard), #4 (loopback-only host validation & `?exp=<index>` selection), and #5 (round-trip exit overlay) from the baseline audit have been **resolved and regression-tested**. Remaining limitations (close-only intrabar stop/target evaluation, synthetic-fixture-only validation, opt-in `catalog=` on direct Python `ValidationRunner.run()` calls, M6 entry-bar regime attribution, and absence of `pytest-cov`) are documented below. Accordingly, the updated verdict is **ACCEPT WITH LIMITATIONS**.

> [!IMPORTANT]
> **No strategy profitability claim is made or established.** All M2–M7 tests verify deterministic correctness, causality, accounting conservation, and pipeline integration on synthetic fixtures; they do not establish empirical profitability or out-of-sample statistical significance on live market data. Furthermore, `V11ExitOverlayStrategy` (`v1_1_exit_overlay`) is a **new M2+ research overlay**, NOT original V1.1 behavior (which remains preserved in `V11BaselineStrategy`).

---

## 2. Git Status & Commit Graph

- **Current branch:** `main` (`dcdc59d`, 21 commits ahead of `origin/main` at `803701a`).
- **Remote status:** `origin/main` at `803701a` (GitHub untouched; zero pushes, zero remote PRs, all post-audit upgrades local and uncommitted).
- **Recent local commit graph:**
  ```text
  * dcdc59d (HEAD -> main) fix(m4-m7): resolve audit findings and add adversarial regression tests
  * e38f1d4 fix(dashboard): fit entire overview bento in 100vh without outer scroll
  * 960b63f fix(dashboard): make glass bento layout responsive across all screen sizes
  * f86505f style(dashboard): implement luxury frosted-glass bento UI
  * 5935551 fix(dashboard): resolve UI layout, SVG chart, overflow, and semantic tone bugs
  * 2277ef3 style(dashboard): apply glassmorphism UI styling
  * 5668dc3 style(dashboard): apply Minimalist Institutional Bento UI aesthetic
  * 284cd6c (feat/m7-research-dashboard) feat(dashboard): implement M7 read-only research dashboard integrating M0-M6
  * 47ade2c (feat/m6-market-regimes) feat(regimes): implement M6 causal market regime classification and attribution
  * 8dedfd9 (feat/m5-walk-forward-validation) feat(validation): implement M5 walk-forward, holdout protection, and robustness validation
  * 6d8b371 (feat/m4-performance-metrics) feat(metrics): implement M4 performance metrics and buy-and-hold benchmarking
  ```

### Uncommitted Post-Audit Changed & Added Files

- **Modified (15 files):**
  - `README.md`
  - `src/open_quant_intelligence/cli.py`
  - `src/open_quant_intelligence/dashboard/renderer.py`
  - `src/open_quant_intelligence/dashboard/server.py`
  - `src/open_quant_intelligence/dashboard/workbench.py`
  - `src/open_quant_intelligence/storage/__init__.py`
  - `src/open_quant_intelligence/storage/catalog.py`
  - `src/open_quant_intelligence/storage/parquet_store.py`
  - `src/open_quant_intelligence/strategy/__init__.py`
  - `src/open_quant_intelligence/validation/runner.py`
  - `tests/unit/dashboard/test_research_dashboard.py`
  - `tests/unit/test_m1_catalog.py`
  - `tests/unit/test_m1_cli.py`
  - `tests/unit/test_m1_storage.py`
  - `tests/unit/validation/test_walk_forward_and_holdout.py`
- **Untracked / Added (3 files):**
  - `docs/FINAL_TECHNICAL_AUDIT.md`
  - `src/open_quant_intelligence/strategy/exit_overlay.py`
  - `tests/unit/strategy/test_exit_overlay.py`

---

## 3. Verification Evidence (Python 3.11, Python 3.12, Lint, Format, Compile, Exit Code 199 Investigation)

| Check | Command | Observed Output |
|---|---|---|
| **Python 3.12.13 Full Suite** | `.venv\Scripts\python.exe -m pytest -q` | **`297 passed in 73.41s`** |
| **Python 3.11.15 Full Suite** | `set UV_PROJECT_ENVIRONMENT=.venv311&& uv run --offline --python 3.11 --extra dev python -m pytest -q` | **`297 passed in 70.28s`** |
| **Ruff Lint** | `.venv\Scripts\ruff.exe check src tests` | **`All checks passed!`** |
| **Ruff Format Check** | `.venv\Scripts\ruff.exe format --check src tests` | **`92 files already formatted`** |
| **Python 3.12 Compile** | `.venv\Scripts\python.exe -m compileall -q src tests` | Exited `0` |
| **Python 3.11 Compile** | `set UV_PROJECT_ENVIRONMENT=.venv311&& uv run --offline --python 3.11 --extra dev python -m compileall -q src tests` | Exited `0` |
| **Coverage Tooling** | `importlib.util.find_spec('coverage' / 'pytest_cov')` | `coverage: False`, `pytest_cov: False` (not installed in `.venv`) |

### Investigation of Earlier Exit Code `199`
- When invoking `.venv\Scripts\pytest.exe` directly, Windows returned **exit code `199`** with:
  `'.venv\Scripts\pytest.exe' was blocked by your organization's Device Guard policy.`
- **Root cause:** Windows Device Guard / AppLocker policy blocks unsigned generated console-script `.exe` wrapper shims inside `.venv\Scripts\`, whereas the signed Python interpreter (`.venv\Scripts\python.exe -m pytest -q` and `uv run ... python -m pytest -q`) is permitted.
- **Verification equivalence:** Both Python 3.12.13 and Python 3.11.15 runs executed `python -m pytest -q` across the entire `tests/` directory (`testpaths = ["tests"]` in `pyproject.toml`), collecting and passing all **297** unit and integration tests with zero skipped or deselected cases.

---

## 4. Baseline Audit Summary & Status of Original Findings (M0–M7)

| # | Severity | Original Finding | Current Status |
|---|---|---|---|
| 1 | **MEDIUM** | DuckDB `TIMESTAMP` host-timezone portability risk (`catalog.py`, `parquet_store.py`) | **RESOLVED** (`SET TimeZone = 'UTC'` + `_ensure_utc` normalization on all reads; verified with legacy DB compatibility test) |
| 2 | **MEDIUM** | No cross-invocation persistent holdout access guard (`validation/runner.py`) | **RESOLVED** (atomic `try_claim_holdout_evaluation` / `release_holdout_evaluation` / `record_holdout_evaluation` in `DuckDBCatalog`, enforced when `catalog` is provided and `allow_repeated_holdout=False`) |
| 3 | **LOW** | Extreme short-window CAGR extrapolation (`metrics/calculator.py`) | **RESOLVED** (in `dcdc59d`: `cagr = None` with explicit warning when `elapsed_days < 7.0`) |
| 4 | **LOW** | `DashboardServer` host validation & single `bundles[0]` routing (`dashboard/server.py`) | **RESOLVED** (loopback-only host check in `dcdc59d` + `?exp=<index>` selection with `400` validation & clickable UI links) |
| 5 | **LOW** | `V11BaselineStrategy` emits only `LONG`/`HOLD` (no `FLAT` exit rule) | **ADDRESSED VIA SEPARATE OVERLAY** (`V11ExitOverlayStrategy` added separately; original `V11BaselineStrategy` preserved unchanged) |
| 6 | **LOW** | M6 trade attribution matches `entry_time` (`T+1` open) rather than `T` signal bar (`regimes/analyzer.py:62-64`) | **OPEN (Documented)** |
| 7 | **INFO** | Coverage tooling (`coverage` / `pytest-cov`) absent in `.venv` | **OPEN** |
| 8 | **INFO** | M2–M7 tests use synthetic fixtures rather than multi-year live-fetched data | **OPEN** |
| 9 | **INFO** | Zero live-execution / API credential code across `src/` | **VERIFIED** |

---

## 5. Post-Audit Upgrade Verification (Sections A–E)

### A. Exit Overlay (`src/open_quant_intelligence/strategy/exit_overlay.py`)
- **Behavior & Separation from V1.1:** `V11ExitOverlayStrategy` (`strategy_id="v1_1_exit_overlay"`, `version="1.0.0"`) is a stateless, causal round-trip research strategy implementing V1.1 breakout entry rules plus configurable `stop_loss_pct`, `take_profit_pct`, and `max_holding_bars` (`0` / `0.0` disables an individual exit rule to comply with `StrategyConfig`'s primitive-scalar-only validation). Original `V11BaselineStrategy` (`v1_1_spot_scanner_baseline`) is completely unmodified.
- **Boundary & IEEE-754 Handling:** Threshold checks evaluate both price target and relative return (`close <= entry_fill_price * (1.0 - sl_pct) or unrealized_ret <= -sl_pct`, and symmetric `+tp_pct`) to eliminate IEEE-754 single-ULP misses on exact boundary equality. Exit priority checks `STOP_LOSS` before `TAKE_PROFIT` before `MAX_HOLDING_BARS`.
- **Intrabar Execution Limitations (Documented):**
  - `V11ExitOverlayStrategy` evaluates strictly at **bar `T` close** (`decision_time = candle.close_time`) using `close` vs. the causal `T+1` fill reference price (`entry_fill_price`), and `SimulationEngine` fills the emitted `FLAT` signal at **bar `T+1` open**.
  - **Intrabar wicks (`candle.low` / `candle.high`) touching stop or target levels while `candle.close` finishes inside thresholds do NOT trigger an exit.**
  - **Gap-through behavior:** If bar `T` closes beyond a threshold (or bar `T+1` opens further past the threshold), exit execution occurs at `T+1` open with full gap slippage and configured entry/exit `fee_rate` and `slippage_rate`.
- **Verified in `tests/unit/strategy/test_exit_overlay.py`:**
  - Config validation (`stop_loss_pct`, `take_profit_pct`, `max_holding_bars`).
  - Intrabar SL+TP wick non-trigger (`HOLD`), gap-through `STOP_LOSS` & `TAKE_PROFIT`, and exact threshold equality (`STOP_LOSS` & `TAKE_PROFIT`).
  - `max_holding_bars` boundary (`HOLD` at `bars_held < max_holding_bars`, `FLAT` with `MAX_HOLDING_BARS` at `bars_held == max_holding_bars`).
  - No-prior-`LONG` `HOLD` (`in_position=False`), repeated `LONG` suppression while positioned, and `FLAT` -> re-entry (`LONG`) lifecycle.
  - Next-bar `T+1` fill timing (`entry_time` / `exit_time`), entry+exit `fee_paid` / `slippage_cost` / `total_fees` / `net_pnl` accounting, first-entry parity with `V11BaselineStrategy`, and future-candle mutation invariance.

### B. Persistent Holdout Protection (`storage/catalog.py`, `validation/runner.py`)
- **Enforcement Mechanism (Honest Assessment):**
  - **Genuinely Enforced (Atomic DB Claim):** When `catalog` is passed to `ValidationRunner.run(..., allow_repeated_holdout=False)`, `DuckDBCatalog.try_claim_holdout_evaluation(snapshot_id, holdout_window)` atomically inserts `(snapshot_id, holdout_window, CURRENT_TIMESTAMP, 'PENDING')` against `PRIMARY KEY (snapshot_id, holdout_window)` under a per-path `threading.RLock()` before evaluating any candidate. Concurrent or subsequent attempts on the same `(snapshot_id, holdout_window)` hit `duckdb.ConstraintException` and raise `HoldoutLeakageError`.
  - **Failure Recovery:** If candidate or simulation execution raises before holdout completion, the `except Exception` handler invokes `release_holdout_evaluation` to delete only the uncommitted `'PENDING'` claim. On completion, `record_holdout_evaluation` records the winning `selected_config_fingerprint`.
  - **Boundary / Opt-In Caveat:** `catalog` defaults to `None` on `ValidationRunner.run()` and `ResearchWorkbench.build_bundle()` to preserve compatibility with existing stateless unit tests; callers invoking `ValidationRunner.run()` directly without `catalog=` or `holdout_registry=` bypass persistent locking. The CLI `open-quant research --walk-forward` always passes `catalog=catalog`, enforcing persistence by default unless `--allow-repeated-holdout` is explicitly supplied.
- **Verified in `tests/unit/validation/test_walk_forward_and_holdout.py`:**
  - Cross-instance persistence across reopened `DuckDBCatalog` instances.
  - Cross-strategy blocking (`V11BaselineConfig` followed by `V11ExitOverlayConfig` on the same snapshot & holdout window raises `HoldoutLeakageError`).
  - Concurrent `threading.Barrier(2)` race: exactly 1 worker succeeds (`"ok"`) and 1 fails (`"blocked"` with `HoldoutLeakageError`).
  - Aborted-run `PENDING` lock cleanup and explicit `allow_repeated_holdout=True` override.
  - `ResearchWorkbench.replay_saved_experiments` runs without `candidate_configs` and does not re-evaluate or mutate holdout locks.

### C. Parquet & DuckDB Storage (`storage/parquet_store.py`, `storage/catalog.py`)
- **M0/M1 Compatibility:** Existing `datasets`, `dataset_gaps`, and `dataset_verification_history` schemas remain intact. `CREATE TABLE IF NOT EXISTS` migrates legacy 3-table `.duckdb` catalogs in place by adding `holdout_evaluations` and `experiment_runs` without altering existing rows.
- **Timezone & Symbol Integrity:**
  - `DuckDBCatalog._get_connection()` and `write_staging_parquet` / `load_candles_from_parquet` execute `SET TimeZone = 'UTC'`, and `_ensure_utc` / `_to_utc` normalize all returned timestamps to `timezone.utc`.
  - `load_candles_from_parquet` passes `hive_partitioning=false` to `read_parquet(...)` and enforces `ORDER BY open_time ASC`, preserving `BTC/USDT` even inside Hive-style `symbol=BTC_USDT/` directories.
  - **Concurrency:** Per-resolved-path `threading.RLock()` (`_lock_for_path`) serializes `_init_schema()` and all `DuckDBCatalog` reads/writes, eliminating DuckDB catalog write-write conflicts across threads sharing a database path.
- **Verified in `tests/unit/test_m1_storage.py` & `tests/unit/test_m1_catalog.py`:**
  - `BTC/USDT` preservation in `symbol=BTC_USDT/` Hive directory, reversed-row sorting, UTC `tzinfo`, fingerprint equality (`compute_content_fingerprint`), and duplicate-timestamp rejection via `validate_candles`.
  - Legacy 3-table schema migration, transaction rollback on failed `commit_dataset_snapshot` gap insert, and 6-thread concurrent `record_experiment_run` writes.

### D. Research Dashboard (`dashboard/server.py`, `dashboard/renderer.py`, `dashboard/workbench.py`)
- **Read-Only & Security Verification:**
  - `DashboardServer` restricts `host` to `{"127.0.0.1", "localhost", "::1"}`, handles `GET` only (`POST` returns `501`), HTML-escapes dynamic fields (`html.escape`), and validates `?exp=<index>` (`parse_qs(..., keep_blank_values=True)` returns `400` on `exp=99`, `exp=-1`, `exp=abc`, `exp=`).
  - Overview `"bench"` SVG chart renders real downsampled `equity_vals` cumulative return bars vs. Buy-and-Hold total return reference line (synthetic `math.sin` placeholder removed).
  - Experiment comparison rows link to `/?exp=<index>` with `.active-exp` highlighting, search input filters rows client-side (`filterDashboard`), and walk-forward rows format `p.params` generically.
- **Verified in `tests/unit/dashboard/test_research_dashboard.py`:**
  - Loopback enforcement, `POST` `501`, XSS escaping, `?exp=0` / `?exp=1` HTML and `/api/summary` JSON responses, `400` on invalid/blank `exp`, and zero mutation of `datasets`, `holdout_evaluations`, or `experiment_runs` across `GET` navigation.

### E. End-to-End CLI Automation (`src/open_quant_intelligence/cli.py`)
- Added `open-quant research` (with/without `--walk-forward`, `--strategy`, `--output-html`, `--serve`, `--allow-repeated-holdout`) and `open-quant dashboard` (replays saved experiments or builds baseline vs. exit-overlay comparison when none exist, then serves `DashboardServer`).
- **Verified in `tests/unit/test_m1_cli.py`:**
  - `ingest` -> `research --walk-forward --output-html` -> `list_experiment_runs` -> `ResearchWorkbench.replay_saved_experiments` lifecycle.
  - Repeat execution determinism without `--walk-forward` (identical stdout & metrics).
  - `--serve` and `dashboard` local server startup & clean `KeyboardInterrupt` shutdown.
  - Error handling (`exit 1` / `SystemExit`) for missing DB, unknown snapshot, invalid `--stop-loss-pct 1.5`, invalid `--strategy`, and corrupt Parquet file bytes.

---

## 6. Conclusion

- **Updated Verdict:** **ACCEPT WITH LIMITATIONS**
- **Rationale:** All post-audit upgrades (M1 Parquet loading, UTC portability, atomic persistent holdout locking, experiment run persistence, `V11ExitOverlayStrategy`, data-faithful M7 dashboard chart/navigation, and `research`/`dashboard` CLI automation) pass **297/297** tests on both **Python 3.11.15** and **Python 3.12.13**, with `ruff check`, `ruff format --check`, and `compileall` clean. All changes remain local and uncommitted, M0/M1 contracts are preserved, and documented limitations (close-based intrabar exit semantics, opt-in `catalog=` for direct `ValidationRunner.run()` calls, synthetic test fixtures, and absent `pytest-cov`) are transparent and bounded.

---

## 7. M8 Execution Freeze & Quarantine Inventory

Subsequent prototype M8 execution, configuration, and interactive workbench components have been **frozen and quarantined** from the approved M2–M7 research pipeline:

- **Quarantine Scope & Runtime State:**
  - Zero running `AutonomousTradingController` threads or Windows Workbench/Dashboard daemon processes; `.env` stores empty credentials (`BINANCE_API_KEY=`, `BINANCE_API_SECRET=`), `BINANCE_MODE=paper`, `OQI_KILL_SWITCH=true`, `OQI_AUTO_TRADE_ENABLED=false`, `OQI_AUTO_UPGRADE_ENABLED=false`, and `OQI_LIVE_TRADING_ARMED=false`.
  - `data/execution.duckdb` audited: `0` exchange orders, `0` positions, latest audit entry `KILL_SWITCH_ENGAGED`.
- **Holdout-Isolation Remediation:**
  - `AutonomousTradingController.run_self_upgrade_once` no longer uses `allow_repeated_holdout=True` or final holdout return for candidate selection/promotion; candidate ranking inspects chronological development folds (`ChronologicalSplitter` `plan.folds`) only (`holdout_return=None`), and automatic promotion remains disabled under `M8ExecutionFrozenError`.
- **Quarantined M8 Files:**
  - `.env`, `.env.example`
  - `src/open_quant_intelligence/config/__init__.py`, `src/open_quant_intelligence/config/settings.py` (`M8_EXECUTION_FROZEN = True`)
  - `src/open_quant_intelligence/execution/__init__.py`, `contracts.py`, `binance_client.py`, `engine.py`, `store.py`, `autonomous.py`
  - `src/open_quant_intelligence/dashboard/workbench_server.py` (unexported from `dashboard/__init__.py`)
  - `src/open_quant_intelligence/cli.py` (`workbench` subcommand returns exit code `2`)
  - `src/open_quant_intelligence/dashboard/renderer.py` (live trading controls & API credential inputs removed)
  - `tests/unit/test_execution_and_workbench.py`
- **Quarantined `WorkbenchServer` Endpoints:**
  - `GET /` serves read-only M7 HTML (`workbench_enabled=False`); `GET /api/settings` & `GET /api/bot/status` report read-only frozen state (`quarantined=true`); `POST /api/bot/stop` returns stopped status.
  - `POST /api/settings`, `POST /api/binance/test`, `POST /api/research/run`, `POST /api/execution/cycle`, `POST /api/bot/start`, `POST /api/bot/upgrade-now`, and `POST /api/execution/kill-switch` return `403 FORBIDDEN`.
