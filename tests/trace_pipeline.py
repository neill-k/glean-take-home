"""Manual diagnostic runner for the RAG pipeline.

Runs the full question-answering pipeline step-by-step and logs the input
and output of each stage to stdout. Not a pytest test — invoke directly:

    uv run python tests/trace_pipeline.py "your question here"
    uv run python tests/trace_pipeline.py "agents and tool use" --n-queries 3 --top-k 5
"""

from __future__ import annotations

import argparse
import io
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from glean.api_client import models

from server import _act_as_headers, _build_chat_client, _wrap_kb_prompt
from utils.citations import build_document_specs, render_answer_with_citations
from utils.search import (
    DEFAULT_DATASOURCE,
    DEFAULT_OBJECT_TYPE,
    _build_client,
    _load_env,
    _rrf_fuse,
    generate_search_queries,
    search_documents,
)

DEFAULT_QUESTION = "How do agents handle tool use?"
DEFAULT_N_QUERIES = 3
DEFAULT_TOP_K = 5


def banner(title: str) -> None:
    print()
    print("=" * 72)
    print(f"  {title}")
    print("=" * 72)


def _clip(text: str, n: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def trace(
    question: str,
    n_queries: int,
    top_k: int,
    datasource: str,
    object_type: str | None,
) -> None:
    banner("STEP 0: setup")
    _load_env()
    print(f"question    : {question}")
    print(f"n_queries   : {n_queries}")
    print(f"top_k       : {top_k}")
    print(f"datasource  : {datasource}")
    print(f"object_type : {object_type!r}")

    banner("STEP 1: generate_search_queries (Chat FAST)")
    t0 = time.perf_counter()
    queries = generate_search_queries(question, n=n_queries)
    print(f"elapsed: {time.perf_counter() - t0:.2f}s")
    print(f"queries ({len(queries)}):")
    for i, q in enumerate(queries, 1):
        print(f"  [{i}] {q}")

    banner("STEP 2: per-query Search (parallel)")
    t0 = time.perf_counter()
    with _build_client() as client:
        with ThreadPoolExecutor(max_workers=min(5, len(queries))) as pool:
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
    print(f"elapsed: {time.perf_counter() - t0:.2f}s")
    for qi, (query, hits) in enumerate(zip(queries, per_query_hits), 1):
        print(f"  query[{qi}] {query!r} -> {len(hits)} hits")
        for h in hits:
            print(
                f"    rank={h['rank']:>2}  {_clip(h.get('title', ''), 60):<60} "
                f"| {_clip(h.get('doc_id', ''), 70)}"
            )

    banner(f"STEP 3: RRF rerank (cap top_k={top_k})")
    fused = _rrf_fuse(per_query_hits, top_k=top_k)
    print(f"fused hits: {len(fused)}")
    for h in fused:
        print(
            f"  rank={h['rank']:>2} score={h.get('rrf_score'):<10} "
            f"{_clip(h.get('title', ''), 55):<55} | {_clip(h.get('doc_id', ''), 70)}"
        )

    banner("STEP 4: build inclusions.document_specs")
    doc_specs = build_document_specs(fused)
    print(f"document_specs: {len(doc_specs)}")
    for s in doc_specs:
        key = getattr(s, "id", None) or getattr(s, "url", None)
        print(f"  {type(s).__name__}: {key}")

    banner("STEP 5: Chat with inclusions")
    wrapped = _wrap_kb_prompt(question, fused)
    print("----- wrapped prompt sent to chat -----")
    print(wrapped)
    print("----- end prompt -----")
    t0 = time.perf_counter()
    with _build_chat_client() as client:
        response = client.client.chat.create(
            messages=[
                models.ChatMessage(
                    author=models.Author.USER,
                    fragments=[models.ChatMessageFragment(text=wrapped)],
                )
            ],
            agent_config=models.AgentConfig(
                agent=models.AgentEnum.FAST,
                tool_sets=models.ToolSets(enable_web_search=False, enable_company_tools=True),
            ),
            inclusions=models.ChatRestrictionFilters(document_specs=doc_specs),
            save_chat=False,
            timeout_millis=90_000,
            http_headers=_act_as_headers(),
        )
    print(f"elapsed: {time.perf_counter() - t0:.2f}s")
    msgs = response.messages or []
    print(f"messages: {len(msgs)}")
    for mi, msg in enumerate(msgs):
        frags = msg.fragments or []
        n_text = sum(1 for f in frags if f.text)
        n_cite = sum(1 for f in frags if f.citation)
        n_sr = sum(len(f.structured_results or []) for f in frags)
        n_act = sum(1 for f in frags if f.action)
        print(
            f"  msg[{mi}] author={msg.author} type={msg.message_type} "
            f"frags={len(frags)} text={n_text} cite={n_cite} sr={n_sr} action={n_act}"
        )
        for fi, frag in enumerate(frags):
            if frag.text:
                print(f"    frag[{fi}] text: {_clip(frag.text, 100)!r}")
            if frag.citation:
                doc = frag.citation.source_document
                print(
                    f"    frag[{fi}] citation: doc_id={(doc.id if doc else None)} "
                    f"title={_clip(doc.title if doc else '', 50)!r}"
                )
            for sr in frag.structured_results or []:
                d = getattr(sr, "document", None)
                print(
                    f"    frag[{fi}] structured_result: doc_id={(d.id if d else None)} "
                    f"title={_clip(d.title if d else '', 50)!r}"
                )
            if frag.action:
                meta = getattr(frag.action, "metadata", None)
                name = getattr(meta, "display_name", None) if meta else None
                print(f"    frag[{fi}] action: {name!r}")

    banner("STEP 6: render_answer_with_citations")
    answer, citations = render_answer_with_citations(response)
    print(f"citations: {len(citations)}")
    for c in citations:
        tok = c.get("tracking_token") or ""
        print(
            f"  [{c['number']}] {_clip(c['title'], 60):<60} | "
            f"{_clip(c.get('doc_id', ''), 70)} | tok={tok[:16]}"
        )

    banner("FINAL ANSWER")
    print(answer)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "question",
        nargs="?",
        default=DEFAULT_QUESTION,
        help=f"Question to answer (default: {DEFAULT_QUESTION!r})",
    )
    parser.add_argument("--n-queries", type=int, default=DEFAULT_N_QUERIES)
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    parser.add_argument("--datasource", default=DEFAULT_DATASOURCE)
    parser.add_argument(
        "--object-type",
        default=DEFAULT_OBJECT_TYPE,
        help='Facet filter on `type` (e.g. "arxivpaper"). Pass "" to disable.',
    )
    args = parser.parse_args()
    trace(
        args.question,
        args.n_queries,
        args.top_k,
        args.datasource,
        args.object_type or None,
    )


if __name__ == "__main__":
    main()
