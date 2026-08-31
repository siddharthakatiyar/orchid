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
from .gateway import ProviderGateway
from .mock import DeterministicMockProvider
from .registry import ProviderRegistry

__all__ = [
    "AdapterFactory",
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
    "build_mock_composition",
    "deterministic_mock_factory",
    "invoke_selected_target",
    "provider_request_for_selected_target",
]
