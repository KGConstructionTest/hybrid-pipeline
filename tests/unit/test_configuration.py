from unittest.mock import Mock

import pytest
from dotenv import dotenv_values

from hybrid_pipelines.configuration import PipelineSettings, float_env, int_env
from hybrid_pipelines.infrastructure.ollama_client import OllamaClientConfig


@pytest.mark.parametrize("value", ["", "invalid", "nan", "inf", "-inf"])
def test_invalid_numeric_environment_uses_default(monkeypatch, value):
    monkeypatch.setenv("TEST_NUMBER", value)
    assert int_env("TEST_NUMBER", 3) == 3
    assert float_env("TEST_NUMBER", 2.5) == 2.5
    assert float_env("TEST_NUMBER") is None


def test_settings_preserve_zero_and_apply_pipeline_limits(monkeypatch):
    monkeypatch.setenv("TEST_NUMBER", "0")
    monkeypatch.setenv("MAX_MENTIONS", "0")
    monkeypatch.setenv("ANALYZE_TIMEOUT_SECONDS", "0.25")
    monkeypatch.setenv("RETRIEVAL_TIMEOUT_SECONDS", "0.25")
    monkeypatch.setenv("PATH_TRANSLATION_BATCH_SIZE", "0")
    monkeypatch.setenv("ANALYZE_LOG_PATH", "")
    settings = PipelineSettings.from_env()
    assert int_env("TEST_NUMBER", 3) == 0
    assert float_env("TEST_NUMBER", 2.5) == 0.0
    assert settings.max_mentions == 1
    assert settings.analyze_timeout_seconds == 1.0
    assert settings.retrieval_timeout_seconds == 1.0
    assert settings.path_translation_batch_size == 1
    assert settings.analyze_log_path == ""


def test_example_configuration_sets_requested_generation_profile(monkeypatch):
    for key, value in dotenv_values(".env.example").items():
        if value is not None:
            monkeypatch.setenv(key, value)
    config = OllamaClientConfig.from_env()
    assert config.timeout_seconds == 3600
    assert config.options == {
        "seed": 42,
        "temperature": 0,
        "top_k": 1,
        "top_p": 1,
        "min_p": 0,
        "num_predict": 2048,
        "num_ctx": 8192,
    }
    assert config.jsonl_path.as_posix() == "logs/ollama_responses.jsonl"
    assert PipelineSettings.from_env().analyze_log_path == "logs/analyze_log.jsonl"


def test_log_defaults_use_logs_directory(monkeypatch):
    monkeypatch.delenv("OLLAMA_JSONL_PATH", raising=False)
    monkeypatch.delenv("ANALYZE_LOG_PATH", raising=False)
    assert OllamaClientConfig.from_env().jsonl_path.as_posix() == "logs/ollama_responses.jsonl"
    assert PipelineSettings.from_env().analyze_log_path == "logs/analyze_log.jsonl"


@pytest.mark.parametrize("value", ["0", "-1", "invalid", "nan", "inf", "-inf", ""])
def test_non_positive_or_invalid_ollama_timeout_uses_default(monkeypatch, value):
    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", value)
    assert OllamaClientConfig.from_env().timeout_seconds == 3600.0


def test_zero_generation_settings_remain_zero(monkeypatch):
    for name in ("OLLAMA_SEED", "OLLAMA_TEMPERATURE", "OLLAMA_MIN_P"):
        monkeypatch.setenv(name, "0")
    options = OllamaClientConfig.from_env().options
    assert options["seed"] == 0
    assert options["temperature"] == 0.0
    assert options["min_p"] == 0.0


def test_shared_system_and_retry_names_are_defaults(monkeypatch):
    monkeypatch.delenv("SYSTEM_PROMPT_NAME", raising=False)
    monkeypatch.delenv("RETRY_PROMPT_NAME", raising=False)
    settings = PipelineSettings.from_env()
    assert settings.system_prompt_name == "system/knowledge_graph.txt"
    assert settings.retry_prompt_name == "prompts/retry.txt"


def test_system_and_retry_names_can_be_configured(monkeypatch):
    monkeypatch.setenv("SYSTEM_PROMPT_NAME", "system/custom.txt")
    monkeypatch.setenv("RETRY_PROMPT_NAME", "prompts/custom-retry.txt")
    settings = PipelineSettings.from_env()
    assert settings.system_prompt_name == "system/custom.txt"
    assert settings.retry_prompt_name == "prompts/custom-retry.txt"


