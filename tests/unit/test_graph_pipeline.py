import asyncio
import copy
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from flask import Flask

from hybrid_pipelines.application.errors import CandidateDisambiguationError, RDFValidationError
from hybrid_pipelines.application.graph_pipeline import GraphHybridService
from hybrid_pipelines.controllers.analyze_controller import create_analyze_blueprint
from hybrid_pipelines.domain.disambiguation import (
    Candidate,
    GraphEdge,
    SemanticCategory,
    parse_mentions,
    parse_selection,
)
from hybrid_pipelines.domain.models import AnalyzeRequest
from hybrid_pipelines.domain.structured_rdf import RDF_PREFIXES
from hybrid_pipelines.infrastructure import PromptRepository

CATEGORIES = [SemanticCategory("Q5", "human"), SemanticCategory("Q618123", "geographical object")]


def answer(payload):
    return {"role": "assistant", "content": json.dumps(payload)}


def ner():
    return answer({"entities": [{"surface": "Adams", "category": "Q5"}]})


def selection(qids=("Q42",)):
    return answer({"entities": [{"mention_id": index, "id": qid} for index, qid in enumerate(qids)]})


def rdf():
    return {"role": "assistant", "content": RDF_PREFIXES + 'wd:Q42 rdfs:label "Douglas Adams"@en .'}


def make_service(responses, paths=None, candidates=None, **options):
    llm = MagicMock()
    llm.schemas = []
    history = []
    replies = iter(responses)

    def chat(messages, timeout, *, response_schema=None):
        history.append(copy.deepcopy(messages))
        llm.schemas.append(copy.deepcopy(response_schema))
        assert timeout > 0
        return next(replies)

    llm.chat.side_effect = chat
    graph = MagicMock()

    @asynccontextmanager
    async def connect():
        yield object()

    graph.connect = connect
    graph.categories = AsyncMock(return_value=CATEGORIES)
    graph.candidates = AsyncMock(
        return_value=candidates if candidates is not None else [Candidate("Q42", "Douglas Adams")]
    )
    graph.paths = AsyncMock(return_value=(paths or [], {"scope": "test graph", "excluded_hubs": []}))
    service = GraphHybridService(llm, graph, PromptRepository(), **options)
    return service, graph, history


def test_offsets_are_exact_python_indices_for_unicode_and_repeated_surfaces():
    text = "🧪 Adams met Adams."
    mentions = parse_mentions(ner()["content"], text, CATEGORIES)
    assert [(m.mention.start, m.mention.end) for m in mentions] == [(2, 7), (12, 17)]
    assert all(text[m.mention.start : m.mention.end] == m.mention.surface for m in mentions)


def test_bare_ner_array_uses_the_same_validated_mentions_as_the_requested_envelope():
    entries = json.loads(ner()["content"])["entities"]
    text = "Adams met Adams"
    assert parse_mentions(json.dumps(entries), text, CATEGORIES) == parse_mentions(ner()["content"], text, CATEGORIES)
    assert parse_mentions("[]", text, CATEGORIES) == []


@pytest.mark.parametrize(
    "entries",
    [
        [{"surface": "Missing", "category": "Q5"}],
        [{"surface": "Adams", "category": "Q999"}],
        [{"surface": "Adams", "category": "Q5", "start": 100}],
        [{"surface": "Adams", "category": "Q5", "occurrence": 3}],
        ["Adams"],
    ],
)
def test_bare_ner_arrays_do_not_bypass_entry_or_source_validation(entries):
    with pytest.raises(ValueError):
        parse_mentions(json.dumps(entries), "Adams", CATEGORIES)


@pytest.mark.parametrize(
    "payload", [{"mentions": []}, {"entities": [], "extra": True}, {"entities": {}}, None, "Adams", 1]
)
def test_unsupported_ner_containers_report_the_received_shape(payload):
    with pytest.raises(ValueError, match="Received JSON"):
        parse_mentions(json.dumps(payload), "Adams", CATEGORIES)


def test_identical_surfaces_can_have_different_categories_by_occurrence():
    raw = json.dumps(
        {
            "entities": [
                {"surface": "Jordan", "category": "Q5", "occurrence": 0},
                {"surface": "Jordan", "category": "Q618123", "occurrence": 1},
            ]
        }
    )
    mentions = parse_mentions(raw, "Jordan visited Jordan", CATEGORIES)
    assert [mention.category for mention in mentions] == ["Q5", "Q618123"]
    assert [mention.mention.start for mention in mentions] == [0, 15]


