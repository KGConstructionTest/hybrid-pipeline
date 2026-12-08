# Run guide

[README](../README.md) · [API](analyze.md) · [Testing](how-to-test.md)

## Requirements

Use Python 3.12, a running Ollama instance, and access to the public Wikidata Action API and SPARQL endpoint. No graph database import is required. Run commands from `hybrid-pipelines/` in the combined workspace, or the repository root if checked out separately.

## Install

PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Bash (Linux/macOS):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

## Configure and start

Copy [.env.example](../.env.example) only if `.env` does not exist:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Bash equivalent: `test -f .env || cp .env.example .env`.

Edit the model, endpoints, limits, and log paths in `.env`. The application loads this file automatically. Keep Ollama running (start `ollama serve` in a separate terminal if necessary), then run:

```powershell
ollama pull llama3.1:8b
python -m hybrid_pipelines
```

If you change the model in `.env`, pull that model instead. The default address is `http://127.0.0.1:5050`.

The installed console command `hybrid-pipelines` starts the same application. The bundled entry point binds to `127.0.0.1:5050` with Flask debug mode enabled for local development. Run from this project directory so `.env`, prompts, and relative log paths resolve as expected.

## Verify

From another terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:5050/health
```

Bash equivalent: `curl http://127.0.0.1:5050/health`. Once healthy, send the [README request](../README.md#usage). See the [API](analyze.md) for error codes.

For a Bash analysis request:

```bash
curl --fail-with-body http://127.0.0.1:5050/analyze \
  -H 'Content-Type: application/json' \
  -d '{"text":"Douglas Adams was born in Cambridge.","idempotence_key":"demo-1"}'
```

The request waits for retrieval and generation to finish. Allow the client enough time for the configured processing budget. Successful output contains resolved entities, raw Turtle, and the `pipeline` audit.

## Pipeline settings

The default Flask pipeline is documented in [graph pipeline settings](graph-pipeline.md). Configure `WIKIDATA_CATEGORY_ROOTS`, search/candidate/graph limits, and the NER, path, summary, and selection templates using [.env.example](../.env.example). Category labels are fetched from Wikidata. Exact source offsets are computed in Python. Existing `.env` files are preserved; new settings default automatically.

All default-pipeline model stages disable tools and allow three validation attempts. The shared analysis budget remains 660 seconds by default. The native Ollama `/api/chat` client, generation profile, RDF system/task templates, and JSONL logging remain in use. Public search receives extracted mention surfaces; SPARQL receives QIDs. This is not a fully offline deployment.

Environment variables already set in the process take precedence over `.env`. Relative log paths are resolved from the working directory. Keep existing `.env` values when upgrading and compare them with [.env.example](../.env.example).

### Inference and request settings

| Setting | Default | Meaning |
|---|---|---|
| `OLLAMA_API_URL` | `http://localhost:11434` | Ollama base URL; a URL ending in `/api/chat` is also accepted. |
| `OLLAMA_MODEL` | `llama3.1:8b` | Model installed in that Ollama instance. |
| `OLLAMA_TIMEOUT_SECONDS` | 660 | Per-generation HTTP timeout, bounded by remaining request time. |
| `ANALYZE_TIMEOUT_SECONDS` | 660 | Default whole-request budget, including retrieval and retries. |
| `MAX_MENTIONS` | 20 | Maximum recognized source occurrences; excess returns 400. |
| `RETRIEVAL_TIMEOUT_SECONDS` | 240 | Joint candidate/graph budget after NER, further capped at half the remaining analysis time. |
| `PATH_TRANSLATION_BATCH_SIZE` | 8 | Paths per translation call; exact-length JSON Schema applies only to this task. |
| `ANALYZE_LOG_PATH` | `logs/analyze_log.jsonl` | Correlated request events and stage results. |
| `OLLAMA_JSONL_PATH` | `logs/ollama_responses.jsonl` | Sent message histories and model responses. |

Generation options use the following defaults:

| Setting | Default |
|---|---|
| `OLLAMA_SEED` | 42 |
| `OLLAMA_TEMPERATURE` | 0 |
| `OLLAMA_TOP_K` | 1 |
| `OLLAMA_TOP_P` | 1 |
| `OLLAMA_MIN_P` | 0 |
| `OLLAMA_NUM_CTX` | 8192 |
| `OLLAMA_NUM_PREDICT` | 2048 |
| `OLLAMA_STOP` | Empty; omitted from generation options |

`OLLAMA_STOP` is a literal stop string, not a parsed JSON list. Invalid numeric environment values fall back to defaults; nonpositive Ollama timeouts use 660 seconds. Environment-based analysis and Wikidata timeouts have a one-second minimum. Per-request `max_processing_seconds` accepts any positive finite number.

### Wikidata and prompts

