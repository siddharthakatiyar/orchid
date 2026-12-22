"""``t3_thread_v1`` configuration and per-instance capability descriptors.

A descriptor states, for one T3 provider instance, its provider family, the models it may run and
which approval behaviour it supports. Routing reads descriptors, never T3's own state, and keeps
reviewer independence: an implementer and its reviewer must come from different provider
families. The family is the Orchid ``independence_group`` of the candidate.

Configuration is a ``[t3]`` table (TOML) or ``"t3"`` object (JSON)::

    [t3]
    url = "ws://127.0.0.1:3773/ws"
    token_env = "ORCHID_T3_TOKEN"        # the bearer session, scoped; never the owner's
    project_id = "<T3 project id>"
    state_dir = "~/.orchid/t3"           # optional; durable replay cursors live here
    # accepted_server_versions = ["0.1.13", "0.1.15-nightly.20261205.5786"]
    #                                    # optional; exact T3 versions the owner approved (default: the built-in pin)
    # token_file = "/path/to/t3-token"   # alternative to token_env: a 0600 file owned by this user

    [[t3.instances]]
    instance_id = "claudeAgent"
    provider_family = "anthropic"
    models = ["claude-sonnet-5-5"]
    approval_support = ["approval-required"]

    [[t3.instances]]
    instance_id = "codex"
    provider_family = "openai"
    models = ["gpt-6.2-sol"]

    [t3.roles.implementation]            # used by ``orchidctl serve --loop --t3-config`` (orchidctl.t3_engine)
    instance_id = "claudeAgent"
    model = "claude-sonnet-5-5"

    [t3.roles.review]                    # a ranked chain of reviewers, tried in order (docs/T3_ENGINE.md)
    candidates = [{ instance_id = "codex", model = "gpt-6.2-sol" }]
    same_model_last_resort = true        # default: the implementer's model reviews in a new thread, flagged

``[t3.roles.implementation]`` takes one ``instance_id``/``model`` (exactly as before) or a ranked ``candidates`` list,
each ``{instance_id, model}`` with optional static priors ``prior`` (a number) and ``risk`` / ``size`` tables (task risk or
size -> number) that ``supervisor.implementation_routing`` adds up into a score; ties keep the list order. ``allow_switch``
(default false; a submission's ``provider.constraints.allow_switch`` overrides it per task) lets an attempt that runs out
of usage or credit continue on the next ready candidate from a checkpoint instead of waiting.

``[t3.roles.review]`` takes either one ``instance_id``/``model`` (a chain of one, as before) or an ordered
``candidates`` list; with neither, the chain is every enabled instance whose ``provider_family`` differs from the
implementer's, in declaration order, each with its first declared model. Every listed candidate must come from a
different family than the implementer. ``same_model_last_resort`` (default true) adds the implementer's own instance and
model as the last link: an explicit owner override of reviewer independence, used only when no other candidate is
ready, always in a new thread and recorded as ``independence = "same_family_last_resort"``.

``accepted_server_versions`` lists the exact ``serverVersion`` strings (a leading ``v`` is ignored) the engine may talk
to; any other reported version refuses the attempt (``t3_version_not_pinned``). There are no wildcards or ranges: T3's
orchestration API is unversioned, so the owner approves each version after checking it. Absent, it is the built-in pin
(``T3_PINNED_VERSION``); an empty list is refused.

A plain ``ws://`` URL is accepted for a loopback host only, unless ``allow_plaintext_network = true`` says the
operator knows the bearer token crosses a network link unencrypted (a VM talking to its own host, for example).
"""

from __future__ import annotations

import errno
import ipaddress
import json
import math
import os
import re
import stat
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from contracts import ContractValidationError

