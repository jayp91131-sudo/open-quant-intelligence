"""Authenticated Binance Spot client for Testnet / Live execution and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from open_quant_intelligence.config.settings import ExecutionMode
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.execution.contracts import (
    ExchangeConnectionStatus,
    ExchangeReconciliationError,
    ExecutionError,
    M8ExecutionFrozenError,
    OrderFilterViolationError,
    OrderStatus,
)


def _map_ccxt_status(raw_status: str | None, filled: float, amount: float) -> OrderStatus:
    norm = (raw_status or "").strip().lower()
    if norm in {"closed", "filled"}:
        return OrderStatus.FILLED
    if norm in {"canceled", "cancelled", "expired"}:
        return OrderStatus.CANCELED
    if norm in {"rejected"}:
        return OrderStatus.REJECTED
    if filled > 0.0 and amount > 0.0 and filled < amount:
        return OrderStatus.PARTIALLY_FILLED
    if norm in {"open", "new"}:
        return OrderStatus.SUBMITTED
    return OrderStatus.UNKNOWN_RECONCILING


def _extract_fee_usdt(raw_order: dict[str, Any], quote_asset: str) -> float:
    fee = raw_order.get("fee")
    if isinstance(fee, dict) and fee.get("cost") is not None:
        if not fee.get("currency") or fee.get("currency") == quote_asset:
            return float(fee["cost"])
    return 0.0


class BinanceSpotExecutionClient:
    """Spot-only Binance execution wrapper with precision validation and idempotent reconciliation."""

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        mode: ExecutionMode,
        exchange_instance: Any = None,
        allow_quarantined_mock: bool = False,
    ) -> None:
        if mode == ExecutionMode.PAPER:
            raise ExecutionError("BinanceSpotExecutionClient is for TESTNET or LIVE mode only.")
        if exchange_instance is None or not allow_quarantined_mock:
            raise M8ExecutionFrozenError(
                "M8 execution freeze active: Binance Testnet/Mainnet connections and order operations are disabled."
            )
        self._exchange = exchange_instance
        self.mode = mode

    def verify_connection(self, symbol: str) -> ExchangeConnectionStatus:
        """Verify authenticated Binance Spot connectivity, balances, and market filters."""
        markets = self._exchange.load_markets()
        if symbol not in markets:
            raise OrderFilterViolationError(f"Symbol {symbol} is not listed on Binance ({self.mode.value}).")

        market = markets[symbol]
        limits = market.get("limits", {}) or {}
        cost_min = float((limits.get("cost") or {}).get("min") or 0.0)
        amt_min = float((limits.get("amount") or {}).get("min") or 0.0)

        server_time_ms = int(self._exchange.fetch_time())
        ticker = self._exchange.fetch_ticker(symbol)
        last_price = float(ticker.get("last") or ticker.get("close") or 0.0)
        raw_bal = self._exchange.fetch_balance()

        base_asset, quote_asset = symbol.split("/", 1)
        balances: dict[str, dict[str, float]] = {}
        total_map = raw_bal.get("total", {}) or {}
        free_map = raw_bal.get("free", {}) or {}
        used_map = raw_bal.get("used", {}) or {}
        for asset in sorted({base_asset, quote_asset, "USDT", "BTC", "ETH", *total_map.keys()}):
            tot = float(total_map.get(asset) or 0.0)
            if asset in {base_asset, quote_asset} or tot > 0.0:
                balances[asset] = {
                    "free": float(free_map.get(asset) or 0.0),
                    "used": float(used_map.get(asset) or 0.0),
                    "total": tot,
                }

        return ExchangeConnectionStatus(
            connected=True,
            mode=self.mode.value,
            symbol=symbol,
            server_time_ms=server_time_ms,
            last_price=last_price,
            min_notional=cost_min,
            min_amount=amt_min,
            balances=balances,
            message=f"Connected to Binance Spot ({self.mode.value}).",
        )

    def fetch_recent_closed_candles(self, symbol: str, timeframe: str, limit: int = 120) -> list[Candle]:
        """Fetch latest completed OHLCV candles from Binance, excluding any still-open bar."""
        server_time_ms = int(self._exchange.fetch_time())
        raw_rows = self._exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        from open_quant_intelligence.domain.timeframe import parse_timeframe, timeframe_to_timedelta

        tf = parse_timeframe(timeframe)
        dur_ms = int(timeframe_to_timedelta(tf).total_seconds() * 1000)
        closed: list[Candle] = []
        for row in raw_rows:
            open_ms = int(row[0])
            close_ms = open_ms + dur_ms
            if close_ms > server_time_ms:
                continue
            closed.append(
                Candle(
                    exchange_id="binance",
                    market_type="spot",
                    symbol=symbol,
                    timeframe=timeframe,
                    open_time=datetime.fromtimestamp(open_ms / 1000, tz=timezone.utc),
                    close_time=datetime.fromtimestamp(close_ms / 1000, tz=timezone.utc),
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    base_volume=float(row[5]),
                    is_closed=True,
                    source="binance_live",
                )
            )
        return closed

    def validate_and_format_amount(self, symbol: str, raw_amount: float, ref_price: float) -> float:
        """Enforce exchange precision, minimum lot size, and minimum notional filter."""
        markets = self._exchange.load_markets()
        if symbol not in markets:
            raise OrderFilterViolationError(f"Symbol {symbol} unavailable on Binance.")
        market = markets[symbol]
        limits = market.get("limits", {}) or {}
        min_amt = float((limits.get("amount") or {}).get("min") or 0.0)
        min_cost = float((limits.get("cost") or {}).get("min") or 0.0)

        formatted = float(self._exchange.amount_to_precision(symbol, raw_amount))
        if formatted <= 0.0 or (min_amt > 0.0 and formatted < min_amt):
            raise OrderFilterViolationError(f"Order quantity {formatted} below exchange min amount {min_amt}.")
        notional = formatted * ref_price
        if min_cost > 0.0 and notional < min_cost:
            raise OrderFilterViolationError(
                f"Order notional {notional:.4f} below exchange min notional {min_cost:.4f}."
            )
        return formatted

    def create_market_order_idempotent(
        self,
        *,
        symbol: str,
        side: str,
        amount: float,
        client_order_id: str,
    ) -> dict[str, Any]:
        """Submit a market spot order with newClientOrderId and reconcile on ambiguous error."""
        params = {"newClientOrderId": client_order_id}
        try:
            raw = self._exchange.create_order(symbol, "market", side.lower(), amount, None, params)
            return self._normalize_order(raw, symbol, client_order_id)
        except Exception as exc:
            reconciled = self.reconcile_order(
                symbol=symbol,
                client_order_id=client_order_id,
                exchange_order_id=None,
            )
            if reconciled is not None:
                return reconciled
            return {
                "client_order_id": client_order_id,
                "exchange_order_id": None,
                "status": OrderStatus.UNKNOWN_RECONCILING,
                "filled_qty": 0.0,
                "avg_fill_price": 0.0,
                "fee_paid": 0.0,
                "error_message": str(exc),
            }

    def reconcile_order(
        self,
        *,
        symbol: str,
        client_order_id: str,
        exchange_order_id: str | None,
    ) -> dict[str, Any] | None:
        """Query exchange by exchange_order_id or origClientOrderId to resolve status."""
        try:
            if exchange_order_id:
                raw = self._exchange.fetch_order(exchange_order_id, symbol)
                return self._normalize_order(raw, symbol, client_order_id)
            raw = self._exchange.fetch_order(None, symbol, {"origClientOrderId": client_order_id})
            return self._normalize_order(raw, symbol, client_order_id)
        except Exception as exc:
            # Fallback scan over open orders if fetch_order by clientOrderId is unsupported
            try:
                open_orders = self._exchange.fetch_open_orders(symbol)
                for row in open_orders:
                    if row.get("clientOrderId") == client_order_id:
                        return self._normalize_order(row, symbol, client_order_id)
            except Exception as inner_exc:
                raise ExchangeReconciliationError(
                    f"Order reconciliation failed for {client_order_id}: {exc}; fallback: {inner_exc}"
                ) from inner_exc
            return None

    def cancel_all_orders(self, symbol: str) -> int:
        """Cancel all open spot orders on symbol (used by kill switch)."""
        open_orders = self._exchange.fetch_open_orders(symbol)
        canceled = 0
        for row in open_orders:
            oid = row.get("id")
            if oid:
                self._exchange.cancel_order(oid, symbol)
                canceled += 1
        return canceled

    @staticmethod
    def _normalize_order(raw: dict[str, Any], symbol: str, client_order_id: str) -> dict[str, Any]:
        quote_asset = symbol.split("/", 1)[1]
        filled = float(raw.get("filled") or 0.0)
        amount = float(raw.get("amount") or 0.0)
        avg_px = float(raw.get("average") or raw.get("price") or 0.0)
        if avg_px == 0.0 and filled > 0.0 and raw.get("cost"):
            avg_px = float(raw["cost"]) / filled
        return {
            "client_order_id": str(raw.get("clientOrderId") or client_order_id),
            "exchange_order_id": str(raw["id"]) if raw.get("id") is not None else None,
            "status": _map_ccxt_status(raw.get("status"), filled, amount),
            "filled_qty": filled,
            "avg_fill_price": avg_px,
            "fee_paid": _extract_fee_usdt(raw, quote_asset),
            "error_message": None,
        }
