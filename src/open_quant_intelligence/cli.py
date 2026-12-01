"""Command-line interface for Open Quant Intelligence."""

import argparse
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from open_quant_intelligence.analytics import QuantDiagnosticsEngine
from open_quant_intelligence.dashboard.renderer import render_dashboard_html
from open_quant_intelligence.dashboard.server import DashboardServer
from open_quant_intelligence.dashboard.workbench import ResearchWorkbench
from open_quant_intelligence.data.validation import validate_candle_csv
from open_quant_intelligence.domain.timeframe import SupportedTimeframe
from open_quant_intelligence.ingestion.pipeline import IngestionPipeline, IngestionRequest
from open_quant_intelligence.ingestion.time_utils import (
    datetime_to_epoch_ms,
    epoch_ms_to_datetime,
)
from open_quant_intelligence.simulation.contracts import SimulationConfig
from open_quant_intelligence.storage.catalog import DuckDBCatalog
from open_quant_intelligence.storage.fingerprint import compute_file_sha256
from open_quant_intelligence.storage.manifest import DurabilityMode
from open_quant_intelligence.strategy.baseline import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.strategy.contracts import Strategy, StrategyConfig
from open_quant_intelligence.strategy.exit_overlay import V11ExitOverlayConfig, V11ExitOverlayStrategy


def _parse_timestamp(ts_val: str) -> int:
    """Parse ISO-8601 string or numeric millisecond string into epoch milliseconds."""
    val = ts_val.strip()
    if val.isdigit():
        return int(val)
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    dt = datetime.fromisoformat(val)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return datetime_to_epoch_ms(dt)