from .t3_client import Secret
from .t3_protocol import RESTRICTED_RUNTIME_MODE, T3_PINNED_VERSION, is_exact_server_version, normalize_server_version

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
DEFAULT_TOKEN_ENV = "ORCHID_T3_TOKEN"
KNOWN_APPROVAL_MODES = ("approval-required", "auto-accept-edits", "auto", "full-access")
# ``plan`` (optional): the planner role, a read-only run that writes a plan (docs/PLANNER.md).
ROLE_NAMES = ("implementation", "review", "plan")
_REVIEW_KEYS = frozenset({"instance_id", "model", "candidates", "same_model_last_resort"})
_IMPLEMENTATION_KEYS = frozenset({"candidates", "allow_switch"})
_IMPLEMENTER_KEYS = frozenset({"instance_id", "model", "prior", "risk", "size"})
# Ranked implementers per engine; each is tried at most once per attempt.
MAX_IMPLEMENTATION_CANDIDATES = 8
MAX_TOKEN_FILE_BYTES = 4096
_TABLE_KEYS = frozenset({
    "url", "project_id", "token_env", "token_file", "state_dir", "approval_timeout_seconds", "require_server_config",
    "allow_plaintext_network", "provider_timeout_seconds", "instances", "roles", "project_ids", "accepted_server_versions",
})
_INSTANCE_KEYS = frozenset({
    "instance_id", "provider_family", "models", "approval_support", "enabled", "options",
    "discover_models", "billing_mode", "estimated_usd", "allow_estimated_spend",
})


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_token_file(path: str | Path) -> Secret:
    """Read a bearer token from ``path``: a regular file (no symlink), owned by this user, mode 0600 or
    stricter. Errors name the path and the problem, never the content."""

    source = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(source, flags)
    except OSError as error:
        if error.errno in {errno.ELOOP, getattr(errno, "EMLINK", -1)}:
            raise ContractValidationError(f"t3 token file {source} must be a regular file, not a symlink") from None
        raise ContractValidationError(f"cannot read t3 token file {source}: {error.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ContractValidationError(f"t3 token file {source} must be a regular file")
        if info.st_uid != os.getuid():
            raise ContractValidationError(f"t3 token file {source} must be owned by the current user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ContractValidationError(
                f"t3 token file {source} has mode {stat.S_IMODE(info.st_mode):04o}; it must be 0600 (chmod 600 {source})"
            )
        data = b""
        while len(data) <= MAX_TOKEN_FILE_BYTES:
            chunk = os.read(fd, 1024)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_TOKEN_FILE_BYTES:
            raise ContractValidationError(f"t3 token file {source} is larger than {MAX_TOKEN_FILE_BYTES} bytes")
        value = data.decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise ContractValidationError(f"cannot read t3 token file {source}") from None
    finally:
        os.close(fd)
    if not value:
        raise ContractValidationError(f"t3 token file {source} is empty")
    if not value.isprintable() or any(ch.isspace() for ch in value):
        raise ContractValidationError(f"t3 token file {source} must hold one token without whitespace")
    return Secret(value)


@dataclass(frozen=True)
class T3InstanceDescriptor:
    instance_id: str
    provider_family: str
    models: tuple[str, ...]
    approval_support: tuple[str, ...] = (RESTRICTED_RUNTIME_MODE,)
    enabled: bool = True
    options: tuple[Mapping[str, Any], ...] = ()
    # Only plan-billed (subscription) instances for now: the dispatch policy check has no per-call cost estimate, so an
    # API-billed instance could never pass a standing policy's budget rule (budget_not_established).
    billing_mode: str = "subscription"

    discover_models: bool = False
    estimated_usd: float | None = None
    allow_estimated_spend: bool = False

    def accepts_model(self, model: str) -> bool:
        return isinstance(model, str) and (model in self.models or (self.discover_models and bool(_MODEL.fullmatch(model))))

    def __post_init__(self) -> None:
        if type(self.discover_models) is not bool:
            raise ContractValidationError("discover_models must be a boolean")
        if type(self.allow_estimated_spend) is not bool:
            raise ContractValidationError(
                f"t3 instance {self.instance_id}: allow_estimated_spend must be true or false"
            )
        if not _NAME.fullmatch(self.instance_id or ""):
            raise ContractValidationError("t3 instance_id is not a valid name")
        # Families decide reviewer independence: "Anthropic" and "anthropic " are the same family.
        object.__setattr__(self, "provider_family", independence_key(self.provider_family or ""))
        if not _NAME.fullmatch(self.provider_family):
            raise ContractValidationError("t3 provider_family is not a valid name")
        if type(self.billing_mode) is not str or self.billing_mode not in ("subscription", "api"):
            raise ContractValidationError(
                f"t3 instance {self.instance_id}: billing_mode {self.billing_mode!r} is not supported; "
                "expected 'subscription' or 'api'"
            )
        if self.estimated_usd is not None:
            if isinstance(self.estimated_usd, bool) or not isinstance(self.estimated_usd, (int, float)):
                raise ContractValidationError(
                    f"t3 instance {self.instance_id}: estimated_usd must be a finite positive number"
                )
            try:
                estimate = float(self.estimated_usd)
            except OverflowError:
                estimate = math.inf
            if not math.isfinite(estimate) or estimate <= 0:
                raise ContractValidationError(
                    f"t3 instance {self.instance_id}: estimated_usd must be a finite positive number"
                )
            object.__setattr__(self, "estimated_usd", estimate)
        if self.billing_mode == "subscription":
            if self.allow_estimated_spend or self.estimated_usd is not None:
                raise ContractValidationError(
                    f"t3 instance {self.instance_id}: subscription billing must not set "
                    "estimated_usd or allow_estimated_spend"
                )
        elif not self.allow_estimated_spend or self.estimated_usd is None:
            raise ContractValidationError(
                f"t3 instance {self.instance_id}: api billing requires allow_estimated_spend = true and a finite "
                "positive estimated_usd; otherwise subscription billing only"
            )
        if not self.models or not all(_MODEL.fullmatch(model) for model in self.models):
            raise ContractValidationError(f"t3 instance {self.instance_id} needs at least one valid model")
        unknown = set(self.approval_support) - set(KNOWN_APPROVAL_MODES)
        if unknown:
            raise ContractValidationError(f"t3 instance {self.instance_id}: unknown approval modes {sorted(unknown)}")

    @property
    def supports_restricted_mode(self) -> bool:
        return RESTRICTED_RUNTIME_MODE in self.approval_support

    @property
    def independence_group(self) -> str:
        return self.provider_family

    def availability_key(self, model: str) -> tuple[str, str]:
        """``(provider, account)`` for the tracker; joined with ``/`` it is ``t3/<instance>/<model>``."""

        return t3_availability_key(self.instance_id, model)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "instance_id": self.instance_id,
            "provider_family": self.provider_family,
            "models": list(self.models),
            "approval_support": list(self.approval_support),
            "enabled": self.enabled,
            "billing_mode": self.billing_mode,
        }
        if self.billing_mode == "api":
            data["estimated_usd"] = self.estimated_usd
            data["allow_estimated_spend"] = self.allow_estimated_spend
        return data


