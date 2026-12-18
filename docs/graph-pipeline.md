# Wikidata graph-assisted NED

[README](../README.md) · [API](analyze.md) · [Run guide](how-to-run.md)

## Architecture

The service in [graph_pipeline.py](../src/hybrid_pipelines/application/graph_pipeline.py) implements three-stage NED with public Wikidata endpoints, followed by RDF generation. NED ends at identity selection; RDF is the downstream knowledge-graph output step.

```mermaid
flowchart TD
    Source[Source text] --> NER[LLM NER with Wikidata categories]
    NER --> Spans[Python computes exact mention spans]
    Spans --> Candidates[Python searches and type-filters candidates]
    Candidates --> Paths[Python extracts paths and filters hubs]
    Paths --> HasPaths{Connecting paths found?}
    HasPaths -->|Yes| Translate[LLM translates directed paths]
    Translate --> Summary[LLM summarizes path descriptions]
    Summary --> Select[LLM selects from each mention's candidate pool]
    HasPaths -->|No| Select
    Select --> Validate[Python validates choices and supplies canonical labels]
    Validate --> RDF[LLM generates RDF from source and selected identities]
    RDF --> Turtle[RDFLib validates raw Turtle]
```

Mentions with no candidates are marked unresolved in Python and excluded from the model's selection task. With no recognized mentions or no nonempty candidate pools, selection is skipped and the source goes to RDF generation. A single mention has no cross-mention candidate pairs, so it does not trigger neighborhood queries. A request with repeated occurrences has separate mention IDs, even when searches are shared.

| Source design | Wikidata adaptation |
|---|---|
| SNOMED archetypes propagated in Neo4j | Configured Wikidata root classes with labels fetched at runtime; candidate type ancestry checked with P31/P279. No ontology mutation or materialized label propagation. |
| Llama 3.1 NER | Local Ollama NER constrained to root category QIDs. |
| Python mention index helper | Exact source lookup with zero-based, end-exclusive offsets; the supplied example's inclusive end is adapted to the existing API convention. |
| Lucene fuzzy retrieval | Action API `wbsearchentities`, then deterministic category filtering. No claim of a Lucene 0.80 similarity threshold. |
| GDS/allShortestPaths | Bounded incoming/outgoing direct-claim neighborhoods and shortest available one- or two-hop connections across mention candidate pools. |
| Global top 350 high-degree nodes | Up to 350 threshold-qualified retrieved intermediates; degree counting saturates at 1000 by default. Not a global ranking or exact GDS equivalent. |
| Path translation and summary | Two distinct LLM tasks; skipped when paths are absent. |
| Final mapping | One retrieved QID or null per occurrence, validated per pool; canonical label from retrieval. |

The Ollama client sends system/user messages directly to `/api/chat`, with no native tools or synthetic assistant turn. Only path translation sends a JSON Schema requiring exactly one nonempty string per path. Raw Turtle and other stages send no decoder schema. Local inference does not make the whole deployment offline: public search receives mention surfaces and SPARQL receives QIDs. No accuracy or speed claim has been established by these implementation tests.

## Templates and contracts

| Setting | Template | Output |
|---|---|---|
| `NER_PROMPT_NAME` | [ner.txt](../prompt/prompts/ner.txt) | `{"entities":[{"surface":"Adams","category":"Q5"}]}` |
| `PATH_PROMPT_NAME` | [path-to-text.txt](../prompt/prompts/path-to-text.txt) | `{"sentences":["one sentence per path"]}` |
| `SUMMARY_PROMPT_NAME` | [path-summary.txt](../prompt/prompts/path-summary.txt) | `{"context":"one paragraph"}` |
| `DISAMBIGUATION_PROMPT_NAME` | [candidate-disambiguation.txt](../prompt/prompts/candidate-disambiguation.txt) | `{"entities":[{"mention_id":0,"id":"Q42"}]}` |
| `GRAPH_RETRY_PROMPT_NAME` | [graph-retry.txt](../prompt/prompts/graph-retry.txt) | Corrected result for the current JSON stage. |

NER receives `${TEXT}` and `${CATEGORIES}`. It returns verbatim surfaces and a configured category QID, never offsets or identity QIDs. Python finds all exact nonoverlapping occurrences of each surface. An optional zero-based `occurrence` integer allows identical surfaces to have different contextual categories. Conflicting categories, absent source surfaces, and invalid occurrence numbers are rejected. Identical spans are deduplicated; nested mentions remain possible.