The [retrieval settings table](graph-pipeline.md#retrieval-settings-and-limits) lists search, category, graph, degree, and endpoint settings. The [prompt guide](prompt.md#templates) lists all eight prompt settings and their files. Limits are independent: for example, 20 mentions with five candidates each can exceed the 50-unique-candidate graph cap. Reduce input size or adjust the applicable cap explicitly.

Typing uses batched Action API P31/P279 reads for every category. `WIKIDATA_TYPE_MAX_DEPTH=12`, `WIKIDATA_TYPE_MAX_NODES=256`, and `WIKIDATA_TYPE_MAX_REQUESTS=8` bound each proof task. These are retrieval limits, not model settings. `pipeline.typing` records when proofs were incomplete; candidates without proof are never accepted just to bypass a timeout. Shared ancestor data is cached per entity.

`RETRIEVAL_TIMEOUT_SECONDS=240` caps candidate and graph retrieval together after NER, at no more than half the remaining analysis time. A lookup interrupted by this deadline stays unresolved, and subsequent unstarted lookups receive the same explicit incomplete status. Completed pools remain available. Inspect `pipeline.retrieval` and `pipeline.typing`; an unresolved mention after a limit does not prove there is no Wikidata match.

`WIKIDATA_GRAPH_TIMEOUT_SECONDS=120` additionally caps graph enrichment within the remaining retrieval window. An unfinished stage returns explicit incomplete metadata and any actual retrieved paths, allowing selection/RDF to proceed with that limitation. Inspect `pipeline.graph.status`, `errors`, `unfinished_anchors`, and `hub_filter_complete` when comparing results. The shared 660-second analysis budget remains unchanged. Generation can still exhaust it; the retrieval cap reserves time rather than guaranteeing success.

`PATH_TRANSLATION_BATCH_SIZE=8` avoids asking the model to translate all 40 paths in one output. Each batch uses Ollama JSON Schema output with an exact sentence count; only a failed batch is retried. Use an Ollama version supporting JSON Schema `format`. Raw RDF and the shared generation options remain unchanged.

`WIKIDATA_CATEGORY_ROOTS` must contain one to 50 valid QIDs with readable labels. Search limit is clamped to 1–50; positive graph limits are clamped to at least one. `WIKIDATA_HUB_TOP_K=0` disables degree-based hub filtering, while neighborhood, intermediate, and path caps still apply.

To pace public endpoint access more conservatively, set for example:

```dotenv
WIKIDATA_REQUEST_INTERVAL_SECONDS=5
WIKIDATA_MAX_RETRIES=3
WIKIDATA_RETRY_BACKOFF_SECONDS=5
WIKIDATA_CACHE_TTL_SECONDS=300
WIKIDATA_DEGREE_BATCH_SIZE=5
```

The default interval is 2 seconds, shared by API/SPARQL reads across analyses in the same application instance. A 429/temporary 5xx response triggers exponential backoff and honors `Retry-After`. Degree checks use small batches, repeated successful reads use the cache, and the generic entity category avoids universal-ancestry queries. Restart the API after changing settings. Pacing, queueing, and retries all consume the analysis budget; a long server-requested cooldown can therefore end in 504. Extra server workers do not share the gate or cache.

## Logs and troubleshooting

Runtime log directories are created automatically. Inspect `logs/analyze_log.jsonl` for request events and `logs/ollama_responses.jsonl` for model responses.

Request logs include `analyze_started`, validated NER annotations, generation responses and validation results, then `analyze_completed` or `analyze_failed`. The completed record contains the response audit. Source text and prompts are logged; treat these files as containing the submitted data.

`candidate_retrieval_started`/`candidate_retrieval_completed` identify each unique surface/category lookup; completed events include candidate count and elapsed seconds. `graph_retrieval_started`/`graph_retrieval_completed` identify the graph stage and its elapsed time. These events distinguish slow candidate typing from neighborhood/degree/label retrieval without increasing the shared inference budget. Remote timeout details name the Action API operation or SPARQL retrieval type.

- For HTTP 503, inspect the health response and check the configured dependencies.
- If Ollama refuses the connection, start `ollama serve`. If generation reports a missing model, pull the exact `OLLAMA_MODEL`; the health check does not verify model installation.
- For HTTP 400 mention/candidate limits, submit shorter text or adjust `MAX_MENTIONS`/`WIKIDATA_MAX_CANDIDATES`.
- For HTTP 422, inspect the phase named in `details` and the corresponding model response. Increasing the token limit may help truncated JSON or Turtle; it does not fix incorrect candidate choices.
- For HTTP 502, inspect required Action API/Ollama availability and returned error details. Wikidata transient errors are retried up to `WIKIDATA_MAX_RETRIES` before failure is returned. Graph-enrichment failures are reported in `pipeline.graph` and can produce an explicitly incomplete HTTP 200 response. For persistent 429 responses, increase `WIKIDATA_REQUEST_INTERVAL_SECONDS` and avoid multiplying server workers. The pipeline does not substitute model-invented IDs after retrieval failures.
- For HTTP 504, check endpoints and graph limits before raising the request budget. Multiple bounded queries and generation attempts share that budget.
- For missing paths, inspect `pipeline.graph` for truncation or hub exclusions. No paths does not establish that a candidate is wrong.
- After changing dependencies, reinstall with `python -m pip install -e ".[dev]"`.
