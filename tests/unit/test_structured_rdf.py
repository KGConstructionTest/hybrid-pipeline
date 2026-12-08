import json

import pytest
from rdflib import Graph, Literal
from rdflib.compare import isomorphic

from hybrid_pipelines.domain.structured_rdf import (
    RDF_PREFIXES,
    model_response_to_turtle,
)


def _validated_graph(response):
    return Graph().parse(data=model_response_to_turtle(response), format="turtle")


def test_raw_turtle_validation_preserves_literals():
    turtle = RDF_PREFIXES + r'wd:Q312 rdfs:label "Apple \"Inc.\""@en ; kg:is kg:company .'
    response = turtle
    graph = _validated_graph(response)
    assert Literal('Apple "Inc."', lang="en") in graph.objects()
    assert set(Graph().parse(data=model_response_to_turtle(response), format="turtle")) == set(graph)


@pytest.mark.parametrize(
    "response",
    [
        "",
        "not json",
        "{}",
        "[]",
        '{"rdf": null}',
        '{"rdf": 3}',
        '{"rdf": ""}',
        '{"rdf": "   "}',
        '{"triples": []}',
        '{"rdf": "", "extra": 1}',
    ],
)
def test_rejects_invalid_or_empty_rdf_responses(response):
    with pytest.raises(ValueError):
        _validated_graph(response)


def test_accepts_raw_turtle_without_json_wrapping():
    turtle = RDF_PREFIXES + 'wd:Q312 rdfs:label "Apple"@en .'
    assert set(_validated_graph(turtle)) == set(Graph().parse(data=turtle, format="turtle"))
    assert model_response_to_turtle(turtle) == turtle


def test_rejects_prefixes_without_triples():
    with pytest.raises(ValueError, match="no triples"):
        _validated_graph(RDF_PREFIXES)


@pytest.mark.parametrize("prefix", ["rdfs", "wd", "kg"])
def test_rejects_missing_or_wrong_required_prefix(prefix):
    turtle = RDF_PREFIXES + '<urn:subject> <urn:predicate> "value" .'
    missing = "\n".join(line for line in turtle.splitlines() if not line.startswith(f"@prefix {prefix}:"))
    with pytest.raises(ValueError, match=f"@prefix {prefix}:"):
        _validated_graph(missing)
    wrong = turtle.replace(f"@prefix {prefix}: <", f"@prefix {prefix}: <https://wrong.example/")
    with pytest.raises(ValueError, match=f"@prefix {prefix}:"):
        _validated_graph(wrong)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_validated_turtle_preserves_all_source_bytes_including_outer_whitespace(newline):
    turtle = (
        RDF_PREFIXES + "@prefix extra: <https://example.org/unused/> .\n\n"
        "# Keep the original graph text.\n"
        'kg:item kg:count "0007"^^xsd:integer ;\n'
        '    rdfs:label "quoted \\"text\\""@en .\n'
        "[] kg:describes kg:item ."
    )
    response = (" \n\t" + turtle + "\n  \t").replace("\n", newline)
    assert model_response_to_turtle(response).encode("utf-8") == response.encode("utf-8")
    assert '"0007"^^xsd:integer' in model_response_to_turtle(response)
    assert isomorphic(_validated_graph(response), Graph().parse(data=turtle, format="turtle"))


def test_unused_xsd_prefix_is_not_an_additional_validation_requirement():
    turtle = RDF_PREFIXES.replace("@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n", "")
    turtle += 'kg:item rdfs:label "Item"@en .'
    assert model_response_to_turtle(turtle) == turtle


@pytest.mark.parametrize(
    "response",
    [
        '{"rdf":',
        '{"rdf": "turtle", "extra": 1}',
        '"not a graph"',
        "42",
        "null",
        "true",
    ],
)
def test_rejects_json_shapes_and_malformed_envelopes(response):
    with pytest.raises(ValueError):
        model_response_to_turtle(response)


@pytest.mark.parametrize(
    "turtle",
    [
        RDF_PREFIXES + 'kgs:item rdfs:label "Item"@en .',
        RDF_PREFIXES + "kg:item kg:incomplete .",
        "```turtle\n" + RDF_PREFIXES + 'kg:item rdfs:label "Item"@en .\n```',
    ],
)
def test_raw_invalid_turtle_is_rejected_without_prefix_or_syntax_repair(turtle):
    with pytest.raises(ValueError, match="Invalid Turtle"):
        model_response_to_turtle(turtle)


def test_bare_resource_names_are_rejected_with_generic_prefix_feedback():
    invalid = RDF_PREFIXES + "Resource_A a kg:resource_type .\nResource_B a kg:resource_type ."
    with pytest.raises(ValueError, match="Named resources must use a declared prefix") as error:
        model_response_to_turtle(invalid)
    assert "Use the declared local namespace consistently" in str(error.value)
    corrected = RDF_PREFIXES + "kg:resource_a a kg:resource_type .\nkg:resource_b a kg:resource_type ."
    assert model_response_to_turtle(corrected) == corrected


def test_label_only_graph_and_descriptive_wikidata_resource_remain_accepted():
    turtle = RDF_PREFIXES + 'wd:brazil rdfs:label "Brazil"@en .'
    assert model_response_to_turtle(turtle) == turtle


@pytest.mark.parametrize(
    "wrapper",
    [
        lambda turtle: json.dumps({"rdf": turtle}),
        lambda turtle: json.dumps(turtle),
        lambda turtle: json.dumps([turtle]),
        lambda turtle: json.dumps({"triples": [{"s": "source", "p": "relation", "o": "target"}]}),
        lambda turtle: '{"rdf": ' + json.dumps(turtle),
        lambda turtle: "```turtle\n" + turtle + "\n```",
    ],
)
def test_json_wrappers_and_fences_are_rejected_even_when_the_embedded_turtle_is_valid(wrapper):
    turtle = RDF_PREFIXES + 'kg:item rdfs:label "Item"@en .'
    response = wrapper(turtle)
    with pytest.raises(ValueError):
        model_response_to_turtle(response)


def test_raw_turtle_starting_with_a_blank_node_is_not_confused_with_a_json_array():
    turtle = "[] <urn:relation> <urn:target> .\n" + RDF_PREFIXES
    assert model_response_to_turtle(turtle) == turtle
    assert len(_validated_graph(turtle)) == 1