@pytest.mark.parametrize(
    "item",
    [
        {"surface": "Missing", "category": "Q5"},
        {"surface": "Adams", "category": "Q999"},
        {"surface": "Adams", "category": []},
        {"surface": "Adams", "category": "Q5", "start": 100},
        {"surface": "Adams", "category": "Q5", "occurrence": 2},
        {"surface": "Adams", "category": "Q5", "occurrence": True},
    ],
)
def test_invalid_ner_is_rejected(item):
    with pytest.raises(ValueError):
        parse_mentions(json.dumps({"entities": [item]}), "Adams", CATEGORIES)


def test_selection_is_per_mention_and_uses_retrieved_canonical_label():
    mentions = parse_mentions(ner()["content"], "Adams met Adams", CATEGORIES)
    pools = {0: [Candidate("Q42", "Douglas Adams")], 1: [Candidate("Q11806", "John Adams")]}
    entities = parse_selection(selection(("Q42", "Q11806"))["content"], mentions, pools)
    assert [e.label for e in entities] == ["Douglas Adams", "John Adams"]
    with pytest.raises(ValueError, match="outside the candidate pool"):
        parse_selection(selection(("Q11806", "Q42"))["content"], mentions, pools)


@pytest.mark.parametrize(
    "choices",
    [
        [],
        [{"mention_id": 0, "id": "Q999"}],
        [{"mention_id": 0, "id": "Q42"}, {"mention_id": 0, "id": "Q42"}],
        [{"mention_id": True, "id": "Q42"}],
    ],
)
def test_invalid_or_incomplete_selection_is_rejected(choices):
    mentions = parse_mentions(ner()["content"], "Adams", CATEGORIES)
    with pytest.raises(ValueError):
        parse_selection(json.dumps({"entities": choices}), mentions, {0: [Candidate("Q42", "Douglas Adams")]})


def test_no_paths_skips_translation_and_summary_but_preserves_audit_and_rdf():
    service, graph, history = make_service([ner(), selection(), rdf()])
    result = service.analyze(AnalyzeRequest("Adams"))
    assert result.entities[0].id == "Q42"
    assert result.entities[0].mention.end == 5
    assert len(history) == 3
    graph.candidates.assert_awaited_once()
    assert "No connecting paths" in result.pipeline["path_context"]
    assert result.to_dict()["pipeline"]["candidates"][0]["candidates"][0]["id"] == "Q42"
    assert [call["name"] for call in result.tool_calls] == [
        "wikidata_categories",
        "wikidata_candidate_search",
        "wikidata_graph_paths",
    ]


def test_bare_ner_array_completes_pipeline_without_spending_retry_attempts():
    bare = answer(json.loads(ner()["content"])["entities"])
    service, graph, history = make_service([bare, selection(), rdf()])
    result = service.analyze(AnalyzeRequest("Adams"))
    assert result.entities[0].id == "Q42"
    assert result.entities[0].mention.start == 0
    assert result.entities[0].mention.end == 5
    assert len(history) == 3
    graph.candidates.assert_awaited_once()


def test_graph_translation_summary_and_selection_follow_retrieval_in_order():
    path = [GraphEdge("Q42", "P19", "Q350", "Douglas Adams", "place of birth", "Cambridge")]
    service, graph, history = make_service(
        [
            ner(),
            answer({"sentences": ["Douglas Adams was born in Cambridge."]}),
            answer({"context": "Douglas Adams was born in Cambridge."}),
            selection(),
            rdf(),
        ],
        paths=[path],
        candidates=[Candidate("Q42", "Douglas Adams"), Candidate("Q999", "DISCARDED_CANDIDATE")],
    )
    result = service.analyze(AnalyzeRequest("Adams"))
    assert len(history) == 5
    assert "place of birth" in history[1][-1]["content"]
    assert "Douglas Adams was born in Cambridge" in history[2][-1]["content"]
    assert "DISCARDED_CANDIDATE" in history[3][-1]["content"]
    # RDF receives selected identity evidence, not path descriptions or rejected candidates.
    assert "DISCARDED_CANDIDATE" not in history[4][-1]["content"]
    assert "place of birth" not in history[4][-1]["content"]
    assert result.pipeline["paths"][0][0]["subject"] == "Q42"
    graph.paths.assert_awaited_once()


