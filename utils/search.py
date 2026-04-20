from __future__ import annotations

import inspect
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeAlias, TypedDict

from dotenv import load_dotenv
from glean.api_client import models
from glean.api_client.errors import GleanBaseError
from glean.api_client.sdk import Glean

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = ROOT / ".env"
DEFAULT_DATASOURCE = "interviewds"
DEFAULT_OBJECT_TYPE = "arxivpaper"
DEFAULT_NUM_QUERIES = 5

SearchHit: TypeAlias = dict[str, str]


class SearchResultGroup(TypedDict):
    query: str
    hits: list[SearchHit]


class SearchBundle(TypedDict):
    question: str
    queries: list[str]
    results: list[SearchResultGroup]
    unique_hits: list[SearchHit]


def _load_env(env_file: Path = DEFAULT_ENV_FILE) -> None:
    if not env_file.exists():
        raise SystemExit(f"Env file not found: {env_file}")
    load_dotenv(env_file)


def _build_client(timeout_ms: int = 90_000) -> Glean:
    token = os.getenv("GLEAN_SEARCH_TOKEN") or os.getenv("GLEAN_CLIENT_TOKEN")
    instance = os.getenv("GLEAN_INSTANCE_NAME")
    server_url = os.getenv("GLEAN_SERVER_URL")
    if not token:
        raise SystemExit("Set GLEAN_SEARCH_TOKEN or GLEAN_CLIENT_TOKEN in .env")
    if not instance and not server_url:
        raise SystemExit("Set GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL in .env")
    return Glean(
        api_token=token.strip(),
        instance=instance.strip() if instance else None,
        server_url=server_url.strip() if not instance and server_url else None,
        timeout_ms=timeout_ms,
    )


def _build_chat_client(timeout_ms: int = 90_000) -> Glean:
    token = os.getenv("GLEAN_CLIENT_TOKEN")
    instance = os.getenv("GLEAN_INSTANCE_NAME")
    server_url = os.getenv("GLEAN_SERVER_URL")
    if not token:
        raise SystemExit("Set GLEAN_CLIENT_TOKEN in .env")
    if not instance and not server_url:
        raise SystemExit("Set GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL in .env")
    return Glean(
        api_token=token.strip(),
        instance=instance.strip() if instance else None,
        server_url=server_url.strip() if not instance and server_url else None,
        timeout_ms=timeout_ms,
    )


def _act_as_headers() -> dict[str, str]:
    act_as = os.getenv("GLEAN_ACT_AS")
    if not act_as:
        raise SystemExit("Set GLEAN_ACT_AS in .env (email for X-Glean-ActAs header)")
    return {"X-Glean-ActAs": act_as.strip()}


_QUERY_GEN_PROMPT = (
    "You expand a user's question into short keyword search queries for a "
    "corporate search engine. Given the question below, produce {n} diverse, "
    "concise queries (3-8 words each) that together cover different facets, "
    "synonyms, and likely document phrasings. Return ONLY a JSON array of "
    "strings, no prose.\n\nQuestion: {question}"
)


def _parse_query_list(text: str, n: int) -> list[str]:
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, list):
                queries = [str(q).strip() for q in parsed if str(q).strip()]
                if queries:
                    return queries[:n]
        except json.JSONDecodeError:
            pass
    lines = [re.sub(r"^[\s\-\*\d\.\)]+", "", line).strip().strip('"\'')
             for line in text.splitlines()]
    return [line for line in lines if line][:n]


def _chat_text(response: models.ChatResponse) -> str:
    parts: list[str] = []
    for msg in response.messages or []:
        if msg.author == models.Author.USER:
            continue
        for frag in msg.fragments or []:
            if frag.text:
                parts.append(frag.text)
    return "".join(parts)


def generate_search_queries(user_question: str, n: int = DEFAULT_NUM_QUERIES) -> list[str]:
    _load_env()
    prompt = _QUERY_GEN_PROMPT.format(n=n, question=user_question.strip())
    with _build_chat_client() as client:
        response = client.client.chat.create(
            messages=[
                models.ChatMessage(
                    author=models.Author.USER,
                    fragments=[models.ChatMessageFragment(text=prompt)],
                )
            ],
            agent_config=models.AgentConfig(agent=models.AgentEnum.FAST),
            save_chat=False,
            timeout_millis=30_000,
            http_headers=_act_as_headers(),
        )
    queries = _parse_query_list(_chat_text(response), n)
    if not queries:
        queries = [user_question.strip()]
    return queries


def _build_object_type_filter(object_type: str | None) -> list[models.FacetFilter] | None:
    if not object_type:
        return None
    return [
        models.FacetFilter(
            field_name="type",
            values=[
                models.FacetFilterValue(
                    value=object_type,
                    relation_type=models.RelationType.EQUALS,
                )
            ],
        )
    ]