def independence_key(value: Any) -> str:
    """The comparable form of a provider family / independence group: trimmed and case-folded."""

    return str(value).strip().casefold()


def t3_availability_key(instance_id: str, model: str) -> tuple[str, str]:
    return "t3", f"{instance_id}/{model}"


@dataclass(frozen=True)
class T3RoleBinding:
    """Which declared instance and model serve one Orchid role (``implementation``, ``review`` or ``plan``)."""

    role: str
    instance_id: str
    model: str
    options: tuple[tuple[str, str | bool], ...] = ()

    def __post_init__(self) -> None:
        if self.role not in ROLE_NAMES:
            raise ContractValidationError(f"unknown t3 role {self.role!r}; expected one of {list(ROLE_NAMES)}")
        if not _NAME.fullmatch(self.instance_id or ""):
            raise ContractValidationError(f"t3 role {self.role}: instance_id is not a valid name")
        if not _MODEL.fullmatch(self.model or ""):
            raise ContractValidationError(f"t3 role {self.role}: model is not a valid model id")


def _prior_table(value: Any, label: str) -> tuple[tuple[str, float], ...]:
    if value is None:
        return ()
    if not isinstance(value, Mapping):
        raise ContractValidationError(f"{label} must be a table of name -> number")
    items = []
    for key, number in value.items():
        if not isinstance(key, str) or not _NAME.fullmatch(key):
            raise ContractValidationError(f"{label}: {key!r} is not a valid name")
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not -1000 <= number <= 1000:
            raise ContractValidationError(f"{label}: {key} must be a number between -1000 and 1000")
        items.append((key, float(number)))
    return tuple(sorted(items))


@dataclass(frozen=True)
class T3ImplementerCandidate:
    """One ranked implementer: a declared instance and model, plus the owner's static priors for the score
    (``prior`` + ``risk[task risk]`` + ``size[task size]``, see ``supervisor.implementation_routing``)."""

    binding: T3RoleBinding
    prior: float = 0.0
    risk: tuple[tuple[str, float], ...] = ()
    size: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        if self.binding.role != "implementation":
            raise ContractValidationError("t3 role implementation: candidates must be implementation bindings")
        if isinstance(self.prior, bool) or not isinstance(self.prior, (int, float)) or not -1000 <= self.prior <= 1000:
            raise ContractValidationError("t3 role implementation: prior must be a number between -1000 and 1000")

    @property
    def instance_id(self) -> str:
        return self.binding.instance_id

    @property
    def model(self) -> str:
        return self.binding.model


