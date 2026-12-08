"""Grounded contracts shared by NER, candidate retrieval, and disambiguation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from .models import EntityMention, WikidataEntity
from .structured_rdf import WD


@dataclass(frozen=True)
class SemanticCategory:
    id: str
    label: str


@dataclass(frozen=True)
class RecognizedMention:
    mention_id: int
    mention: EntityMention
    category: str

    def to_dict(self) -> dict[str, Any]:
        return {"mention_id": self.mention_id, **self.mention.to_dict(), "category": self.category}


@dataclass(frozen=True)
class Candidate:
    id: str
    label: str
    description: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class GraphEdge:
    subject: str
    property: str
    object: str
    subject_label: str
    property_label: str
    object_label: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def parse_mentions(raw: str, text: str, categories: list[SemanticCategory]) -> list[RecognizedMention]:
    """Expand exact source surfaces into all nonoverlapping occurrences, with Python offsets."""
    payload = json.loads(raw)
    # Llama can return the requested entries as a bare array even after correction.
    # Only normalize this unambiguous container; all entry validation stays strict.
    if isinstance(payload, list):
        payload = {"entities": payload}
    if not isinstance(payload, dict) or set(payload) != {"entities"} or not isinstance(payload["entities"], list):
        raise ValueError(
            'NER requires {"entities": [{"surface": "...", "category": "Q..."}]} '
            "or a bare array of those entries. "
            f"Received JSON {type(payload).__name__}"
            + (f" with keys {sorted(payload)}." if isinstance(payload, dict) else ".")
        )
    allowed = {category.id for category in categories}
    spans: dict[tuple[int, int], tuple[str, str]] = {}
    for item in payload["entities"]:
        if (
            not isinstance(item, dict)
            or not {"surface", "category"} <= set(item)
            or set(item) - {"surface", "category", "occurrence"}
        ):
            raise ValueError("NER items require surface, category, and optional occurrence; no offsets or entity IDs.")
        surface, category = item["surface"], item["category"]
        if (
            not isinstance(surface, str)
            or not surface.strip()
            or not isinstance(category, str)
            or category not in allowed
        ):
            raise ValueError("NER requires a nonempty surface and an allowed category QID.")
        occurrence = item.get("occurrence")
        if "occurrence" in item and (type(occurrence) is not int or occurrence < 0):
            raise ValueError("Occurrence must be a zero-based nonnegative integer when supplied.")
        start = text.find(surface)
        if start < 0:
            raise ValueError(f"NER surface {surface!r} does not occur verbatim in the source.")
        occurrence_index = 0
        while start >= 0:
            end = start + len(surface)
            if occurrence is None or occurrence_index == occurrence:
                previous = spans.get((start, end))
                if previous and previous[1] != category:
                    raise ValueError(f"NER assigned conflicting categories to {surface!r}; specify occurrence.")
                spans[start, end] = (surface, category)
            start = text.find(surface, end)
            occurrence_index += 1
        if occurrence is not None and occurrence >= occurrence_index:
            raise ValueError(f"Occurrence {occurrence} does not exist for {surface!r}.")
    return [
        RecognizedMention(index, EntityMention(surface, start, end), category)
        for index, ((start, end), (surface, category)) in enumerate(sorted(spans.items()))
    ]


def parse_selection(
    raw: str, mentions: list[RecognizedMention], pools: dict[int, list[Candidate]]
) -> list[WikidataEntity]:
    """The model chooses only a per-mention retrieved ID; canonical names come from retrieval."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Disambiguation returned invalid JSON: {exc}. "
            'Every selection requires "mention_id" and "id" properties. '
            'For an unresolved mention use {"mention_id":1,"id":null}; '
            'never use {"mention_id":1,null}. Preserve the intended choices and correct the syntax.'
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {"entities"} or not isinstance(payload["entities"], list):
        raise ValueError("Disambiguation requires an entities array.")
    choices = {}
    for item in payload["entities"]:
        if not isinstance(item, dict) or set(item) != {"mention_id", "id"}:
            raise ValueError("Each choice requires exactly mention_id and id (QID or null).")
        mention_id, qid = item["mention_id"], item["id"]
        if type(mention_id) is not int or mention_id not in pools:
            raise ValueError(f"Unknown mention_id {mention_id!r}; use these integer IDs: {sorted(pools)}.")
        if mention_id in choices:
            raise ValueError(f"Duplicate mention_id {mention_id}; return each mention at most once.")
        if qid is not None and (not isinstance(qid, str) or qid not in {c.id for c in pools[mention_id]}):
            raise ValueError(f"ID {qid!r} is outside the candidate pool for mention {mention_id}.")
        choices[mention_id] = qid
    # Empty pools are unresolved by definition; their null choice may be omitted
    # or explicitly returned after the model reads those mentions in the source.
    for mention in mentions:
        if not pools[mention.mention_id]:
            choices.setdefault(mention.mention_id, None)
    if set(choices) != {mention.mention_id for mention in mentions}:
        raise ValueError("Return exactly one choice for every mention, using null when unresolved.")
    entities = []
    for mention in mentions:
        qid = choices[mention.mention_id]
        candidate = next((c for c in pools[mention.mention_id] if c.id == qid), None)
        entities.append(
            WikidataEntity(
                mention.mention,
                qid,
                f"{WD}{qid}" if qid else None,
                candidate.label if candidate else mention.mention.surface,
            )
        )
    return entities
