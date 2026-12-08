# Prompts

[README](../README.md) · [API](analyze.md) · [Graph pipeline](graph-pipeline.md) · [Testing](how-to-test.md)

The graph pipeline runs separate NER, deterministic candidate retrieval, path translation, path summarization, and candidate selection stages before RDF. Python computes exact offsets and validates each identity against that mention's retrieved candidate pool.

## Templates

| Setting | Default template | Purpose |
|---|---|---|
| `NER_PROMPT_NAME` | [ner.txt](../prompt/prompts/ner.txt) | Extract verbatim surfaces and allowed Wikidata semantic categories. |
| `PATH_PROMPT_NAME` | [path-to-text.txt](../prompt/prompts/path-to-text.txt) | Translate directed paths into sentences. |
| `SUMMARY_PROMPT_NAME` | [path-summary.txt](../prompt/prompts/path-summary.txt) | Summarize path sentences. |
| `DISAMBIGUATION_PROMPT_NAME` | [candidate-disambiguation.txt](../prompt/prompts/candidate-disambiguation.txt) | Select one retrieved QID or null for every mention. |
| `GRAPH_RETRY_PROMPT_NAME` | [graph-retry.txt](../prompt/prompts/graph-retry.txt) | Correct the current JSON stage. |
| `SYSTEM_PROMPT_NAME` | [knowledge_graph.txt](../prompt/system/knowledge_graph.txt) | RDF-only system instructions. |
| `RDF_BUILD_PROMPT_NAME` | [rdf-build.txt](../prompt/prompts/rdf-build.txt) | Extract source facts using resolved annotations and selected identity evidence. |
| `RETRY_PROMPT_NAME` | [retry.txt](../prompt/prompts/retry.txt) | Correct RDF output. |

See [.env.example](../.env.example), [PipelineSettings](../src/hybrid_pipelines/configuration.py), and [application wiring](../src/hybrid_pipelines/app.py).

## Contracts and context

NER returns an `entities` array containing `surface` and `category`, with an optional zero-based `occurrence` number when repeated surfaces have different categories. Python computes zero-based, end-exclusive spans. The category is a semantic-root QID, not the identity of the mention.

The prompt requests the outer `{"entities": [...]}` object. The parser also accepts a bare JSON array of the same entries, since the model may omit that wrapper. Both shapes undergo identical source/category/occurrence validation; prose, alternate field names, and extra fields remain invalid. The raw model response is retained in logs.

```json
{"entities":[{"surface":"Adams","category":"Q5"}]}
```

Translation returns a sentences array with one nonempty sentence per path. Summary returns a context string. Selection returns an entities array of mention_id and id pairs for supplied nonempty candidate pools; Python handles empty pools locally. Each ID must be in that mention's retrieved pool or null; canonical labels come from retrieval. Selection receives both generated prose and actual directed paths.

Selection may also explicitly return null for a known empty-pool mention. Python accepts that redundant unresolved entry, but rejects unknown/duplicate mention IDs and any non-null selection for an empty pool. Mention IDs always refer to the original NER annotations, even when the selection payload contains gaps.

```json
{"entities":[{"mention_id":0,"id":"Q42"}]}
```

When a supplied pool is nonempty but none fits, the complete entry is `{"mention_id":0,"id":null}`. A standalone null inside an object, such as `{"mention_id":0,null}`, is invalid JSON. Retry feedback explicitly explains this syntax; malformed choices are not converted to RDF or silently repaired.

These are internal model contracts, distinct from the HTTP entity format documented in the [API guide](analyze.md). Python adds the final mention span, IRI, and canonical label to the HTTP response.

| Task | Template inputs |
|---|---|
| NER | `${TEXT}`, `${CATEGORIES}` |
| Path translation | `${PATHS}` |
| Path summary | `${SENTENCES}` |
| Candidate disambiguation | `${TEXT}`, `${CANDIDATES}`, `${PATHS}`, `${CONTEXT}` |
| RDF | `${USER_TEXT}`, `${NED_ENTITIES}`, `${RESOLVED_EVIDENCE}`, `${RESOLVED_RESOURCES}` |
| Either retry template | `${TASK}`, `${ORIGINAL_PROMPT}`, `${INVALID_RESPONSE}`, `${VALIDATION_ERROR}` |

RDF receives the original text, NED annotations, selected candidate evidence, and allowed Wikidata resource list in a fresh context. Discarded candidates and path prose are not extra source facts. It returns raw Turtle without JSON wrapping or Markdown fences. RDFLib checks syntax, required rdfs/wd/kg prefixes, and a nonempty graph; it does not guarantee factual correctness or enforce every stylistic instruction.

Templates are substituted once, without recursively interpreting placeholder-like source strings. Full stage contracts and retrieval limits are documented in [the graph pipeline guide](graph-pipeline.md).

## Generation and retries

The Ollama client sends system and user messages directly to `/api/chat`, with no native tools or synthetic assistant turn. Only path translation uses Ollama's JSON Schema `format`: an object containing exactly one nonempty sentence per outer path. Translation runs in ordered batches of eight by default; a two-edge path still requires one sentence. Only a failed batch is retried. Other stages, including raw Turtle generation, send no decoder schema. The generation profile is configured through `.env` and is unchanged by batching.

The shared RDF system prompt is used only for RDF generation. JSON stages use their own task contract and a general instruction to treat supplied data as data. Editing an output contract also requires keeping its Python parser consistent; editing wording alone does not change validation.

Each generation stage allows three validation attempts within the shared processing budget. Retry prompts contain the original task, full latest invalid response, and full validation error. Earlier retry chains are not accumulated, and successful retrieval is not repeated to repair selection JSON. Source, ontology, and error text are treated as data.


NER, path translation, path summary and candidate selection use JSON output schemas. NER categories come from the configured runtime category list; selection constrains each mention to its own retrieved candidate IDs or JSON null. Host validation still checks exact source spans, coverage and candidate membership. RDF generation remains raw Turtle without a response schema. These constraints improve structural output and do not establish semantic correctness.