def build_parser() -> argparse.ArgumentParser:
    """Construct argument parser for the Open Quant Intelligence CLI."""
    parser = argparse.ArgumentParser(
        prog="open-quant",
        description="Open Quant Intelligence (V2) — Local Quantitative Research Foundation",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # 1. Validate subcommand (M0 legacy compatibility)
    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate an OHLCV candle CSV file against canonical data contracts.",
    )
    validate_parser.add_argument(
        "path",
        type=str,
        help="Path to the OHLCV CSV file to validate.",
    )
    validate_parser.add_argument(
        "--fail-on-gaps",
        action="store_true",
        default=False,
        help="Fail validation with non-zero exit code if any missing-candle intervals are detected.",
    )
    validate_parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        default=False,
        help="Suppress detailed output; only print error status.",
    )

    # 2. Ingest subcommand (M1)
    ingest_parser = subparsers.add_parser(
        "ingest",
        help="Ingest historical public market data into local canonical storage.",
    )
    ingest_parser.add_argument(
        "--exchange",
        type=str,
        default="binance",
        help="Target exchange identifier (default: binance).",
    )
    ingest_parser.add_argument(
        "--symbol",
        type=str,
        required=True,
        help="Market symbol pair (e.g. BTC/USDT).",
    )
    ingest_parser.add_argument(
        "--timeframe",
        type=str,
        required=True,
        choices=[tf.value for tf in SupportedTimeframe],
        help="Timeframe interval (e.g. 1m, 5m, 15m, 30m, 1h, 4h, 1d).",
    )
    ingest_parser.add_argument(
        "--since",
        type=str,
        required=True,
        help="Start timestamp (ISO-8601 or epoch ms).",
    )
    ingest_parser.add_argument(
        "--until",
        type=str,
        required=True,
        help="Exclusive end timestamp (ISO-8601 or epoch ms).",
    )
    ingest_parser.add_argument(
        "--output-dir",
        type=str,
        default="data",
        help="Base root data directory (default: data).",
    )
    ingest_parser.add_argument(
        "--fail-on-gaps",
        action="store_true",
        default=False,
        help="Exit with error if dataset contains any missing intervals.",
    )
    ingest_parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Force re-query exchange even if committed snapshot already exists.",
    )
    ingest_parser.add_argument(
        "--durability-mode",
        type=str,
        default="degraded_allowed",
        choices=["strict", "degraded_allowed"],
        help="Durability enforcement mode: strict (fail on sync failure) or degraded_allowed (default).",
    )

    # 3. Datasets subcommand (M1)
    datasets_parser = subparsers.add_parser(
        "datasets",
        help="Inspect and verify local dataset catalog snapshots.",
    )
    datasets_sub = datasets_parser.add_subparsers(dest="datasets_subcommand", help="Dataset operations")

    list_parser = datasets_sub.add_parser("list", help="List registered dataset snapshots.")
    list_parser.add_argument("--symbol", type=str, default=None, help="Filter by symbol.")
    list_parser.add_argument("--timeframe", type=str, default=None, help="Filter by timeframe.")
    list_parser.add_argument("--status", type=str, default=None, help="Filter by quality status.")
    list_parser.add_argument("--db-path", type=str, default="data/catalog.duckdb", help="Path to catalog.duckdb.")

    inspect_parser = datasets_sub.add_parser("inspect", help="Inspect dataset details and gap events.")
    inspect_parser.add_argument("identifier", type=str, help="Snapshot ID, content fingerprint, or ingestion UUID.")
    inspect_parser.add_argument("--db-path", type=str, default="data/catalog.duckdb", help="Path to catalog.duckdb.")

    verify_parser = datasets_sub.add_parser("verify", help="Verify physical Parquet integrity against catalog.")
    verify_parser.add_argument("identifier", type=str, help="Snapshot ID, content fingerprint, or ingestion UUID.")
    verify_parser.add_argument("--db-path", type=str, default="data/catalog.duckdb", help="Path to catalog.duckdb.")

    # 4. Research subcommand (M2-M7)
    research_parser = subparsers.add_parser(
        "research",
        help="Run end-to-end M2-M6 research simulation and optional walk-forward validation on a snapshot.",
    )
    research_parser.add_argument("--snapshot", type=str, required=True, help="Snapshot ID, fingerprint, or symbol.")
    research_parser.add_argument("--db-path", type=str, default="data/catalog.duckdb", help="Path to catalog.duckdb.")
    research_parser.add_argument("--label", type=str, default=None, help="Experiment label.")
    research_parser.add_argument(
        "--strategy",
        type=str,
        default="v11_exit_overlay",
        choices=["v11_baseline", "v11_exit_overlay"],
        help="Strategy to evaluate (default: v11_exit_overlay).",
    )
    research_parser.add_argument("--volume-multiple", type=float, default=2.0, help="Relative volume threshold.")
    research_parser.add_argument("--breakout-lookback", type=int, default=20, help="High breakout lookback bars.")
    research_parser.add_argument("--stop-loss-pct", type=float, default=0.03, help="Exit overlay stop-loss fraction.")
    research_parser.add_argument(
        "--take-profit-pct",
        type=float,
        default=0.06,
        help="Exit overlay take-profit fraction.",
    )
    research_parser.add_argument("--max-holding-bars", type=int, default=48, help="Exit overlay max holding bars.")
    research_parser.add_argument("--initial-cash", type=float, default=10_000.0, help="Initial simulation cash.")
    research_parser.add_argument("--fee-rate", type=float, default=0.001, help="One-way fee rate.")
    research_parser.add_argument("--slippage-rate", type=float, default=0.001, help="One-way slippage rate.")
    research_parser.add_argument(
        "--walk-forward",
        action="store_true",
        default=False,
        help="Run walk-forward candidate sensitivity and holdout validation.",
    )
    research_parser.add_argument(
        "--allow-repeated-holdout",
        action="store_true",
        default=False,
        help="Override persistent holdout lock for exploratory re-runs.",
    )
    research_parser.add_argument(
        "--output-html",
        type=str,
        default=None,
        help="Write standalone dashboard HTML report.",
    )
    research_parser.add_argument(
        "--serve",
        action="store_true",
        default=False,
        help="Launch local M7 dashboard server.",
    )
    research_parser.add_argument("--host", type=str, default="127.0.0.1", help="Loopback host for --serve.")
    research_parser.add_argument("--port", type=int, default=8080, help="Port for --serve.")

    # 5. Dashboard subcommand (M7)
    dash_parser = subparsers.add_parser(
        "dashboard",
        help="Launch the read-only M7 research dashboard for persisted experiments on a snapshot.",
    )
    dash_parser.add_argument("--snapshot", type=str, required=True, help="Snapshot ID, fingerprint, or symbol.")
    dash_parser.add_argument("--db-path", type=str, default="data/catalog.duckdb", help="Path to catalog.duckdb.")
    dash_parser.add_argument("--host", type=str, default="127.0.0.1", help="Loopback host (default: 127.0.0.1).")
    dash_parser.add_argument("--port", type=int, default=8080, help="Port (default: 8080).")

    # 6. Interactive Workbench subcommand (Settings + Real Binance + M8)
    wb_parser = subparsers.add_parser(
        "workbench",
        help="Launch interactive Workbench UI with Binance API settings, real ingestion, and risk-gated execution.",
    )
    wb_parser.add_argument("--data-dir", type=str, default="data", help="Root data directory (default: data).")
    wb_parser.add_argument("--env-file", type=str, default=".env", help="Local .env settings file (default: .env).")
    wb_parser.add_argument("--snapshot", type=str, default=None, help="Optional snapshot ID or symbol to preload.")
    wb_parser.add_argument("--host", type=str, default="127.0.0.1", help="Loopback host (default: 127.0.0.1).")
    wb_parser.add_argument("--port", type=int, default=8080, help="Port (default: 8080).")

    return parser