@dataclass(frozen=True)
class T3EngineConfig:
    url: str
    project_id: str
    token_env: str = DEFAULT_TOKEN_ENV
    state_dir: Path | None = None
    approval_timeout_seconds: float = 120.0
    require_server_config: bool = True
    instances: tuple[T3InstanceDescriptor, ...] = ()
    token_file: Path | None = None
    allow_plaintext_network: bool = False
    provider_timeout_seconds: float = 1800.0
    settle_threads: bool = True
    roles: tuple[T3RoleBinding, ...] = ()
    # Orchid project id -> T3 project id; projects not listed use ``project_id``.
    project_ids: tuple[tuple[str, str], ...] = ()
    # Exact T3 ``serverVersion`` strings the owner approved; any other reported version refuses the attempt.
    accepted_server_versions: tuple[str, ...] = (T3_PINNED_VERSION,)
    # The ranked reviewer chain ``[t3.roles.review] candidates``; empty = one ``review`` role binding if given, else derived
    # (``reviewer_chain``).
    review_candidates: tuple[T3RoleBinding, ...] = ()
    # The implementer's own instance/model as the last reviewer (new thread, flagged): the owner's explicit override.
    review_same_model_last_resort: bool = True
    # Whether a ``[t3.roles.review]`` table was given at all (the served engine requires one, even an empty one).
    review_declared: bool = False
    # The ranked implementers ``[t3.roles.implementation] candidates`` (the first is also the ``implementation`` role
    # binding); empty = the single ``instance_id``/``model`` form, which behaves exactly as before.
    implementation_candidates: tuple[T3ImplementerCandidate, ...] = ()
    # Whether an attempt that runs out of usage or credit may continue on the next ready implementer (checkpoint and
    # reroute). A submission's ``provider.constraints.allow_switch`` overrides it per task.
    implementation_allow_switch: bool = False
    # Held only when a caller passes it explicitly (tests, a secret manager); otherwise read from
    # ``token_env`` at use time so the token never sits in a config object or file.
    _token: Secret | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not (self.url.startswith("ws://") or self.url.startswith("wss://")):
            raise ContractValidationError("t3 url must be a ws:// or wss:// URL")
        if "@" in self.url.split("/", 3)[2]:
            raise ContractValidationError("t3 url must not embed credentials")
        try:
            host = urlsplit(self.url).hostname
        except ValueError:
            raise ContractValidationError("t3 url is not a valid URL") from None
        if not host:
            raise ContractValidationError("t3 url needs a host")
        if self.url.startswith("ws://") and not _is_loopback_host(host) and not self.allow_plaintext_network:
            raise ContractValidationError(
                "t3 url is plain ws:// to a non-loopback host: the bearer token would cross the network unencrypted; "
                "use wss://, or set allow_plaintext_network = true for a private link you trust (a VM to its host)"
            )
        if not self.project_id:
            raise ContractValidationError("t3 project_id is required")
        if self.approval_timeout_seconds <= 0:
            raise ContractValidationError("t3 approval_timeout_seconds must be positive")
        if self.provider_timeout_seconds <= 0:
            raise ContractValidationError("t3 provider_timeout_seconds must be positive")
        names = [item.instance_id for item in self.instances]
        if len(names) != len(set(names)):
            raise ContractValidationError("duplicate t3 instance_id")
        if not _NAME.fullmatch(self.token_env or ""):
            raise ContractValidationError("t3 token_env must be an environment variable name")
        for orchid_project, t3_project in self.project_ids:
            if not orchid_project or not t3_project:
                raise ContractValidationError("t3 project_ids entries need an Orchid and a T3 project id")
        if not isinstance(self.accepted_server_versions, tuple) or not self.accepted_server_versions:
            raise ContractValidationError("t3 accepted_server_versions must list at least one exact T3 version")
        if not all(isinstance(version, str) for version in self.accepted_server_versions):
            raise ContractValidationError("t3 accepted_server_versions must list exact T3 versions as strings")
        # Normalized like the TOML parser does (``v0.1.15`` is ``0.1.15``), so a config built in code compares the same way.
        object.__setattr__(
            self, "accepted_server_versions",
            tuple(dict.fromkeys(normalize_server_version(version) for version in self.accepted_server_versions)),
        )
        for version in self.accepted_server_versions:
            if not isinstance(version, str) or not is_exact_server_version(version):
                raise ContractValidationError(
                    f"t3 accepted_server_versions: {version!r} is not an exact T3 version "
                    "(no wildcards or ranges; for example \"0.1.13\")"
                )
        self._validate_roles()

    def accepts_server_version(self, reported: str) -> bool:
        """Whether a ``serverVersion`` reported by T3 is one the owner approved (exact match, leading ``v`` ignored)."""

        return normalize_server_version(reported) in self.accepted_server_versions

    def _validate_roles(self) -> None:
        if self.implementation_candidates:
            primary = self.implementation_candidates[0].binding
            if self.role("implementation") is None:
                object.__setattr__(self, "roles", (*self.roles, primary))
            elif self.role("implementation") != primary:
                raise ContractValidationError(
                    "t3 role implementation: give either instance_id/model or candidates, not both"
                )
        elif self.implementation_allow_switch:
            raise ContractValidationError("t3 role implementation: allow_switch needs a candidates list")
        seen = [binding.role for binding in self.roles]
        if len(seen) != len(set(seen)):
            raise ContractValidationError("duplicate t3 role")
        for binding in self.roles:
            self._check_binding(binding)
        if self.review_candidates and self.role("review") is not None:
            raise ContractValidationError("t3 role review: give either instance_id/model or candidates, not both")
        if self.role("review") is not None or self.review_candidates:
            object.__setattr__(self, "review_declared", True)
        keys = [(item.instance_id, item.model) for item in self.review_candidates]
        if len(keys) != len(set(keys)):
            raise ContractValidationError("t3 role review: duplicate candidate")
        models: dict[str, str] = {}
        for binding in self.review_candidates:
            if binding.role != "review":
                raise ContractValidationError("t3 role review: candidates must be review bindings")
            self._check_binding(binding)
            if models.setdefault(binding.instance_id, binding.model) != binding.model:
                # One adapter (provider alias ``t3-<instance>``) per instance: a second model there would share its alias.
                raise ContractValidationError(
                    f"t3 role review: instance {binding.instance_id} is listed with two models; list one per instance"
                )
        self._validate_implementers()
        implementation = self.role("implementation")
        if implementation is not None and not self.implementation_candidates:
            for review in self.explicit_reviewers():
                if not check_independence(self.instances, implementation.instance_id, review.instance_id):
                    raise ContractValidationError(
                        "t3 roles: the reviewer must come from a different provider_family than the implementer"
                    )
        for review in self.explicit_reviewers() if self.implementation_candidates else ():
            # Ranked implementers: the family that actually implemented is skipped at review time; a reviewer that could
            # never review any of them is a configuration error.
            if not any(check_independence(self.instances, item.instance_id, review.instance_id)
                       for item in self.implementation_candidates):
                raise ContractValidationError(
                    "t3 roles: the reviewer must come from a different provider_family than at least one implementer"
                )

    def _validate_implementers(self) -> None:
        candidates = self.implementation_candidates
        if not candidates:
            return
        if len(candidates) > MAX_IMPLEMENTATION_CANDIDATES:
            raise ContractValidationError(
                f"t3 role implementation: at most {MAX_IMPLEMENTATION_CANDIDATES} candidates are supported"
            )
        models: dict[str, str] = {}
        for item in candidates:
            self._check_binding(item.binding)
            if item.instance_id in models:
                raise ContractValidationError(
                    f"t3 role implementation: instance {item.instance_id} is listed twice; list each instance once"
                )
            models[item.instance_id] = item.model
        # One adapter (provider alias ``t3-<instance>``) serves an instance in every role, so it runs one model.
        for review in self.explicit_reviewers():
            if models.get(review.instance_id, review.model) != review.model:
                raise ContractValidationError(
                    f"t3 roles: instance {review.instance_id} implements with {models[review.instance_id]} and reviews "
                    f"with {review.model}; one instance runs one model"
                )

    def _check_binding(self, binding: T3RoleBinding) -> None:
        descriptor = self.descriptor(binding.instance_id)
        if descriptor is None:
            raise ContractValidationError(f"t3 role {binding.role}: instance {binding.instance_id} is not declared")
        if not descriptor.enabled:
            raise ContractValidationError(f"t3 role {binding.role}: instance {binding.instance_id} is disabled")
        if not descriptor.supports_restricted_mode:
            raise ContractValidationError(
                f"t3 role {binding.role}: instance {binding.instance_id} does not declare approval-required"
            )
        if not descriptor.accepts_model(binding.model):
            raise ContractValidationError(
                f"t3 role {binding.role}: model {binding.model} is not declared for {binding.instance_id}"
            )
        if binding.role == "plan" and descriptor.billing_mode != "subscription":
            raise ContractValidationError(
                f"t3 role plan: instance {binding.instance_id} uses {descriptor.billing_mode} billing; "
                "plan role supports subscription billing only"
            )

    def role(self, name: str) -> T3RoleBinding | None:
        return next((binding for binding in self.roles if binding.role == name), None)

    def explicit_reviewers(self) -> tuple[T3RoleBinding, ...]:
        """The reviewers the owner named: the ``candidates`` list, or the single ``review`` binding (a chain of one)."""

        if self.review_candidates:
            return self.review_candidates
        review = self.role("review")
        return (review,) if review is not None else ()

    def reviewer_chain(self) -> tuple[T3RoleBinding, ...]:
        """The ranked reviewers of a different provider family than the implementer, without the last resort.

        Explicit (``candidates``, or one ``instance_id``/``model``) when given; otherwise every enabled instance that
        supports the restricted mode and whose family differs from the implementer's, in declaration order, each with its
        first declared model."""

        explicit = self.explicit_reviewers()
        if explicit:
            return explicit
        if self.implementation_candidates:
            # Ranked implementers: every enabled instance that is independent of at least one of them (the family that
            # actually implemented is skipped at review time), with the model it implements with, if any.
            models = {item.instance_id: item.model for item in self.implementation_candidates}
            return tuple(
                T3RoleBinding("review", item.instance_id, models.get(item.instance_id, item.models[0]))
                for item in self.instances
                if item.enabled and item.supports_restricted_mode
                and any(check_independence(self.instances, other.instance_id, item.instance_id)
                        for other in self.implementation_candidates)
            )
        implementation = self.role("implementation")
        implementer = self.descriptor(implementation.instance_id) if implementation is not None else None
        if implementer is None:
            return ()
        return tuple(
            T3RoleBinding("review", item.instance_id, item.models[0])
            for item in self.instances
            if item.enabled and item.supports_restricted_mode and item.provider_family != implementer.provider_family
        )

    def last_resort_reviewer(self) -> T3RoleBinding | None:
        """The implementer's own instance and model as a reviewer, when ``same_model_last_resort`` allows it."""

        implementation = self.role("implementation")
        if implementation is None or not self.review_same_model_last_resort:
            return None
        return T3RoleBinding("review", implementation.instance_id, implementation.model)

    def project_for(self, orchid_project_id: str) -> str:
        return dict(self.project_ids).get(orchid_project_id, self.project_id)

    def resolve_token(self) -> Secret:
        """The bearer token, or a ``ContractValidationError`` that says where it was looked for (never its value).
        ``token_file`` wins over ``token_env`` when both are set."""

        if self._token is not None:
            return self._token
        if self.token_file is not None:
            return read_token_file(self.token_file)
        value = os.environ.get(self.token_env, "").strip()
        if not value:
            raise ContractValidationError(f"no t3 token: set ${self.token_env} or token_file")
        return Secret(value)

    def token(self) -> Secret | None:
        try:
            return self.resolve_token()
        except ContractValidationError:
            return None

    def with_token(self, token: str) -> "T3EngineConfig":
        from dataclasses import replace

        return replace(self, _token=Secret(token))

    def descriptor(self, instance_id: str) -> T3InstanceDescriptor | None:
        return next((item for item in self.instances if item.instance_id == instance_id), None)


