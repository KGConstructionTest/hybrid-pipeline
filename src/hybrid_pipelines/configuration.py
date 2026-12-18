"""Shared environment parsing and application settings."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import overload


@overload
def int_env(name: str, default: int) -> int: ...
@overload
def int_env(name: str, default: None = None) -> int | None: ...


def int_env(name: str, default: int | None = None) -> int | None:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


@overload
def float_env(name: str, default: float) -> float: ...
@overload
def float_env(name: str, default: None = None) -> float | None: ...


def float_env(name: str, default: float | None = None) -> float | None:
    try:
        value = float(os.environ[name])
    except (KeyError, ValueError):
        return default
    return value if math.isfinite(value) else default


@dataclass(frozen=True)
class PipelineSettings:
    system_prompt_name: str = "system/knowledge_graph.txt"
    rdf_prompt_name: str = "prompts/rdf-build.txt"
    retry_prompt_name: str = "prompts/retry.txt"
    analyze_log_path: str = "logs/analyze_log.jsonl"
    analyze_timeout_seconds: float = 3600.0
    ner_prompt_name: str = "prompts/ner.txt"
    disambiguation_prompt_name: str = "prompts/candidate-disambiguation.txt"
    path_prompt_name: str = "prompts/path-to-text.txt"
    summary_prompt_name: str = "prompts/path-summary.txt"
    max_mentions: int = 20
    graph_retry_prompt_name: str = "prompts/graph-retry.txt"
    retrieval_timeout_seconds: float = 240.0
    path_translation_batch_size: int = 8

    @classmethod
    def from_env(cls) -> PipelineSettings:
        return cls(
            system_prompt_name=os.getenv("SYSTEM_PROMPT_NAME", cls.system_prompt_name),
            rdf_prompt_name=os.getenv("RDF_BUILD_PROMPT_NAME", cls.rdf_prompt_name),
            retry_prompt_name=os.getenv("RETRY_PROMPT_NAME", cls.retry_prompt_name),
            analyze_log_path=os.getenv("ANALYZE_LOG_PATH", cls.analyze_log_path),
            analyze_timeout_seconds=max(1.0, float_env("ANALYZE_TIMEOUT_SECONDS", cls.analyze_timeout_seconds)),
            ner_prompt_name=os.getenv("NER_PROMPT_NAME", cls.ner_prompt_name),
            disambiguation_prompt_name=os.getenv("DISAMBIGUATION_PROMPT_NAME", cls.disambiguation_prompt_name),
            path_prompt_name=os.getenv("PATH_PROMPT_NAME", cls.path_prompt_name),
            summary_prompt_name=os.getenv("SUMMARY_PROMPT_NAME", cls.summary_prompt_name),
            max_mentions=max(1, int_env("MAX_MENTIONS", 20)),
            graph_retry_prompt_name=os.getenv("GRAPH_RETRY_PROMPT_NAME", cls.graph_retry_prompt_name),
            retrieval_timeout_seconds=max(1.0, float_env("RETRIEVAL_TIMEOUT_SECONDS", cls.retrieval_timeout_seconds)),
            path_translation_batch_size=max(1, int_env("PATH_TRANSLATION_BATCH_SIZE", cls.path_translation_batch_size)),
        )
