import csv
import os
import time
from pathlib import Path
from typing import Iterable

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
RETRIABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}
RETRIABLE_NETWORK_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
)


def load_env() -> None:
    load_dotenv(Path(os.getenv("GLEAN_ENV_FILE", ROOT / ".env")))


def doc_id_for(file: Path, root: Path = ROOT) -> str:
    """Deterministic doc id for a file. Must match what index_files uploads."""
    datasource_root = root / "datasource"
    rel = file.relative_to(datasource_root).as_posix() if file.is_relative_to(datasource_root) else file.name
    return rel[-200:]


def _chunks(items, size):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _build_timeout(timeout: float | httpx.Timeout) -> httpx.Timeout:
    if isinstance(timeout, httpx.Timeout):
        return timeout
    return httpx.Timeout(timeout, connect=min(timeout, 10.0))


def fetch_statuses(
    doc_ids: Iterable[str],
    *,
    object_type: str | None = None,
    datasource: str | None = None,
    token: str | None = None,
    base_url: str | None = None,
    timeout: float | httpx.Timeout = 60.0,
    batch_size: int = 25,
    max_attempts: int = 5,
    initial_delay: float = 1.0,
) -> dict[str, dict]:
    """Bulk-check the indexing status of doc_ids. Returns {docId: status_dict}."""
    load_env()
    object_type = object_type or os.getenv("GLEAN_OBJECT_TYPE", "ArxivPaper")
    datasource = datasource or os.getenv("GLEAN_DATASOURCE", "interviewds")
    token = token or os.getenv("GLEAN_INDEXING_TOKEN", "")
    base_url = (
        base_url
        or os.getenv("GLEAN_SERVER_URL")
        or f"https://{os.getenv('GLEAN_INSTANCE_NAME')}-be.glean.com"
    ).rstrip("/")

    result: dict[str, dict] = {}
    docs = [{"objectType": object_type, "docId": d} for d in doc_ids]
    if not docs:
        return result
    if batch_size <= 0:
        raise ValueError("batch_size must be > 0")
    if max_attempts <= 0:
        raise ValueError("max_attempts must be > 0")

    with httpx.Client(timeout=_build_timeout(timeout)) as client:
        for batch in _chunks(docs, batch_size):
            delay = initial_delay
            last_error: BaseException | None = None
            for attempt in range(1, max_attempts + 1):
                try:
                    r = client.post(
                        f"{base_url}/api/index/v1/debug/{datasource}/documents",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"debugDocuments": batch},
                    )
                    if r.status_code in RETRIABLE_STATUS:
                        if attempt >= max_attempts:
                            r.raise_for_status()
                        time.sleep(delay)
                        delay = min(delay * 2, 30.0)
                        continue
                    r.raise_for_status()
                    break
                except RETRIABLE_NETWORK_ERRORS as exc:
                    last_error = exc
                    if attempt >= max_attempts:
                        sample_ids = ", ".join(item["docId"] for item in batch[:3])
                        raise httpx.ReadTimeout(
                            "Timed out while checking document status batch "
                            f"(size={len(batch)}, sample_doc_ids=[{sample_ids}])"
                        ) from exc
                    time.sleep(delay)
                    delay = min(delay * 2, 30.0)
            else:
                if last_error is not None:
                    raise last_error
                raise RuntimeError("fetch_statuses exhausted retries without a response")
            for item in r.json().get("documentStatuses", []):
                status = item.get("debugInfo", {}).get("status", {}) or {}
                result[item.get("docId")] = status
    return result


def main() -> None:
    csv_path = ROOT / "datasource" / "output" / "arxiv_topic_collection.csv"
    with csv_path.open(encoding="utf-8", newline="") as f:
        paths = [(ROOT / row["local_pdf_path"]).resolve() for row in csv.DictReader(f)]
    doc_ids = [doc_id_for(p) for p in paths]
    statuses = fetch_statuses(doc_ids)
    for doc_id in doc_ids:
        st = statuses.get(doc_id, {})
        print(doc_id, st.get("uploadStatus"), st.get("indexingStatus"))


if __name__ == "__main__":
    main()