def parse_t3_config(data: Mapping[str, Any]) -> T3EngineConfig:
    table = data.get("t3", data)
    if not isinstance(table, Mapping):
        raise ContractValidationError("t3 configuration must be an object")
    descriptors = []
    for raw in table.get("instances", []):
        if not isinstance(raw, Mapping):
            raise ContractValidationError("each t3 instance must be an object")
        unknown_instance = sorted(set(raw) - _INSTANCE_KEYS)
        if unknown_instance:
            raise ContractValidationError(f"unknown t3 instance keys: {unknown_instance}")
        raw_billing = raw.get("billing_mode", "subscription")
        if type(raw_billing) is not str:
            raise ContractValidationError("t3 instance billing_mode must be 'subscription' or 'api'")
        descriptors.append(
            T3InstanceDescriptor(
                instance_id=str(raw.get("instance_id", "")),
                provider_family=str(raw.get("provider_family", "")),
                models=tuple(raw.get("models", ())),
                approval_support=tuple(raw.get("approval_support", (RESTRICTED_RUNTIME_MODE,))),
                enabled=bool(raw.get("enabled", True)),
                options=tuple(dict(item) for item in raw.get("options", ())),
                discover_models=raw.get("discover_models", False),
                billing_mode=raw_billing,
                estimated_usd=raw.get("estimated_usd"),
                allow_estimated_spend=raw.get("allow_estimated_spend", False),
            )
        )
    if "token" in table:
        raise ContractValidationError(
            "t3 token must come from the environment (token_env) or a token_file, not the config file"
        )
    unknown = sorted(set(table) - _TABLE_KEYS)
    if unknown:
        raise ContractValidationError(f"unknown t3 configuration keys: {unknown}")
    raw_roles = table.get("roles", {})
    if not isinstance(raw_roles, Mapping):
        raise ContractValidationError("t3 roles must be a table of role name -> {instance_id, model}")
    roles = []
    review_candidates: list[T3RoleBinding] = []
    same_model_last_resort = True
    review_declared = False
    implementation_candidates: list[T3ImplementerCandidate] = []
    allow_switch = False
    for name, raw in raw_roles.items():
        if name == "implementation" and isinstance(raw, Mapping) and ("candidates" in raw or "allow_switch" in raw):
            if set(raw) - _IMPLEMENTATION_KEYS:
                raise ContractValidationError("t3 role implementation: give either instance_id/model or candidates, not both")
            allow_switch = _strict_bool(raw, "allow_switch", False, label="t3 role implementation")
            raw_candidates = raw.get("candidates")
            if not isinstance(raw_candidates, list) or not raw_candidates:
                raise ContractValidationError(
                    "t3 role implementation: candidates must be a non-empty list of {instance_id, model}"
                )
            for item in raw_candidates:
                if not isinstance(item, Mapping) or not {"instance_id", "model"} <= set(item) or set(item) - _IMPLEMENTER_KEYS:
                    raise ContractValidationError(
                        "t3 role implementation: each candidate must be {instance_id, model[, prior, risk, size]}"
                    )
                prior = item.get("prior", 0.0)
                implementation_candidates.append(T3ImplementerCandidate(
                    T3RoleBinding("implementation", str(item["instance_id"]), str(item["model"])),
                    prior=prior,
                    risk=_prior_table(item.get("risk"), "t3 role implementation: risk"),
                    size=_prior_table(item.get("size"), "t3 role implementation: size"),
                ))
            continue
        if name == "review" and isinstance(raw, Mapping) and not set(raw) - _REVIEW_KEYS:
            review_declared = True
            same_model_last_resort = _strict_bool(raw, "same_model_last_resort", True, label="t3 role review")
            if "candidates" in raw:
                if "instance_id" in raw or "model" in raw:
                    raise ContractValidationError("t3 role review: give either instance_id/model or candidates, not both")
                raw_candidates = raw["candidates"]
                if not isinstance(raw_candidates, list) or not raw_candidates:
                    raise ContractValidationError("t3 role review: candidates must be a non-empty list of {instance_id, model}")
                for item in raw_candidates:
                    if not isinstance(item, Mapping) or set(item) != {"instance_id", "model"}:
                        raise ContractValidationError("t3 role review: each candidate must be {instance_id, model}")
                    review_candidates.append(T3RoleBinding("review", str(item["instance_id"]), str(item["model"])))
                continue
            if "instance_id" not in raw and "model" not in raw:
                continue  # derived chain
            roles.append(T3RoleBinding("review", str(raw.get("instance_id", "")), str(raw.get("model", ""))))
            continue
        if not isinstance(raw, Mapping) or set(raw) - {"instance_id", "model"}:
            raise ContractValidationError(f"t3 role {name} must be {{instance_id, model}}")
        roles.append(T3RoleBinding(str(name), str(raw.get("instance_id", "")), str(raw.get("model", ""))))
    raw_projects = table.get("project_ids", {})
    if not isinstance(raw_projects, Mapping):
        raise ContractValidationError("t3 project_ids must be a table of Orchid project id -> T3 project id")
    state_dir = table.get("state_dir")
    token_file = table.get("token_file")
    return T3EngineConfig(
        accepted_server_versions=_accepted_versions(table),
        url=str(table.get("url", "")),
        project_id=str(table.get("project_id", "")),
        token_env=str(table.get("token_env", DEFAULT_TOKEN_ENV)),
        state_dir=Path(str(state_dir)).expanduser() if state_dir else None,
        approval_timeout_seconds=float(table.get("approval_timeout_seconds", 120.0)),
        require_server_config=bool(table.get("require_server_config", True)),
        instances=tuple(descriptors),
        token_file=Path(str(token_file)).expanduser() if token_file else None,
        allow_plaintext_network=_strict_bool(table, "allow_plaintext_network", False),
        provider_timeout_seconds=float(table.get("provider_timeout_seconds", 1800.0)),
        roles=tuple(roles),
        project_ids=tuple((str(key), str(value)) for key, value in raw_projects.items()),
        review_candidates=tuple(review_candidates),
        review_same_model_last_resort=same_model_last_resort,
        review_declared=review_declared,
        implementation_candidates=tuple(implementation_candidates),
        implementation_allow_switch=allow_switch,
    )


