# Design Note - Glean-grounded Enterprise Chatbot MCP Tool

## 1. Summary

This project is a small Glean-backed question-answering tool. It takes a fixed corpus of 300 arXiv PDFs, indexes them into one sandbox datasource, and exposes a single MCP tool, `accept_answer_question`, that returns a grounded answer with inline citations.

At runtime, the tool follows one path. It expands the user's question into a few search-friendly variants, runs those searches in parallel, fuses the results, and then asks Glean Chat to answer using only the shortlisted documents. The goal was to show a clean, Glean-native flow from indexing to retrieval to answer generation.

## 2. Workflow

The indexing side lives in `utils/index_files.py`. It reads `datasource/output/arxiv_topic_collection.csv`, which points at the local PDF corpus. For each row, it builds a `DocumentDefinition` with a deterministic id, a title from the CSV, the upstream arXiv URL as the `view_url`, the base64-encoded PDF body, and relatively open sandbox permissions via `allow_all_datasource_users_access=True`. Uploads run in a thread pool with retries for transient HTTP and network failures. Before uploading anything, the script checks Glean's debug status endpoint and skips documents that look okay, so rerunning the indexer during development should be safe. The companion script `utils/check_index.py` is for checking `uploadStatus` and `indexingStatus` directly.

One important caveat is that the code assumes the sandbox datasource `interviewds` already exists and is configured to accept these documents. I had to adjust the URL regex before indexing would work (it now includes arxiv URLs). 

On the retrieval side, `utils/search.py` does two different jobs. `search_documents()`, sends a Search API request scoped to `interviewds`, adds a facet filter for `type=arxivpaper`, and normalizes the response for rest of the pipeline: rank, title, URL, `doc_id`, and a short snippet. Second is `generate_search_queries()`. It is a Chat API call using the FAST agent with `GLEAN_CLIENT_TOKEN` and `X-Glean-ActAs` to expand the user questions into a few queries that are more likely to match how papers are titled and described. After that, `perform_searches()` fans the queries out in parallel and fuses the ranked lists with Reciprocal Rank Fusion (`k=60`). I chose RRF becuase it's simple, doesn't need an LLM reranker, and gives a nice blended ranking from multiple query variants. It can also be easily tuned or swapped out later.

The answer step is in `server.py`, which is also where the MCP tool lives. Once I have the fused list, `_chat_with_inclusions()` calls `chat.create()` with a constructed prompt, the FAST agent, web search disabled, company tools enabled, and `inclusions=ChatRestrictionFilters(document_specs=...)` built from the list of documents found during retreival. `inclusions` is intended to ground in the specific files retrieved while also leveraging Glean's Agent for retrieval and context management. Instead of pasting raw document text into the prompt, I give Glean the list of candidate documents and let it do the final retrieval inside those bounds. Chat call is stateless (`save_chat=False`) and uses `X-Glean-ActAs`. After the response comes back, `utils/citations.py` parses teh message fragments and structured results to build a stable answer string plus a normalized citation list.

## 4. Tradeoffs and limitations

- Indexing is CSV-driven and does not manage lifecycle or changes. This was done to minimize complexity for this task.
  
- Ingestion kept out of MCP surface. I felt like this was more realistic for a deployment/production scenario, where indexing would be a background process.

- Query expansion adds a small amount of latency but should help with recall to ensure the most relevant documents are considered. RRF is an easy way to blend results without needing a reranker model.

- If retrieval comes back empty, the tool returns `"No relevant documents were found."` as a normal answer payload instead of raising an MCP error. This lets clients decide what to do.

- Permissions are pretty open. Every document is uploaded with `allow_all_datasource_users_access=True`.

- Observability is pretty light. The indexer logs to `logs/index_files_*.log`, and the MCP tool reports progress through the FastMCP context.

- Doesn't try to handle bad retrieval quality. If the search results are not relevant, the answer will likely be bad too. A better implementation would attempt to run evals to measure the likelihood of relevance issues and handle the no/low-relevance cases differently.