def handle_validate(args: argparse.Namespace) -> int:
    """Handle validate subcommand."""
    target_path = Path(args.path)
    result = validate_candle_csv(target_path, fail_on_gaps=args.fail_on_gaps)

    if not args.quiet:
        print(result.summary())

    if result.is_valid:
        return 0
    else:
        if args.quiet:
            print(f"FAILED: {len(result.errors)} errors, {len(result.gaps)} gaps", file=sys.stderr)
        return 1


def handle_ingest(args: argparse.Namespace) -> int:
    """Handle ingest subcommand."""
    try:
        since_ms = _parse_timestamp(args.since)
        until_ms = _parse_timestamp(args.until)
        timeframe = SupportedTimeframe(args.timeframe)
    except Exception as e:
        print(f"Error parsing ingestion arguments: {e}", file=sys.stderr)
        return 1

    durability_mode = DurabilityMode.STRICT if args.durability_mode == "strict" else DurabilityMode.DEGRADED_ALLOWED

    request = IngestionRequest(
        exchange_id=args.exchange,
        symbol=args.symbol,
        timeframe=timeframe,
        since_ms=since_ms,
        until_ms=until_ms,
        fail_on_gaps=args.fail_on_gaps,
        force=args.force,
        durability_mode=durability_mode,
    )

    try:
        pipeline = IngestionPipeline(output_dir=args.output_dir, durability_mode=durability_mode)
    except TypeError:
        # Compatibility with mocks that only accept output_dir
        pipeline = IngestionPipeline(output_dir=args.output_dir)

    try:
        res = pipeline.ingest(request)
    except Exception as err:
        print(f"Ingestion failed: {err}", file=sys.stderr)
        return 1

    req_since_str = epoch_ms_to_datetime(since_ms).isoformat()
    req_until_str = epoch_ms_to_datetime(until_ms).isoformat()
    first_open_str = res.actual_first_open.isoformat() if res.actual_first_open else "None"
    last_close_str = res.actual_last_close.isoformat() if res.actual_last_close else "None"
    missing = res.quality_report.missing_intervals

    print("=" * 60)
    print("Open Quant Intelligence — Historical Ingestion Report")
    print("=" * 60)
    print(f"Snapshot ID:           {res.snapshot_id}")
    print(f"Ingestion UUID:        {res.ingestion_uuid}")
    print(f"Exchange:              {res.manifest.exchange_id} (public vision cluster)")
    market_tf = f"Market: {res.manifest.market_type} | Timeframe: {res.manifest.timeframe}"
    print(f"Symbol:                {res.manifest.symbol} | {market_tf}")
    print(f"Requested Range (UTC): {req_since_str} -> {req_until_str}")
    print(f"Coverage Range (UTC):  {first_open_str} -> {last_close_str}")
    print(f"Expected Intervals:    {res.quality_report.expected_records}")
    print(f"Recorded Intervals:    {res.quality_report.record_count} ({missing} missing)")
    print(f"Ingestion Status:      {res.ingestion_status}")
    print(f"Quality Status:        {res.quality_report.status.value}")
    print(f"Content Fingerprint:   {res.content_fingerprint}")
    print(f"Parquet Artifact:      {res.parquet_artifact_path or 'None (EMPTY dataset)'}")
    print(f"Artifact SHA-256:      {res.parquet_artifact_sha256 or 'None (EMPTY dataset)'}")
    print(f"Catalog Record:        REGISTERED ({pipeline.catalog.db_path})")
    durability_str = (
        f"{res.durability_status} ({res.durability_warning})" if res.durability_warning else res.durability_status
    )
    print(f"Durability Status:     {durability_str}")
    print("=" * 60)

    if args.fail_on_gaps and res.quality_report.status.value == "GAP_CONTAINING":
        return 1

    return 0