def test_path_translation_batches_keep_order_and_constrain_only_translation_output():
    paths = [
        [GraphEdge(f"Q{100 + index}", "P279", "Q9000", f"Entity{index}", "subclass of", "Type")] for index in range(5)
    ]
    service, _, history = make_service(
        [
            ner(),
            answer({"sentences": ["A", "B"]}),
            answer({"sentences": ["C", "D"]}),
            answer({"sentences": ["E"]}),
            answer({"context": "Summary"}),
            selection(),
            rdf(),
        ],
        paths=paths,
        path_translation_batch_size=2,
    )
    result = service.analyze(AnalyzeRequest("Adams"))
    assert result.pipeline["path_sentences"] == ["A", "B", "C", "D", "E"]
    schemas = getattr(service.llm, "schemas", [])
    assert [
        schema["properties"]["sentences"]["minItems"]
        for schema in schemas
        if schema and "sentences" in schema["properties"]
    ] == [2, 2, 1]
    assert [
        schema["properties"]["sentences"]["maxItems"]
        for schema in schemas
        if schema and "sentences" in schema["properties"]
    ] == [2, 2, 1]
    assert "entities" in schemas[0]["properties"]
    assert "context" in schemas[-3]["properties"]
    assert "entities" in schemas[-2]["properties"]
    assert schemas[-1] is None
    assert len(history) == 7


def test_translation_retry_repeats_only_the_failed_small_batch():
    paths = [
        [GraphEdge(f"Q{100 + index}", "P279", "Q9000", f"Entity{index}", "subclass of", "Type")] for index in range(3)
    ]
    service, _, history = make_service(
        [
            ner(),
            answer({"sentences": ["A", "B"]}),
            answer({"sentences": []}),
            answer({"sentences": ["C"]}),
            answer({"context": "Summary"}),
            selection(),
            rdf(),
        ],
        paths=paths,
        path_translation_batch_size=2,
    )
    result = service.analyze(AnalyzeRequest("Adams"))
    assert result.pipeline["path_sentences"] == ["A", "B", "C"]
    assert "Return exactly 1 nonempty sentences" in history[3][-1]["content"]
    assert "Entity2" in history[3][-1]["content"]
    assert "Entity0" not in history[3][-1]["content"]


def test_candidate_recovery_budget_preserves_time_for_raw_rdf_without_guessing_ids():
    recognized = answer(
        {"entities": [{"surface": "EntityAlpha", "category": "Q5"}, {"surface": "EntityBeta", "category": "Q5"}]}
    )
    graph_output = {"role": "assistant", "content": RDF_PREFIXES + 'kg:entity_alpha rdfs:label "EntityAlpha"@en .'}
    service, graph, history = make_service([recognized, graph_output], retrieval_timeout_seconds=0.01)

    async def slow(*args):
        await asyncio.sleep(5)
        return []

    graph.candidates.side_effect = slow
    result = service.analyze(AnalyzeRequest("EntityAlpha EntityBeta", max_processing_seconds=1))
    assert [entity.id for entity in result.entities] == [None, None]
    assert result.rdf == graph_output["content"]
    assert result.pipeline["retrieval"]["candidate_budget_exhausted"]
    assert result.pipeline["retrieval"]["status"] == "incomplete"
    assert len(history) == 2
    assert graph.candidates.await_count == 1
    assert graph.paths.await_args is not None
    assert graph.paths.await_args.kwargs["timeout_seconds"] == 0


def test_short_analysis_budget_reserves_half_its_remaining_time_for_generation():
    service, graph, _ = make_service([ner(), rdf()])

    async def slow(*args):
        await asyncio.sleep(5)
        return []

    graph.candidates.side_effect = slow
    result = service.analyze(AnalyzeRequest("Adams", max_processing_seconds=0.2))
    assert 0 < result.pipeline["retrieval"]["budget_seconds"] <= 0.1 + 1e-8
    assert result.pipeline["retrieval"]["configured_budget_seconds"] == 240
    assert result.entities[0].id is None


def test_remote_timeouts_before_the_recovery_budget_are_not_hidden():
    service, graph, _ = make_service([ner()])
    graph.candidates.side_effect = TimeoutError("Remote endpoint timed out")
    with pytest.raises(TimeoutError, match="Remote endpoint timed out"):
        service.analyze(AnalyzeRequest("Adams"))


