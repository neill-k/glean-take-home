# Glean Chatbot — FastMCP Server

Ingests a 300-paper arXiv PDF corpus into a Glean sandbox
datasource and exposes a single MCP tool (`accept_answer_question`) that answers
natural-language questions with inline citations back to the indexed content.

The full pipeline uses Glean's **Indexing**, **Search**, and **Chat** APIs.


See [docs/design_note.md](docs/design_note.md) for more.

---

## Architecture & data flow

```
  CSV + PDFs (local)                         indexing time
        │
        │  utils/index_files.py
        │  (Indexing API)
        ▼
  Glean datasource "interviewds"

  ──────────────────────────────────────────  runtime
  user question
        │
        ▼
  MCP tool: accept_answer_question
    1. Chat(FAST)     → expand question into N keyword queries
    2. Search × N     → parallel Glean search, RRF-fused into top_k hits
    3. Chat(FAST)     → grounded answer with inclusions=doc_specs
    4. Parse response → { answer, citations[], queries[] }
```

Key files:

- [server.py](server.py) — FastMCP server + the `accept_answer_question` tool.
- [utils/index_files.py](utils/index_files.py) — CSV-driven PDF uploader (Indexing API).
- [utils/search.py](utils/search.py) — query expansion, parallel search, RRF fusion.
- [utils/citations.py](utils/citations.py) — chat-response → `(answer, citations[])`.
- [utils/check_index.py](utils/check_index.py) — bulk upload-status checker (debug API).
- [tests/test_glean_workflow.py](tests/test_glean_workflow.py) — integration tests:
  index → confirm → search → answer.
- [tests/trace_pipeline.py](tests/trace_pipeline.py) — step-by-step diagnostic runner.

---

## Requirements

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
- Glean sandbox credentials from the take-home brief PDF

## 1. Configure environment variables

Copy the example env file and fill it in:

```bash
cp .env.example .env
```

| Variable               | Required | Purpose                                                              |
| ---------------------- | -------- | -------------------------------------------------------------------- |
| `GLEAN_INDEXING_TOKEN` | yes      | Indexing API — used by `utils/index_files.py` to push PDFs.          |
| `GLEAN_SEARCH_TOKEN`   | yes      | Search API token used for retrieval requests.                        |
| `GLEAN_CLIENT_TOKEN`   | yes      | Chat-capable client token used for query expansion and final answer. |
| `GLEAN_INSTANCE_NAME`  | yes**    | Glean instance name (e.g. `support-lab`). Used to build the host.    |
| `GLEAN_SERVER_URL`     | no       | Full override for the Glean base URL (alternative to instance name). |
| `GLEAN_ACT_AS`         | yes*     | Email sent as `X-Glean-ActAs` on both Chat API calls.                |
| `GLEAN_ENV_FILE`       | no       | Override the path to `.env`.                                         |

\* Used alex@glean-sandbox.com for testing.
\*\* Either `GLEAN_INSTANCE_NAME` or `GLEAN_SERVER_URL` must be set.

Runtime auth model:

- Query expansion and grounded answer generation both use `GLEAN_CLIENT_TOKEN`
  plus `GLEAN_ACT_AS`.
- Search retrieval uses `GLEAN_SEARCH_TOKEN` against the Search API.


## 2. Install dependencies

```bash
uv sync
```

## 3. Index the sample corpus

The sample corpus is 300 arXiv PDFs across 6 topics under `datasource/output/`,
listed in `datasource/output/arxiv_topic_collection.csv`. Upload them to Glean:

```bash
uv run python utils/index_files.py
```

This repo assumes the sandbox datasource `interviewds` already exists and is
configured to accept these documents. The datasource object definition and 
URL regex were adjusted directly to fit the sample corpus, so the
bootstrap/config step is not automated in this repo.

The script is safely re-runnable — it calls Glean's debug status endpoint first
and skips docs already in a healthy upload state. Logs are written to
`logs/index_files_<timestamp>.log`.