def handle_datasets(args: argparse.Namespace) -> int:
    """Handle datasets inspect/list/verify subcommands."""
    sub = args.datasets_subcommand
    db_path = Path(args.db_path)
    if not db_path.exists():
        print(f"Catalog database not found at {db_path}", file=sys.stderr)
        return 1

    catalog = DuckDBCatalog(db_path)

    if sub == "list":
        records = catalog.list_datasets(
            symbol=args.symbol,
            timeframe=args.timeframe,
            quality_status=args.status,
        )
        if not records:
            print("No datasets found matching criteria.")
            return 0

        print(f"{'Snapshot ID':<20} {'Symbol':<12} {'TF':<6} {'Quality':<16} {'Records':<10} {'Ingested At'}")
        print("-" * 80)
        for r in records:
            ingested_str = r.ingested_at.strftime("%Y-%m-%d %H:%M:%S")
            line = (
                f"{r.snapshot_id:<20} {r.symbol:<12} {r.timeframe:<6} "
                f"{r.quality_status:<16} {r.record_count:<10} {ingested_str}"
            )
            print(line)
        return 0

    elif sub == "inspect":
        record = catalog.find_by_id_or_fingerprint(args.identifier)
        if not record:
            print(f"Dataset '{args.identifier}' not found in catalog.", file=sys.stderr)
            return 1

        gaps = catalog.get_gaps(record.snapshot_id)
        print("=" * 60)
        print(f"Dataset Snapshot: {record.snapshot_id}")
        print("=" * 60)
        print(f"Identity:            {record.dataset_identity}")
        print(f"Exchange / Market:   {record.exchange_id} / {record.market_type}")
        print(f"Symbol / Timeframe:  {record.symbol} / {record.timeframe}")
        print(f"Requested Window:    {record.requested_since.isoformat()} -> {record.requested_until.isoformat()}")
        print(f"Coverage Window:     {record.actual_first_open} -> {record.actual_last_close}")
        print(f"Expected Records:    {record.expected_records}")
        print(f"Actual Records:      {record.record_count}")
        print(f"Missing Intervals:   {record.missing_intervals}")
        print(f"Quality Status:      {record.quality_status}")
        print(f"Content SHA-256:     {record.content_fingerprint_sha256}")
        print(f"Parquet Path:        {record.file_path or 'None'}")
        print(f"Parquet SHA-256:     {record.file_sha256 or 'None'}")
        print(f"Parquet Size:        {record.file_size_bytes or 0} bytes")
        print(f"CCXT Version:        {record.ccxt_version}")
        print(f"Ingested At:         {record.ingested_at.isoformat()}")

        if gaps:
            print("-" * 60)
            print(f"Gap Events ({len(gaps)} total):")
            for g in gaps:
                exp_s = g["expected_open"]
                sub_s = g["subsequent_open"]
                cnt = g["missing_count"]
                print(f"  [{g['gap_type']}] expected={exp_s} subsequent={sub_s} missing={cnt}")
        print("=" * 60)
        return 0

    elif sub == "verify":
        record = catalog.find_by_id_or_fingerprint(args.identifier)
        if not record:
            print(f"Dataset '{args.identifier}' not found in catalog.", file=sys.stderr)
            return 1

        verification_id = f"ver_{uuid.uuid4().hex[:12]}"

        if record.quality_status == "EMPTY":
            catalog.record_verification(
                verification_id=verification_id,
                snapshot_id=record.snapshot_id,
                result="VERIFIED_EMPTY",
                computed_file_sha256=None,
            )
            print(f"VERIFIED: Dataset {record.snapshot_id} is an immutable EMPTY snapshot (no physical file expected).")
            return 0

        if not record.file_path:
            catalog.record_verification(
                verification_id=verification_id,
                snapshot_id=record.snapshot_id,
                result="FAILED_NO_PATH",
                error_message="Catalog record missing file_path",
            )
            print(f"FAILED: Snapshot {record.snapshot_id} missing file path in catalog.", file=sys.stderr)
            return 1

        file_path = Path(record.file_path)
        if not file_path.exists():
            catalog.record_verification(
                verification_id=verification_id,
                snapshot_id=record.snapshot_id,
                result="FAILED_FILE_MISSING",
                error_message=f"File not found on disk: {file_path}",
            )
            print(f"FAILED: Parquet file {file_path} does not exist.", file=sys.stderr)
            return 1

        computed_sha = compute_file_sha256(file_path)
        if computed_sha == record.file_sha256:
            catalog.record_verification(
                verification_id=verification_id,
                snapshot_id=record.snapshot_id,
                result="VERIFIED_MATCH",
                computed_file_sha256=computed_sha,
            )
            print(f"VERIFIED: Parquet artifact checksum matches catalog ({computed_sha}).")
            return 0
        else:
            catalog.record_verification(
                verification_id=verification_id,
                snapshot_id=record.snapshot_id,
                result="FAILED_HASH_MISMATCH",
                computed_file_sha256=computed_sha,
                error_message=f"Computed {computed_sha} != expected {record.file_sha256}",
            )
            print(f"FAILED: Checksum mismatch! Disk={computed_sha}, Catalog={record.file_sha256}", file=sys.stderr)
            return 1

    return 1


