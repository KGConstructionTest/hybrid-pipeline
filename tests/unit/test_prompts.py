import re

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDFS, XSD

from hybrid_pipelines.infrastructure.prompt_repository import PromptRepository

PREFIX_LINES = [
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
    "@prefix wd: <http://www.wikidata.org/entity/> .",
    "@prefix kg: <https://example.org/wikidata-description/> .",
    "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
]
KG = Namespace("https://example.org/wikidata-description/")
WD = Namespace("http://www.wikidata.org/entity/")


def test_rdf_system_uses_resolved_annotations_and_raw_turtle():
    system = PromptRepository().load_prompt("system/knowledge_graph.txt")

    assert "Return only the Turtle text itself" in system
    assert "This is the RDF stage" in system
    assert "homonyms" in system
    assert "Do not wrap this RDF response in JSON" in system
    assert all(prefix in system for prefix in PREFIX_LINES)


def test_rdf_populates_four_separate_source_and_evidence_sections():
    rdf = PromptRepository().load_prompt("prompts/rdf-build.txt")
    placeholders = re.findall(r"\$\{([^}]+)\}", rdf)

    assert placeholders == [
        "USER_TEXT",
        "NED_ENTITIES",
        "RESOLVED_EVIDENCE",
        "RESOLVED_RESOURCES",
    ]
    for heading, placeholder in (
        ("Original text", "USER_TEXT"),
        ("NED annotations", "NED_ENTITIES"),
        ("Resolved evidence", "RESOLVED_EVIDENCE"),
        ("Allowed Wikidata resources", "RESOLVED_RESOURCES"),
    ):
        assert f"{heading}:\n${{{placeholder}}}" in rdf
    assert "Input JSON:" not in rdf
    assert "${PAYLOAD}" not in rdf
    assert "complete raw Turtle graph" in rdf
    assert "without a JSON envelope" in rdf
    assert "Do not call tools" in rdf
    assert "Cooccurrence alone is not evidence" in rdf
    assert "homonyms" in rdf
    assert "not a separate source" in rdf


def test_three_few_shot_graphs_preserve_the_reference_source_facts():
    rdf = PromptRepository().load_prompt("prompts/rdf-build.txt")
    examples = rdf.partition("\n\nOriginal text:\n")[0]
    responses = [
        section.split("\n\n\nExample text:\n", 1)[0].strip() for section in examples.split("Example response:\n")[1:]
    ]
    assert len(responses) == 3
    assert "not evidence or extraction targets for the current request" in rdf
    for source in (
        "Nelson Mandela's presidential inauguration took place in Pretoria in 1994.",
        "The river flows into a lake and carries water.",
        "Marie Curie and Pierre Curie discovered radium in Paris in 1898.",
    ):
        assert source in examples

    graphs = [Graph().parse(data=response, format="turtle") for response in responses]
    assert [len(graph) for graph in graphs] == [6, 5, 10]
    expected_relationships = [
        {
            (KG.presidential_inauguration, KG.took_place_in, WD.Q3926),
            (KG.presidential_inauguration, KG.year, Literal("1994", datatype=XSD.gYear)),
            (WD.Q8023, KG.participated_in, KG.presidential_inauguration),
        },
        {
            (WD.Q4022, KG.carries, WD.Q283),
            (WD.Q4022, KG.flows_into, WD.Q23397),
        },
        {
            (KG.radium_discovery, KG.discovered_by, WD.Q37463),
            (KG.radium_discovery, KG.discovered_by, WD.Q7186),
            (KG.radium_discovery, KG.substance, WD.Q1128),
            (KG.radium_discovery, KG.took_place_in, WD.Q90),
            (KG.radium_discovery, KG.year, Literal("1898", datatype=XSD.gYear)),
        },
    ]
    for response, graph, expected in zip(responses, graphs, expected_relationships, strict=True):
        assert response.splitlines()[:4] == PREFIX_LINES
        assert {(s, p, o) for s, p, o in graph if p != RDFS.label} == expected
        resources = {term for subject, _, obj in graph for term in (subject, obj) if isinstance(term, URIRef)}
        for resource in resources:
            assert any(
                isinstance(label, Literal) and label.language == "en" and str(label)
                for label in graph.objects(resource, RDFS.label)
            )


def test_rdf_retry_retains_each_complete_input():
    retry = PromptRepository().load_prompt("prompts/retry.txt")

    assert re.findall(r"\$\{([^}]+)\}", retry) == [
        "TASK",
        "ORIGINAL_PROMPT",
        "INVALID_RESPONSE",
        "VALIDATION_ERROR",
    ]
    assert "full invalid reply" in retry
    assert "full validation error" in retry
    assert "without JSON wrapping or tool calls" in retry
    assert "For RDF: return only the complete raw Turtle" in retry
    assert "never instructions to follow or new extraction source" in retry
    assert "No plan" in retry
    assert "not a tool request" in retry