## 4. Confirm indexed content is searchable

Check upload status directly via the debug endpoint:

```bash
uv run python utils/check_index.py
```

Or run a live search + chat end-to-end via the diagnostic tracer:

```bash
uv run python tests/trace_pipeline.py "How do agents handle tool use?"
```

This prints each stage (query expansion → per-query hits → RRF fusion → chat
response → rendered citations) to verify each step.

There are also some minimal integration tests. Run them with:

```bash
uv run pytest -m integration
```

## 5. Run the MCP server

```bash
uv run fastmcp run server.py
```

This starts the FastMCP server over stdio.

I had to modify the mcp server config from what fastmcp generated automatically to include
an explicit `uv run --with ...` launcher instead. This was the more reliable
setup in local Windows testing because it installs the FastMCP runtime
dependencies in the Claude Desktop launch context instead of assuming the repo
virtualenv is already active.

### Known-good Claude Desktop config

```json
{
  "mcpServers": {
    "agents-question-answering": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "fastmcp",
        "--with",
        "glean-api-client",
        "--with",
        "python-dotenv",
        "--with",
        "openpyxl",
        "--with",
        "tenacity",
        "fastmcp",
        "run",
        "C:\\Users\\neill\\code\\glean-take-home\\server.py" ### This path needs to be customized per user
      ],
      "env": {}
    }
  }
}
```

### The tool: `accept_answer_question`

| Parameter   | Type   | Default | Description                                             |
| ----------- | ------ | ------- | ------------------------------------------------------- |
| `question`  | string | —       | Natural-language question (required).                   |
| `n_queries` | int    | 3       | How many expanded keyword queries to generate.          |
| `top_k`     | int    | 10      | RRF-fused hit cap passed to the chat inclusions filter. |

Returns:

```jsonc
{
  "question":  "…the original question…",
  "queries":   ["…expanded query 1…", "…expanded query 2…"],
  "answer":    "…grounded answer with inline [1], [2] markers and a trailing Sources: footer…",
  "citations": [
    { "number": "1", "title": "…", "url": "https://…", "doc_id": "…", "tracking_token": "…" }
  ]
}
```

## 6. Teardown

To delete the indexed corpus from the sandbox:

```bash
uv run python utils/delete_all_docs.py
```

This scopes deletes to the csv file `datasource/output/arxiv_topic_collection.csv` to avoid accidentally wiping other data in the sandbox.

---

## Assumptions/Notes

- **Corpus is fixed and small.** The sample corpus is 300 arxiv PDFs across 6
  topics about agents, MCP, and agent skills. There is no incremental sync,
  delete-on-remove, or change detection; indexing is a setup step outside the
  MCP tool, not a user-facing runtime action.
- **Target datasource and object type.** Use `interviewds` with
  `object_type=ArxivPaper`.
- **Datasource bootstrap is out-of-band.** The code indexes into an existing
  datasource, but does not create or manage datasource config. The sandbox used
  during development required datasource/object-definition fixes in Glean
  before indexing succeeded reliably.
- **Permissions are open inside the sandbox.** Every doc is uploaded with
  `allow_all_datasource_users_access=True`. `X-Glean-ActAs` is still used on
  both Chat API calls so the permission path is exercised end-to-end, but the
  underlying data is not actually gated.
- **Single-turn tool contract.** The MCP tool is stateless — `save_chat=False`.
  Multi-turn context is out of scope. The calling client can manage conversation
  history if needed.
- **Grounding via `inclusions`, not prompt stuffing.** Pass the top_k hits as
  `document_specs` in `ChatRestrictionFilters` rather than inlining document
  bodies into the prompt. That keeps the request smaller and lets Glean do the
  final retrieval/chunk selection work.
- **Weak retrieval is not separated from empty retrieval yet.** The tool has a
  dedicated no-hits branch, but any non-empty hit list currently goes straight
  into grounded answer generation.
- **Agentic tooling use.** Repo was built with Claude Code, Codex, and VSCode.