def _build_strategy_spec(
    args: argparse.Namespace,
) -> tuple[StrategyConfig, list[StrategyConfig] | None, object]:
    if args.strategy == "v11_baseline":
        cfg: StrategyConfig = V11BaselineConfig(
            volume_multiple=args.volume_multiple,
            breakout_lookback=args.breakout_lookback,
        )

        def _factory_base(c: StrategyConfig) -> Strategy:
            return V11BaselineStrategy(c)  # type: ignore[arg-type, return-value]

        candidates: list[StrategyConfig] | None = (
            [
                V11BaselineConfig(
                    volume_multiple=max(0.5, args.volume_multiple - 0.3),
                    breakout_lookback=args.breakout_lookback,
                ),
                cfg,
                V11BaselineConfig(
                    volume_multiple=args.volume_multiple + 0.5,
                    breakout_lookback=args.breakout_lookback,
                ),
            ]
            if args.walk_forward
            else None
        )
        return cfg, candidates, _factory_base

    cfg = V11ExitOverlayConfig(
        volume_multiple=args.volume_multiple,
        breakout_lookback=args.breakout_lookback,
        stop_loss_pct=args.stop_loss_pct,
        take_profit_pct=args.take_profit_pct,
        max_holding_bars=args.max_holding_bars,
    )

    def _factory_exit(c: StrategyConfig) -> Strategy:
        return V11ExitOverlayStrategy(c)  # type: ignore[arg-type, return-value]

    candidates = (
        [
            V11ExitOverlayConfig(
                volume_multiple=max(0.5, args.volume_multiple - 0.3),
                breakout_lookback=args.breakout_lookback,
                stop_loss_pct=args.stop_loss_pct,
                take_profit_pct=args.take_profit_pct,
                max_holding_bars=args.max_holding_bars,
            ),
            cfg,
            V11ExitOverlayConfig(
                volume_multiple=args.volume_multiple + 0.5,
                breakout_lookback=args.breakout_lookback,
                stop_loss_pct=args.stop_loss_pct,
                take_profit_pct=args.take_profit_pct,
                max_holding_bars=args.max_holding_bars,
            ),
        ]
        if args.walk_forward
        else None
    )
    return cfg, candidates, _factory_exit