def test_repeated_mentions_share_search_but_have_independent_choices():
    candidates = [Candidate("Q42", "Douglas Adams"), Candidate("Q11806", "John Adams")]
    service, graph, _ = make_service([ner(), selection(("Q42", "Q11806")), rdf()], candidates=candidates)
    result = service.analyze(AnalyzeRequest("Adams met Adams"))
    assert [entity.id for entity in result.entities] == ["Q42", "Q11806"]
    graph.candidates.assert_awaited_once()


def test_missing_candidates_can_only_resolve_to_null():
    service, _, history = make_service([ner(), rdf()], candidates=[])
    result = service.analyze(AnalyzeRequest("Adams"))
    assert result.entities[0].id is None
    assert result.entities[0].label == "Adams"
    assert len(history) == 2
    assert "NED is complete" in history[1][-1]["content"]


def test_empty_pool_mentions_are_resolved_locally_and_excluded_from_model_choices():
    recognized = answer(
        {"entities": [{"surface": "Adams", "category": "Q5"}, {"surface": "unknown", "category": "Q5"}]}
    )
    service, graph, history = make_service([recognized, selection(), rdf()])
    graph.candidates.side_effect = [[Candidate("Q42", "Douglas Adams")], []]
    result = service.analyze(AnalyzeRequest("Adams met unknown"))
    assert [entity.id for entity in result.entities] == ["Q42", None]
    assert result.entities[1].label == "unknown"
    prompt = history[1][-1]["content"]
    supplied = json.loads(
        prompt.split("Mentions and retrieved candidate pools:\n", 1)[1].split("Retrieved directed paths", 1)[0].strip()
    )
    assert [item["mention_id"] for item in supplied] == [0]
    # The public audit still preserves every mention, including the empty pool.
    assert len(result.pipeline["candidates"]) == 2
    assert result.pipeline["candidates"][1]["candidates"] == []


def test_selection_can_repeat_null_choices_for_known_empty_pools_without_retry():
    surfaces = ["EntityAlpha", "EntityBeta", "EntityGamma", "EntityDelta", "EntityEpsilon"]
    recognized = answer({"entities": [{"surface": surface, "category": "Q618123"} for surface in surfaces]})
    chosen = selection(("Q10001", None, None, None, "Q10005"))
    service, graph, history = make_service([recognized, chosen, rdf()])
    graph.candidates.side_effect = [
        [Candidate("Q10001", "EntityAlpha")],
        [],
        [],
        [],
        [Candidate("Q10005", "EntityEpsilon")],
    ]
    result = service.analyze(AnalyzeRequest("; ".join(surfaces)))
    assert [entity.id for entity in result.entities] == ["Q10001", None, None, None, "Q10005"]
    assert len(history) == 3
    assert [entity.mention.surface for entity in result.entities] == surfaces


@pytest.mark.parametrize(
    "choices",
    [
        [{"mention_id": 0, "id": "Q42"}, {"mention_id": 99, "id": None}],
        [{"mention_id": 0, "id": "Q42"}, {"mention_id": 1, "id": None}, {"mention_id": 1, "id": None}],
        [{"mention_id": 0, "id": "Q42"}, {"mention_id": 1, "id": "Q42"}],
    ],
)
def test_empty_pool_tolerance_never_allows_unknown_duplicate_or_fabricated_choices(choices):
    raw = json.dumps({"entities": [{"surface": "Adams", "category": "Q5"}, {"surface": "unknown", "category": "Q5"}]})
    mentions = parse_mentions(raw, "Adams unknown", CATEGORIES)
    with pytest.raises(ValueError):
        parse_selection(json.dumps({"entities": choices}), mentions, {0: [Candidate("Q42", "Douglas Adams")], 1: []})


def test_retry_does_not_repeat_ner_or_external_retrieval():
    service, graph, history = make_service([ner(), selection(("Q999",)), selection(), rdf()])
    result = service.analyze(AnalyzeRequest("Adams"))
    assert result.entities[0].id == "Q42"
    assert "outside the candidate pool" in history[2][-1]["content"]
    graph.candidates.assert_awaited_once()