def test_app_passes_configured_system_and_retry_names_to_service(monkeypatch):
    import hybrid_pipelines.app as app_module

    monkeypatch.setattr(app_module, "load_dotenv", lambda: None)
    monkeypatch.setenv("SYSTEM_PROMPT_NAME", "system/custom.txt")
    monkeypatch.setenv("RETRY_PROMPT_NAME", "prompts/custom-retry.txt")
    factory = Mock()
    monkeypatch.setenv("RETRIEVAL_TIMEOUT_SECONDS", "123")
    monkeypatch.setenv("PATH_TRANSLATION_BATCH_SIZE", "4")
    monkeypatch.setattr(app_module, "GraphHybridService", factory)
    app = app_module.create_app()
    assert app.url_map
    kwargs = factory.call_args.kwargs
    assert kwargs["system_prompt_name"] == "system/custom.txt"
    assert kwargs["retry_prompt_name"] == "prompts/custom-retry.txt"
    assert kwargs["retrieval_timeout_seconds"] == 123
    assert kwargs["path_translation_batch_size"] == 4


def test_example_configuration_selects_shared_prompt_names():
    values = dotenv_values(".env.example")
    assert values["SYSTEM_PROMPT_NAME"] == "system/knowledge_graph.txt"
    assert values["RETRY_PROMPT_NAME"] == "prompts/retry.txt"


DEFAULT_GENERATION_PROFILE = {
    "seed": 42,
    "temperature": 0.0,
    "top_k": 1,
    "top_p": 1.0,
    "min_p": 0.0,
    "num_ctx": 8192,
    "num_predict": 2048,
}
GENERATION_ENV_NAMES = (
    "OLLAMA_MODEL",
    "OLLAMA_TIMEOUT_SECONDS",
    "OLLAMA_SEED",
    "OLLAMA_TEMPERATURE",
    "OLLAMA_TOP_K",
    "OLLAMA_TOP_P",
    "OLLAMA_MIN_P",
    "OLLAMA_NUM_CTX",
    "OLLAMA_NUM_PREDICT",
    "OLLAMA_STOP",
)


@pytest.fixture
def clean_generation_environment(monkeypatch):
    for name in GENERATION_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_direct_config_and_empty_environment_share_complete_generation_defaults(clean_generation_environment):
    direct = OllamaClientConfig()
    loaded = OllamaClientConfig.from_env()
    assert direct.model == loaded.model == "llama3.1:8b"
    assert direct.timeout_seconds == loaded.timeout_seconds == 3600.0
    assert direct.options == loaded.options == DEFAULT_GENERATION_PROFILE
    assert direct.options is not loaded.options


@pytest.mark.parametrize("value", ["", "invalid", "nan", "inf", "-inf"])
def test_invalid_generation_overrides_keep_the_complete_default_profile(
    clean_generation_environment, monkeypatch, value
):
    for name in GENERATION_ENV_NAMES:
        if name not in {"OLLAMA_MODEL", "OLLAMA_STOP"}:
            monkeypatch.setenv(name, value)
    config = OllamaClientConfig.from_env()
    assert config.timeout_seconds == 3600.0
    assert config.options == DEFAULT_GENERATION_PROFILE


def test_generation_overrides_preserve_zero_and_unmodified_defaults(clean_generation_environment, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "custom-model")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("OLLAMA_SEED", "0")
    monkeypatch.setenv("OLLAMA_TEMPERATURE", "0")
    monkeypatch.setenv("OLLAMA_TOP_K", "0")
    monkeypatch.setenv("OLLAMA_TOP_P", "0.5")
    monkeypatch.setenv("OLLAMA_MIN_P", "0")
    monkeypatch.setenv("OLLAMA_NUM_CTX", "4096")
    config = OllamaClientConfig.from_env()
    assert config.model == "custom-model"
    assert config.timeout_seconds == 12.5
    assert config.options == {
        **DEFAULT_GENERATION_PROFILE,
        "seed": 0,
        "temperature": 0.0,
        "top_k": 0,
        "top_p": 0.5,
        "min_p": 0.0,
        "num_ctx": 4096,
    }


def test_generation_default_options_are_not_shared_between_instances():
    first = OllamaClientConfig()
    second = OllamaClientConfig()
    first.options["seed"] = 7
    assert second.options == DEFAULT_GENERATION_PROFILE


@pytest.mark.parametrize("value", [None, "invalid", "nan", "inf", "-inf", ""])
def test_analyze_budget_defaults_to_shared_timeout(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ANALYZE_TIMEOUT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("ANALYZE_TIMEOUT_SECONDS", value)
    assert PipelineSettings().analyze_timeout_seconds == 3600.0
    assert PipelineSettings.from_env().analyze_timeout_seconds == 3600.0


@pytest.mark.parametrize("stop", ["END", '["END", "STOP"]', "  STOP  "])
def test_stop_override_remains_an_optional_unmodified_string(clean_generation_environment, monkeypatch, stop):
    monkeypatch.setenv("OLLAMA_STOP", stop)
    options = OllamaClientConfig.from_env().options
    assert options == {**DEFAULT_GENERATION_PROFILE, "stop": stop}
