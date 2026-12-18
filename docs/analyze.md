# API

[README](../README.md) · [Run guide](how-to-run.md) · [Prompts](prompt.md)

## GET /health

Checks Ollama connectivity, configured Wikidata category labels, and a small SPARQL query. Returns 200 when both `llm` and `wikidata` are reachable, otherwise 503. Connectivity alone does not certify model accuracy or successful larger graph queries.

Example healthy response with the default model:

```json
{
  "llm": {"status": "ok", "model": "llama3.1:8b"},
  "wikidata": {"status": "ok", "backend": "Wikidata search and SPARQL"}
}
```

The Ollama check tests connectivity to `/api/tags`; it does not verify that the configured model is installed. A failed dependency reports `status: unavailable` with `details`.

## POST /analyze

### Request

```json
{"text":"Douglas Adams was born in Cambridge.","max_processing_seconds":3600,"idempotence_key":"demo-1"}
```

Requests are synchronous and use `Content-Type: application/json`.

| Field | Required | Contract |
|---|---|---|
| `text` | Yes | Nonempty string, trimmed before processing. |
| `max_processing_seconds` | No | Positive finite number for the whole request; omitted or null uses `ANALYZE_TIMEOUT_SECONDS` (3600). Booleans are invalid. |
| `idempotence_key` | No | String grouping request logs; omitted, null, or empty keys receive a UUID. This does not cache results or prevent reprocessing. |

Retry counts are fixed at three per generation stage. The request field `max_rdf_attempts` is not supported and returns 400.

### Processing and response

1. **NER:** the LLM extracts verbatim surfaces with allowed Wikidata semantic categories. Python computes exact character spans for each occurrence.
2. **Candidate selection:** Python searches Wikidata and proves category membership through bounded batched P31/P279 Action API reads. It does not use transitive SPARQL for typing. No LLM participates in retrieval; unproved candidates are excluded and limits are recorded.
3. **Graph context:** Python finds shortest available one- or two-hop connections in bounded candidate neighborhoods and filters high-degree intermediates. Two LLM tasks translate and summarize paths; both are skipped when no paths exist.
4. **Disambiguation:** Python marks mentions with empty pools unresolved. The LLM selects one candidate or null for each remaining mention. Python checks exact coverage, unique mention IDs, and membership in each supplied pool. Canonical labels come from retrieved candidates. Selection is skipped when no mention has candidates.
5. **RDF:** a fresh context receives the source, resolved annotations, selected candidate evidence, and resource list. Discarded candidates and path prose are excluded.

All LLM stages use Ollama `/api/chat` with system/user messages, no native tools, and no synthetic assistant turn. Only path translation sends a JSON Schema, requiring exactly one nonempty string per supplied path. Other stages, including raw Turtle generation, send no forced decoder schema. The client logs actual messages.

NER surfaces must occur verbatim in the trimmed source and use an allowed category QID. Python computes zero-based, end-exclusive Unicode character offsets. Repeated surfaces expand into separate occurrences; NER may specify an occurrence number when categories differ. Empty NER results skip selection and proceed to RDF, which must still satisfy its nonempty-graph contract.

Internally, NER accepts either the requested `{"entities": [...]}` result or a bare JSON array of the same entries. Both receive the same validation. This does not change the HTTP response format.

The selection model may omit locally unresolved mentions or explicitly return their known IDs with `"id": null`. Both are accepted. Unknown mention IDs, duplicates, and non-null IDs for empty pools remain invalid. Original mention IDs and source offsets are preserved; filtered mentions are never silently renumbered.

Every generation stage has up to three validation attempts under the shared processing budget. Retries contain the original task, latest invalid response, and validation error, without accumulating older retries. Successful earlier stages and external retrieval are not rerun to repair selection JSON. External failures are not replaced with ungrounded IDs.

RDF model output is raw Turtle, with no forced Ollama `format` or RDF schema. Only raw Turtle is accepted; JSON wrappers and JSON triples arrays are invalid model output. The parser checks Turtle syntax, required `rdfs`, `wd`, and `kg` declarations, and a non-empty graph. The prompts request the additional `xsd` declaration and source-supported relationships. The code does not compare RDF IDs with NED or reject datatype lexical forms after parsing, and returns the validated Turtle without local correction.

JSON stages use `GRAPH_RETRY_PROMPT_NAME`; RDF uses `RETRY_PROMPT_NAME`. Graph prose is model-generated and may be imperfect; final selection also receives raw directed paths. Candidate provenance does not establish contextual identity accuracy.