def test_malformed_null_choice_receives_actionable_retry_before_rdf_generation():
    malformed = {"role": "assistant", "content": '{"entities":[{"mention_id":0,"id":"Q42"},{"mention_id":1,null}]}'}
    service, graph, history = make_service([ner(), malformed, selection(("Q42", None)), rdf()])
    result = service.analyze(AnalyzeRequest("Adams met Adams"))
    assert [entity.id for entity in result.entities] == ["Q42", None]
    retry = history[2][-1]["content"]
    assert 'For an unresolved mention use {"mention_id":1,"id":null}' in retry
    assert 'never use {"mention_id":1,null}' in retry
    assert malformed["content"] in retry
    assert result.rdf == rdf()["content"]
    assert len(history) == 4
    graph.candidates.assert_awaited_once()


def test_malformed_selection_json_is_not_reinterpreted_as_rdf_or_locally_repaired():
    mentions = parse_mentions(ner()["content"], "Adams", CATEGORIES)
    with pytest.raises(ValueError, match="Disambiguation returned invalid JSON"):
        parse_selection('{"entities":[{"mention_id":0,null}]}', mentions, {0: [Candidate("Q42", "Douglas Adams")]})


@pytest.mark.parametrize("phase", ["NER", "DISAMBIGUATION", "RDF"])
def test_three_invalid_replies_stop_the_failing_stage(phase):
    invalid = {"role": "assistant", "content": "INVALID"}
    replies = {"NER": [], "DISAMBIGUATION": [ner()], "RDF": [ner(), selection()]}[phase]
    service, _, history = make_service(replies + [invalid] * 3)
    error_type = RDFValidationError if phase == "RDF" else CandidateDisambiguationError
    with pytest.raises(error_type) as exc:
        service.analyze(AnalyzeRequest("Adams"))
    assert exc.value.attempts == 3
    assert len(history) == len(replies) + 3


def test_analysis_budget_cancels_external_retrieval():
    service, graph, _ = make_service([ner()])

    async def slow(*args):
        await asyncio.sleep(5)

    graph.categories.side_effect = slow
    with pytest.raises(TimeoutError):
        service.analyze(AnalyzeRequest("Adams", max_processing_seconds=0.1))


def test_http_response_exposes_new_pipeline():
    service, _, _ = make_service([ner(), selection(), rdf()])
    app = Flask(__name__)
    app.register_blueprint(create_analyze_blueprint(service))
    result = app.test_client().post("/analyze", json={"text": "Adams"})
    assert result.status_code == 200
    assert result.json is not None
    assert result.json["pipeline"]["ner"][0]["end"] == 5
    assert result.json["entities"][0]["label"] == "Douglas Adams"


def test_empty_ner_skips_selection_and_retrieval():
    service, graph, history = make_service([answer({"entities": []}), rdf()])
    result = service.analyze(AnalyzeRequest("Nothing identified."))
    assert result.entities == []
    graph.candidates.assert_not_awaited()
    assert len(history) == 2


def test_mention_limit_fails_without_asking_model_to_drop_mentions():
    service, graph, history = make_service([ner()], max_mentions=1)
    with pytest.raises(ValueError, match="MAX_MENTIONS"):
        service.analyze(AnalyzeRequest("Adams met Adams"))
    assert len(history) == 1
    graph.candidates.assert_not_awaited()


def test_generation_schemas_constrain_ner_and_per_mention_choices_but_leave_rdf_raw():
    responses = [
        answer({"entities": [{"surface": "Adams", "category": "Q5"}, {"surface": "city", "category": "Q618123"}]}),
        selection(("Q42", None)),
        rdf(),
    ]
    service, graph, _ = make_service(responses)
    graph.candidates.side_effect = [[Candidate("Q42", "Adams")], [Candidate("Q700001", "Example city")]]
    service.analyze(AnalyzeRequest("Adams visited a city."))
    ner_schema, selection_schema, rdf_schema = getattr(service.llm, "schemas", [])
    item = ner_schema["properties"]["entities"]["items"]
    assert item["properties"]["category"]["enum"] == ["Q5", "Q618123"]
    assert item["required"] == ["surface", "category"]
    assert item["additionalProperties"] is False
    choices = selection_schema["properties"]["entities"]["items"]["oneOf"]
    assert [choice["properties"]["mention_id"]["const"] for choice in choices] == [0, 1]
    assert choices[0]["properties"]["id"]["enum"] == ["Q42", None]
    assert choices[1]["properties"]["id"]["enum"] == ["Q700001", None]
    assert selection_schema["properties"]["entities"]["minItems"] == 2
    assert selection_schema["properties"]["entities"]["maxItems"] == 2
    assert rdf_schema is None