NER requests an `entities` object envelope but also accepts a bare JSON array containing those same entries. This only normalizes the outer container; it does not repair surfaces, invent categories, discard extra fields, or bypass validation. Other JSON stage contracts remain unchanged.

Candidate search is reused per exact surface/category pair in each request. Successful HTTP JSON responses and per-entity type edges are cached across analyses in the same application instance for a bounded time. Category filtering follows P31 on the first candidate edge and P279 for class ancestry, or P279 ancestry from the candidate itself, including a zero-hop category match. It uses batched Action API reads rather than transitive SPARQL queries. The generic `Q35120` (entity) fallback keeps verified search results without an ancestry traversal. Wikidata has no universal domain taxonomy equivalent to SNOMED's archetypes: configure roots appropriate to the domain. Incorrect NER categories can exclude the correct candidate. User surfaces remain HTTP parameters; only verified search QIDs participate in retrieval.

The same bounded typing procedure applies to every configured category. Deprecated assertions are ignored and preferred-rank assertions take precedence. Batches contain at most 50 entities. Shared ancestors are reused from the entity cache; cycles terminate without additional guesses. Search order and per-mention candidate limits are preserved. A candidate is retained only after a complete path to the requested category has been observed within the configured depth/node/request limits. Reaching a limit or encountering missing entity data can exclude valid candidates, so `pipeline.typing` records completeness, limits, checked-node count, batch count, missing nodes, and candidate IDs without a category proof. It does not silently accept untyped search results.

Path translation receives `${PATHS}` in ordered batches of eight by default. A two-edge path still produces one sentence. Exact-length JSON Schema constrains each batch; validation retries repeat only that batch. Summary receives all `${SENTENCES}` in one task. Selection receives `${TEXT}`, `${CANDIDATES}`, `${PATHS}`, and `${CONTEXT}`. Its candidate payload contains only mentions with nonempty pools, preserving their original mention IDs. The model must cover those mentions exactly once, using an ID from the applicable pool or null. Python restores the locally unresolved mentions in the complete response. Canonical labels are supplied by the host, never accepted from model output. Repeated surfaces at distinct spans may resolve differently. Missing paths are not evidence against a candidate.

If the model also returns null for a known mention with an empty pool, that entry is accepted as the same locally unresolved result. It cannot supply a non-null identity for an empty pool, introduce a new mention ID, or return a duplicate. An omitted empty-pool entry is filled with null; omission of a nonempty-pool choice remains invalid.

Raw paths accompany generated summaries during selection because prose may be imperfect. Paths preserve actual directed subject/property/object assertions even when connectivity is traversed backwards. For a candidate pair, direct paths take precedence over two-hop paths. Parallel assertions can create multiple paths. Connections are considered across mentions in the submitted text; text is not automatically segmented into sentences.

Each raw edge contains `subject`, `property`, `object`, `subject_label`, `property_label`, and `object_label`. Neighborhood queries retrieve only IDs and edges. After path selection, candidate labels are reused and other labels are requested from the Action API in batches of up to 50 IDs, only for nodes/properties in the selected paths. IDs remain as a fallback when no label is available. This removes the SPARQL label service from neighborhood queries and avoids fetching labels for unused neighbors. Labels aid interpretation; actual IDs and edge directions remain the retrieved evidence.

RDF uses the existing `SYSTEM_PROMPT_NAME`, `RDF_BUILD_PROMPT_NAME`, and `RETRY_PROMPT_NAME`. It receives the original source, annotations, selected candidate evidence, and resolved resource list in a fresh context. It does not receive discarded candidates or path prose as source facts. Syntax/prefix/nonempty validation remains unchanged; RDF IDs are not separately checked against NED. Templates are substituted once, so placeholder-like source strings are not recursively expanded.

## Retrieval settings and limits