def search_documents(
    query: str,
    top_k: int = 5,
    datasource: str = DEFAULT_DATASOURCE,
    object_type: str | None = DEFAULT_OBJECT_TYPE,
    client: Glean | None = None,
) -> list[SearchHit]:
    if client is None:
        _load_env()
        with _build_client() as owned:
            return search_documents(
                query,
                top_k=top_k,
                datasource=datasource,
                object_type=object_type,
                client=owned,
            )
    response = client.client.search.query(
        query=query,
        page_size=top_k,
        max_snippet_size=240,
        request_options=models.SearchRequestOptions(
            datasource_filter=datasource,
            response_hints=[models.ResponseHint.RESULTS],
            facet_bucket_size=max(top_k, 10),
            facet_filters=_build_object_type_filter(object_type),
            return_llm_content_over_snippets=True,
        ),
    )
    hits: list[SearchHit] = []
    for rank, result in enumerate(response.results or [], start=1):
        doc = result.document
        snippet = next((" ".join((s.text or "").split()) for s in (result.snippets or []) if s.text), "")
        hits.append(
            {
                "rank": str(rank),
                "title": result.title or (doc.title if doc else "") or "(untitled)",
                "url": result.url or (doc.url if doc else "") or "",
                "doc_id": doc.id if doc and doc.id else "",
                "snippet": snippet,
            }
        )
    return hits


RRF_K = 60


def _rrf_fuse(
    per_query_hits: list[list[SearchHit]],
    top_k: int,
) -> list[SearchHit]:
    scores: dict[str, float] = {}
    best_hit: dict[str, SearchHit] = {}
    for hits in per_query_hits:
        for hit in hits:
            key = hit.get("doc_id") or hit.get("url") or hit.get("title") or ""
            if not key:
                continue
            try:
                rank = int(hit.get("rank") or 0)
            except ValueError:
                rank = 0
            if rank <= 0:
                rank = len(best_hit) + 1
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            prior = best_hit.get(key)
            if prior is None or rank < int(prior.get("rank") or 10**9):
                best_hit[key] = hit
    ordered_keys = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)
    fused: list[SearchHit] = []
    for new_rank, key in enumerate(ordered_keys[:top_k], start=1):
        hit = dict(best_hit[key])
        hit["rank"] = str(new_rank)
        hit["rrf_score"] = f"{scores[key]:.6f}"
        fused.append(hit)
    return fused


def fetch_document_contents(
    hits: list[SearchHit],
    client: Glean | None = None,
) -> dict[str, str]:
    """Fetch full `fullTextList` body for each hit. Returns {doc_id_or_url: text}."""
    if not hits:
        return {}
    if client is None:
        _load_env()
        with _build_client() as owned:
            return fetch_document_contents(hits, client=owned)

    specs: list[models.DocumentSpecUnion] = []
    keys: list[str] = []
    seen: set[str] = set()
    for hit in hits:
        doc_id = hit.get("doc_id") or ""
        url = hit.get("url") or ""
        key = doc_id or url
        if not key or key in seen:
            continue
        seen.add(key)
        keys.append(key)
        specs.append(models.DocumentSpec2(id=doc_id) if doc_id else models.DocumentSpec1(url=url))
    if not specs:
        return {}

    snippet_fallback = {
        (hit.get("doc_id") or hit.get("url") or ""): (hit.get("snippet") or "")
        for hit in hits
        if (hit.get("doc_id") or hit.get("url") or "")
    }
    request = models.GetDocumentsRequest(
        document_specs=specs,
        include_fields=[models.GetDocumentsRequestIncludeField.DOCUMENT_CONTENT],
    )
    retrieve_params = inspect.signature(client.client.documents.retrieve).parameters
    try:
        if "get_documents_request" in retrieve_params:
            response = client.client.documents.retrieve(get_documents_request=request)
        elif "request" in retrieve_params:
            response = client.client.documents.retrieve(request=request)
        else:
            # Fall back to a positional call for older/newer generated SDK variants.
            response = client.client.documents.retrieve(request)
    except GleanBaseError as exc:
        if exc.status_code in {401, 403}:
            # Some tokens can search but cannot retrieve full document bodies.
            return {key: text for key, text in snippet_fallback.items() if text}
        raise

    docs = response.documents or {}
    out: dict[str, str] = {}
    for key in keys:
        entry = docs.get(key)
        if entry is None:
            continue
        content = getattr(entry, "content", None)
        text_list = getattr(content, "full_text_list", None) if content else None
        if text_list:
            out[key] = "\n\n".join(t for t in text_list if t)
    return out


def perform_searches(
    user_question: str,
    n_queries: int = DEFAULT_NUM_QUERIES,
    top_k: int = 5,
    datasource: str = DEFAULT_DATASOURCE,
    object_type: str | None = DEFAULT_OBJECT_TYPE,
    max_workers: int = 5,
) -> SearchBundle:
    queries = generate_search_queries(user_question, n=n_queries)
    with _build_client() as client:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(queries))) as pool:
            per_query_hits = list(
                pool.map(
                    lambda q: search_documents(
                        q,
                        top_k=top_k,
                        datasource=datasource,
                        object_type=object_type,
                        client=client,
                    ),
                    queries,
                )
            )
    results_by_query: list[SearchResultGroup] = [
        {"query": query, "hits": hits} for query, hits in zip(queries, per_query_hits)
    ]
    fused = _rrf_fuse(per_query_hits, top_k=top_k)
    return {
        "question": user_question,
        "queries": queries,
        "results": results_by_query,
        "unique_hits": fused,
    }


def main() -> None:
    question = "How do our agents handle tool use?"
    bundle = perform_searches(question, n_queries=3, top_k=3)
    print(f"Question: {bundle['question']}")
    print("Generated queries:")
    for q in bundle["queries"]:
        print(f"  - {q}")
    print(f"\nUnique hits ({len(bundle['unique_hits'])}):")
    for hit in bundle["unique_hits"]:
        print(f"  {hit['title']} — {hit['url']}")


if __name__ == "__main__":
    main()
