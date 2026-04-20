import base64
import csv
import datetime as dt
import logging
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Iterator

import httpx
from dotenv import load_dotenv
from glean.api_client.errors import GleanError
from glean.api_client.models.contentdefinition import ContentDefinition
from glean.api_client.models.documentdefinition import DocumentDefinition
from glean.api_client.models.documentpermissionsdefinition import (
    DocumentPermissionsDefinition,
)
from glean.api_client.sdk import Glean

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from utils.check_index import doc_id_for, fetch_statuses

logger = logging.getLogger("index_files")

MAX_WORKERS = 20
MAX_ATTEMPTS = 6
OBJECT_TYPE = "ArxivPaper"

RETRIABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}
RETRIABLE_NETWORK_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
)


def _status_code(exc: BaseException) -> int:
    if isinstance(exc, GleanError):
        return getattr(exc.raw_response, "status_code", 0)
    return 0


def _is_retriable(exc: BaseException) -> bool:
    if isinstance(exc, GleanError):
        return _status_code(exc) in RETRIABLE_STATUS
    return isinstance(exc, RETRIABLE_NETWORK_ERRORS)


def _error_detail(exc: BaseException) -> str:
    """Extract status + response body for Glean errors; fall back to str(exc)."""
    if isinstance(exc, GleanError):
        resp = getattr(exc, "raw_response", None)
        status = getattr(resp, "status_code", None)
        body = getattr(resp, "text", "") or ""
        if status is not None or body:
            return f"HTTP {status}: {body[:2000]}"
    return str(exc)


def _configure_logging(log_dir: Path) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"index_files_{dt.datetime.now():%Y%m%d_%H%M%S}.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    for h in list(root_logger.handlers):
        root_logger.removeHandler(h)

    stream = logging.StreamHandler()
    stream.setLevel(logging.INFO)
    stream.setFormatter(fmt)
    root_logger.addHandler(stream)

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    root_logger.addHandler(file_handler)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    return log_path


def build_content(path: Path) -> ContentDefinition:
    if path.suffix.lower() != ".pdf":
        raise ValueError(f"expected .pdf, got {path.suffix}: {path}")
    return ContentDefinition(
        mime_type="application/pdf",
        binary_content=base64.b64encode(path.read_bytes()).decode("ascii"),
    )


def iter_csv_rows(csv_path: Path) -> Iterator[dict[str, str]]:
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        yield from csv.DictReader(handle)


def build_client(timeout_ms: int = 120_000) -> Glean:
    token = os.getenv("GLEAN_INDEXING_TOKEN", "")
    instance = os.getenv("GLEAN_INSTANCE_NAME") or None
    server_url = os.getenv("GLEAN_SERVER_URL") or None
    if not token or not (instance or server_url):
        raise SystemExit("Set GLEAN_INDEXING_TOKEN and GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL in .env")
    return Glean(api_token=token, instance=instance, server_url=server_url, timeout_ms=timeout_ms)


def build_document(root: Path, datasource: str, file: Path, row: dict[str, str]) -> DocumentDefinition:
    title = (row.get("title") or "").strip() or file.name
    return DocumentDefinition(
        datasource=datasource,
        id=doc_id_for(file, root),
        title=title,
        filename=file.name,
        object_type=OBJECT_TYPE,
        view_url=(row.get("pdf_url") or "").strip() or (row.get("url") or "").strip() or file.as_uri(),
        body=build_content(file),
        permissions=DocumentPermissionsDefinition(allow_all_datasource_users_access=True),
    )


def _already_uploaded(status: dict | None) -> bool:
    """True if Glean already has this doc uploaded (success or pending). Retry FAIL/NOT_UPLOADED."""
    s = ((status or {}).get("uploadStatus") or "").upper()
    if not s or s == "NOT_UPLOADED":
        return False
    if "FAIL" in s or "ERROR" in s:
        return False
    return True


def index_one(
    client: Glean,
    datasource: str,
    root: Path,
    file: Path,
    row: dict[str, str],
) -> None:
    doc = build_document(root, datasource, file, row)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            client.indexing.documents.index(datasource=datasource, documents=[doc])
            return
        except BaseException as exc:
            if attempt >= MAX_ATTEMPTS or not _is_retriable(exc):
                raise
            backoff = min(60.0, 2 ** attempt) * (0.5 + random.random() * 0.5)
            logger.warning(
                "retry %d/%d in %.1fs after %s: %s",
                attempt, MAX_ATTEMPTS, backoff, type(exc).__name__, file.name,
            )
            time.sleep(backoff)


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    log_path = _configure_logging(root / "logs")
    logger.info("Logging to %s", log_path)

    env_file = Path(os.getenv("GLEAN_ENV_FILE", root / ".env"))
    csv_path = root / "datasource" / "output" / "arxiv_topic_collection.csv"
    datasource = os.getenv("GLEAN_DATASOURCE", "interviewds")

    load_dotenv(env_file)

    entries = [
        (path, row)
        for row in iter_csv_rows(csv_path)
        if (path := (root / (row.get("local_pdf_path") or "").strip()).resolve()).is_file()
    ]
    if not entries:
        raise SystemExit("No indexable rows found in CSV")

    total_before = len(entries)
    logger.info("Checking upload status for %d docs", total_before)
    statuses = fetch_statuses(
        [doc_id_for(p, root) for p, _ in entries],
        object_type=OBJECT_TYPE,
        datasource=datasource,
    )
    entries = [
        (p, r) for p, r in entries
        if not _already_uploaded(statuses.get(doc_id_for(p, root)))
    ]
    skipped = total_before - len(entries)
    if skipped:
        logger.info("Skipping %d already-uploaded docs", skipped)
    if not entries:
        logger.info("Nothing to index")
        return

    total = len(entries)
    start_ts = time.monotonic()
    done = failed = 0
    lock = threading.Lock()

    logger.info("Indexing %d docs (workers=%d)", total, MAX_WORKERS)

    with build_client() as client, ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {
            pool.submit(index_one, client, datasource, root, path, row): path
            for path, row in entries
        }
        for fut in as_completed(futures):
            path = futures[fut]
            try:
                fut.result()
                with lock:
                    done += 1
                    elapsed = time.monotonic() - start_ts
                    rate = done / max(elapsed, 1e-6)
                    logger.info("[%d/%d] ok %s (%.2f docs/s)",
                                done + failed, total, path.name, rate)
            except Exception as exc:
                with lock:
                    failed += 1
                    logger.error(
                        "[%d/%d] FAIL %s: %s: %s",
                        done + failed, total, path.name, type(exc).__name__, _error_detail(exc),
                    )
                    logger.debug("traceback for %s", path.name, exc_info=exc)

    logger.info("Done: %d indexed, %d failed in %.1fs", done, failed, time.monotonic() - start_ts)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