| Setting | Default | Effect |
|---|---|---|
| `WIKIDATA_API_URL` | `https://www.wikidata.org/w/api.php` | Action API for labels and search. |
| `WIKIDATA_SPARQL_URL` | `https://query.wikidata.org/sparql` | Neighborhood and degree queries; candidate typing does not use it. |
| `WIKIDATA_LANGUAGE` | `en` | Search/label language. |
| `WIKIDATA_CATEGORY_ROOTS` | See `.env.example` | Allowed category QIDs; runtime labels must exist. |
| `WIKIDATA_SEARCH_LIMIT` | 15 (maximum 50) | Initial search candidates before category filtering. |
| `WIKIDATA_CANDIDATE_LIMIT` | 5 | Retained candidates per mention. |
| `MAX_MENTIONS` | 20 | Recognized source occurrences allowed per request; excess returns 400. |
| `RETRIEVAL_TIMEOUT_SECONDS` | 240 | Combined candidate/graph budget after NER, capped at half the remaining analysis time. |
| `PATH_TRANSLATION_BATCH_SIZE` | 8 | Paths per translation task; failed batches retry independently. |
| `WIKIDATA_MAX_CANDIDATES` | 50 | Unique candidate graph nodes; excess returns 400. |
| `WIKIDATA_NEIGHBORHOOD_LIMIT` | 200 | Item-to-item incident assertions per candidate. |
| `WIKIDATA_MAX_INTERMEDIATES` | 100 | Intermediates considered, in stable QID order. Others are omitted from paths. |
| `WIKIDATA_MAX_PATHS` | 40 | Returned paths and translation sentence count. |
| `WIKIDATA_HUB_MIN_DEGREE` | 1000 | Incident assertion degree threshold. Counts stop at this threshold. |
| `WIKIDATA_HUB_TOP_K` | 350 | Maximum threshold-qualified intermediates excluded; ties use QID order. Set 0 to disable. |
| `WIKIDATA_TIMEOUT_SECONDS` | 60 | Per HTTP call timeout. |
| `WIKIDATA_REQUEST_INTERVAL_SECONDS` | 2 | Minimum wait from completion of one HTTP attempt to the next; shared across analyses in one application instance. |
| `WIKIDATA_MAX_RETRIES` | 3 | Additional attempts for temporary failures, maximum 10; 0 disables retries. |
| `WIKIDATA_RETRY_BACKOFF_SECONDS` | 5 | Initial retry delay; doubles per failure up to 60 seconds. A longer `Retry-After` takes precedence. |
| `WIKIDATA_CACHE_TTL_SECONDS` | 300 | Lifetime of successful JSON responses in memory; 0 disables caching. |
| `WIKIDATA_CACHE_MAX_ENTRIES` | 256 | Maximum cached responses, with least-recently-used eviction. |
| `WIKIDATA_DEGREE_BATCH_SIZE` | 5 | Intermediate degree checks per SPARQL request, capped at 20; each node keeps its own degree-count limit. |
| `WIKIDATA_TYPE_MAX_DEPTH` | 12 | Maximum P31/P279 edges traversed for a category proof. |
| `WIKIDATA_TYPE_MAX_NODES` | 256 | Maximum distinct entities inspected per candidate-pool typing task. |
| `WIKIDATA_TYPE_MAX_REQUESTS` | 8 | Maximum logical Action API batches per typing task; HTTP retry limits still apply. |
| `WIKIDATA_GRAPH_TIMEOUT_SECONDS` | 120 | Budget for graph enrichment, including neighborhoods, degree checks, label reads, pacing, and retries. |
| `WIKIDATA_USER_AGENT` | Project identifier | Set a deployment/contact identifier when operating the service. |

Neighborhood queries limit the endpoint's sample before ordering the bounded result by subject/property/object, avoiding a full sort of potentially large incident-edge sets. The sample is endpoint-dependent and may change across reads after cache expiry; `neighborhood_sampling` records this limitation. Only item-to-item truthy direct claims participate; literals, qualifiers, and statement ranks beyond the direct-claim view do not contribute paths. The response reports truncated anchors, omitted intermediates, excluded hubs, and whether the path cap was reached. Degree filtering concerns intermediates only, not endpoints. Counts are saturated, so qualifying nodes are not ranked by true degree. These caps and Wikidata coverage mean paths are not exhaustive or guaranteed globally shortest.

Wikidata HTTP attempts run one at a time through a shared, thread-safe gate in each application instance, including analyses using different asyncio event loops. Waiting yields to the overall processing deadline. The interval is measured after an attempt completes, so slow requests do not overlap with later ones. Cache hits make no network request. Intermediate degree checks are batched rather than sending one request per node. Separate server processes or separately created application instances have independent gates and caches.

HTTP 408, 429, 500, 502, 503, and 504, temporary transport errors, and Action API `maxlag`/`ratelimited` responses receive bounded retries. Numeric and HTTP-date `Retry-After` headers are honored and delay other reads through the same gate, even when the failing request exhausts its retries. Errors are never cached; exhausted failures are reported instead of being treated as empty evidence. Health checks bypass the response cache to test current connectivity, while still respecting the shared pacing policy.

