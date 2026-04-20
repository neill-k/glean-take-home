from __future__ import annotations

import csv
import os
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from dotenv import load_dotenv

from server import _answer_sync
from utils.check_index import ROOT as REPO_ROOT
from utils.check_index import doc_id_for, fetch_statuses
from utils.index_files import OBJECT_TYPE, build_client, index_one
from utils.search import search_documents

pytestmark = pytest.mark.integration

CSV_PATH = REPO_ROOT / "datasource" / "output" / "arxiv_topic_collection.csv"
STATUS_TIMEOUT_SECONDS = 90
SEARCH_TIMEOUT_SECONDS = 180
POLL_INTERVAL_SECONDS = 5


@dataclass(frozen=True)
class SampleDocument:
    path: Path
    row: dict[str, str]
    doc_id: str
    title: str
    arxiv_id: str

    @property
    def search_queries(self) -> list[str]:
        first_words = " ".join(self.title.split()[:8]).strip()
        queries = [self.title.strip(), self.arxiv_id.strip(), first_words]
        return [query for query in queries if query]


def _skip_without_live_env() -> None:
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        pytest.skip(f"Live Glean test env file not found: {env_path}")

    load_dotenv(env_path)

    missing: list[str] = []
    if not os.getenv("GLEAN_INDEXING_TOKEN"):
        missing.append("GLEAN_INDEXING_TOKEN")
    if not (os.getenv("GLEAN_INSTANCE_NAME") or os.getenv("GLEAN_SERVER_URL")):
        missing.append("GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL")
    if not (os.getenv("GLEAN_SEARCH_TOKEN") or os.getenv("GLEAN_CLIENT_TOKEN")):
        missing.append("GLEAN_SEARCH_TOKEN or GLEAN_CLIENT_TOKEN")
    if missing:
        pytest.skip("Missing live Glean configuration: " + ", ".join(missing))


def _pick_sample_document() -> SampleDocument:
    if not CSV_PATH.exists():
        pytest.skip(f"CSV not found: {CSV_PATH}")

    candidates: list[tuple[int, Path, dict[str, str]]] = []
    with CSV_PATH.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            rel_path = (row.get("local_pdf_path") or "").strip()
            title = (row.get("title") or "").strip()
            if not rel_path or not title:
                continue
            path = (REPO_ROOT / rel_path).resolve()
            if path.is_file():
                candidates.append((path.stat().st_size, path, row))

    if not candidates:
        pytest.skip("No PDF-backed rows were found in the datasource CSV")

    _, path, row = min(candidates, key=lambda item: item[0])
    return SampleDocument(
        path=path,
        row=row,
        doc_id=doc_id_for(path, REPO_ROOT),
        title=(row.get("title") or "").strip(),
        arxiv_id=(row.get("arxiv_id") or "").strip(),
    )


def _status_is_healthy(status: dict[str, str]) -> bool:
    upload_status = (status.get("uploadStatus") or "").upper()
    indexing_status = (status.get("indexingStatus") or "").upper()

    if not upload_status or upload_status == "NOT_UPLOADED":
        return False
    if "FAIL" in upload_status or "ERROR" in upload_status:
        return False
    if "FAIL" in indexing_status or "ERROR" in indexing_status:
        return False
    return True


def _doc_id_matches(search_doc_id: str, expected_doc_id: str) -> bool:
    normalized = (search_doc_id or "").strip()
    expected = (expected_doc_id or "").strip()
    return bool(normalized and expected and (normalized == expected or normalized.endswith(expected)))


def _wait_for_status(doc_id: str) -> dict[str, str]:
    datasource = os.getenv("GLEAN_DATASOURCE", "interviewds")
    deadline = time.monotonic() + STATUS_TIMEOUT_SECONDS
    last_status: dict[str, str] = {}

    while time.monotonic() < deadline:
        statuses = fetch_statuses(
            [doc_id],
            object_type=OBJECT_TYPE,
            datasource=datasource,
        )
        last_status = statuses.get(doc_id, {}) or {}
        if _status_is_healthy(last_status):
            return last_status
        time.sleep(POLL_INTERVAL_SECONDS)

    pytest.fail(f"Document {doc_id} never reached a healthy upload state: {last_status}")


def _wait_for_search_hit(sample: SampleDocument) -> dict[str, str]:
    datasource = os.getenv("GLEAN_DATASOURCE", "interviewds")
    deadline = time.monotonic() + SEARCH_TIMEOUT_SECONDS
    last_hits: list[dict[str, str]] = []

    while time.monotonic() < deadline:
        for query in sample.search_queries:
            hits = search_documents(query=query, top_k=10, datasource=datasource)
            last_hits = hits
            for hit in hits:
                if _doc_id_matches(hit.get("doc_id", ""), sample.doc_id):
                    return hit
        time.sleep(POLL_INTERVAL_SECONDS)

    pytest.fail(
        "Document did not become searchable. "
        f"doc_id={sample.doc_id} queries={sample.search_queries} last_hits={last_hits}"
    )


@pytest.fixture(scope="session")
def live_glean() -> None:
    _skip_without_live_env()


@pytest.fixture(scope="session")
def sample_document(live_glean: None) -> SampleDocument:
    return _pick_sample_document()


@pytest.fixture(scope="session")
def indexed_document(sample_document: SampleDocument) -> SampleDocument:
    datasource = os.getenv("GLEAN_DATASOURCE", "interviewds")
    with build_client() as client:
        index_one(
            client=client,
            datasource=datasource,
            root=REPO_ROOT,
            file=sample_document.path,
            row=sample_document.row,
        )
    return sample_document


def test_index_one_document(indexed_document: SampleDocument) -> None:
    status = _wait_for_status(indexed_document.doc_id)

    assert status
    assert (status.get("uploadStatus") or "").upper() != "NOT_UPLOADED"


def test_check_index_of_that_document(indexed_document: SampleDocument) -> None:
    statuses = fetch_statuses(
        [indexed_document.doc_id],
        object_type=OBJECT_TYPE,
        datasource=os.getenv("GLEAN_DATASOURCE", "interviewds"),
    )

    assert indexed_document.doc_id in statuses
    assert _status_is_healthy(statuses[indexed_document.doc_id])


def test_search_for_that_document(indexed_document: SampleDocument) -> None:
    hit = _wait_for_search_hit(indexed_document)

    assert _doc_id_matches(hit["doc_id"], indexed_document.doc_id)
    assert hit["title"]


def test_create_question_for_query() -> None:
    result = _answer_sync("query", n_queries=1, top_k=5)

    assert result["question"] == "query"
    assert isinstance(result["answer"], str)
    assert result["answer"].strip()
    assert isinstance(result["queries"], list)
    assert result["queries"]
    assert isinstance(result["citations"], list)