The response contains `text`, `entities`, `rdf`, `tool_calls` (names, arguments, results), `source_attribution`, and `pipeline`. Each entity contains `mention` (surface, start, end), `id`, `iri`, and canonical `label`. Unresolved IDs/IRIs are null and use the source surface as label. `pipeline` contains `ner`, `candidates`, `paths`, `path_sentences`, `path_context`, and `graph` metadata.

`tool_calls` is an audit field recording deterministic host operations, not model-selected calls. Operation names are `wikidata_categories`, `wikidata_candidate_search`, and `wikidata_graph_paths`. Each record contains `name`, `arguments`, and `result`; repeated surface/category pairs share one search record.

An illustrative entity entry for the example request, if the writer is selected:

```json
{
  "mention": {"surface": "Douglas Adams", "start": 0, "end": 13},
  "id": "Q42",
  "iri": "http://www.wikidata.org/entity/Q42",
  "label": "Douglas Adams"
}
```

The `pipeline` object provides the intermediate evidence:

| Field | Content |
|---|---|
| `ner` | Source annotations with `mention_id`, `surface`, `start`, `end`, and category QID. |
| `candidates` | Those annotations plus each mention's retrieved candidate array (`id`, `label`, `description`). |
| `typing` | Metadata by original mention ID: method, completeness, proof limits, API batch count, missing nodes, and candidate IDs without a category proof. |
| `paths` | Lists of one or two directed edges, with subject/property/object IDs and readable labels. |
| `path_sentences` | Generated translations in path order; batches default to eight paths, with retries scoped to the failed batch. Empty when no paths were found. |
| `retrieval` | Effective/configured candidate-plus-graph budget, elapsed seconds, completeness, and budget exhaustion flags. |
| `path_context` | Generated summary, or a no-paths reminder. |
| `graph` | Retrieval scope and filtering/truncation metadata. |

Graph metadata always includes `scope`, `excluded_hubs`, and `truncated_anchors`. When cross-mention candidate pairs are evaluated, it also includes `hub_min_degree`, `hub_ranking`, `omitted_intermediates`, `path_limit_reached`, and `neighborhood_sampling`. Reaching the path cap signals a limit, not proof that additional paths exist. Retrieval is bounded and not exhaustive over Wikidata. See [architecture](graph-pipeline.md).

After NER, candidate and graph retrieval together receive at most `RETRIEVAL_TIMEOUT_SECONDS` (240 by default) or half the remaining analysis time. Graph enrichment receives at most another configured limit of 120 seconds within that same retrieval window. When the retrieval deadline interrupts a candidate lookup, its pool is unresolved with `method = "retrieval_budget_exhausted"`, `complete = false`, and `limits_reached = ["retrieval_time"]`. Completed pools are retained. `pipeline.retrieval` reports `budget_seconds`, `configured_budget_seconds`, `seconds`, `status`, `budget_exhausted`, and `candidate_budget_exhausted`.

`pipeline.graph.status` is `not_needed`, `complete`, or `incomplete`. Incomplete results list errors and unfinished anchors; `hub_filter_complete` indicates whether degree filtering finished. HTTP 200 may contain explicitly incomplete retrieval, while still using only retrieved candidate identities and actual paths. Candidate-search/API failures before the retrieval deadline continue to fail the request. An empty pool caused by a typing or time limit is unresolved, not evidence that no suitable entity exists. Reserving time reduces retrieval overruns but does not guarantee generation finishes within the shared deadline.

### Status codes

| Status | Meaning |
|---|---|
| 200 | Analysis completed. |
| 400 | Invalid request, mention limit, or candidate graph size limit exceeded. |
| 422 | A generation stage exhausted its validation attempts. |
| 502 | External service failure. |
| 504 | Timeout or processing budget exhausted. |

All JSON generation failures retain the `Candidate disambiguation failed.` error envelope, including NER, path translation, and summary failures. The `details` field names the failed phase; inspect it rather than assuming final selection failed. Example:

```json
{
  "error": "Candidate disambiguation failed.",
  "attempts": 3,
  "details": "DISAMBIGUATION validation error: ID 'Q999' is outside the candidate pool for mention 0."
}
```

RDF failures return `RDF parsing failed.` with `attempts` and `details`. Transport errors return `error` and `details`; timeout responses also include a hint. A request error returns an `error` string. No partial successful analysis response is returned after a stage fails.


## Configuration and logs

See [.env.example](../.env.example) and the [prompt guide](prompt.md) for the shared system/retry templates and task placeholders. Logs are written to `logs/analyze_log.jsonl` and `logs/ollama_responses.jsonl`.
