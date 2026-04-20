import csv
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv
from glean.api_client.errors import GleanError
from glean.api_client.sdk import Glean

logger = logging.getLogger("delete_all_docs")


def build_client(timeout_ms: int = 60_000) -> Glean:
    token = os.getenv("GLEAN_INDEXING_TOKEN", "")
    instance = os.getenv("GLEAN_INSTANCE_NAME") or None
    server_url = os.getenv("GLEAN_SERVER_URL") or None
    if not token or not (instance or server_url):
        raise SystemExit("Set GLEAN_INDEXING_TOKEN and GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL in .env")
    return Glean(api_token=token, instance=instance, server_url=server_url, timeout_ms=timeout_ms)


def doc_ids_from_csv(root: Path, csv_path: Path) -> list[str]:
    datasource_root = root / "datasource"
    ids: list[str] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            rel = (row.get("local_pdf_path") or "").strip()
            if not rel:
                continue
            file = (root / rel).resolve()
            doc_id = (
                file.relative_to(datasource_root).as_posix()
                if file.is_relative_to(datasource_root)
                else file.name
            )
            ids.append(doc_id)
    return ids


def delete_one(client: Glean, datasource: str, object_type: str, doc_id: str) -> str:
    try:
        client.indexing.documents.delete(datasource=datasource, object_type=object_type, id=doc_id)
        return f"ok {doc_id}"
    except GleanError as exc:
        status = getattr(exc.raw_response, "status_code", 0)
        return f"err[{status}] {doc_id}: {exc}"


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = Path(__file__).resolve().parents[1]
    load_dotenv(Path(os.getenv("GLEAN_ENV_FILE", root / ".env")))
    datasource = os.getenv("GLEAN_DATASOURCE", "interviewds")
    object_type = os.getenv("GLEAN_OBJECT_TYPE", "ArxivPaper")
    csv_path = root / "datasource" / "output" / "arxiv_topic_collection.csv"

    ids = doc_ids_from_csv(root, csv_path)
    if not ids:
        raise SystemExit("No doc ids found in CSV")
    logger.info("Deleting %d docs from %s", len(ids), datasource)

    done = 0
    with build_client() as client, ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(delete_one, client, datasource, object_type, i): i for i in ids}
        for fut in as_completed(futures):
            done += 1
            logger.info("[%d/%d] %s", done, len(ids), fut.result())

    logger.info("Done")


if __name__ == "__main__":
    main()
