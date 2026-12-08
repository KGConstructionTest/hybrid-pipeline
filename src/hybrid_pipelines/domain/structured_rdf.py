from __future__ import annotations

from rdflib import Graph, Namespace
from rdflib.namespace import RDFS, XSD

WD = Namespace("http://www.wikidata.org/entity/")
KG = Namespace("https://example.org/wikidata-description/")
REQUIRED_PREFIXES = {"rdfs": str(RDFS), "wd": str(WD), "kg": str(KG)}
RDF_NAMESPACES = {**REQUIRED_PREFIXES, "xsd": str(XSD)}
RDF_PREFIXES = "".join(f"@prefix {prefix}: <{iri}> .\n" for prefix, iri in RDF_NAMESPACES.items())


def _response_turtle(response_text: str) -> str:
    """Require raw Turtle without unwrapping or rewriting the model response."""
    if not isinstance(response_text, str) or not response_text.strip():
        raise ValueError("RDF response must be a non-empty Turtle string.")
    return response_text


def _turtle_graph(rdf: str) -> Graph:
    try:
        graph = Graph(bind_namespaces="none").parse(data=rdf, format="turtle")
    except Exception as exc:  # RDFLib exposes parser-specific exception classes.
        raise ValueError(
            f"Invalid Turtle: {exc}\n"
            "Named resources must use a declared prefix or an <absolute IRI>. "
            "Use the declared local namespace consistently for unresolved resources. "
            "Correct all such names in the complete graph; do not return only the corrected lines."
        ) from exc
    namespaces = dict(graph.namespaces())
    for prefix, iri in REQUIRED_PREFIXES.items():
        if str(namespaces.get(prefix, "")) != iri:
            raise ValueError(f"RDF must declare @prefix {prefix}: <{iri}> .")
    validate_graph(graph)
    return graph


def validate_graph(graph: Graph) -> None:
    if len(graph) == 0:
        raise ValueError("RDF response contains no triples.")


def model_response_to_turtle(response_text: str) -> str:
    """Return the validated source Turtle without serialization or local correction."""
    rdf = _response_turtle(response_text)
    _turtle_graph(rdf)
    return rdf
