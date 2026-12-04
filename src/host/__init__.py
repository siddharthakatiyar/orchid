"""Host platform detection, capability reporting, and host tool paths."""

from .platform import (
    HostCapabilities,
    HostConfigError,
    SandboxUnavailableError,
    UnsupportedHostError,
    current_os,
    detect_capabilities,
    load_host_config,
    refuse_sandboxed_engines,
    require_sandbox,
)

__all__ = [
    "HostCapabilities",
    "HostConfigError",
    "SandboxUnavailableError",
    "UnsupportedHostError",
    "current_os",
    "detect_capabilities",
    "load_host_config",
    "refuse_sandboxed_engines",
    "require_sandbox",
]
