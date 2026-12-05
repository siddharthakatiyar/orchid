"""``[t3] accepted_server_versions``: the owner approves exact T3 versions, and a refusal says which version it saw.

Adapter-level checks run against the fake T3 server; the supervisor path (execution result and the BLOCKED event reason
that ``orchidctl events`` prints) is in ``tests/orchidctl/test_t3_engine.py``.
"""

from __future__ import annotations

import pytest

from contracts import CancellationToken, ContractValidationError, NormalizedOutcome
from providers import AdapterStatus
from providers.outcome import OutcomeClassificationContext, RawAdapterOutcome, classify_adapter_outcome
from providers.t3_config import T3EngineConfig, parse_t3_config
from providers.t3_protocol import T3_PINNED_VERSION
from tests.providers.t3_fake import FakeT3Server
from tests.providers.test_t3_thread import TARGET, adapter_for, complete_script, config, request_for

NIGHTLY = "0.1.15-nightly.20261205.5786"


def table(**overrides):
    value = {"url": "ws://127.0.0.1:3773/ws", "project_id": "t3-proj"}
    value.update(overrides)
    return {"t3": value}


def served(version: str) -> dict:
    return {"settings": {"snoozeLimitedThreads": False}, "environment": {"serverVersion": version}}


# -- configuration --------------------------------------------------------------------------------------------------


def test_without_the_setting_only_the_built_in_pin_is_accepted():
    cfg = parse_t3_config(table())
    assert cfg.accepted_server_versions == (T3_PINNED_VERSION,)
    assert cfg.accepts_server_version(T3_PINNED_VERSION) and cfg.accepts_server_version(f"v{T3_PINNED_VERSION}")
    assert not cfg.accepts_server_version(NIGHTLY)


def test_an_accepted_list_is_exact_and_ignores_a_leading_v():
    cfg = parse_t3_config(table(accepted_server_versions=["0.1.13", f"v{NIGHTLY}", NIGHTLY]))
    assert cfg.accepted_server_versions == ("0.1.13", NIGHTLY)  # normalized and de-duplicated
    assert cfg.accepts_server_version(NIGHTLY) and cfg.accepts_server_version(f" v{NIGHTLY} ")
    # Exact: neither a prefix nor a later nightly of the same release is accepted.
    assert not cfg.accepts_server_version("0.1.15")
    assert not cfg.accepts_server_version("0.1.15-nightly.20261206.5800")
    assert not cfg.accepts_server_version("0.1.1")


@pytest.mark.parametrize("value", ["0.1.13", 13, {"v": "0.1.13"}, ["0.1.13", 14], [None], True])
def test_a_badly_typed_setting_is_refused(value):
    with pytest.raises(ContractValidationError, match="accepted_server_versions must be a list of version strings"):
        parse_t3_config(table(accepted_server_versions=value))


def test_an_empty_list_is_refused():
    with pytest.raises(ContractValidationError, match="at least one exact T3 version"):
        parse_t3_config(table(accepted_server_versions=[]))


@pytest.mark.parametrize("value", ["*", "0.1.*", ">=0.1.13", "^0.1.13", "0.1.13 - 0.1.15", "latest", "", "v", "0.1.x || 0.2"])
def test_wildcards_ranges_and_non_versions_are_refused(value):
    with pytest.raises(ContractValidationError, match="not an exact T3 version"):
        parse_t3_config(table(accepted_server_versions=[value]))


def test_the_dataclass_refuses_an_empty_tuple_too():
    with pytest.raises(ContractValidationError, match="at least one exact T3 version"):
        T3EngineConfig(url="ws://127.0.0.1:3773/ws", project_id="p", accepted_server_versions=())


# -- the adapter's check --------------------------------------------------------------------------------------------


def test_an_owner_accepted_nightly_runs(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config=served(NIGHTLY)) as server:
        cfg = config(server, tmp_path, accepted_server_versions=(T3_PINNED_VERSION, NIGHTLY))
        raw = adapter_for(server, tmp_path, cfg=cfg).invoke_raw(request, CancellationToken())
        assert len(server.launches) == 1
    assert raw.adapter_status is AdapterStatus.COMPLETED, raw.safe_error_code
    assert raw.safe_error_detail == ()


def test_a_version_the_owner_did_not_accept_is_refused_and_named(tmp_path):
    request = request_for(tmp_path / "wt")
    with FakeT3Server(complete_script(request), server_config=served(f"v{NIGHTLY}")) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
        assert server.launches == []  # nothing is launched on an unapproved server
    assert raw.adapter_status is AdapterStatus.MISCONFIGURED
    assert raw.safe_error_code == "t3_version_not_pinned"
    assert raw.safe_error_detail == (("server_version", NIGHTLY),)


def test_a_hostile_reported_version_is_sanitized_and_bounded(tmp_path):
    request = request_for(tmp_path / "wt")
    reported = "0.1.16 $(rm -rf ~) Bearer abc/def\n" + "x" * 200
    with FakeT3Server(complete_script(request), server_config=served(reported)) as server:
        raw = adapter_for(server, tmp_path).invoke_raw(request, CancellationToken())
    assert raw.safe_error_code == "t3_version_not_pinned"
    (key, value), = raw.safe_error_detail
    assert key == "server_version" and len(value) <= 64
    assert all(ch.isalnum() or ch in "._:-" for ch in value)


# -- detail plumbing --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("detail", [
    (("server_version", "has space"),),
    (("Server-Version", "0.1.15"),),
    (("server_version", ""),),
    (("a", "1"), ("a", "2")),
    tuple((f"k{i}", "1") for i in range(5)),
    ("server_version",),
])
def test_raw_outcome_refuses_unsafe_detail(detail):
    with pytest.raises(ValueError):
        RawAdapterOutcome(AdapterStatus.MISCONFIGURED, "t0", "t1", safe_error_code="x", safe_error_detail=detail)


def test_classification_carries_the_detail_of_a_failure_only(tmp_path):
    request = request_for(tmp_path / "wt")
    context = OutcomeClassificationContext(request, "t3_thread_v1/1")
    failed = RawAdapterOutcome(
        AdapterStatus.MISCONFIGURED, "t0", "t1", safe_error_code="t3_version_not_pinned",
        safe_error_detail=(("server_version", NIGHTLY),),
    )
    result = classify_adapter_outcome(failed, TARGET, context)
    assert result.outcome is NormalizedOutcome.NEEDS_HUMAN
    assert result.failure_reason == "t3_version_not_pinned"
    assert result.failure_detail == (("server_version", NIGHTLY),)
    completed = classify_adapter_outcome(RawAdapterOutcome(AdapterStatus.COMPLETED, "t0", "t1", exit_code=0), TARGET, context)
    assert completed.failure_reason is None and completed.failure_detail == ()
