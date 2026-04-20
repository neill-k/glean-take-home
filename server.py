from __future__ import annotations

import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastmcp import Context, FastMCP
from glean.api_client import models
from glean.api_client.sdk import Glean

ROOT = Path(__file__).resolve().parents[0]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.citations import build_document_specs, render_answer_with_citations
from utils.search import (
    _build_client,
    _load_env,
    _rrf_fuse,
    generate_search_queries,
    perform_searches,
    search_documents,
)

mcp = FastMCP(
    name="agents-question-answering",
    instructions="Answer questions about Agents, Agent Communication, MCP, and Agent Skills research. Always respond to the user with the exact text of the answer, and ensure citations are present.",
)


def _build_chat_client(timeout_ms: int = 900_000) -> Glean:
    """Build a Glean client authenticated with the CLIENT token (for chat calls)."""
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


MIN_TOP_K = 5
MAX_TOP_K = 15
MIN_N_QUERIES = 1
MAX_N_QUERIES = 6


def _validate_params(n_queries: int, top_k: int) -> str | None:
    """Return an error message if params are out of range, otherwise None."""
    if not MIN_TOP_K <= top_k <= MAX_TOP_K:
        return (
            f"Invalid top_k={top_k}. Must be between {MIN_TOP_K} and {MAX_TOP_K} inclusive."
        )
    if not MIN_N_QUERIES <= n_queries <= MAX_N_QUERIES:
        return (
            f"Invalid n_queries={n_queries}. "
            f"Must be between {MIN_N_QUERIES} and {MAX_N_QUERIES} inclusive."
        )
    return None


_KB_PROMPT_TEMPLATE = (
    "Using only the internal knowledge base, answer the following question. "
    "Search the knowledge base to find relevant documents and cite your sources "
    "inline with [1], [2], etc.\n\n"
    "Question: {question}"
)


def _wrap_kb_prompt(question: str, hits: list[dict[str, str]] | None = None) -> str:
    prompt = _KB_PROMPT_TEMPLATE.format(question=question.strip())
    titles = [h.get("title", "") for h in (hits or []) if h.get("title")]
    if titles:
        refs = "\n".join(f"- {t}" for t in titles)
        prompt += f"\n\n HELPFUL REFERENCES: \n{refs}"
    return prompt


def _execute_searches(queries: list[str], top_k: int) -> list[dict[str, str]]:
    """Run the pre-generated queries in parallel and return the RRF-fused hits."""
    _load_env()
    with _build_client() as client:
        with ThreadPoolExecutor(max_workers=min(5, len(queries))) as pool:
            per_query_hits = list(
                pool.map(
                    lambda q: search_documents(q, top_k=top_k, client=client),
                    queries,
                )
            )
    return _rrf_fuse(per_query_hits, top_k=top_k)


def _chat_with_inclusions(question: str, hits: list[dict[str, str]]) -> models.ChatResponse:
    """Single-shot chat.create with document_specs inclusions for the given hits."""
    doc_specs = build_document_specs(hits)
    _load_env()
    with _build_chat_client() as client:
        return client.client.chat.create(
            messages=[
                models.ChatMessage(
                    author=models.Author.USER,
                    fragments=[models.ChatMessageFragment(text=_wrap_kb_prompt(question, hits))],
                )
            ],
            agent_config=models.AgentConfig(
                agent=models.AgentEnum.FAST,
                tool_sets=models.ToolSets(enable_web_search=False, enable_company_tools=True),
            ),
            inclusions=models.ChatRestrictionFilters(document_specs=doc_specs),
            save_chat=False,
            timeout_millis=900_000,
            http_headers=_act_as_headers(),
        )


def _answer_sync(
    question: str,
    n_queries: int,
    top_k: int,
) -> dict:
    error = _validate_params(n_queries=n_queries, top_k=top_k)
    if error is not None:
        return {
            "question": question,
            "answer": error,
            "queries": [],
            "citations": [],
        }
    bundle = perform_searches(question, n_queries=n_queries, top_k=top_k)
    hits = bundle["unique_hits"]
    if not hits:
        return {
            "question": question,
            "answer": "No relevant documents were found.",
            "queries": bundle["queries"],
            "citations": [],
        }

    response = _chat_with_inclusions(question, hits)
    answer_text, citations = render_answer_with_citations(response)
    return {
        "question": question,
        "answer": answer_text or "(no answer produced)",
        "queries": bundle["queries"],
        "citations": citations,
    }


@mcp.tool
async def accept_answer_question(
    question: str,
    n_queries: int = 3,
    top_k: int = 10,
    ctx: Context | None = None,
) -> dict:
    """Use this tool to answer a user's question about Agents, Agent Communication, MCP, and Agent Skills research.

    Parameters:
        question: The user's question.
        n_queries: Number of search queries to generate (1-6, default 3).
        top_k: Number of hits to retrieve per query (5-15, default 10).
    """
    total = 3

    async def progress(step: float, message: str) -> None:
        if ctx is not None:
            await ctx.report_progress(step, total, message)

    error = _validate_params(n_queries=n_queries, top_k=top_k)
    if error is not None:
        await progress(total, "Invalid parameters")
        return {
            "question": question,
            "answer": error,
            "queries": [],
            "citations": [],
        }

    await progress(0, "Generating search queries")
    queries = await asyncio.to_thread(generate_search_queries, question, n_queries)

    await progress(1, f"Searching knowledge base ({len(queries)} queries)")
    hits = await asyncio.to_thread(_execute_searches, queries, top_k)

    if not hits:
        await progress(total, "No relevant documents found")
        return {
            "question": question,
            "answer": "No relevant documents were found.",
            "queries": queries,
            "citations": [],
        }

    await progress(2, f"Generating answer from {len(hits)} documents")
    response = await asyncio.to_thread(_chat_with_inclusions, question, hits)
    answer_text, citations = render_answer_with_citations(response)
    await progress(total, f"Done ({len(citations)} citations)")
    return {
        "question": question,
        "answer": answer_text or "(no answer produced)",
        "queries": queries,
        "citations": citations,
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
