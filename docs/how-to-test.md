# Tests and quality checks

[README](../README.md) · [Run guide](how-to-run.md)

## Setup

Use Python 3.12 and activate the project virtual environment as described in the [run guide](how-to-run.md). Run from this project directory:

```powershell
python -m pip install -e ".[dev]"
```

## Automated checks

Run the same checks as CI, in this order:

```powershell
python -m ruff format --check .
python -m ruff check .
python -m pyright
python -m pytest
```

These commands also work in Bash. Formatting and lint checks do not modify files. To apply formatting intentionally, run `python -m ruff format .`.

## Test coverage

Unit tests cover the graph pipeline, deterministic Wikidata retrieval, unresolved mentions, retries, limits, RDF validation, HTTP responses, configuration, and logging. External calls are replaced with test doubles; Ollama and Wikidata are not required.

Graph pipeline tests cover exact Unicode/repeated-source spans, per-occurrence semantic categories, candidate-pool enforcement, canonical labels, deterministic type-filtered retrieval, SPARQL query parsing, shortest paths and direction, hub filtering, audit metadata, stage ordering, retries, and cancellation. Unit tests do not establish real-world disambiguation accuracy.

Run only unit tests with `python -m pytest tests/unit`. HTTP behavior is covered by unit tests in this project.

For focused pipeline and retrieval checks:

```powershell
python -m pytest tests/unit/test_graph_pipeline.py tests/unit/test_wikidata_graph.py -q
```

| Test module | Coverage |
|---|---|
| `test_graph_pipeline.py` | Stage ordering, exact spans, repeated occurrences, candidate selection, failed-batch retries, ordered translation schemas, time reservation, incomplete retrieval audit, and global cancellation. |
| `test_wikidata_graph.py` | Search/type filtering, query syntax, path direction/length, hub and intermediate limits, missing-label fallback, and API errors. |
| `test_wikidata_transport.py` | Shared pacing across event loops, cache lifetime/eviction, duplicate reads, retry limits/backoff, `Retry-After`, and cancellation. |
| `test_wikidata_typing.py` | Bounded category proofs, claim ranks, subclass-vs-metaclass semantics, cycles, limits, missing data, batches, and per-entity cache reuse. |
| `test_analyze_controller.py` | Request validation, response fields, and HTTP error mappings. |
| `test_structured_rdf.py` | Raw Turtle acceptance, prefix/nonempty requirements, literal preservation, and invalid wrappers/syntax. |
| `test_prompts.py` | RDF instructions, template inputs, few-shot examples, and retry content. |
| `test_configuration.py` | Environment defaults/overrides, generation profile, and application settings wiring. |
| `test_ollama_client.py` | Task messages, unchanged generation options/timeouts, response logging, and JSON Schema sent only when explicitly requested. |
| `test_request_logger.py` | Correlated JSONL request events. |

These checks use deterministic doubles and do not assert an accuracy score for the selected model. SPARQL parsing verifies syntax, not live endpoint performance or data coverage.

## Live verification

Start the dependencies and API following the [run guide](how-to-run.md). Check `GET /health`, then send the [README example](../README.md#usage). Inspect RDF, JSONL logs, `tool_calls`, and the new `pipeline` audit. Live checks depend on model behavior and public Wikidata availability and are not part of CI.

For each live sample:

1. Confirm health reports both `llm` and `wikidata` as `ok`, and that the configured model has been pulled.
2. Submit a short text with an `idempotence_key` so its events are easy to locate.
3. Check that `text[start:end]` matches each returned surface in the trimmed input. Inspect category assignments and per-mention candidate pools.
4. Confirm each selected QID belongs to its own candidate pool; assess whether its description matches the intended contextual identity. Null is valid when candidates do not fit.
5. Inspect actual path directions alongside summaries, and review `pipeline.graph` for truncation, hub exclusions, or omitted intermediates. A single mention or disconnected graph can legitimately produce no paths.
6. Inspect RDF against the original text. Valid Turtle is not proof that the statements are correct or complete. Compare representative cases against manually labeled expected identities before making accuracy claims.

For documentation-only edits, verify Markdown links, fenced JSON examples, documented setting names, and `git diff --check`. The full model workflow does not need to be rerun when only documentation changes.