def handle_research(args: argparse.Namespace) -> int:
    """Handle end-to-end M2-M7 research subcommand."""
    db_path = Path(args.db_path)
    if not db_path.exists():
        print(f"Catalog database not found at {db_path}", file=sys.stderr)
        return 1

    catalog = DuckDBCatalog(db_path)
    try:
        record, candles, context = ResearchWorkbench.load_snapshot(catalog, args.snapshot)
        cfg, candidates, factory = _build_strategy_spec(args)
        sim_cfg = SimulationConfig(
            initial_cash=args.initial_cash,
            fee_rate=args.fee_rate,
            slippage_rate=args.slippage_rate,
        )
        label = args.label or f"{args.strategy}-{record.symbol}"
        bundle = ResearchWorkbench.build_bundle(
            experiment_label=label,
            candles=candles,
            context=context,
            dataset_record=record,
            strategy_factory=factory,  # type: ignore[arg-type]
            strategy_config=cfg,
            sim_config=sim_cfg,
            candidate_configs=candidates,
            catalog=catalog,
            allow_repeated_holdout=args.allow_repeated_holdout,
        )
    except Exception as err:
        print(f"Research run failed: {err}", file=sys.stderr)
        return 1

    m = bundle.metrics
    b = bundle.benchmark
    diag = QuantDiagnosticsEngine.analyze(bundle)
    print("=" * 60)
    print("Open Quant Intelligence — Research Experiment Summary")
    print("=" * 60)
    print(f"Experiment:            {bundle.experiment_label}")
    print(f"Snapshot ID:           {bundle.dataset.snapshot_id}")
    print(f"Strategy:              {bundle.simulation.strategy_id} v{bundle.simulation.strategy_version}")
    print(f"Total Return (MTM):    {m.total_return * 100.0:+.2f}%")
    print(f"Excess vs B&H:         {b.excess_total_return * 100.0:+.2f}%")
    print(f"Max Drawdown:          {m.max_drawdown * 100.0:.2f}%")
    print(f"Closed Trades:         {m.trade_count}")
    psr_disp = (
        f"{diag.probabilistic_sharpe_ratio * 100.0:.1f}%" if diag.probabilistic_sharpe_ratio is not None else "n/a"
    )
    cal_disp = f"{diag.calmar_ratio:.2f}" if diag.calmar_ratio is not None else "n/a"
    print(f"Institutional Grade:   {diag.grade} ({diag.institutional_score}/100, PSR={psr_disp})")
    print(
        f"Bar Risk (95%):        VaR={diag.var_95_bar * 100.0:.2f}% | "
        f"CVaR={diag.cvar_95_bar * 100.0:.2f}% | Calmar={cal_disp}"
    )
    print(f"2x Friction Return:    {diag.stressed_2x_friction_return * 100.0:+.2f}%")
    if bundle.validation is not None:
        hr = bundle.validation.holdout_result
        print(f"Holdout Return:        {hr.holdout_metrics.total_return * 100.0:+.2f}%")
    print("=" * 60)

    if args.output_html:
        out_path = Path(args.output_html)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            render_dashboard_html(bundle, ResearchWorkbench.compare_experiments([bundle])),
            encoding="utf-8",
        )
        print(f"Dashboard HTML written to {out_path}")

    if args.serve:
        server = DashboardServer([bundle], host=args.host, port=args.port)
        server.start()
        print(f"Serving M7 Research Dashboard at {server.url} (Ctrl+C to stop)")
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()

    return 0


