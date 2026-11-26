"""Research dashboard and M0-M6 integration workbench (M7)."""

from open_quant_intelligence.dashboard.contracts import (
    DashboardError,
    DatasetSummary,
    ExperimentComparisonRow,
    ResearchBundle,
)
from open_quant_intelligence.dashboard.renderer import render_dashboard_html
from open_quant_intelligence.dashboard.server import DashboardServer
from open_quant_intelligence.dashboard.workbench import ResearchWorkbench

__all__ = [
    "DashboardError",
    "DashboardServer",
    "DatasetSummary",
    "ExperimentComparisonRow",
    "ResearchBundle",
    "ResearchWorkbench",
    "render_dashboard_html",
]
