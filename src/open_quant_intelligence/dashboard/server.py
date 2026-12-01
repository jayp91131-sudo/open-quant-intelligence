"""Read-only local HTTP research server for M7 dashboard."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Sequence
from urllib.parse import parse_qs, urlsplit

from open_quant_intelligence.dashboard._security import (
    ExclusiveLoopbackHTTPServer,
    is_loopback_host,
    send_security_headers,
    validate_loopback_request,
)
from open_quant_intelligence.dashboard.contracts import ResearchBundle
from open_quant_intelligence.dashboard.renderer import render_dashboard_html
from open_quant_intelligence.dashboard.workbench import ResearchWorkbench


class DashboardServer:
    """Lightweight, read-only local HTTP server exposing M7 research bundles."""

    def __init__(
        self,
        bundles: Sequence[ResearchBundle],
        *,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if not bundles:
            raise ValueError("DashboardServer requires at least one ResearchBundle.")
        if not is_loopback_host(host):
            raise ValueError(f"DashboardServer only permits loopback host binding, got: {host!r}")
        self._bundles = tuple(bundles)
        self._comparisons = ResearchWorkbench.compare_experiments(self._bundles)
        self._server = ExclusiveLoopbackHTTPServer((host, port), self._make_handler())
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        comparisons = self._comparisons
        bundles = self._bundles

        def _resolve_bundle(query: str) -> tuple[int, ResearchBundle] | None:
            params = parse_qs(query, keep_blank_values=True)
            if "exp" not in params:
                return 0, bundles[0]
            try:
                idx = int(params["exp"][0])
            except (TypeError, ValueError):
                return None
            if idx < 0 or idx >= len(bundles):
                return None
            return idx, bundles[idx]

        class _Handler(BaseHTTPRequestHandler):
            def end_headers(self) -> None:
                send_security_headers(self)
                super().end_headers()

            def do_GET(self) -> None:  # noqa: N802
                rejected = validate_loopback_request(self)
                if rejected is not None:
                    self.send_error(rejected[0], rejected[1])
                    return
                parsed = urlsplit(self.path)
                if parsed.path == "/":
                    resolved = _resolve_bundle(parsed.query)
                    if resolved is None:
                        self.send_error(HTTPStatus.BAD_REQUEST, "Invalid experiment index")
                        return
                    _, selected = resolved
                    body = render_dashboard_html(selected, comparisons, selected_index=resolved[0]).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif parsed.path == "/api/summary":
                    resolved = _resolve_bundle(parsed.query)
                    if resolved is None:
                        self.send_error(HTTPStatus.BAD_REQUEST, "Invalid experiment index")
                        return
                    idx, selected = resolved
                    payload = {
                        "selected_experiment_index": idx,
                        "primary_experiment": selected.experiment_label,
                        "dataset_identity": selected.dataset.dataset_identity,
                        "snapshot_id": selected.dataset.snapshot_id,
                        "total_return": selected.metrics.total_return,
                        "sharpe_ratio": selected.metrics.sharpe_ratio,
                        "max_drawdown": selected.metrics.max_drawdown,
                        "experiment_count": len(bundles),
                    }
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        return _Handler

    def start(self) -> None:
        """Start serving in a background daemon thread."""
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Shutdown and close the local HTTP server."""
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