def _accepted_versions(table: Mapping[str, Any]) -> tuple[str, ...]:
    if "accepted_server_versions" not in table:
        return (T3_PINNED_VERSION,)
    raw = table["accepted_server_versions"]
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ContractValidationError("t3 accepted_server_versions must be a list of version strings")
    if not raw:
        raise ContractValidationError("t3 accepted_server_versions must list at least one exact T3 version")
    return tuple(dict.fromkeys(normalize_server_version(item) for item in raw))


def _strict_bool(table: Mapping[str, Any], key: str, default: bool, *, label: str = "t3") -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ContractValidationError(f"{label} {key} must be true or false")
    return value


def load_t3_config(path: str | Path) -> T3EngineConfig:
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
        data = tomllib.loads(text) if source.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError) as exc:
        raise ContractValidationError(f"cannot read t3 configuration: {source}") from exc
    return parse_t3_config(data)


# -- routing ----------------------------------------------------------------------------------


def eligible_instances(
    descriptors: Iterable[T3InstanceDescriptor],
    *,
    model: str | None = None,
    exclude_families: Iterable[str] = (),
    require_restricted_mode: bool = True,
) -> list[T3InstanceDescriptor]:
    """Deterministic candidate filter: enabled, supports the restricted runtime mode, runs ``model``
    when given, and is not from an excluded provider family. Sorted by instance id."""

    excluded = {independence_key(family) for family in exclude_families}
    return sorted(
        (
            item
            for item in descriptors
            if item.enabled
            and (item.supports_restricted_mode or not require_restricted_mode)
            and (model is None or item.accepts_model(model))
            and item.provider_family not in excluded
        ),
        key=lambda item: item.instance_id,
    )