Candidate and graph retrieval together receive at most 240 seconds after NER, or half the remaining shared analysis time. A candidate lookup interrupted by this deadline becomes an empty unresolved pool with explicit `retrieval_budget_exhausted` metadata; completed pools remain available. Unstarted lookups after the cap receive the same incomplete status. No candidate identity is guessed. `pipeline.retrieval` reports the effective/configured budget, elapsed time, completeness, and exhaustion flags. Endpoint failures before this deadline still propagate.

Graph enrichment also has its own bounded time budget, limited to the remaining retrieval window. Failed or unfinished neighborhoods are listed in `unfinished_anchors`; `errors` identifies neighborhood/degree/label failures. `status` is `complete`, `incomplete`, or `not_needed`; complete means the bounded stage finished, not that all Wikidata was explored. If degree checks fail, `hub_filter_complete` is false and no hub counts are invented. If label lookup fails, known candidate labels and actual IDs remain. Retrieved paths may still be used with an explicit incomplete-context warning. A request can return HTTP 200 with incomplete retrieval; inspect the audit before treating such a result as a fully enriched evaluation example. Model failures still propagate as errors. The reservation reduces retrieval overruns but cannot guarantee that generation meets its deadline.

Candidate pools preserve Wikidata's search order after category filtering; Python does not perform a separate similarity ranking. One-hop neighborhoods of the candidate endpoints supply the edges for both one- and two-hop connections. Paths are emitted in stable candidate-pair order until the global cap is reached, so later pairs can receive no path context even when connections exist.

Each generation stage has three validation attempts, under the shared `ANALYZE_TIMEOUT_SECONDS` budget (3600 seconds by default). Retries include the original task and latest complete failure, without earlier retry chains or repeated retrieval. `OLLAMA_TIMEOUT_SECONDS` bounds each local call by remaining analysis time. Public endpoint errors are reported rather than silently treated as an empty candidate pool.

`pipeline` in the HTTP response exposes `ner`, `candidates`, `typing`, `retrieval`, `paths`, `path_sentences`, `path_context`, and `graph`. The audit field `tool_calls` records category, search, and path operations made by the host, including typing metadata for each search. JSONL logs retain stage responses and validation failures, candidate/graph durations, interrupted lookups, and translation batch starts. The per-entity type cache uses the configured TTL and holds at most `WIKIDATA_CACHE_MAX_ENTRIES` entries separately from the HTTP response cache.

## Code map

| Module | Responsibility |
|---|---|
| [app.py](../src/hybrid_pipelines/app.py) | Load environment settings and assemble the Flask application. |
| [graph_pipeline.py](../src/hybrid_pipelines/application/graph_pipeline.py) | Coordinate stages, request deadline, retries, and response audit. |
| [errors.py](../src/hybrid_pipelines/application/errors.py) | Generation validation errors mapped to HTTP 422. |
| [disambiguation.py](../src/hybrid_pipelines/domain/disambiguation.py) | Mention/category parsing, exact spans, candidate contracts, and per-mention selection checks. |
| [wikidata_graph.py](../src/hybrid_pipelines/infrastructure/wikidata_graph.py) | Category labels, candidate retrieval, neighborhoods, label fallback, bounded degrees, and paths. |
| [wikidata_typing.py](../src/hybrid_pipelines/infrastructure/wikidata_typing.py) | Batched bounded category proofs, per-entity type cache, and proof-limit metadata. |
| [wikidata_transport.py](../src/hybrid_pipelines/infrastructure/wikidata_transport.py) | Shared request pacing, retry cooldowns, and bounded expiring response cache. |
| [ollama_client.py](../src/hybrid_pipelines/infrastructure/ollama_client.py) | Local chat requests, generation options, response logging, and connectivity checks. |
| [structured_rdf.py](../src/hybrid_pipelines/domain/structured_rdf.py) | Validate Turtle without serialization or local repair. |
| [analyze_controller.py](../src/hybrid_pipelines/controllers/analyze_controller.py) | Validate HTTP requests and map results/errors to status codes. |

Wikidata references: [data access](https://www.wikidata.org/wiki/Wikidata:Data_access), [SPARQL property paths](https://www.wikidata.org/wiki/Wikidata:SPARQL_tutorial), [query optimization](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/query_optimization), and [Wikimedia rate-limit guidance](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits).