def handle_dashboard(args: argparse.Namespace) -> int:
    """Handle read-only M7 dashboard server subcommand."""
    db_path = Path(args.db_path)
    if not db_path.exists():
        print(f"Catalog database not found at {db_path}", file=sys.stderr)
        return 1

    catalog = DuckDBCatalog(db_path)
    try:
        bundles = ResearchWorkbench.replay_saved_experiments(catalog, args.snapshot)
        if not bundles:
            record, candles, context = ResearchWorkbench.load_snapshot(catalog, args.snapshot)
            b_exit = ResearchWorkbench.build_bundle(
                experiment_label=f"v11_exit_overlay-{record.symbol}",
                candles=candles,
                context=context,
                dataset_record=record,
                strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
                strategy_config=V11ExitOverlayConfig(),
                catalog=catalog,
            )
            b_base = ResearchWorkbench.build_bundle(
                experiment_label=f"v11_baseline-{record.symbol}",
                candles=candles,
                context=context,
                dataset_record=record,
                strategy_factory=lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type, return-value]
                strategy_config=V11BaselineConfig(),
                catalog=catalog,
            )
            bundles = (b_exit, b_base)
    except Exception as err:
        print(f"Failed to prepare dashboard bundles: {err}", file=sys.stderr)
        return 1

    server = DashboardServer(bundles, host=args.host, port=args.port)
    server.start()
    print(f"Serving M7 Research Dashboard ({len(bundles)} experiment(s)) at {server.url} (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def _build_initial_workbench_bundles(data_dir: Path, snapshot: str | None) -> tuple:
    from datetime import timedelta

    from open_quant_intelligence.data.quality import analyze_dataset_quality
    from open_quant_intelligence.domain.candle import Candle
    from open_quant_intelligence.storage.catalog import CatalogDatasetRecord
    from open_quant_intelligence.storage.fingerprint import compute_content_fingerprint
    from open_quant_intelligence.strategy.contracts import EvaluationContext

    catalog = DuckDBCatalog(data_dir / "catalog.duckdb")
    target_id = snapshot
    if target_id is None:
        committed = [r for r in catalog.list_datasets() if r.ingestion_status == "COMMITTED" and r.record_count >= 60]
        if committed:
            target_id = committed[0].snapshot_id

    if target_id is not None:
        bundles = ResearchWorkbench.replay_saved_experiments(catalog, target_id)
        if bundles:
            return bundles
        rec, candles, ctx = ResearchWorkbench.load_snapshot(catalog, target_id)
        b_exit = ResearchWorkbench.build_bundle(
            experiment_label=f"v1.1-exit-overlay ({rec.symbol})",
            candles=candles,
            context=ctx,
            dataset_record=rec,
            strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
            strategy_config=V11ExitOverlayConfig(),
            catalog=catalog,
        )
        return (b_exit,)

    # Bootstrap empty-repo placeholder bundle using temporary in-memory/catalog seed
    import tempfile

    boot_dir = Path(tempfile.mkdtemp(prefix="oqi_wb_boot_"))
    epoch = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    seed_candles: list[Candle] = []
    for idx in range(70):
        op_t = epoch + timedelta(hours=idx)
        px = 90_000.0 + idx * 10.0
        seed_candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_t,
                close_time=op_t + timedelta(hours=1),
                open=px,
                high=px + 20.0,
                low=px - 20.0,
                close=px + 5.0,
                base_volume=100.0,
                is_closed=True,
            )
        )
    since_ms = int(seed_candles[0].open_time.timestamp() * 1000)
    until_ms = int(seed_candles[-1].close_time.timestamp() * 1000)  # type: ignore[union-attr]
    qual = analyze_dataset_quality(seed_candles, since_ms=since_ms, until_ms=until_ms, timeframe=SupportedTimeframe.H1)
    fp = compute_content_fingerprint(seed_candles, "binance", "spot", "BTC/USDT", "1h", since_ms, until_ms)
    boot_cat = DuckDBCatalog(boot_dir / "boot.duckdb")
    boot_rec = CatalogDatasetRecord(
        snapshot_id="snap_bootstrap_ready",
        dataset_identity=f"binance:spot:BTC/USDT:1h:{since_ms}:{until_ms}",
        exchange_id="binance",
        market_type="spot",
        symbol="BTC/USDT",
        timeframe="1h",
        requested_since=seed_candles[0].open_time,
        requested_until=seed_candles[-1].close_time,  # type: ignore[arg-type]
        actual_first_open=seed_candles[0].open_time,
        actual_last_close=seed_candles[-1].close_time,
        expected_records=qual.expected_records,
        record_count=qual.record_count,
        gap_count=qual.gap_count,
        missing_intervals=qual.missing_intervals,
        content_fingerprint_sha256=fp,
        file_sha256=None,
        file_path=None,
        file_size_bytes=None,
        ccxt_version="4.4.52",
        ingestion_uuid="boot-uuid",
        ingested_at=datetime.now(timezone.utc),
        ingestion_status="COMMITTED",
        quality_status=qual.quality_status,
    )
    boot_cat.commit_dataset_snapshot(boot_rec)
    boot_ctx = EvaluationContext.from_catalog(boot_cat, "snap_bootstrap_ready", qual)
    boot_bundle = ResearchWorkbench.build_bundle(
        experiment_label="Ready — Fetch Real Binance Data in Settings",
        candles=seed_candles,
        context=boot_ctx,
        dataset_record=boot_rec,
        strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
        strategy_config=V11ExitOverlayConfig(),
    )
    return (boot_bundle,)


def handle_workbench(args: argparse.Namespace) -> int:
    """Quarantined M8 interactive workbench entrypoint (fails closed under M8 freeze)."""
    _ = args
    print(
        "M8 execution freeze active: the interactive Binance/autonomous workbench is quarantined and disabled. "
        "Use `open-quant research` or `open-quant dashboard` for approved M2-M7 research.",
        file=sys.stderr,
    )
    return 2


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint function."""
    if argv is None:
        argv = sys.argv[1:]

    parser = build_parser()
    if argv and argv[0] not in ("validate", "ingest", "datasets", "research", "dashboard", "workbench", "-h", "--help"):
        # Synthesize validate subcommand for backward compatibility
        argv = ["validate"] + argv

    args = parser.parse_args(argv)

    if args.subcommand == "validate":
        return handle_validate(args)
    elif args.subcommand == "ingest":
        return handle_ingest(args)
    elif args.subcommand == "datasets":
        return handle_datasets(args)
    elif args.subcommand == "research":
        return handle_research(args)
    elif args.subcommand == "dashboard":
        return handle_dashboard(args)
    elif args.subcommand == "workbench":
        return handle_workbench(args)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