def reviewer_candidates(
    descriptors: Sequence[T3InstanceDescriptor], implementer_instance: str
) -> list[T3InstanceDescriptor]:
    """Instances allowed to review work implemented on ``implementer_instance``: a different
    provider family, never merely a different instance of the same family."""

    implementer = next((item for item in descriptors if item.instance_id == implementer_instance), None)
    if implementer is None:
        raise ContractValidationError("implementer instance has no descriptor")
    return eligible_instances(descriptors, exclude_families={implementer.provider_family})


def check_independence(
    descriptors: Sequence[T3InstanceDescriptor], implementer_instance: str, reviewer_instance: str
) -> bool:
    by_id = {item.instance_id: item for item in descriptors}
    implementer, reviewer = by_id.get(implementer_instance), by_id.get(reviewer_instance)
    return (
        implementer is not None
        and reviewer is not None
        and independence_key(implementer.provider_family) != independence_key(reviewer.provider_family)
    )


__all__ = [
    "DEFAULT_TOKEN_ENV",
    "ROLE_NAMES",
    "MAX_IMPLEMENTATION_CANDIDATES",
    "T3EngineConfig",
    "T3ImplementerCandidate",
    "T3InstanceDescriptor",
    "T3RoleBinding",
    "check_independence",
    "eligible_instances",
    "independence_key",
    "load_t3_config",
    "parse_t3_config",
    "read_token_file",
    "reviewer_candidates",
    "t3_availability_key",
]
