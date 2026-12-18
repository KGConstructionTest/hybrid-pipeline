# Hybrid Pipelines

Flask API that builds RDF/Turtle knowledge graphs using local Ollama inference and public Wikidata endpoints. The workflow is **NER → deterministic candidate retrieval → graph-assisted disambiguation → RDF**. It adapts the LLM–ontology design to Wikidata without requiring Neo4j or an ontology import. This is the repository's only pipeline; there is no model-directed retrieval mode.

## Requirements

- Python 3.12 (the supported runtime).
- A running Ollama instance and network access to Wikidata's Action API and SPARQL endpoint.

## Quick start

Run from this project directory (`hybrid-pipelines/` when using the combined workspace):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
ollama pull llama3.1:8b
python -m hybrid_pipelines
```

Keep Ollama running. Edit `.env` using [.env.example](.env.example); the application loads it automatically. If you select another model, pull that model instead. See the [run guide](docs/how-to-run.md) for Bash instructions and troubleshooting.

## Usage

The default API address is `http://127.0.0.1:5050`. From another terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:5050/health
$body = @{ text = "Douglas Adams was born in Cambridge." } | ConvertTo-Json
$result = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:5050/analyze -ContentType application/json -Body $body
$result.entities
$result.rdf
$result.pipeline | ConvertTo-Json -Depth 20
```

1. **NER:** the LLM extracts verbatim source surfaces and classifies them against configured Wikidata semantic roots whose labels are fetched at runtime. Python computes exact zero-based, end-exclusive character spans, including repeated occurrences.
2. **Candidate selection (no LLM):** Python searches Wikidata, filters candidates through instance/subclass ancestry, and retains a bounded per-mention pool of authentic QIDs, labels, and descriptions.
3. **Graph-assisted disambiguation:** Python retrieves bounded candidate neighborhoods, finds shortest available one- or two-hop connections between candidates of different mentions, and filters high-degree intermediates. The LLM translates paths, summarizes them, and selects one retrieved QID or null per mention. Python enforces per-mention candidate membership and supplies canonical labels.
4. **RDF:** a fresh context contains the source, resolved annotations, and selected identity evidence. The LLM returns raw Turtle validated by RDFLib.

All model calls disable tools. Each generation stage has up to three validation attempts under the shared processing budget. With no retrieved paths, translation and summarization are skipped. The response adds a `pipeline` audit containing NER annotations, candidate pools, raw directed paths, generated path prose, and retrieval limits; `tool_calls` records deterministic host retrievals.

Public Wikidata search replaces Lucene retrieval without promising a 0.80 similarity threshold. Wikidata category roots are configurable, rather than a universal SNOMED-style hierarchy. Hub filtering uses threshold-qualified retrieved intermediates, not a global GDS ranking of Wikidata's top 350 nodes. See the [adaptation and limits](docs/graph-pipeline.md).

Span alignment and per-pool selection are enforced. RDF validation remains syntax/prefix/nonempty validation; it does not establish factual correctness or enforce an RDF-ID whitelist. See the [API contract](docs/analyze.md).

## Configuration and logs

[.env.example](.env.example) lists the available settings. Defaults are `llama3.1:8b`, seed 42, temperature 0, and a 2048-token generation limit. The Ollama client sends task messages directly to `/api/chat`, without native tools or synthetic assistant turns. Events and model responses are logged to `logs/analyze_log.jsonl` and `logs/ollama_responses.jsonl`.

Set `WIKIDATA_CATEGORY_ROOTS` to classes appropriate for your source domain. The API fetches their readable labels and filters candidates through their ancestry. The shared request budget defaults to 3600 seconds; graph retrieval is capped at 50 unique candidates, 200 incident edges per candidate, 100 intermediate nodes, and 40 returned paths. See the [configuration reference](docs/how-to-run.md#pipeline-settings) before changing limits.

Wikidata HTTP reads are serialized and spaced by 2 seconds by default across analyses in one application instance. Successful responses are cached for 5 minutes; degree checks use batches of five nodes. Temporary failures have up to three retries with exponential backoff and `Retry-After` support. Set `WIKIDATA_REQUEST_INTERVAL_SECONDS` to a larger value for slower access; waiting remains within the request budget.

Candidate typing uses bounded batched Action API reads rather than transitive SPARQL. Proof limits and missing data are exposed in `pipeline.typing`; only category-proved candidates are accepted. After NER, candidate and graph retrieval share at most 240 seconds or half the remaining analysis time, whichever is smaller. Graph enrichment is additionally capped at 120 seconds. Interrupted candidate lookups remain unresolved; `pipeline.retrieval`, `pipeline.typing`, and `pipeline.graph` expose incomplete evidence. HTTP 200 can include these limitations, so inspect the audit when evaluating results. Path translation uses batches of eight paths with an exact-length JSON Schema; retries repeat only the failed batch. RDF remains raw Turtle. The model profile is unchanged; the shared analysis budget is 3600 seconds.

Full source text goes to the configured Ollama service; extracted surfaces and QIDs go to public Wikidata. Logs include source text and model responses. The default deployment uses local inference but requires network access for grounding.

## Quality checks

With the virtual environment active:

```powershell
python -m ruff format --check .
python -m ruff check .
python -m pyright
python -m pytest
```

Tests use doubles for external services. CI runs the same checks on Python 3.12 for pushes, pull requests, and manual runs.

## Project structure

- [src/hybrid_pipelines/](src/hybrid_pipelines/): application, domain, infrastructure, and HTTP controllers.
- [graph_pipeline.py](src/hybrid_pipelines/application/graph_pipeline.py), [disambiguation.py](src/hybrid_pipelines/domain/disambiguation.py), and [wikidata_graph.py](src/hybrid_pipelines/infrastructure/wikidata_graph.py): pipeline orchestration, validated contracts, and deterministic retrieval.
- [prompt/](prompt/): system instructions and task templates.
- [tests/](tests/): automated checks.
- [docs/](docs/): operational and API documentation.

## Documentation

[Run guide](docs/how-to-run.md) · [API](docs/analyze.md) · [Graph pipeline](docs/graph-pipeline.md) · [Prompts](docs/prompt.md) · [Testing](docs/how-to-test.md)


NER, path translation, path summary and candidate selection use JSON output schemas. NER categories come from the configured runtime category list; selection constrains each mention to its own retrieved candidate IDs or JSON null. Host validation still checks exact source spans, coverage and candidate membership. RDF generation remains raw Turtle without a response schema. These constraints improve structural output and do not establish semantic correctness.
