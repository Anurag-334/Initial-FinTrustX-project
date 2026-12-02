"""Render production startup entrypoint for FinTrustX."""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import sys
import urllib.request
from pathlib import Path

import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("render_start")


def ensure_feature_store() -> None:
    """Optionally download feature_store.db from FEATURE_STORE_URL if missing."""
    db_path = Path(os.getenv("FEATURE_STORE_DB_PATH", "data/feature_store.db"))
    source_url = os.getenv("FEATURE_STORE_URL", "").strip()

    if db_path.exists():
        logger.info("Feature store found at %s", db_path)
        return

    if not source_url:
        logger.warning(
            "Feature store not found at %s and FEATURE_STORE_URL is not set; "
            "API will run using request payload defaults.",
            db_path,
        )
        return

    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(db_path.suffix + ".download")
    logger.info("Downloading feature store from FEATURE_STORE_URL to %s...", db_path)

    urllib.request.urlretrieve(source_url, tmp_path)

    if source_url.lower().endswith(".gz"):
        with gzip.open(tmp_path, "rb") as src, open(db_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        tmp_path.unlink(missing_ok=True)
    else:
        tmp_path.replace(db_path)

    logger.info("Feature store downloaded successfully (%d bytes).", db_path.stat().st_size)


def main() -> None:
    ensure_feature_store()
    host = os.getenv("API_HOST", "0.0.0.0")
    port = int(os.getenv("PORT", os.getenv("API_PORT", "8000")))
    uvicorn.run("api.main:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
