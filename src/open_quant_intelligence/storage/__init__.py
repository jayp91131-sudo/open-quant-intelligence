"""Module initialization for storage package."""

from open_quant_intelligence.storage.catalog import (
    CatalogDatasetRecord,
    CatalogExperimentRecord,
    DuckDBCatalog,
)
from open_quant_intelligence.storage.fingerprint import compute_content_fingerprint, compute_file_sha256
from open_quant_intelligence.storage.manifest import IngestionManifest, ManifestManager, ManifestStage
from open_quant_intelligence.storage.parquet_store import (
    DatasetPathCollisionError,
    StagingRowMismatchError,
    load_candles_from_parquet,
    publish_staging_file_no_clobber,
    write_staging_parquet,
)

__all__ = [
    "CatalogDatasetRecord",
    "CatalogExperimentRecord",
    "DatasetPathCollisionError",
    "DuckDBCatalog",
    "IngestionManifest",
    "ManifestManager",
    "ManifestStage",
    "StagingRowMismatchError",
    "compute_content_fingerprint",
    "compute_file_sha256",
    "load_candles_from_parquet",
    "publish_staging_file_no_clobber",
    "write_staging_parquet",
]
