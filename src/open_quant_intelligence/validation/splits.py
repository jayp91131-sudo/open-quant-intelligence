"""Chronological splitter and holdout boundary guard for M5 validation."""

from __future__ import annotations

from typing import Sequence

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.simulation.contracts import TimeWindow
from open_quant_intelligence.validation.contracts import (
    ChronologicalFold,
    ChronologicalSplitPlan,
    HoldoutLeakageError,
    InsufficientValidationDataError,
    ValidationSplitConfig,
)


class ChronologicalSplitter:
    """Builds leak-free chronological development folds and an untouched holdout window."""

    @classmethod
    def build_plan(
        cls,
        candles: Sequence[Candle],
        config: ValidationSplitConfig | None = None,
    ) -> ChronologicalSplitPlan:
        """Split contiguous candles chronologically into walk-forward folds and final holdout."""
        cfg = config or ValidationSplitConfig()
        total = len(candles)
        if total < cfg.min_train_bars + cfg.n_folds * cfg.min_test_bars + cfg.min_test_bars:
            raise InsufficientValidationDataError(
                f"Insufficient candles ({total}) for min_train_bars={cfg.min_train_bars}, "
                f"n_folds={cfg.n_folds}, min_test_bars={cfg.min_test_bars}."
            )

        for idx in range(1, total):
            if candles[idx].open_time <= candles[idx - 1].open_time:
                raise HoldoutLeakageError("Candles must be strictly chronologically ordered.")

        holdout_bars = max(cfg.min_test_bars, int(round(total * cfg.holdout_fraction)))
        dev_bars = total - holdout_bars
        if dev_bars < cfg.min_train_bars + cfg.n_folds * cfg.min_test_bars:
            raise InsufficientValidationDataError(
                f"Development region ({dev_bars} bars) too small for {cfg.n_folds} folds "
                f"with min_train_bars={cfg.min_train_bars} and min_test_bars={cfg.min_test_bars}."
            )

        available_test_bars = dev_bars - cfg.min_train_bars
        fold_test_bars = available_test_bars // cfg.n_folds
        if fold_test_bars < cfg.min_test_bars:
            raise InsufficientValidationDataError(
                f"Computed fold_test_bars ({fold_test_bars}) < min_test_bars ({cfg.min_test_bars})."
            )

        folds: list[ChronologicalFold] = []
        for f_idx in range(cfg.n_folds):
            test_start = cfg.min_train_bars + f_idx * fold_test_bars
            test_end = (dev_bars - 1) if (f_idx == cfg.n_folds - 1) else (test_start + fold_test_bars - 1)
            train_end = test_start - 1
            train_start = 0 if cfg.anchored else max(0, train_end - cfg.min_train_bars + 1)

            if train_end >= test_start or test_end >= dev_bars:
                raise HoldoutLeakageError("Chronological fold boundary overlap detected.")

            tr_start_ts = candles[train_start].close_time
            tr_end_ts = candles[train_end].close_time
            te_start_ts = candles[test_start].close_time
            te_end_ts = candles[test_end].close_time
            if tr_start_ts is None or tr_end_ts is None or te_start_ts is None or te_end_ts is None:
                raise InsufficientValidationDataError("All candles in split plan must have close_time.")

            folds.append(
                ChronologicalFold(
                    fold_index=f_idx,
                    train_start_idx=train_start,
                    train_end_idx=train_end,
                    test_start_idx=test_start,
                    test_end_idx=test_end,
                    train_window=TimeWindow(start_time=tr_start_ts, end_time=tr_end_ts),
                    test_window=TimeWindow(start_time=te_start_ts, end_time=te_end_ts),
                    train_bars=train_end - train_start + 1,
                    test_bars=test_end - test_start + 1,
                )
            )

        holdout_start_idx = dev_bars
        holdout_end_idx = total - 1
        h_start_ts = candles[holdout_start_idx].close_time
        h_end_ts = candles[holdout_end_idx].close_time
        if h_start_ts is None or h_end_ts is None:
            raise InsufficientValidationDataError("Holdout candles must have close_time.")

        return ChronologicalSplitPlan(
            total_bars=total,
            development_bars=dev_bars,
            holdout_bars=holdout_bars,
            holdout_start_idx=holdout_start_idx,
            holdout_end_idx=holdout_end_idx,
            holdout_window=TimeWindow(start_time=h_start_ts, end_time=h_end_ts),
            folds=tuple(folds),
            split_config_fingerprint=cfg.compute_fingerprint(),
        )
