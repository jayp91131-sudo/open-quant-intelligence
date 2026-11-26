"""Read-only local HTTP research server for M7 dashboard."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Sequence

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
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError(f"DashboardServer only permits loopback host binding, got: {host!r}")
        self._bundles = tuple(bundles)
        self._comparisons = ResearchWorkbench.compare_experiments(self._bundles)
        self._server = ThreadingHTTPServer((host, port), self._make_handler())
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        primary = self._bundles[0]
        comparisons = self._comparisons
        bundles = self._bundles

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/" or self.path.startswith("/?"):
                    body = render_dashboard_html(primary, comparisons).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/api/summary":
                    payload = {
                        "primary_experiment": primary.experiment_label,
                        "dataset_identity": primary.dataset.dataset_identity,
                        "snapshot_id": primary.dataset.snapshot_id,
                        "total_return": primary.metrics.total_return,
                        "sharpe_ratio": primary.metrics.sharpe_ratio,
                        "max_drawdown": primary.metrics.max_drawdown,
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
