"""The in-process provider gateway and built-in deterministic mock."""

from .base import PreflightResult, ProviderAdapter
from .composition import (
    AdapterFactory,
    CompositionError,
    ConfiguredMockAdapterIdentity,
    ConfiguredMockComposition,
    ConfiguredMockRoute,
    build_mock_composition,
    deterministic_mock_factory,
    invoke_selected_target,
    provider_request_for_selected_target,
)
from .config import ProviderConfig, load_provider_config
from .codex_cli import (
    BUILTIN_PROVIDER_ADAPTERS,
    CODEX_CLI_ADAPTER_ALIAS,
    CODEX_CLI_ADAPTER_VERSION,
    CONTROL_PLANE_DISABLED_CODEX_FEATURES,
    CodexCliAdapter,
    CodexCliCapabilities,
    CodexEngineConfig,
    CodexEventRecord,
    CodexJsonlParser,
    ParsedCodexEvents,
    build_codex_command,
    build_codex_prompt,
    codex_final_output_schema,
    validate_codex_final_output,
)
from .gateway import ProviderGateway
from .mock import DeterministicMockProvider
from .outcome import (
    ADAPTER_OUTCOME_VERSION,
    MAX_DIAGNOSTIC_ARTIFACT_BYTES,
    AdapterArtifact,
    AdapterStatus,
    OutcomeClassificationContext,
    RawAdapterOutcome,
    classify_adapter_outcome,
)
from .registry import ProviderRegistry

__all__ = [
    "AdapterFactory",
    "ADAPTER_OUTCOME_VERSION",
    "MAX_DIAGNOSTIC_ARTIFACT_BYTES",
    "AdapterArtifact",
    "AdapterStatus",
    "BUILTIN_PROVIDER_ADAPTERS",
    "CODEX_CLI_ADAPTER_ALIAS",
    "CODEX_CLI_ADAPTER_VERSION",
    "CONTROL_PLANE_DISABLED_CODEX_FEATURES",
    "CodexCliAdapter",
    "CodexCliCapabilities",
    "CodexEngineConfig",
    "CodexEventRecord",
    "CodexJsonlParser",
    "CompositionError",
    "ConfiguredMockAdapterIdentity",
    "ConfiguredMockComposition",
    "ConfiguredMockRoute",
    "PreflightResult",
    "ProviderAdapter",
    "ProviderConfig",
    "load_provider_config",
    "ProviderGateway",
    "DeterministicMockProvider",
    "ProviderRegistry",
    "ParsedCodexEvents",
    "OutcomeClassificationContext",
    "RawAdapterOutcome",
    "build_mock_composition",
    "build_codex_command",
    "build_codex_prompt",
    "classify_adapter_outcome",
    "codex_final_output_schema",
    "deterministic_mock_factory",
    "invoke_selected_target",
    "provider_request_for_selected_target",
    "validate_codex_final_output",
]
